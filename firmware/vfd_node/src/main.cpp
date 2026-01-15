/**
 * RAK4631 VFD Node Firmware
 *
 * Controls Veichi CL23 Solar Pump Inverter via Modbus RTU over RS485
 * Communicates via Meshtastic mesh network using PRIVATE_APP port
 *
 * Hardware:
 * - RAK19003 WisBlock Base Board
 * - RAK4631 nRF52840 + SX1262 LoRa module
 * - RAK5802 RS485 Module (connected to Serial1)
 *
 * Veichi CL23 Modbus Settings (default):
 * - Baud Rate: 9600
 * - Data Bits: 8
 * - Parity: None
 * - Stop Bits: 1
 * - Slave Address: 1
 */

#include <Arduino.h>
#include <ArduinoJson.h>
#include <ModbusMaster.h>

// =============================================================================
// Configuration
// =============================================================================

// RS485 Serial (RAK5802 on Serial1)
#define RS485_SERIAL Serial1
#define RS485_BAUD 9600
#define RS485_DE_PIN WB_IO1   // Driver Enable pin for RS485 transceiver
#define RS485_RE_PIN WB_IO2   // Receiver Enable pin (active LOW)

// Modbus settings
#define MODBUS_SLAVE_ID 1
#define MODBUS_TIMEOUT_MS 1000  // Shorter timeout for responsiveness

// Veichi CL23 Register Addresses (verify with your manual)
// Note: These are holding register addresses
#define REG_RUN_COMMAND     0x0000  // Run command: 0=Stop, 1=Run
#define REG_FREQ_SETTING    0x0001  // Frequency setting (Hz * 100)
#define REG_RUN_STATUS      0x0002  // Running status flags
#define REG_OUTPUT_FREQ     0x0003  // Output frequency (Hz * 100)
#define REG_OUTPUT_CURRENT  0x0004  // Output current (A * 100)
#define REG_DC_BUS_VOLTAGE  0x0005  // DC bus voltage (V * 10)
#define REG_OUTPUT_VOLTAGE  0x0006  // Output voltage (V * 10)
#define REG_FAULT_CODE      0x0007  // Fault code (0 = no fault)

// LED for status
#define STATUS_LED LED_BUILTIN

// Meshtastic PRIVATE_APP port
#define PRIVATE_APP_PORT 256

// Watchdog timeout (seconds)
#define WATCHDOG_TIMEOUT_S 30

// VFD frequency limits (configurable)
#define VFD_MIN_FREQ 0.0f
#define VFD_MAX_FREQ 60.0f

// Power management for solar operation
#define LOW_POWER_MODE_ENABLED true
#define LOW_POWER_IDLE_MS 30000  // Enter low power mode after 30s of no commands

// =============================================================================
// Global Objects
// =============================================================================

ModbusMaster modbus;

// Cached VFD status
struct VFDStatus {
    bool running;
    float frequency;
    float current;
    float dcVoltage;
    float outputVoltage;
    uint16_t faultCode;
    unsigned long lastUpdate;
} vfdStatus = {false, 0, 0, 0, 0, 0, 0};

// Serial command buffer
char msgBuffer[256];
int msgBufferIndex = 0;

// Non-blocking Modbus state machine
enum ModbusState {
    MODBUS_IDLE,
    MODBUS_READING,
    MODBUS_WAITING,
    MODBUS_VERIFY_START,   // Waiting to verify VFD start
    MODBUS_VERIFY_STOP     // Waiting to verify VFD stop
};

ModbusState modbusState = MODBUS_IDLE;
unsigned long modbusStartTime = 0;

// VFD command result tracking for async verification
struct VFDCommandResult {
    bool pending;
    bool success;
    String requestId;
    unsigned long timestamp;
} vfdPendingResult = {false, false, "", 0};

#define VFD_VERIFY_DELAY_MS 100  // Delay before reading back VFD status

// Non-blocking LED state
struct LEDState {
    bool active;
    unsigned long startTime;
    unsigned long duration;
};

