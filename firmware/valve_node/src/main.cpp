/**
 * RAK4631 Valve Node Firmware
 *
 * Controls latching solenoid valves via RAK13001 relay module + DRV8871 H-bridge
 * Communicates via Meshtastic mesh network using PRIVATE_APP port
 *
 * Hardware:
 * - RAK19003 WisBlock Base Board
 * - RAK4631 nRF52840 + SX1262 LoRa module
 * - RAK13001 Relay Module (optional, for high-current switching)
 * - DRV8871 H-Bridge for latching solenoid control
 *
 * DRV8871 Connections (directly to RAK4631 GPIO or via RAK13001):
 * - IN1: GPIO for direction control
 * - IN2: GPIO for direction control
 * - Solenoid connected to motor outputs
 *
 * Latching Solenoid Control:
 * - To OPEN: Pulse IN1=HIGH, IN2=LOW for 50-100ms
 * - To CLOSE: Pulse IN1=LOW, IN2=HIGH for 50-100ms
 * - After pulse, both LOW (no holding current needed for latching type)
 */

#include <Arduino.h>
#include <ArduinoJson.h>
#include <Adafruit_LittleFS.h>
#include <InternalFileSystem.h>

using namespace Adafruit_LittleFS_Namespace;

// =============================================================================
// Configuration
// =============================================================================

// Number of valve channels (max 4 for typical setup)
#define NUM_VALVES 4

// DRV8871 H-Bridge pin assignments per channel
// Adjust these based on your WisBlock IO slot connections
const uint8_t VALVE_IN1_PINS[NUM_VALVES] = {WB_IO1, WB_IO3, WB_IO5, WB_A0};
const uint8_t VALVE_IN2_PINS[NUM_VALVES] = {WB_IO2, WB_IO4, WB_IO6, WB_A1};

// Pulse duration for latching solenoids (ms)
#define PULSE_DURATION_MS 100

// Meshtastic PRIVATE_APP port number
#define PRIVATE_APP_PORT 256

// LED for status indication
#define STATUS_LED LED_BUILTIN

// Watchdog timeout (seconds)
#define WATCHDOG_TIMEOUT_S 30

// State persistence file
#define STATE_FILE "/valve_state.bin"

// =============================================================================
// Valve State
// =============================================================================

enum ValveState : uint8_t {
    VALVE_UNKNOWN = 0,
    VALVE_OPEN = 1,
    VALVE_CLOSED = 2
};

ValveState valveStates[NUM_VALVES] = {VALVE_UNKNOWN};

// =============================================================================
// Non-blocking Valve Control State Machine
// =============================================================================

enum PulseAction : uint8_t {
    PULSE_NONE = 0,
    PULSE_OPENING = 1,
    PULSE_CLOSING = 2
};

struct ValvePulse {
    PulseAction action;
    unsigned long startTime;
};

ValvePulse pendingPulses[NUM_VALVES] = {{PULSE_NONE, 0}};

// =============================================================================
// Non-blocking LED State
// =============================================================================

struct LEDState {
    bool active;
    unsigned long startTime;
    unsigned long duration;
};

LEDState ledState = {false, 0, 0};

// =============================================================================
// Meshtastic Integration (Simplified for standalone operation)
// =============================================================================

// Buffer for incoming messages
char msgBuffer[256];
int msgBufferIndex = 0;

// =============================================================================
// Watchdog Timer (nRF52840)
// =============================================================================

void initWatchdog() {
    // Configure watchdog for WATCHDOG_TIMEOUT_S seconds
    NRF_WDT->CONFIG = WDT_CONFIG_SLEEP_Run << WDT_CONFIG_SLEEP_Pos;
    NRF_WDT->CRV = WATCHDOG_TIMEOUT_S * 32768;  // 32.768 kHz clock
    NRF_WDT->RREN = WDT_RREN_RR0_Enabled << WDT_RREN_RR0_Pos;
    NRF_WDT->TASKS_START = 1;
    Serial.println("Watchdog initialized");
}

void feedWatchdog() {
    NRF_WDT->RR[0] = WDT_RR_RR_Reload;
}

// =============================================================================
// State Persistence
// =============================================================================

File stateFile(InternalFS);

