#!/bin/bash
#
# Cloudflare Tunnel Setup Script
# For Raspberry Pi 5 - Solar Control System
#
# Security-hardened with Access policy guidance
#

set -euo pipefail

echo "=========================================="
echo "Cloudflare Tunnel Setup (Security Hardened)"
echo "=========================================="
echo

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m'

print_status() { echo -e "${GREEN}[*]${NC} $1"; }
print_warning() { echo -e "${YELLOW}[!]${NC} $1"; }
print_error() { echo -e "${RED}[x]${NC} $1"; }
print_info() { echo -e "${CYAN}[i]${NC} $1"; }

# Security check: warn if running as root
if [ "$EUID" -eq 0 ]; then
    print_warning "Running as root. Credentials will be owned by root."
    print_warning "Consider running as a dedicated service user instead."
fi

# Check if cloudflared is installed
if ! command -v cloudflared &> /dev/null; then
    print_status "Installing cloudflared..."

    ARCH=$(uname -m)
    case "$ARCH" in
        aarch64|arm64)
            CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm64.deb"
            ;;
        x86_64)
            CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb"
            ;;
        armv7l)
            CLOUDFLARED_URL="https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-arm.deb"
            ;;
        *)
            print_error "Unsupported architecture: $ARCH"
            exit 1
            ;;
    esac

    TMP_DEB=$(mktemp)
    curl -fsSL "$CLOUDFLARED_URL" -o "$TMP_DEB"
    sudo dpkg -i "$TMP_DEB"
    rm -f "$TMP_DEB"

    print_status "cloudflared installed successfully"
else
    print_status "cloudflared is already installed"
fi

print_info "Version: $(cloudflared --version)"
echo

# Authentication
CONFIG_DIR="$HOME/.cloudflared"
mkdir -p "$CONFIG_DIR"
chmod 700 "$CONFIG_DIR"

if [ -f "$CONFIG_DIR/cert.pem" ]; then
    print_warning "Cloudflare credentials already exist."
    read -rp "Do you want to re-authenticate? (y/N): " REAUTH
    if [[ ! "$REAUTH" =~ ^[Yy]$ ]]; then
        echo "Using existing credentials..."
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
read -rp "Enter a name for your tunnel (e.g., solar-control): " TUNNEL_NAME
TUNNEL_NAME=${TUNNEL_NAME:-solar-control}