LEDState ledState = {false, 0, 0};

// =============================================================================
// Watchdog Timer (nRF52840)
// =============================================================================

void initWatchdog() {
    NRF_WDT->CONFIG = WDT_CONFIG_SLEEP_Run << WDT_CONFIG_SLEEP_Pos;
    NRF_WDT->CRV = WATCHDOG_TIMEOUT_S * 32768;
    NRF_WDT->RREN = WDT_RREN_RR0_Enabled << WDT_RREN_RR0_Pos;
    NRF_WDT->TASKS_START = 1;
    Serial.println("Watchdog initialized");
}

void feedWatchdog() {
    NRF_WDT->RR[0] = WDT_RR_RR_Reload;
}

// =============================================================================
// RS485 Direction Control
// =============================================================================

void rs485PreTransmission() {
    digitalWrite(RS485_RE_PIN, HIGH);  // Disable receiver
    digitalWrite(RS485_DE_PIN, HIGH);  // Enable driver
    // RAK5802 uses optocoupled RS485 which needs longer settling time
    // 500us is safe for most optocoupled transceivers
    delayMicroseconds(500);
}

void rs485PostTransmission() {
    // Wait for UART TX buffer to complete
    RS485_SERIAL.flush();
    // Allow time for last byte to fully transmit (at 9600 baud, ~1ms per byte)
    delayMicroseconds(1200);
    digitalWrite(RS485_DE_PIN, LOW);   // Disable driver
    digitalWrite(RS485_RE_PIN, LOW);   // Enable receiver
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
// Modbus Communication
// =============================================================================

bool modbusWriteRegister(uint16_t reg, uint16_t value) {
    uint8_t result = modbus.writeSingleRegister(reg, value);

    if (result == modbus.ku8MBSuccess) {
        Serial.printf("Modbus write OK: reg=0x%04X, value=%d\n", reg, value);
        return true;
    } else {
        Serial.printf("Modbus write FAILED: reg=0x%04X, error=0x%02X\n", reg, result);
        return false;
    }
}

bool modbusReadRegisters(uint16_t startReg, uint8_t count, uint16_t* values) {
    uint8_t result = modbus.readHoldingRegisters(startReg, count);

    if (result == modbus.ku8MBSuccess) {
        for (uint8_t i = 0; i < count; i++) {
            values[i] = modbus.getResponseBuffer(i);
        }
        return true;
    } else {
        Serial.printf("Modbus read FAILED: reg=0x%04X, error=0x%02X\n", startReg, result);
        return false;
    }
}

// =============================================================================
// VFD Control Functions
// =============================================================================

bool vfdStartAsync() {
    // Non-blocking version - initiates start, verification happens in processModbusUpdate()
    Serial.println("Starting VFD (async)...");
    bool success = modbusWriteRegister(REG_RUN_COMMAND, 1);
    if (success) {
        // Schedule non-blocking verification
        modbusState = MODBUS_VERIFY_START;
        modbusStartTime = millis();
        // Optimistically assume started - will be corrected by verification
        vfdStatus.running = true;
    }
    return success;
}

bool vfdStopAsync() {
    // Non-blocking version - initiates stop, verification happens in processModbusUpdate()
    Serial.println("Stopping VFD (async)...");
    bool success = modbusWriteRegister(REG_RUN_COMMAND, 0);
    if (success) {
        // Schedule non-blocking verification
        modbusState = MODBUS_VERIFY_STOP;
        modbusStartTime = millis();
        // Optimistically assume stopped - will be corrected by verification
        vfdStatus.running = false;
    }
    return success;
}

// Legacy blocking versions for backward compatibility
bool vfdStart() {
    Serial.println("Starting VFD...");
    bool success = modbusWriteRegister(REG_RUN_COMMAND, 1);
    if (success) {
        // Brief non-blocking pause is handled by RS485 timing
        uint16_t status;
        if (modbusReadRegisters(REG_RUN_STATUS, 1, &status)) {
            vfdStatus.running = (status & 0x01) != 0;
            if (!vfdStatus.running) {
                Serial.println("WARNING: VFD did not start - check fault codes");
            }
        } else {
            // Assume started if write succeeded but read failed
            vfdStatus.running = true;
        }
    }
    return success && vfdStatus.running;
}

bool vfdStop() {
    Serial.println("Stopping VFD...");
    bool success = modbusWriteRegister(REG_RUN_COMMAND, 0);
    if (success) {
        uint16_t status;
        if (modbusReadRegisters(REG_RUN_STATUS, 1, &status)) {
            vfdStatus.running = (status & 0x01) != 0;
        } else {
            vfdStatus.running = false;
        }
    }
    return success;
}

bool vfdSetFrequency(float freqHz) {
    if (freqHz < VFD_MIN_FREQ || freqHz > VFD_MAX_FREQ) {
        Serial.printf("Invalid frequency: %.1f Hz (valid range: %.1f-%.1f)\n",
                      freqHz, VFD_MIN_FREQ, VFD_MAX_FREQ);
        return false;
    }

    uint16_t freqValue = (uint16_t)(freqHz * 100);
    Serial.printf("Setting frequency to %.1f Hz (value=%d)\n", freqHz, freqValue);

    bool success = modbusWriteRegister(REG_FREQ_SETTING, freqValue);
    if (success) {
        vfdStatus.frequency = freqHz;
    }
    return success;
}

bool vfdReadStatus() {
    uint16_t values[8];

    // Read all status registers at once
    if (!modbusReadRegisters(REG_RUN_STATUS, 6, values)) {
        return false;
    }

    vfdStatus.running = (values[0] & 0x01) != 0;  // Bit 0 = running
    vfdStatus.frequency = values[1] / 100.0f;     // REG_OUTPUT_FREQ
    vfdStatus.current = values[2] / 100.0f;       // REG_OUTPUT_CURRENT
    vfdStatus.dcVoltage = values[3] / 10.0f;      // REG_DC_BUS_VOLTAGE
    vfdStatus.outputVoltage = values[4] / 10.0f;  // REG_OUTPUT_VOLTAGE
    vfdStatus.faultCode = values[5];              // REG_FAULT_CODE
    vfdStatus.lastUpdate = millis();

    Serial.printf("VFD Status: run=%d, freq=%.1f, curr=%.1f, dcV=%.0f, outV=%.0f, fault=%d\n",
        vfdStatus.running, vfdStatus.frequency, vfdStatus.current,
        vfdStatus.dcVoltage, vfdStatus.outputVoltage, vfdStatus.faultCode);

    return true;
}

// =============================================================================
// Non-blocking Status Update
// =============================================================================

void scheduleStatusUpdate() {
    if (modbusState == MODBUS_IDLE) {
        modbusState = MODBUS_READING;
        modbusStartTime = millis();
    }
}

void processModbusUpdate() {
    unsigned long now = millis();

    switch (modbusState) {
        case MODBUS_READING:
            // Perform the read (still blocking, but we control when)
            vfdReadStatus();
            modbusState = MODBUS_IDLE;
            break;

        case MODBUS_VERIFY_START:
            // Wait for VFD to process command before verification
            if (now - modbusStartTime >= VFD_VERIFY_DELAY_MS) {
                uint16_t status;
                if (modbusReadRegisters(REG_RUN_STATUS, 1, &status)) {
                    vfdStatus.running = (status & 0x01) != 0;
                    if (!vfdStatus.running) {
                        Serial.println("WARNING: VFD did not start - check fault codes");
                        // Read fault code
                        uint16_t fault;
                        if (modbusReadRegisters(REG_FAULT_CODE, 1, &fault)) {
                            vfdStatus.faultCode = fault;
                            if (fault != 0) {
                                Serial.printf("VFD Fault Code: %d\n", fault);
                            }
                        }
                    } else {
                        Serial.println("VFD start verified");
                    }
                }
                modbusState = MODBUS_IDLE;
            }
            break;

        case MODBUS_VERIFY_STOP:
            // Wait for VFD to process command before verification
            if (now - modbusStartTime >= VFD_VERIFY_DELAY_MS) {
                uint16_t status;
                if (modbusReadRegisters(REG_RUN_STATUS, 1, &status)) {
                    vfdStatus.running = (status & 0x01) != 0;
                    if (vfdStatus.running) {
                        Serial.println("WARNING: VFD did not stop");
                    } else {
                        Serial.println("VFD stop verified");
                    }
                }
                modbusState = MODBUS_IDLE;
            }
            break;

        default:
            break;
    }
}

// =============================================================================
// Message Protocol
// =============================================================================

/**
 * Parse and handle incoming JSON command
 *
 * Command format (compact for LoRa):
 * {"c":"vst","r":"abc12345"}           // vfd_start
 * {"c":"vsp","r":"abc12345"}           // vfd_stop
 * {"c":"vsf","r":"abc12345","f":45.0}  // vfd_set_freq
 * {"c":"vgt","r":"abc12345"}           // vfd_get
 * {"c":"p","r":"abc12345"}             // ping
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

    StaticJsonDocument<512> response;  // Increased for status response
    response["r"] = requestId;
    response["a"] = true;

    if (strcmp(cmd, "vst") == 0 || strcmp(cmd, "vfd_start") == 0) {
        bool success = vfdStart();
        response["a"] = success;
        response["run"] = vfdStatus.running;
        if (!success) {
            if (vfdStatus.faultCode != 0) {
                response["e"] = "vfd_fault";
                response["flt"] = vfdStatus.faultCode;
            } else {
                response["e"] = "modbus";
            }
        }

    } else if (strcmp(cmd, "vsp") == 0 || strcmp(cmd, "vfd_stop") == 0) {
        bool success = vfdStop();
        response["a"] = success;
        response["run"] = vfdStatus.running;
        if (!success) response["e"] = "modbus";

    } else if (strcmp(cmd, "vsf") == 0 || strcmp(cmd, "vfd_set_freq") == 0) {
        if (!doc.containsKey("f") && !doc.containsKey("freq")) {
            response["a"] = false;
            response["e"] = "missing_freq";
        } else {
            float freq = doc["f"] | doc["freq"] | 0.0f;
            if (freq < VFD_MIN_FREQ || freq > VFD_MAX_FREQ) {
                response["a"] = false;
                response["e"] = "invalid_freq";
                response["min"] = VFD_MIN_FREQ;
                response["max"] = VFD_MAX_FREQ;
            } else {
                bool success = vfdSetFrequency(freq);
                response["a"] = success;
                response["f"] = vfdStatus.frequency;
                if (!success) response["e"] = "modbus";
            }
        }

    } else if (strcmp(cmd, "vgt") == 0 || strcmp(cmd, "vfd_get") == 0) {
        bool success = vfdReadStatus();
        response["a"] = success;
        response["run"] = vfdStatus.running;
        response["f"] = vfdStatus.frequency;
        response["cur"] = vfdStatus.current;
        response["dcv"] = vfdStatus.dcVoltage;
        response["outv"] = vfdStatus.outputVoltage;
        response["flt"] = vfdStatus.faultCode;
        if (!success) response["e"] = "modbus";

    } else if (strcmp(cmd, "p") == 0 || strcmp(cmd, "ping") == 0) {
        response["type"] = "vfd";
        response["model"] = "CL23";

    } else if (strcmp(cmd, "s") == 0 || strcmp(cmd, "status") == 0) {
        // Full status with metadata
        vfdReadStatus();
        response["run"] = vfdStatus.running;
        response["f"] = vfdStatus.frequency;
        response["cur"] = vfdStatus.current;
        response["dcv"] = vfdStatus.dcVoltage;
        response["outv"] = vfdStatus.outputVoltage;
        response["flt"] = vfdStatus.faultCode;
        response["age"] = millis() - vfdStatus.lastUpdate;

    } else {
        response["a"] = false;
        response["e"] = "unknown";
    }

    String output;
    serializeJson(response, output);
    return output;
}

// =============================================================================
// Serial Command Interface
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
    delay(2000);

    Serial.println("\n========================================");
    Serial.println("RAK4631 VFD Node - Solar Control System");
    Serial.println("Veichi CL23 Solar Pump Controller");
    Serial.println("========================================\n");

    // Initialize status LED
    pinMode(STATUS_LED, OUTPUT);
    startLEDBlink(100);

    // Initialize RS485 direction control pins
    pinMode(RS485_DE_PIN, OUTPUT);
    pinMode(RS485_RE_PIN, OUTPUT);
    digitalWrite(RS485_DE_PIN, LOW);
    digitalWrite(RS485_RE_PIN, LOW);  // Enable receiver by default

    // Initialize RS485 serial
    RS485_SERIAL.begin(RS485_BAUD);
    Serial.printf("RS485 initialized at %d baud\n", RS485_BAUD);

    // Initialize Modbus
    modbus.begin(MODBUS_SLAVE_ID, RS485_SERIAL);
    modbus.preTransmission(rs485PreTransmission);
    modbus.postTransmission(rs485PostTransmission);
    Serial.printf("Modbus initialized, slave ID=%d\n", MODBUS_SLAVE_ID);

    // Initial status read
    Serial.println("Reading initial VFD status...");
    if (vfdReadStatus()) {
        Serial.println("VFD communication OK");
    } else {
        Serial.println("WARNING: VFD communication failed - check connections");
    }

    // Initialize watchdog timer
    initWatchdog();

    Serial.println("\nReady! Send JSON commands via Serial.");
    Serial.println("Examples:");
    Serial.println("  {\"c\":\"vst\",\"r\":\"test\"}");
    Serial.println("  {\"c\":\"vsp\",\"r\":\"test\"}");
    Serial.println("  {\"c\":\"vsf\",\"r\":\"test\",\"f\":45.0}");
    Serial.println("  {\"c\":\"vgt\",\"r\":\"test\"}");
    Serial.println();

    startLEDBlink(200);
}

void loop() {
    unsigned long now = millis();

    // Feed watchdog
    feedWatchdog();

    // Process non-blocking LED
    processLED();

    // Handle serial commands
    handleSerialInput();

    // Process any pending Modbus updates
    processModbusUpdate();

    // Periodic status update every 10 seconds (non-blocking trigger)
    static unsigned long lastStatusUpdate = 0;
    if (now - lastStatusUpdate > 10000) {
        scheduleStatusUpdate();
        lastStatusUpdate = now;
    }

    // Heartbeat LED - blink faster if VFD is running (non-blocking)
    static unsigned long lastBlink = 0;
    unsigned long blinkInterval = vfdStatus.running ? 1000 : 5000;
    if (now - lastBlink > blinkInterval) {
        startLEDBlink(vfdStatus.running ? 50 : 20);
        lastBlink = now;
    }

    // Fault indication - rapid blink if fault detected (non-blocking)
    if (vfdStatus.faultCode != 0) {
        static unsigned long lastFaultBlink = 0;
        if (now - lastFaultBlink > 200) {
            if (!ledState.active) {
                startLEDBlink(100);
            }
            lastFaultBlink = now;
        }
    }
}

// =============================================================================
// Meshtastic Module Integration (Template)
// =============================================================================

/*
 * To integrate with Meshtastic firmware:
 *
 * class VFDModule : public MeshModule {
 * public:
 *     VFDModule() : MeshModule("vfd", meshtastic_PortNum_PRIVATE_APP) {}
 *
 * protected:
 *     virtual ProcessMessage handleReceived(const meshtastic_MeshPacket &mp) override {
 *         auto &p = mp.decoded;
 *         String response = handleCommand((const char*)p.payload.bytes);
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
 * static VFDModule vfdModule;
 */