void saveValveState() {
    if (stateFile.open(STATE_FILE, FILE_O_WRITE)) {
        stateFile.seek(0);
        stateFile.write(valveStates, sizeof(valveStates));
        stateFile.close();
        Serial.println("Valve state saved to flash");
    } else {
        Serial.println("Failed to save valve state");
    }
}

void loadValveState() {
    if (stateFile.open(STATE_FILE, FILE_O_READ)) {
        uint8_t loadedStates[NUM_VALVES];
        if (stateFile.read(loadedStates, sizeof(loadedStates)) == sizeof(loadedStates)) {
            for (int i = 0; i < NUM_VALVES; i++) {
                valveStates[i] = (ValveState)loadedStates[i];
            }
            Serial.println("Valve state loaded from flash");
        }
        stateFile.close();
    } else {
        Serial.println("No saved valve state found");
    }
}

// =============================================================================
// Valve Control Functions (Non-blocking)
// =============================================================================

void initValvePins() {
    for (int i = 0; i < NUM_VALVES; i++) {
        pinMode(VALVE_IN1_PINS[i], OUTPUT);
        pinMode(VALVE_IN2_PINS[i], OUTPUT);
        // Start with both LOW (no current)
        digitalWrite(VALVE_IN1_PINS[i], LOW);
        digitalWrite(VALVE_IN2_PINS[i], LOW);
    }
    Serial.println("Valve pins initialized");
}

bool startOpenValve(uint8_t channel) {
    if (channel >= NUM_VALVES) {
        Serial.printf("Invalid channel: %d\n", channel);
        return false;
    }

    if (pendingPulses[channel].action != PULSE_NONE) {
        Serial.printf("Channel %d busy\n", channel);
        return false;
    }

    Serial.printf("Opening valve channel %d\n", channel);

    // Start pulse to open: IN1=HIGH, IN2=LOW
    digitalWrite(VALVE_IN1_PINS[channel], HIGH);
    digitalWrite(VALVE_IN2_PINS[channel], LOW);

    pendingPulses[channel].action = PULSE_OPENING;
    pendingPulses[channel].startTime = millis();

    return true;
}

bool startCloseValve(uint8_t channel) {
    if (channel >= NUM_VALVES) {
        Serial.printf("Invalid channel: %d\n", channel);
        return false;
    }

    if (pendingPulses[channel].action != PULSE_NONE) {
        Serial.printf("Channel %d busy\n", channel);
        return false;
    }

    Serial.printf("Closing valve channel %d\n", channel);

    // Start pulse to close: IN1=LOW, IN2=HIGH
    digitalWrite(VALVE_IN1_PINS[channel], LOW);
    digitalWrite(VALVE_IN2_PINS[channel], HIGH);

    pendingPulses[channel].action = PULSE_CLOSING;
    pendingPulses[channel].startTime = millis();

    return true;
}

// Debounce flash writes - only save if state changed and after a delay
static bool stateChanged = false;
static unsigned long lastStateChangeTime = 0;
#define FLASH_WRITE_DELAY_MS 5000  // Wait 5 seconds before writing to reduce flash wear

void processValvePulses() {
    unsigned long now = millis();

    for (int i = 0; i < NUM_VALVES; i++) {
        if (pendingPulses[i].action != PULSE_NONE) {
            // Handle millis() overflow: if startTime is in the future, reset it
            if (pendingPulses[i].startTime > now &&
                pendingPulses[i].startTime - now > 0x80000000UL) {
                // Overflow occurred, adjust by treating difference as positive
                pendingPulses[i].startTime = now;
            }

            if (now - pendingPulses[i].startTime >= PULSE_DURATION_MS) {
                // Complete the pulse - stop current
                digitalWrite(VALVE_IN1_PINS[i], LOW);
                digitalWrite(VALVE_IN2_PINS[i], LOW);

                // Update state
                if (pendingPulses[i].action == PULSE_OPENING) {
                    valveStates[i] = VALVE_OPEN;
                    Serial.printf("Valve %d opened\n", i);
                } else if (pendingPulses[i].action == PULSE_CLOSING) {
                    valveStates[i] = VALVE_CLOSED;
                    Serial.printf("Valve %d closed\n", i);
                }

                pendingPulses[i].action = PULSE_NONE;

                // Mark state as changed, will be saved after delay to reduce flash wear
                stateChanged = true;
                lastStateChangeTime = now;
            }
        }
    }

    // Debounced flash write - save state after FLASH_WRITE_DELAY_MS of no changes
    if (stateChanged && (now - lastStateChangeTime >= FLASH_WRITE_DELAY_MS)) {
        saveValveState();
        stateChanged = false;
    }
}

