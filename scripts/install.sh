#!/bin/bash
#
# Solar Control System - Installation Script
# For Raspberry Pi 5
#

set -e

echo "=========================================="
echo "Solar Control System - Installation"
echo "=========================================="
echo

# Check if running as root
if [ "$EUID" -eq 0 ]; then
    echo "Please run this script as a regular user (not root)"
    exit 1
fi

# Variables
INSTALL_DIR="$HOME/solar-control"
VENV_DIR="$INSTALL_DIR/venv"
SERVICE_NAME="solar-control"

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

print_status() {
    echo -e "${GREEN}[*]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[!]${NC} $1"
}

print_error() {
    echo -e "${RED}[x]${NC} $1"
}

# Check Python version
print_status "Checking Python version..."
PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
PYTHON_MAJOR=$(echo $PYTHON_VERSION | cut -d. -f1)
PYTHON_MINOR=$(echo $PYTHON_VERSION | cut -d. -f2)

if [ "$PYTHON_MAJOR" -lt 3 ] || ([ "$PYTHON_MAJOR" -eq 3 ] && [ "$PYTHON_MINOR" -lt 9 ]); then
    print_error "Python 3.9+ is required. Found: Python $PYTHON_VERSION"
    exit 1
fi
print_status "Python $PYTHON_VERSION found"

# Update system packages
print_status "Updating system packages..."
sudo apt-get update

# Install system dependencies (including Pi5 specific packages)
print_status "Installing system dependencies..."
sudo apt-get install -y \
    python3-pip \
    python3-venv \
    python3-rpi-lgpio \
    git \
    libffi-dev \
    libssl-dev

# Create installation directory if needed
if [ ! -d "$INSTALL_DIR" ]; then
    print_status "Creating installation directory..."
    mkdir -p "$INSTALL_DIR"
fi

# Copy application files
print_status "Copying application files..."
if [ -d "app" ]; then
    cp -r app "$INSTALL_DIR/"
    cp requirements.txt "$INSTALL_DIR/"
    cp -r scripts "$INSTALL_DIR/" 2>/dev/null || true
    cp .env.example "$INSTALL_DIR/.env.example" 2>/dev/null || true
else
    print_error "Application files not found. Run this script from the project directory."
    exit 1
fi

# Create virtual environment
print_status "Creating Python virtual environment..."
python3 -m venv "$VENV_DIR"

# Activate venv and install dependencies
print_status "Installing Python dependencies..."
source "$VENV_DIR/bin/activate"
pip install --upgrade pip
pip install -r "$INSTALL_DIR/requirements.txt"
deactivate

# Create data directory
print_status "Creating data directory..."
mkdir -p "$INSTALL_DIR/data"

# Create .env file if it doesn't exist
if [ ! -f "$INSTALL_DIR/.env" ]; then
    print_status "Creating .env configuration file..."

    # Generate secure secrets
    SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    HMAC_SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(32))')

    cat > "$INSTALL_DIR/.env" << EOF
# Solar Control Configuration
APP_NAME=Solar Control
SECRET_KEY=$SECRET_KEY
DEBUG=false

# Database
DATABASE_URL=sqlite:///./data/solar_control.db

# Meshtastic
# Use udev symlink for stable device path
MESH_SERIAL_PORT=/dev/meshtastic
# IMPORTANT: Generate unique PSK with: meshtastic --ch-set psk random --ch-index 0
MESH_CHANNEL_PSK=
# Limit mesh hops for control messages
MESH_HOP_LIMIT=3
# Shared secret for message authentication (must match on all nodes)
MESH_HMAC_SECRET=$HMAC_SECRET

# JWT
JWT_ALGORITHM=HS256
JWT_EXPIRE_MINUTES=1440

# Timezone
TIMEZONE=UTC
EOF

    print_warning "Please configure MESH_CHANNEL_PSK in $INSTALL_DIR/.env"
    print_warning "Generate with: meshtastic --ch-set psk random --ch-index 0"
fi

# Add user to dialout group for serial access
print_status "Adding user to dialout group for serial access..."
sudo usermod -a -G dialout $USER

