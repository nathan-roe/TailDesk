#!/bin/bash
###############################################################################
# REMOTE ACCESS CLIENT SETUP SCRIPT
# Purpose: Configure client machine for Tailscale + Remmina remote connections
# Version: 1.1
# Compatibility: Ubuntu/Debian, macOS (partial), WSL
#
# Usage:
#   ./client-setup.sh                        # interactive menu
#   ./client-setup.sh install                # install prerequisites
#   ./client-setup.sh import /path/to/file   # import server credentials
#   ./client-setup.sh create NAME IP [PORT]  # create connection profile manually
#   ./client-setup.sh test 100.x.y.z         # test connectivity to server
#   ./client-setup.sh clean                  # remove temp/backup files
###############################################################################

set -euo pipefail

readonly RED='\033[0;31m'
readonly BLUE='\033[0;34m'
readonly GREEN='\033[0;32m'
readonly YELLOW='\033[1;33m'
readonly WHITE='\033[1;37m'
readonly NC='\033[0m'

readonly REMMINA_PROFILE_DIR="$HOME/.config/remmina/servers"
readonly LOG_FILE="$HOME/.remote-client-setup.log"
readonly HELPER_DIR="$HOME/.remote-access-config"

###############################################################################
# Utility functions
###############################################################################

log() {
    mkdir -p "$(dirname "$LOG_FILE")"
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"
}
info()    { log "${BLUE}[INFO]${NC}  $*"; }
success() { log "${GREEN}[DONE]${NC}  $*"; }
warn()    { log "${YELLOW}[WARN]${NC}  $*"; }
error()   { log "${RED}[ERROR]${NC} $*"; exit 1; }

detect_os() {
    if command -v wslpath &>/dev/null; then
        echo "wsl"
    elif [[ "$OSTYPE" == "linux-gnu"* ]]; then
        echo "linux"
    elif [[ "$OSTYPE" == "darwin"* ]]; then
        echo "macos"
    else
        echo "unknown"
    fi
}

# Validate an IPv4 or Tailscale IP address (100.x.x.x range also valid)
validate_ip() {
    local ip="$1"
    if [[ ! "$ip" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
        error "Invalid IP address: '$ip'. Expected format: 100.x.y.z"
    fi
}

# Validate a port number
validate_port() {
    local port="$1"
    if [[ ! "$port" =~ ^[0-9]+$ ]] || (( port < 1 || port > 65535 )); then
        error "Invalid port: '$port'. Must be a number between 1 and 65535."
    fi
}

###############################################################################
# Dependency management
###############################################################################

verify_dependencies() {
    info "Checking basic dependencies..."
    local missing=()
    for dep in curl wget; do
        command -v "$dep" &>/dev/null || missing+=("$dep")
    done

    if [[ ${#missing[@]} -gt 0 ]]; then
        warn "Missing: ${missing[*]}. Installing..."
        case "$(detect_os)" in
            linux|wsl) sudo apt-get update -qq && sudo apt-get install -y "${missing[@]}" ;;
            macos)     brew install "${missing[@]}" || error "Install Homebrew first." ;;
            *)         error "Cannot auto-install on this OS. Install manually: ${missing[*]}" ;;
        esac
    fi
    success "Dependencies satisfied."
}

install_dependencies() {
    verify_dependencies
    install_remmina
    install_tailscale_client
}

###############################################################################
# Remmina
###############################################################################

install_remmina() {
    info "Checking Remmina installation..."

    if command -v remmina &>/dev/null; then
        local ver
        ver=$(remmina --version 2>/dev/null | head -n1 || echo "unknown")
        success "Remmina already installed ($ver)."
        return 0
    fi

    case "$(detect_os)" in
        linux|wsl)
            info "Installing Remmina via APT..."
            sudo apt-get update -qq
            sudo apt-get install -y \
                remmina \
                remmina-plugin-rdp \
                remmina-plugin-vnc \
                remmina-plugin-secret

            if ! command -v remmina &>/dev/null; then
                warn "APT install failed — trying Snap..."
                sudo snap install remmina --classic
            fi
            ;;
        macos)
            warn "Remmina is not available on macOS."
            warn "Alternatives: Screens 5, Royal TSX, or Microsoft Remote Desktop."
            return 1
            ;;
        *)
            error "Unsupported OS for automatic Remmina installation."
            ;;
    esac

    success "Remmina installed."
}