# Sanitize tunnel name
TUNNEL_NAME=$(echo "$TUNNEL_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9-]/-/g')

# Check if tunnel already exists
if cloudflared tunnel list 2>/dev/null | grep -q "$TUNNEL_NAME"; then
    print_warning "Tunnel '$TUNNEL_NAME' already exists."
    read -rp "Use existing tunnel? (Y/n): " USE_EXISTING
    if [[ "$USE_EXISTING" =~ ^[Nn]$ ]]; then
        read -rp "Enter a different name: " TUNNEL_NAME
        TUNNEL_NAME=$(echo "$TUNNEL_NAME" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9-]/-/g')
        print_status "Creating new tunnel: $TUNNEL_NAME"
        cloudflared tunnel create "$TUNNEL_NAME"
    fi
else
    print_status "Creating tunnel: $TUNNEL_NAME"
    cloudflared tunnel create "$TUNNEL_NAME"
fi

# Get tunnel ID
TUNNEL_ID=$(cloudflared tunnel list | grep "$TUNNEL_NAME" | awk '{print $1}')
if [ -z "$TUNNEL_ID" ]; then
    print_error "Failed to get tunnel ID"
    exit 1
fi
print_status "Tunnel ID: $TUNNEL_ID"

# Get hostname
echo
print_info "You need a domain on Cloudflare to route traffic through the tunnel."
read -rp "Enter the hostname for your tunnel (e.g., solar.yourdomain.com): " HOSTNAME

if [ -z "$HOSTNAME" ]; then
    print_error "Hostname cannot be empty"
    exit 1
fi

# Extract domain for Access policy
DOMAIN=$(echo "$HOSTNAME" | rev | cut -d. -f1-2 | rev)

# Validate hostname format
if [[ ! "$HOSTNAME" =~ ^[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*$ ]]; then
    print_error "Invalid hostname format: $HOSTNAME"
    exit 1
fi

# Route DNS
print_status "Routing DNS for $HOSTNAME..."
cloudflared tunnel route dns "$TUNNEL_NAME" "$HOSTNAME" 2>/dev/null || {
    print_warning "DNS routing may already exist or require manual setup"
}

# Create config file with security hardening
CONFIG_FILE="$CONFIG_DIR/config.yml"

print_status "Creating tunnel configuration with security hardening..."

cat > "$CONFIG_FILE" << EOF
# Cloudflare Tunnel Configuration
# Solar Control System - Security Hardened

tunnel: $TUNNEL_ID
credentials-file: $CONFIG_DIR/$TUNNEL_ID.json

# Metrics for monitoring (optional - bind to localhost only)
metrics: localhost:3100

# Origin server configuration
originRequest:
  # Connection settings
  connectTimeout: 30s
  tcpKeepAlive: 30s

  # TLS settings - keep enabled for production
  noTLSVerify: false

  # HTTP/2 for better performance
  http2Origin: true

  # Keep-alive settings
  keepAliveConnections: 10
  keepAliveTimeout: 90s

# Ingress rules
ingress:
  # Main application
  - hostname: $HOSTNAME
    service: http://localhost:8000
    originRequest:
      httpHostHeader: $HOSTNAME

  # Catch-all rule (required)
  - service: http_status:404
EOF

chmod 600 "$CONFIG_FILE"
print_status "Configuration saved to $CONFIG_FILE"

# Set secure permissions on credentials
if [ -f "$CONFIG_DIR/$TUNNEL_ID.json" ]; then
    chmod 600 "$CONFIG_DIR/$TUNNEL_ID.json"
fi

# Test configuration
print_status "Validating tunnel configuration..."
if ! cloudflared tunnel ingress validate --config "$CONFIG_FILE"; then
    print_error "Configuration validation failed"
    exit 1
fi

# Install as system service
echo
read -rp "Install tunnel as a system service? (Y/n): " INSTALL_SERVICE

if [[ ! "$INSTALL_SERVICE" =~ ^[Nn]$ ]]; then
    print_status "Installing cloudflared as a service..."

    # Create system config directory
    sudo mkdir -p /etc/cloudflared

    # Copy config with secure permissions
    sudo cp "$CONFIG_FILE" /etc/cloudflared/config.yml
    sudo cp "$CONFIG_DIR/$TUNNEL_ID.json" /etc/cloudflared/

    # Secure permissions (root:root, restrictive)
    sudo chmod 600 /etc/cloudflared/$TUNNEL_ID.json
    sudo chmod 644 /etc/cloudflared/config.yml
    sudo chown root:root /etc/cloudflared/$TUNNEL_ID.json
    sudo chown root:root /etc/cloudflared/config.yml

    # Update config file paths
    sudo sed -i "s|$CONFIG_DIR|/etc/cloudflared|g" /etc/cloudflared/config.yml

    # Install service
    sudo cloudflared service install

    # Enable and start service
    print_status "Starting cloudflared service..."
    sudo systemctl enable cloudflared
    sudo systemctl start cloudflared

    # Wait and check status
    sleep 3
    if sudo systemctl is-active --quiet cloudflared; then
        print_status "Cloudflared service is running!"
    else
        print_warning "Service may not have started correctly. Check with:"
        echo "  sudo systemctl status cloudflared"
        echo "  sudo journalctl -u cloudflared -f"
    fi
else
    print_info "To run the tunnel manually:"
    echo "  cloudflared tunnel --config $CONFIG_FILE run"
fi

# Print security recommendations
echo
echo "=========================================="
echo "Setup Complete - Security Recommendations"
echo "=========================================="
echo
echo -e "Your application will be available at:"
echo -e "  ${CYAN}https://$HOSTNAME${NC}"
echo
echo -e "${YELLOW}CRITICAL: Configure Cloudflare Access for authentication!${NC}"
echo
echo "Option 1: Quick Setup via Dashboard"
echo "  1. Go to https://one.dash.cloudflare.com/"
echo "  2. Navigate to Access > Applications"
echo "  3. Click 'Add an application' > 'Self-hosted'"
echo "  4. Application domain: $HOSTNAME"
echo "  5. Configure policy: Allow specific emails/domains"
echo
echo "Option 2: Using Wrangler CLI (recommended for automation)"
echo "  npx wrangler access app create solar-control \\"
echo "    --domain $HOSTNAME \\"
echo "    --type self-hosted"
echo
echo "Recommended Access Policies:"
echo "  - Email domain restriction (e.g., @yourdomain.com)"
echo "  - Multi-factor authentication required"
echo "  - Session duration: 24 hours max"
echo "  - Country restrictions if applicable"
echo
echo "Additional Security Hardening:"
echo "  1. Enable Cloudflare WAF rules for the hostname"
echo "  2. Configure rate limiting in Cloudflare dashboard"
echo "  3. Enable Bot Fight Mode"
echo "  4. Review Security > Settings for additional options"
echo
echo "Service Commands:"
echo "  sudo systemctl status cloudflared"
echo "  sudo systemctl restart cloudflared"
echo "  sudo journalctl -u cloudflared -f"
echo
echo "Tunnel Management:"
echo "  cloudflared tunnel list"
echo "  cloudflared tunnel info $TUNNEL_NAME"
echo
print_warning "Ensure the Solar Control service is running on port 8000:"
echo "  sudo systemctl status solar-control"
echo
