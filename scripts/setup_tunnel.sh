#!/bin/bash
#
# Cloudflare Tunnel Setup Script
# For Raspberry Pi 5
#

set -e

echo "=========================================="
echo "Cloudflare Tunnel Setup"
echo "=========================================="
echo

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

print_status() {
    echo -e "${GREEN}[*]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[!]${NC} $1"
}

print_error() {
    echo -e "${RED}[x]${NC} $1"
}

print_info() {
    echo -e "${CYAN}[i]${NC} $1"
}

# Check if cloudflared is installed
if ! command -v cloudflared &> /dev/null; then
    print_status "Installing cloudflared..."

    # Detect architecture
    ARCH=$(uname -m)
    if [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then
        CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb"
    elif [ "$ARCH" = "x86_64" ]; then
        CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb"
    else
        print_error "Unsupported architecture: $ARCH"
        exit 1
    fi

    curl -L "$CLOUDFLARED_URL" -o /tmp/cloudflared.deb
    sudo dpkg -i /tmp/cloudflared.deb
    rm /tmp/cloudflared.deb

    print_status "cloudflared installed successfully"
else
    print_status "cloudflared is already installed"
fi

# Check cloudflared version
cloudflared --version

echo
print_info "This script will help you set up a Cloudflare Tunnel to expose"
print_info "your Solar Control application to the internet securely."
echo

# Check if already authenticated
if [ -f "$HOME/.cloudflared/cert.pem" ]; then
    print_warning "Cloudflare credentials already exist."
    read -p "Do you want to re-authenticate? (y/N): " REAUTH
    if [ "$REAUTH" != "y" ] && [ "$REAUTH" != "Y" ]; then
        echo "Skipping authentication..."
    else
        print_status "Opening browser for Cloudflare authentication..."
        cloudflared tunnel login
    fi
else
    print_status "Opening browser for Cloudflare authentication..."
    print_info "Please log in to your Cloudflare account and authorize the tunnel."
    cloudflared tunnel login
fi

# Get tunnel name
echo
read -p "Enter a name for your tunnel (e.g., solar-control): " TUNNEL_NAME
TUNNEL_NAME=${TUNNEL_NAME:-solar-control}

# Check if tunnel already exists
if cloudflared tunnel list | grep -q "$TUNNEL_NAME"; then
    print_warning "Tunnel '$TUNNEL_NAME' already exists."
    read -p "Use existing tunnel? (Y/n): " USE_EXISTING
    if [ "$USE_EXISTING" = "n" ] || [ "$USE_EXISTING" = "N" ]; then
        read -p "Enter a different name: " TUNNEL_NAME
        print_status "Creating new tunnel: $TUNNEL_NAME"
        cloudflared tunnel create "$TUNNEL_NAME"
    fi
else
    print_status "Creating tunnel: $TUNNEL_NAME"
    cloudflared tunnel create "$TUNNEL_NAME"
fi

# Get tunnel ID
TUNNEL_ID=$(cloudflared tunnel list | grep "$TUNNEL_NAME" | awk '{print $1}')
print_status "Tunnel ID: $TUNNEL_ID"

# Get hostname
echo
print_info "You need a domain on Cloudflare to route traffic through the tunnel."
print_info "The hostname will be like: solar.yourdomain.com"
echo
read -p "Enter the hostname for your tunnel (e.g., solar.yourdomain.com): " HOSTNAME

if [ -z "$HOSTNAME" ]; then
    print_error "Hostname cannot be empty"
    exit 1
fi

# Route DNS
print_status "Routing DNS for $HOSTNAME..."
cloudflared tunnel route dns "$TUNNEL_NAME" "$HOSTNAME" || {
    print_warning "DNS routing may already exist or require manual setup"
}

# Create config file
CONFIG_DIR="$HOME/.cloudflared"
CONFIG_FILE="$CONFIG_DIR/config.yml"

print_status "Creating tunnel configuration..."

mkdir -p "$CONFIG_DIR"
cat > "$CONFIG_FILE" << EOF
tunnel: $TUNNEL_ID
credentials-file: $CONFIG_DIR/$TUNNEL_ID.json

# Origin server configuration
originRequest:
  connectTimeout: 30s
  noTLSVerify: false

ingress:
  - hostname: $HOSTNAME
    service: http://localhost:8000
    originRequest:
      httpHostHeader: $HOSTNAME
  - service: http_status:404
EOF

print_status "Configuration saved to $CONFIG_FILE"

# Test configuration
print_status "Testing tunnel configuration..."
cloudflared tunnel ingress validate

# Install as system service
echo
read -p "Install tunnel as a system service? (Y/n): " INSTALL_SERVICE

if [ "$INSTALL_SERVICE" != "n" ] && [ "$INSTALL_SERVICE" != "N" ]; then
    print_status "Installing cloudflared as a service..."

    # Copy config and credentials to system location with secure permissions
    sudo mkdir -p /etc/cloudflared
    sudo cp "$CONFIG_FILE" /etc/cloudflared/config.yml
    sudo cp "$CONFIG_DIR/$TUNNEL_ID.json" /etc/cloudflared/

    # Set secure permissions on credentials
    sudo chmod 600 /etc/cloudflared/$TUNNEL_ID.json
    sudo chmod 644 /etc/cloudflared/config.yml
    sudo chown root:root /etc/cloudflared/$TUNNEL_ID.json
    sudo chown root:root /etc/cloudflared/config.yml

    # Update config file paths
    sudo sed -i "s|$CONFIG_DIR|/etc/cloudflared|g" /etc/cloudflared/config.yml

    # Install service
    sudo cloudflared service install

    # Start service
    print_status "Starting cloudflared service..."
    sudo systemctl start cloudflared
    sudo systemctl enable cloudflared

    # Check status
    sleep 2
    if sudo systemctl is-active --quiet cloudflared; then
        print_status "Cloudflared service is running!"
    else
        print_warning "Service may not have started correctly. Check with:"
        echo "  sudo systemctl status cloudflared"
        echo "  sudo journalctl -u cloudflared -f"
    fi
else
    print_info "To run the tunnel manually:"
    echo "  cloudflared tunnel run $TUNNEL_NAME"
fi

echo
echo "=========================================="
echo "Cloudflare Tunnel Setup Complete!"
echo "=========================================="
echo
echo "Your application will be available at:"
echo -e "  ${CYAN}https://$HOSTNAME${NC}"
echo
echo -e "${YELLOW}IMPORTANT: Configure Cloudflare Access for security!${NC}"
echo
echo "To add authentication to your tunnel:"
echo "1. Go to https://one.dash.cloudflare.com/"
echo "2. Navigate to Access > Applications"
echo "3. Click 'Add an application' > 'Self-hosted'"
echo "4. Set application domain to: $HOSTNAME"
echo "5. Configure authentication policy:"
echo "   - Email-based one-time PIN"
echo "   - Or integrate with identity provider (Google, GitHub, etc.)"
echo "6. Save the application"
echo
echo "This prevents unauthorized access to your solar control system!"
echo
echo "Service commands:"
echo "  sudo systemctl status cloudflared"
echo "  sudo systemctl restart cloudflared"
echo "  sudo journalctl -u cloudflared -f"
echo
echo "Tunnel management:"
echo "  cloudflared tunnel list"
echo "  cloudflared tunnel info $TUNNEL_NAME"
echo
print_warning "Make sure the Solar Control service is running:"
echo "  sudo systemctl status solar-control"
echo
