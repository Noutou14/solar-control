# Solar Control System - Installation Manual

Complete step-by-step guide for installing all hardware and software components.

---

## Table of Contents

1. [System Overview](#1-system-overview)
2. [Required Hardware](#2-required-hardware)
3. [Required Tools](#3-required-tools)
4. [Part 1: Raspberry Pi 5 Central Hub](#part-1-raspberry-pi-5-central-hub)
5. [Part 2: Meshtastic USB Gateway](#part-2-meshtastic-usb-gateway)
6. [Part 3: RAK4631 Valve Node](#part-3-rak4631-valve-node)
7. [Part 4: RAK4631 VFD Node](#part-4-rak4631-vfd-node)
8. [Part 5: Network Configuration](#part-5-network-configuration)
9. [Part 6: Testing & Verification](#part-6-testing--verification)
10. [Troubleshooting](#troubleshooting)

---

## 1. System Overview

```
                                    MESH NETWORK (LoRa 915MHz)
                                           |
    +------------------+          +--------+--------+
    |  Raspberry Pi 5  |          |                 |
    |  (Central Hub)   |     +----+----+       +----+----+
    |                  |     | Valve   |       | VFD     |
    | - Web Interface  |     | Node 1  |       | Node 1  |
    | - Scheduling     |     | RAK4631 |       | RAK4631 |
    | - Database       |     +---------+       +---------+
    +--------+---------+          |                 |
             |                    |                 |
    +--------+---------+     +----+----+       +----+----+
    | Meshtastic USB   |     | Latching|       | VFD     |
    | Gateway          |     | Solenoid|       | (Pump)  |
    | (T-Beam/RAK4631) |     | Valves  |       |         |
    +------------------+     +---------+       +---------+
```

---

## 2. Required Hardware

### Central Hub
| Item | Quantity | Notes |
|------|----------|-------|
| Raspberry Pi 5 (4GB or 8GB) | 1 | 8GB recommended |
| Raspberry Pi 5 Power Supply (27W USB-C) | 1 | Official PSU recommended |
| MicroSD Card (32GB+) | 1 | Class 10 / A2 rating |
| Meshtastic USB Device | 1 | T-Beam, RAK4631, or Heltec |
| Weatherproof Enclosure | 1 | IP65 or better for outdoor |
| LoRa Antenna (915MHz/868MHz) | 1 | Match your region |

### Per Valve Node
| Item | Quantity | Notes |
|------|----------|-------|
| RAK19003 WisBlock Mini Base | 1 | |
| RAK4631 Core Module | 1 | nRF52840 + SX1262 |
| DRV8871 H-Bridge Module | 1 per valve | For latching solenoids |
| Latching Solenoid Valve | 1-4 | 12V or 24V DC |
| LoRa Antenna (915MHz/868MHz) | 1 | |
| Solar Panel (6V 1W+) | 1 | Optional for solar power |
| LiPo Battery (3.7V 2000mAh+) | 1 | |
| Weatherproof Enclosure | 1 | IP67 recommended |

### Per VFD Node
| Item | Quantity | Notes |
|------|----------|-------|
| RAK19007 WisBlock Base | 1 | Full-size for RS485 slot |
| RAK4631 Core Module | 1 | nRF52840 + SX1262 |
| RAK5802 RS485 Module | 1 | For Modbus communication |
| VFD (Variable Frequency Drive) | 1 | Veichi CL23 or compatible |
| LoRa Antenna (915MHz/868MHz) | 1 | |
| 24V Power Supply | 1 | For RAK + VFD control power |
| Weatherproof Enclosure | 1 | |

---

## 3. Required Tools

- Phillips screwdriver set
- Wire strippers
- Crimping tool (for Dupont/JST connectors)
- Multimeter
- Soldering iron (for custom connections)
- USB-C cable (for Pi)
- USB-A to USB-C cable (for Meshtastic device)
- Micro USB cable (for RAK4631 programming)
- Computer with:
  - SSH client
  - PlatformIO IDE or Arduino IDE
  - Serial terminal (screen, minicom, or PuTTY)

---

## Part 1: Raspberry Pi 5 Central Hub

### Step 1.1: Prepare the MicroSD Card

1. Download Raspberry Pi Imager from https://www.raspberrypi.com/software/

2. Insert MicroSD card into your computer

3. Open Raspberry Pi Imager and configure:
   ```
   Device: Raspberry Pi 5
   OS: Raspberry Pi OS Lite (64-bit)
   Storage: Your MicroSD card
   ```

4. Click the gear icon (Advanced options):
   ```
   Hostname: solar-control
   Enable SSH: Yes (use password authentication)
   Username: pi
   Password: [choose a strong password]
   Configure WiFi: Yes (enter your network details)
   Locale: Set your timezone
   ```

5. Click "Write" and wait for completion

### Step 1.2: First Boot & SSH Access

1. Insert MicroSD into Raspberry Pi 5
2. Connect power supply
3. Wait 2-3 minutes for first boot
4. Find the Pi's IP address (check your router or use `ping solar-control.local`)
5. SSH into the Pi:
   ```bash
   ssh pi@solar-control.local
   # or
   ssh pi@<IP_ADDRESS>
   ```

### Step 1.3: System Update

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y git python3-pip python3-venv
```

### Step 1.4: Clone the Project

```bash
cd ~
git clone https://github.com/YOUR_USERNAME/solar-control.git
cd solar-control
```

### Step 1.5: Run Installation Script

```bash
chmod +x scripts/install.sh
sudo ./scripts/install.sh
```

This script will:
- Install Python dependencies
- Create systemd service
- Set up udev rules for Meshtastic device
- Generate secure keys
- Create the database

### Step 1.6: Configure Environment

```bash
# Edit the environment file
sudo nano /opt/solar-control/.env
```

Configure these required values:
```env
# Security - CHANGE THESE!
SECRET_KEY=<generated-by-install-script>
MESH_HMAC_SECRET=<generate-with: openssl rand -hex 32>
MESH_CHANNEL_PSK=<your-meshtastic-channel-psk>

# Meshtastic
MESH_SERIAL_PORT=/dev/meshtastic
MESH_HOP_LIMIT=3

# Optional: Enable binary protocol when firmware supports it
# MESH_USE_BINARY_PROTOCOL=false

# Timezone
TIMEZONE=Africa/Johannesburg
```

### Step 1.7: Start the Service

```bash
sudo systemctl enable solar-control
sudo systemctl start solar-control
sudo systemctl status solar-control
```

### Step 1.8: Verify Web Interface

Open in browser: `http://solar-control.local:8000`

---

## Part 2: Meshtastic USB Gateway

### Step 2.1: Flash Meshtastic Firmware

1. Connect your Meshtastic device (T-Beam, RAK4631, Heltec) via USB to your computer

2. Go to https://flasher.meshtastic.org/

3. Select:
   - Device: Your device type
   - Firmware: Latest stable version

4. Click "Flash" and follow prompts

### Step 2.2: Configure Meshtastic Settings

Using the Meshtastic Python CLI:

```bash
# Install Meshtastic CLI on your computer
pip install meshtastic

# Set region (IMPORTANT - must match your country)
meshtastic --set lora.region US    # or EU_868, AU_915, etc.

# Set a unique channel PSK (REQUIRED for security)
meshtastic --ch-set psk random --ch-index 0

# Note the PSK - you'll need it for all nodes and the Pi
meshtastic --ch-get psk --ch-index 0

# Set channel name (optional but helpful)
meshtastic --ch-set name "SolarCtrl" --ch-index 0

# Set node name
meshtastic --set-owner "Gateway"

# Enable serial communication
meshtastic --set serial.enabled true
meshtastic --set serial.mode PROTO
```

### Step 2.3: Connect to Raspberry Pi

1. Disconnect from your computer
2. Connect USB cable to Raspberry Pi 5 USB port
3. Verify detection:
   ```bash
   # On the Pi
   ls -la /dev/meshtastic
   # Should show symlink to /dev/ttyUSB0 or /dev/ttyACM0

   # Check dmesg
   dmesg | tail -20
   ```

### Step 2.4: Test Connection

```bash
# Test Meshtastic connection
meshtastic --port /dev/meshtastic --info
```

---

## Part 3: RAK4631 Valve Node

### Step 3.1: Assemble Hardware

1. **Attach RAK4631 to Base Board**
   - Align RAK4631 module with CPU slot on RAK19003
   - Press down firmly until it clicks
   - Secure with screws if provided

2. **Connect LoRa Antenna**
   - Attach antenna to IPEX connector on RAK4631
   - **WARNING**: Never power on without antenna connected!

3. **Wire DRV8871 H-Bridge (per valve)**

   ```
   RAK4631 GPIO    DRV8871        Solenoid
   ───────────────────────────────────────
   WB_IO1  ──────► IN1
   WB_IO2  ──────► IN2
                   OUT1 ─────────► Coil +
                   OUT2 ─────────► Coil -

   Power Supply    DRV8871
   ───────────────────────────────────────
   +12V/24V ─────► VM (Motor Voltage)
   GND ──────────► GND
   ```

   **Pin assignments for 4 channels:**
   | Channel | IN1 Pin | IN2 Pin |
   |---------|---------|---------|
   | 0 | WB_IO1 | WB_IO2 |
   | 1 | WB_IO3 | WB_IO4 |
   | 2 | WB_IO5 | WB_IO6 |
   | 3 | WB_A0 | WB_A1 |

4. **Connect Power**
   - LiPo battery to battery connector on RAK19003
   - Solar panel to solar input (if using)

### Step 3.2: Install PlatformIO

On your development computer:

```bash
# Install PlatformIO CLI
pip install platformio

# Or use VS Code with PlatformIO extension
```

### Step 3.3: Flash Valve Node Firmware

```bash
cd firmware/valve_node

# Connect RAK4631 via USB
# Put into bootloader mode: Double-tap reset button (LED pulses)

# Build and upload
pio run -t upload

# Monitor serial output
pio device monitor -b 115200
```

### Step 3.4: Test Valve Node

In the serial monitor, send test commands:

```json
{"c":"p","r":"test1"}
```
Expected response:
```json
{"r":"test1","a":true,"type":"valve","ch_cnt":4}
```

Test valve operation:
```json
{"c":"vs","r":"test2","ch":0,"st":"o"}
```
Expected response:
```json
{"r":"test2","a":true,"ch":0,"st":"o"}
```

### Step 3.5: Configure Meshtastic on Valve Node

The valve node runs as a Meshtastic device. Configure it to match your network:

```bash
# Connect to valve node via USB
meshtastic --port /dev/ttyACM0 --set lora.region US
meshtastic --port /dev/ttyACM0 --ch-set psk "YOUR_PSK_HERE" --ch-index 0
meshtastic --port /dev/ttyACM0 --set-owner "Valve-1"
```

### Step 3.6: Note the Node ID

```bash
meshtastic --port /dev/ttyACM0 --info | grep "Node ID"
# Example output: Node ID: !ab12cd34
```

Save this ID - you'll need it when adding the device in the web interface.

---

## Part 4: RAK4631 VFD Node

### Step 4.1: Assemble Hardware

1. **Attach RAK4631 to Base Board**
   - Use RAK19007 (full-size base) for the IO expansion slot
   - Press RAK4631 into CPU slot firmly

2. **Install RAK5802 RS485 Module**
   - Insert RAK5802 into IO Slot 1 (Slot A)
   - Secure with screws

3. **Connect LoRa Antenna**
   - Attach antenna to IPEX connector
   - **WARNING**: Never power on without antenna!

4. **Wire RS485 to VFD**

   ```
   RAK5802 (RS485)     VFD (Veichi CL23)
   ─────────────────────────────────────
   A+ ────────────────► RS485 A+
   B- ────────────────► RS485 B-
   GND ───────────────► GND (if available)
   ```

   **VFD Modbus Settings (set on VFD display):**
   | Parameter | Value | Notes |
   |-----------|-------|-------|
   | Modbus Address | 1 | Or match firmware setting |
   | Baud Rate | 9600 | Match firmware |
   | Data Bits | 8 | |
   | Parity | None | |
   | Stop Bits | 1 | |

5. **Connect Power**
   - 24V power supply to RAK19007 DC input
   - Ensure VFD control power is connected

### Step 4.2: Flash VFD Node Firmware

```bash
cd firmware/vfd_node

# Connect RAK4631 via USB
# Put into bootloader mode: Double-tap reset button

# Build and upload
pio run -t upload

# Monitor serial output
pio device monitor -b 115200
```

### Step 4.3: Test VFD Node

In serial monitor:

```json
{"c":"p","r":"test1"}
```
Expected:
```json
{"r":"test1","a":true,"type":"vfd"}
```

Test VFD status:
```json
{"c":"vgt","r":"test2"}
```
Expected:
```json
{"r":"test2","a":true,"run":false,"f":0.0}
```

### Step 4.4: Configure Meshtastic on VFD Node

```bash
meshtastic --port /dev/ttyACM0 --set lora.region US
meshtastic --port /dev/ttyACM0 --ch-set psk "YOUR_PSK_HERE" --ch-index 0
meshtastic --port /dev/ttyACM0 --set-owner "VFD-1"
```

### Step 4.5: Note the Node ID

```bash
meshtastic --port /dev/ttyACM0 --info | grep "Node ID"
# Example: !ef56gh78
```

---

## Part 5: Network Configuration

### Step 5.1: Verify All Nodes See Each Other

On the Raspberry Pi:

```bash
# Check connected nodes
meshtastic --port /dev/meshtastic --nodes
```

Expected output shows all nodes:
```
Node ID      Name       Last Heard
!aabbccdd    Gateway    0 seconds ago
!ab12cd34    Valve-1    5 seconds ago
!ef56gh78    VFD-1      3 seconds ago
```

### Step 5.2: Add Devices in Web Interface

1. Open `http://solar-control.local:8000`

2. Log in (default credentials from install script)

3. Go to **Devices** page

4. Click **Add Device**:
   ```
   Name: Valve Node 1
   Node ID: !ab12cd34
   Type: Valve
   ```

5. Repeat for VFD node:
   ```
   Name: VFD Pump 1
   Node ID: !ef56gh78
   Type: VFD
   ```

### Step 5.3: Configure Valves

1. Go to **Valves** page

2. Click **Add Valve**:
   ```
   Name: Zone 1 - North Field
   Device: Valve Node 1
   Channel: 0
   ```

3. Repeat for each valve channel (0-3)

### Step 5.4: Configure VFD

1. Go to **VFDs** page

2. Click **Add VFD**:
   ```
   Name: Main Pump
   Device: VFD Pump 1
   Min Frequency: 20.0 Hz
   Max Frequency: 50.0 Hz
   ```

### Step 5.5: Set Up Remote Access (Optional)

For secure remote access via Cloudflare Tunnel:

```bash
cd ~/solar-control
./scripts/setup_tunnel.sh
```

Follow the prompts to:
1. Authenticate with Cloudflare
2. Create tunnel
3. Configure DNS
4. Set up Cloudflare Access (authentication)

---

## Part 6: Testing & Verification

### Step 6.1: Test Valve Control

1. Go to **Valves** page in web interface

2. Click **Open** on Zone 1

3. Verify:
   - Web shows "Opening..."
   - Node LED blinks
   - You hear solenoid click
   - Status changes to "Open"

4. Click **Close** and verify the same

### Step 6.2: Test VFD Control

1. Go to **VFDs** page

2. Click **Start** on Main Pump

3. Verify:
   - VFD display shows "RUN"
   - Motor starts

4. Adjust frequency slider and verify motor speed changes

5. Click **Stop** and verify motor stops

### Step 6.3: Test Scheduling

1. Go to **Schedules** page

2. Create a test schedule:
   ```
   Name: Test Schedule
   Action: Open Valve
   Target: Zone 1 - North Field
   Cron: */5 * * * *  (every 5 minutes)
   Duration: 1 minute
   Enabled: Yes
   ```

3. Wait for schedule to trigger and verify valve opens/closes

### Step 6.4: Check Logs

1. Go to **Logs** page

2. Verify events are being recorded:
   - Valve open/close events
   - VFD start/stop events
   - Schedule triggers
   - Any errors

### Step 6.5: Range Test

1. Move a valve node to its intended location

2. Monitor signal strength:
   ```bash
   meshtastic --port /dev/meshtastic --nodes
   ```

3. Check SNR (Signal-to-Noise Ratio):
   - Greater than 10 dB: Excellent
   - 5-10 dB: Good
   - 0-5 dB: Marginal
   - Below 0 dB: Poor, consider antenna/placement changes

---

## Troubleshooting

### Node Not Appearing in Mesh

**Symptoms**: Node doesn't show in `meshtastic --nodes`

**Solutions**:
1. Verify antenna is connected
2. Check PSK matches all nodes:
   ```bash
   meshtastic --ch-get psk --ch-index 0
   ```
3. Verify region setting matches:
   ```bash
   meshtastic --get lora.region
   ```
4. Check for interference - move nodes apart during testing

### Valve Not Responding

**Symptoms**: Command sent but valve doesn't move

**Solutions**:
1. Check node ID is correct in device settings
2. Verify H-bridge wiring:
   ```
   Multimeter test:
   - IN1 HIGH, IN2 LOW: Should see ~12V across solenoid
   - IN1 LOW, IN2 HIGH: Should see ~12V reversed
   ```
3. Check solenoid coil resistance (typically 10-50 ohms)
4. Verify power supply voltage matches solenoid rating

### VFD Communication Error

**Symptoms**: "Modbus timeout" or no response

**Solutions**:
1. Check RS485 wiring (A+ to A+, B- to B-)
2. Verify VFD Modbus settings match firmware:
   - Address: 1
   - Baud: 9600
   - Parity: None
3. Check termination - add 120 ohm resistor at end of long RS485 runs
4. Test with USB-RS485 adapter directly to VFD

### Service Won't Start

**Symptoms**: `systemctl status solar-control` shows failed

**Solutions**:
1. Check logs:
   ```bash
   sudo journalctl -u solar-control -n 50
   ```
2. Verify Meshtastic device connected:
   ```bash
   ls -la /dev/meshtastic
   ```
3. Check permissions:
   ```bash
   sudo usermod -a -G dialout solar-control
   ```
4. Verify Python environment:
   ```bash
   source /opt/solar-control/venv/bin/activate
   python -c "import meshtastic"
   ```

### Poor Signal / Packet Loss

**Symptoms**: Intermittent communication, high latency

**Solutions**:
1. Improve antenna placement:
   - Higher is better
   - Clear line of sight
   - Away from metal objects
2. Use external antenna instead of onboard
3. Reduce hop limit if nodes are close:
   ```bash
   # In .env file
   MESH_HOP_LIMIT=2
   ```
4. Check for LoRa interference (other devices on same frequency)

### Database Errors

**Symptoms**: Web interface errors, missing data

**Solutions**:
1. Check database file:
   ```bash
   ls -la /opt/solar-control/data/solar_control.db
   ```
2. Reset database (WARNING: loses all data):
   ```bash
   sudo systemctl stop solar-control
   rm /opt/solar-control/data/solar_control.db
   sudo systemctl start solar-control
   ```
3. Check disk space:
   ```bash
   df -h
   ```

---

## Appendix A: Pin Reference

### RAK4631 WisBlock GPIO Mapping

| WisBlock Pin | nRF52840 Pin | Arduino Pin |
|--------------|--------------|-------------|
| WB_IO1 | P0.17 | 17 |
| WB_IO2 | P1.02 | 34 |
| WB_IO3 | P0.21 | 21 |
| WB_IO4 | P0.04 | 4 |
| WB_IO5 | P0.09 | 9 |
| WB_IO6 | P0.10 | 10 |
| WB_A0 | P0.05/AIN3 | A0 |
| WB_A1 | P0.31/AIN7 | A1 |

### RAK5802 RS485 Pinout

| Pin | Function |
|-----|----------|
| A+ | RS485 Data+ |
| B- | RS485 Data- |
| VCC | 3.3V (from base) |
| GND | Ground |

---

## Appendix B: Meshtastic Quick Reference

```bash
# Get device info
meshtastic --info

# List nodes in mesh
meshtastic --nodes

# Set region
meshtastic --set lora.region US

# Generate random PSK
meshtastic --ch-set psk random --ch-index 0

# Get current PSK
meshtastic --ch-get psk --ch-index 0

# Set PSK from base64
meshtastic --ch-set psk "BASE64_STRING" --ch-index 0

# Set device name
meshtastic --set-owner "NodeName"

# Send test message
meshtastic --sendtext "Hello" --dest !aabbccdd

# Reset to defaults
meshtastic --factory-reset
```

---

## Appendix C: LED Status Codes

### RAK4631 Status LED

| Pattern | Meaning |
|---------|---------|
| Slow blink (1Hz) | Normal operation |
| Fast blink (5Hz) | Receiving/transmitting |
| Solid ON | Processing command |
| Double blink | Valve pulse active |
| OFF | Sleep mode / No power |

### Gateway LED (varies by device)

| Pattern | Meaning |
|---------|---------|
| Breathing | Connected, idle |
| Rapid flash | Transmitting |
| Solid | Receiving |

---

## Appendix D: Safety Warnings

1. **Electrical Safety**
   - Disconnect power before wiring
   - Use appropriate wire gauge for current
   - Install fuses on all power lines
   - Use IP-rated enclosures outdoors

2. **RF Safety**
   - Never operate without antenna connected
   - Keep antenna away from body during transmission
   - Follow local RF regulations

3. **Water/Irrigation Safety**
   - Install manual shutoff valves as backup
   - Test fail-safe behavior (valves should close on power loss)
   - Monitor for leaks during initial operation

4. **VFD Safety**
   - VFDs contain high voltage - qualified personnel only
   - Allow capacitors to discharge before servicing
   - Follow VFD manufacturer safety guidelines

---

**Document Version**: 1.0
**Last Updated**: 2024
**Project**: Solar Control System