const char* getValveStateStr(ValveState state) {
    switch (state) {
        case VALVE_OPEN: return "o";
        case VALVE_CLOSED: return "c";
        default: return "u";
    }
}

// =============================================================================
// Non-blocking LED Control
// =============================================================================

void startLEDBlink(unsigned long duration) {
    digitalWrite(STATUS_LED, HIGH);
    ledState.active = true;
    ledState.startTime = millis();
    ledState.duration = duration;
}

void processLED() {
    if (ledState.active) {
        if (millis() - ledState.startTime >= ledState.duration) {
            digitalWrite(STATUS_LED, LOW);
            ledState.active = false;
        }
    }
}

// =============================================================================
// Message Protocol
// =============================================================================

/**
 * Parse and handle incoming JSON command
 *
 * Command format (compact for LoRa):
 * {"c":"vs","r":"abc12345","ch":0,"st":"o"}  // valve_set open
 * {"c":"vs","r":"abc12345","ch":0,"st":"c"}  // valve_set close
 * {"c":"vg","r":"abc12345","ch":0}           // valve_get
 * {"c":"p","r":"abc12345"}                   // ping
 * {"c":"s","r":"abc12345"}                   // status
 */
String handleCommand(const char* json) {
    StaticJsonDocument<256> doc;
    DeserializationError error = deserializeJson(doc, json);

    if (error) {
        Serial.printf("JSON parse error: %s\n", error.c_str());
        return "{\"a\":false,\"e\":\"parse\"}";
    }

    const char* cmd = doc["c"] | doc["cmd"];
    const char* requestId = doc["r"] | doc["rid"] | "";

    StaticJsonDocument<256> response;
    response["r"] = requestId;
    response["a"] = true;

    // Handle valve_set command
    if (strcmp(cmd, "vs") == 0 || strcmp(cmd, "valve_set") == 0) {
        // Validate channel field is present
        if (!doc.containsKey("ch")) {
            response["a"] = false;
            response["e"] = "missing_ch";
        } else if (!doc.containsKey("st")) {
            response["a"] = false;
            response["e"] = "missing_st";
        } else {
            int channel = doc["ch"];
            const char* state = doc["st"] | "";  // Default to empty string if null

            if (channel < 0 || channel >= NUM_VALVES) {
                response["a"] = false;
                response["e"] = "invalid_ch";
            } else if (state == nullptr || state[0] == '\0') {
                response["a"] = false;
                response["e"] = "invalid_st";
            } else {
                bool success = false;
                if (strcmp(state, "o") == 0 || strcmp(state, "open") == 0) {
                    success = startOpenValve(channel);
                } else if (strcmp(state, "c") == 0 || strcmp(state, "close") == 0) {
                    success = startCloseValve(channel);
                } else {
                    response["a"] = false;
                    response["e"] = "invalid_st";
                }

                if (success) {
                    response["ch"] = channel;
                    response["st"] = state;
                } else if (!response.containsKey("e")) {
                    response["a"] = false;
                    response["e"] = "busy";
                }
            }
        }

    // Handle valve_get command
    } else if (strcmp(cmd, "vg") == 0 || strcmp(cmd, "valve_get") == 0) {
        if (!doc.containsKey("ch")) {
            response["a"] = false;
            response["e"] = "missing_ch";
        } else {
            int channel = doc["ch"];
            if (channel >= 0 && channel < NUM_VALVES) {
                response["ch"] = channel;
                response["st"] = getValveStateStr(valveStates[channel]);
            } else {
                response["a"] = false;
                response["e"] = "invalid_ch";
            }
        }

    // Handle ping command
    } else if (strcmp(cmd, "p") == 0 || strcmp(cmd, "ping") == 0) {
        response["type"] = "valve";
        response["ch_cnt"] = NUM_VALVES;

    // Handle status command
    } else if (strcmp(cmd, "s") == 0 || strcmp(cmd, "status") == 0) {
        JsonArray states = response.createNestedArray("v");
        for (int i = 0; i < NUM_VALVES; i++) {
            states.add(getValveStateStr(valveStates[i]));
        }

    } else {
        response["a"] = false;
        response["e"] = "unknown";
    }

    String output;
    serializeJson(response, output);
    return output;
}