# Create udev rule for stable Meshtastic device path
print_status "Creating udev rule for Meshtastic device..."
sudo tee /etc/udev/rules.d/99-meshtastic.rules > /dev/null << 'EOF'
# Silicon Labs CP210x UART Bridge (common Meshtastic gateway)
SUBSYSTEM=="tty", ATTRS{idVendor}=="10c4", ATTRS{idProduct}=="ea60", SYMLINK+="meshtastic", MODE="0666"
# CH340/CH341 USB-Serial (alternative)
SUBSYSTEM=="tty", ATTRS{idVendor}=="1a86", ATTRS{idProduct}=="7523", SYMLINK+="meshtastic", MODE="0666"
# FTDI USB-Serial
SUBSYSTEM=="tty", ATTRS{idVendor}=="0403", ATTRS{idProduct}=="6001", SYMLINK+="meshtastic", MODE="0666"
EOF

# Reload udev rules
sudo udevadm control --reload-rules
sudo udevadm trigger

print_status "Meshtastic device will be available at /dev/meshtastic"

# Create systemd service file with proper dependencies
print_status "Creating systemd service..."
sudo tee /etc/systemd/system/${SERVICE_NAME}.service > /dev/null << EOF
[Unit]
Description=Solar Control Web Application
After=network.target
# Optional dependency on Meshtastic device - service starts even if device missing
Wants=dev-meshtastic.device
After=dev-meshtastic.device
# Restart policy for reliability
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
User=$USER
WorkingDirectory=$INSTALL_DIR
Environment="PATH=$VENV_DIR/bin"
ExecStart=$VENV_DIR/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=10
# Give some time for device initialization
ExecStartPre=/bin/sleep 2
# Watchdog - systemd will restart if no heartbeat for 120s
WatchdogSec=120
# Resource limits for solar/embedded systems
MemoryMax=256M
CPUQuota=80%
# Logging
StandardOutput=journal
StandardError=journal
SyslogIdentifier=${SERVICE_NAME}

[Install]
WantedBy=multi-user.target
EOF

# Create logrotate configuration
print_status "Configuring log rotation..."
sudo tee /etc/logrotate.d/${SERVICE_NAME} > /dev/null << EOF
/var/log/journal/*/${SERVICE_NAME}*.journal {
    weekly
    rotate 4
    compress
    missingok
    notifempty
}
EOF

# Reload systemd
print_status "Reloading systemd..."
sudo systemctl daemon-reload

# Enable and start service
print_status "Enabling and starting service..."
sudo systemctl enable ${SERVICE_NAME}
sudo systemctl start ${SERVICE_NAME}

# Check service status
sleep 2
if sudo systemctl is-active --quiet ${SERVICE_NAME}; then
    print_status "Service is running!"
else
    print_warning "Service may not have started correctly. Check with:"
    echo "  sudo systemctl status ${SERVICE_NAME}"
    echo "  sudo journalctl -u ${SERVICE_NAME} -f"
fi

echo
echo "=========================================="
echo "Installation Complete!"
echo "=========================================="
echo
echo "Application installed to: $INSTALL_DIR"
echo "Configuration file: $INSTALL_DIR/.env"
echo
echo "IMPORTANT SECURITY STEPS:"
echo "1. Generate unique Meshtastic PSK:"
echo "   meshtastic --ch-set psk random --ch-index 0"
echo "2. Copy the PSK to $INSTALL_DIR/.env as MESH_CHANNEL_PSK"
echo "3. Configure the same PSK on all your mesh nodes"
echo
echo "Service commands:"
echo "  sudo systemctl status ${SERVICE_NAME}"
echo "  sudo systemctl restart ${SERVICE_NAME}"
echo "  sudo journalctl -u ${SERVICE_NAME} -f"
echo
echo "Access the web interface at:"
echo "  http://localhost:8000"
echo "  http://$(hostname -I | awk '{print $1}'):8000"
echo
print_warning "You need to log out and back in for serial port access to work"
print_warning "Run setup_tunnel.sh to configure Cloudflare Tunnel for internet access"
echo