###############################################################################
# Tailscale client
###############################################################################

install_tailscale_client() {
    info "Checking Tailscale installation..."

    if command -v tailscale &>/dev/null; then
        success "Tailscale already installed."
        local state
        state=$(tailscale status --json 2>/dev/null | grep -o '"BackendState":"[^"]*"' | cut -d'"' -f4 || true)
        if [[ "$state" == "Running" ]]; then
            success "Connected to Tailnet. IP: $(tailscale ip 2>/dev/null)"
        else
            warn "Not connected. Running tailscale up..."
            tailscale up
        fi
        return 0
    fi

    case "$(detect_os)" in
        linux|wsl)
            local codename
            codename=$(. /etc/os-release && echo "${VERSION_CODENAME:-}")
            [[ -n "$codename" ]] || codename=$(lsb_release -cs 2>/dev/null) \
                || error "Could not determine OS release codename."
            # Use signed APT repository instead of curl|sh to avoid executing
            # untrusted remote code. APT verifies packages against the signing key.
            curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.noarmor.gpg" \
                | sudo tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
            curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.tailscale-keyring.list" \
                | sudo tee /etc/apt/sources.list.d/tailscale.list >/dev/null
            sudo apt-get update -qq
            sudo apt-get install -y tailscale
            sudo systemctl enable tailscaled
            sudo systemctl start tailscaled
            info "Authenticating — visit the displayed URL..."
            tailscale up
            ;;
        macos)
            warn "Download the macOS app from: https://tailscale.com/download/mac"
            return 1
            ;;
        *)
            error "Unsupported OS for automatic Tailscale installation."
            ;;
    esac

    success "Tailscale client ready."
}

###############################################################################
# Remmina profile management
###############################################################################

create_connection_profile() {
    local server_name="$1"
    local tailnet_ip="$2"
    local port="${3:-5901}"
    local protocol="${4:-vnc}"

    validate_ip "$tailnet_ip"
    validate_port "$port"

    # Sanitize server_name: allow only alphanumerics, dots, dashes, underscores
    if [[ ! "$server_name" =~ ^[A-Za-z0-9._-]+$ ]]; then
        error "Invalid server name '$server_name'. Use only letters, numbers, dots, dashes, underscores."
    fi

    local protocol_upper="${protocol^^}"
    mkdir -p "$REMMINA_PROFILE_DIR"

    local profile_path="$REMMINA_PROFILE_DIR/${server_name}.remmina"

    cat > "$profile_path" << EOF
[remmina]
name=${server_name}
protocol=${protocol_upper}
server=${tailnet_ip}:${port}
userid=
password=!
quality=high
resolution=same-as-local
screen_id=0
color_depth=default
compression=yes
EOF
    # Note: ignore-tls-errors is intentionally omitted. Remmina defaults to
    # verifying certificates. For VNC over Tailscale, TLS errors should not
    # occur; for RDP, ensure the server certificate is valid.

    chmod 600 "$profile_path"
    success "Profile created: $profile_path"
    info "Launch with: remmina '$profile_path'"
}