// =============================================================================
// Serial Command Interface (for testing without Meshtastic)
// =============================================================================

void handleSerialInput() {
    while (Serial.available()) {
        char c = Serial.read();

        if (c == '\n' || c == '\r') {
            if (msgBufferIndex > 0) {
                msgBuffer[msgBufferIndex] = '\0';
                Serial.printf("Received: %s\n", msgBuffer);

                String response = handleCommand(msgBuffer);
                Serial.printf("Response: %s\n", response.c_str());

                msgBufferIndex = 0;
            }
        } else if (msgBufferIndex < sizeof(msgBuffer) - 1) {
            msgBuffer[msgBufferIndex++] = c;
        }
    }
}

// =============================================================================
// Main Setup & Loop
// =============================================================================

void setup() {
    Serial.begin(115200);
    delay(2000);  // Wait for serial monitor

    Serial.println("\n========================================");
    Serial.println("RAK4631 Valve Node - Solar Control System");
    Serial.println("========================================\n");

    // Initialize internal filesystem for state persistence
    InternalFS.begin();

    // Initialize status LED
    pinMode(STATUS_LED, OUTPUT);
    startLEDBlink(100);

    // Initialize valve control pins
    initValvePins();

    // Load saved valve state from flash
    loadValveState();

    // Only close unknown valves on first boot (not all valves every time)
    Serial.println("Checking valve states...");
    for (int i = 0; i < NUM_VALVES; i++) {
        if (valveStates[i] == VALVE_UNKNOWN) {
            Serial.printf("Valve %d unknown, closing...\n", i);
            startCloseValve(i);
            // Wait for pulse to complete before next valve
            while (pendingPulses[i].action != PULSE_NONE) {
                processValvePulses();
                delay(10);
            }
        } else {
            Serial.printf("Valve %d state: %s\n", i, getValveStateStr(valveStates[i]));
        }
    }

    // Initialize watchdog timer
    initWatchdog();

    Serial.println("\nReady! Send JSON commands via Serial.");
    Serial.println("Example: {\"c\":\"vs\",\"r\":\"test\",\"ch\":0,\"st\":\"o\"}");
    Serial.println();

    startLEDBlink(200);
}

void loop() {
    unsigned long now = millis();

    // Feed watchdog
    feedWatchdog();

    // Process non-blocking valve pulses
    processValvePulses();

    // Process non-blocking LED
    processLED();

    // Handle serial commands (for testing)
    handleSerialInput();

    // Heartbeat LED every 5 seconds (non-blocking)
    static unsigned long lastBlink = 0;
    if (now - lastBlink > 5000) {
        startLEDBlink(20);  // Very short blink to save power
        lastBlink = now;
    }
}

// =============================================================================
// Meshtastic Module Integration (Template)
// =============================================================================

/*
 * To integrate with Meshtastic firmware, create a custom module:
 *
 * class ValveModule : public MeshModule {
 * public:
 *     ValveModule() : MeshModule("valve", meshtastic_PortNum_PRIVATE_APP) {}
 *
 * protected:
 *     virtual ProcessMessage handleReceived(const meshtastic_MeshPacket &mp) override {
 *         auto &p = mp.decoded;
 *         String response = handleCommand((const char*)p.payload.bytes);
 *         // Send response back to sender
 *         sendResponse(mp.from, response);
 *         return ProcessMessage::CONTINUE;
 *     }
 *
 *     void sendResponse(NodeNum dest, const String& response) {
 *         meshtastic_MeshPacket *reply = allocDataPacket();
 *         reply->to = dest;
 *         reply->decoded.portnum = meshtastic_PortNum_PRIVATE_APP;
 *         memcpy(reply->decoded.payload.bytes, response.c_str(), response.length());
 *         reply->decoded.payload.size = response.length();
 *         service.sendToMesh(reply);
 *     }
 * };
 *
 * static ValveModule valveModule;
 */