import_saved_credentials() {
    local source_path="${1:-$HOME/.remote-access-info.txt}"

    if [[ ! -f "$source_path" ]]; then
        error "Credential file not found: $source_path"
    fi

    info "Importing server information from: $source_path"

    local hostname tailscale_ip protocol port
    hostname=$(grep    "^HOSTNAME:"     "$source_path" | cut -d':' -f2 | tr -d ' ')
    tailscale_ip=$(grep "^TAILSCALE_IP:" "$source_path" | cut -d':' -f2 | tr -d ' ')
    protocol=$(grep    "^PROTOCOL:"     "$source_path" | cut -d':' -f2 | tr -d ' ' || echo "vnc")
    port=$(grep        "^VNC_PORT:"     "$source_path" | cut -d':' -f2 | tr -d ' ' || echo "5901")

    # Validate protocol against allowlist — reject unexpected values from the file
    case "${protocol:-vnc}" in
        vnc|rdp) ;;
        *) warn "Unknown protocol '${protocol}' in credentials file — defaulting to vnc."
           protocol="vnc" ;;
    esac

    if [[ -z "$tailscale_ip" ]] || [[ "$tailscale_ip" == run* ]]; then
        error "Invalid or missing Tailscale IP in credentials file. Verify server setup."
    fi
    if [[ -z "$hostname" ]]; then
        error "Hostname missing in credentials file."
    fi

    create_connection_profile "${hostname}" "$tailscale_ip" "${port:-5901}" "${protocol:-vnc}"
    success "Imported profile for '$hostname'."
}

###############################################################################
# Helper utilities
###############################################################################

install_helper_tools() {
    info "Installing helper utilities to: $HELPER_DIR"
    mkdir -p "$HELPER_DIR"

    # update-server-profile.sh: safely updates the IP in existing Remmina profiles
    cat > "$HELPER_DIR/update-server-profile.sh" << 'HELPER'
#!/bin/bash
# Updates the server IP in existing Remmina profiles.
# Usage: NEW_SERVER_IP='100.x.y.z' ./update-server-profile.sh [profile-dir]
set -euo pipefail

if [[ -z "${NEW_SERVER_IP:-}" ]]; then
    echo "Error: NEW_SERVER_IP not set."
    echo "Usage: export NEW_SERVER_IP='100.x.y.z' && $0 [profile-dir]"
    exit 1
fi

# Validate IP format
if [[ ! "$NEW_SERVER_IP" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    echo "Error: NEW_SERVER_IP '$NEW_SERVER_IP' is not a valid IP address."
    exit 1
fi

PROFILE_DIR="${1:-$HOME/.config/remmina/servers}"

# Use nullglob so the loop body is skipped when no .remmina files exist
shopt -s nullglob
profiles=("$PROFILE_DIR"/*.remmina)
shopt -u nullglob

for profile in "${profiles[@]}"; do
    [[ -f "$profile" ]] || continue
    old_entry=$(grep '^server=' "$profile" || true)
    old_ip=$(echo "$old_entry" | cut -d'=' -f2 | cut -d':' -f1)
    old_port=$(echo "$old_entry" | cut -d':' -f2)

    # Validate old_port before interpolating into sed to prevent injection
    if [[ ! "$old_port" =~ ^[0-9]+$ ]]; then
        echo "Skipping $profile — unexpected port value: '$old_port'"
        continue
    fi

    # Use | as sed delimiter to avoid clashes with IP dots/slashes
    sed -i "s|^server=.*|server=${NEW_SERVER_IP}:${old_port}|g" "$profile"
    echo "Updated: $profile  ($old_ip -> $NEW_SERVER_IP)"
done
HELPER

    chmod +x "$HELPER_DIR/update-server-profile.sh"
    success "Helper tools installed in: $HELPER_DIR"
}

###############################################################################
# Connectivity testing
###############################################################################

quick_test_connection() {
    local target_ip="$1"
    validate_ip "$target_ip"

    info "Testing connectivity to $target_ip..."

    if ping -c 3 "$target_ip" &>/dev/null; then
        success "Host reachable via ICMP."
    else
        warn "Ping failed. Check Tailscale connection on both ends."
    fi

    if command -v nc &>/dev/null; then
        if timeout 5 nc -zv "$target_ip" 5901 &>/dev/null 2>&1; then
            success "VNC port 5901 is accessible."
        else
            warn "VNC port 5901 not reachable. Ensure vncserver is running on the server."
        fi
    else
        warn "netcat (nc) not installed — skipping port check."
    fi

    if command -v remmina &>/dev/null; then
        info "To connect: remmina -c vnc://$target_ip:5901"
    fi
}

###############################################################################
# Tailscale peer status
###############################################################################

list_active_connections() {
    info "Tailscale peer status:"

    # Use jq only if available; fall back to raw tailscale status
    if command -v jq &>/dev/null; then
        tailscale status --json 2>/dev/null \
            | jq -r '.Peer | to_entries[] | "\(.value.HostName): \(if .value.Online then "Online" else "Offline" end)"' \
            2>/dev/null || tailscale status
    else
        tailscale status
    fi
}

###############################################################################
# Cleanup
###############################################################################

cleanup_old_configs() {
    info "Cleaning up backup and temp files..."
    find "$REMMINA_PROFILE_DIR" -name "*.bak" -delete 2>/dev/null || true
    if [[ -n "${TMPDIR:-}" ]]; then
        find "$TMPDIR" -maxdepth 1 -name "*tailscale*" -mtime +7 -delete 2>/dev/null || true
    fi
    : > "$LOG_FILE"  # truncate log
    success "Cleanup complete."
}

###############################################################################
# Interactive menu
###############################################################################

show_menu() {
    clear
    echo -e "${WHITE}╔════════════════════════════════════════════╗${NC}"
    echo -e "${WHITE}║   CLIENT CONNECTOR MENU                    ║${NC}"
    echo -e "${WHITE}╠════════════════════════════════════════════╣${NC}"
    echo -e "${WHITE}║${NC}  1. Install all prerequisites              ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  2. Import server from credentials file    ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  3. Create connection profile manually      ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  4. List active Tailscale peers             ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  5. Test server connectivity                ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  6. Clean up temp/backup files              ${WHITE}║${NC}"
    echo -e "${WHITE}║${NC}  7. Exit                                    ${WHITE}║${NC}"
    echo -e "${WHITE}╚════════════════════════════════════════════╝${NC}"
}

handle_menu_selection() {
    local choice="$1"
    case "$choice" in
        1)
            install_dependencies
            install_helper_tools
            read -rp "Press Enter to continue..."
            ;;
        2)
            read -rp "Path to server credentials file: " src
            import_saved_credentials "$src"
            read -rp "Press Enter to continue..."
            ;;
        3)
            read -rp "Server name: " name
            read -rp "Tailnet IP:  " ip
            read -rp "Port [5901]: " port
            port="${port:-5901}"
            create_connection_profile "$name" "$ip" "$port"
            read -rp "Press Enter to continue..."
            ;;
        4)
            list_active_connections
            read -rp "Press Enter to continue..."
            ;;
        5)
            read -rp "Server Tailscale IP: " target
            quick_test_connection "$target"
            read -rp "Press Enter to continue..."
            ;;
        6)
            cleanup_old_configs
            read -rp "Press Enter to continue..."
            ;;
        7)
            exit 0
            ;;
        *)
            warn "Invalid selection."
            sleep 1
            ;;
    esac
}

###############################################################################
# Main
###############################################################################

main() {
    echo -e "${BLUE}"
    cat << 'BANNER'
============================================================================
               REMOTE ACCESS CLIENT CONNECTOR
                    Tailscale + Remmina Ready
============================================================================
BANNER
    echo -e "${NC}"

    verify_dependencies

    while true; do
        show_menu
        read -rp "Select option [1-7]: " choice
        handle_menu_selection "$choice"
    done
}

###############################################################################
# Entry point — support both direct action flags and interactive menu
###############################################################################

if [[ $# -ge 1 ]]; then
    ACTION="$1"
    shift
    case "$ACTION" in
        install)
            install_dependencies
            install_helper_tools
            ;;
        import)
            [[ $# -ge 1 ]] || error "Usage: $0 import <credentials-file>"
            import_saved_credentials "$1"
            ;;
        create)
            [[ $# -ge 2 ]] || error "Usage: $0 create <name> <tailscale-ip> [port] [protocol]"
            create_connection_profile "$@"
            ;;
        test)
            [[ $# -ge 1 ]] || error "Usage: $0 test <tailscale-ip>"
            quick_test_connection "$1"
            ;;
        clean)
            cleanup_old_configs
            ;;
        menu)
            main
            ;;
        *)
            echo "Available actions: install, import, create, test, clean, menu"
            exit 1
            ;;
    esac
else
    main
fi
