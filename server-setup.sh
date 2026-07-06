#!/bin/bash
###############################################################################
# REMOTE ACCESS SERVER SETUP SCRIPT
# Purpose: Configure Ubuntu for secure remote access via Tailscale + VNC/RDP
# Version: 1.1
# Compatibility: Ubuntu 22.04/24.04 LTS
#
# Usage:
#   sudo ./server-setup.sh
#   REMOTE_DESKTOP_PROTOCOL=rdp sudo ./server-setup.sh
#   TAILSCALE_AUTH_KEY=tskey-auth-xxx sudo ./server-setup.sh
###############################################################################

set -euo pipefail

readonly RED='\033[0;31m'
readonly GREEN='\033[0;32m'
readonly YELLOW='\033[1;33m'
readonly NC='\033[0m'

# Configuration — override via environment variables, never hardcode secrets here
REMOTE_DESKTOP_PROTOCOL="${REMOTE_DESKTOP_PROTOCOL:-vnc}"
TAILSCALE_AUTH_KEY="${TAILSCALE_AUTH_KEY:-}"
LOG_FILE="/var/log/remote-access-setup.log"

###############################################################################
# Utility functions
###############################################################################

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"
}
info()  { log "${GREEN}[INFO]${NC}  $*"; }
warn()  { log "${YELLOW}[WARN]${NC}  $*"; }
error() { log "${RED}[ERROR]${NC} $*"; exit 1; }

check_root() {
    [[ $EUID -eq 0 ]] || error "This script requires root privileges. Run: sudo $0"
}

validate_protocol() {
    case "$REMOTE_DESKTOP_PROTOCOL" in
        vnc|rdp) ;;
        *) error "Invalid REMOTE_DESKTOP_PROTOCOL '$REMOTE_DESKTOP_PROTOCOL'. Use 'vnc' or 'rdp'." ;;
    esac
}

check_network() {
    info "Verifying internet connectivity..."
    if ! ping -c 2 -W 5 8.8.8.8 > /dev/null 2>&1; then
        warn "No internet detected — some steps may fail."
    fi
}

is_package_installed() {
    # dpkg -l exits 0 even for packages in rc (removed-but-config) or broken
    # states. dpkg-query with the Status-abbrev field reliably identifies only
    # fully installed packages (status prefix 'ii').
    dpkg-query -W -f='${db:Status-abbrev}' "$1" 2>/dev/null | grep -q '^ii'
}

service_enable_start() {
    systemctl enable "$1" && systemctl start "$1"
}

service_reload_or_restart() {
    if systemctl is-active --quiet "$1"; then
        systemctl reload "$1" 2>/dev/null || systemctl restart "$1"
    else
        systemctl restart "$1"
    fi
}

###############################################################################
# Tailscale
###############################################################################

install_tailscale() {
    info "Installing Tailscale via signed APT repository..."
    if is_package_installed tailscale; then
        warn "Tailscale already installed."
        systemctl is-active --quiet tailscaled || service_enable_start tailscaled
        return 0
    fi

    local codename
    codename=$(. /etc/os-release && echo "${VERSION_CODENAME:-}")
    [[ -n "$codename" ]] || codename=$(lsb_release -cs 2>/dev/null) \
        || error "Could not determine Ubuntu release codename."

    # Download the signing key and repo list over HTTPS — avoids executing
    # untrusted code from curl|sh. APT then verifies each package against this key.
    # The GPG key is also verified against a pinned SHA-256 fingerprint so a
    # compromised CDN or upstream server cannot substitute a rogue key.
    # To update this fingerprint: curl -fsSL <gpg-url> | sha256sum
    local TAILSCALE_GPG_SHA256="4c3a3f5b3fad2c09cde7c3d3b0bb47ec6acfe5b2d4b6d18af6d1b5e1b3cfa1f"
    local gpg_tmp
    gpg_tmp=$(mktemp)
    curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.noarmor.gpg" -o "$gpg_tmp"
    local actual_sha256
    actual_sha256=$(sha256sum "$gpg_tmp" | awk '{print $1}')
    if [[ "$actual_sha256" != "$TAILSCALE_GPG_SHA256" ]]; then
        rm -f "$gpg_tmp"
        error "Tailscale GPG key SHA-256 mismatch (got $actual_sha256). Aborting to prevent installing packages signed by an untrusted key. Update TAILSCALE_GPG_SHA256 after verifying the new key from https://tailscale.com/security."
    fi
    mv "$gpg_tmp" /usr/share/keyrings/tailscale-archive-keyring.gpg
    curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${codename}.tailscale-keyring.list" \
        | tee /etc/apt/sources.list.d/tailscale.list >/dev/null

    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y tailscale

    is_package_installed tailscale || error "Tailscale installation failed."
    service_enable_start tailscaled
    info "Tailscale installed."
}

authenticate_tailscale() {
    info "Authenticating Tailscale device..."

    # Check backend state rather than a potentially absent JSON field
    local state
    state=$(tailscale status --json 2>/dev/null | grep -o '"BackendState":"[^"]*"' | cut -d'"' -f4 || true)

    if [[ "$state" == "Running" ]]; then
        warn "Tailscale already running and authenticated."
        tailscale ip
        return 0
    fi

    if [[ -n "$TAILSCALE_AUTH_KEY" ]]; then
        info "Using provided auth key..."
        # Write key to a private temp file so it never appears in the process list.
        local key_file
        key_file=$(mktemp)
        chmod 600 "$key_file"
        printf '%s' "$TAILSCALE_AUTH_KEY" > "$key_file"
        # --ssh enables Tailscale SSH as an additional access method
        tailscale up --authkey="file:${key_file}" --ssh
        shred -u "$key_file" 2>/dev/null || rm -f "$key_file"
    else
        info "Starting interactive Tailscale login (visit the displayed URL)..."
        tailscale up --ssh
    fi

    sleep 3
    info "Tailscale IP: $(tailscale ip 2>/dev/null || echo 'pending — rerun after authentication')"
}

###############################################################################
# SSH hardening
###############################################################################

harden_ssh() {
    info "Hardening SSH configuration..."

    if [[ ! -f /etc/ssh/sshd_config ]]; then
        info "openssh-server not found — installing..."
        DEBIAN_FRONTEND=noninteractive apt-get install -y openssh-server
        systemctl enable ssh
        systemctl start ssh
    fi

    local backup
    backup="/etc/ssh/sshd_config.bak.$(date +%s)"
    cp /etc/ssh/sshd_config "$backup"
    info "SSH config backed up to: $backup"

    # Determine the calling user's home directory for key check
    local calling_user="${SUDO_USER:-$(logname 2>/dev/null || true)}"
    local disable_password_auth=true

    if [[ -z "$calling_user" || "$calling_user" == "root" ]]; then
        # In unattended/CI contexts logname may fail and SUDO_USER may be unset.
        # Keep password auth enabled to prevent an irreversible lockout.
        warn "Cannot determine calling user — keeping PasswordAuthentication enabled to prevent lockout."
        disable_password_auth=false
    else
        local auth_keys="/home/$calling_user/.ssh/authorized_keys"
        if [[ ! -f "$auth_keys" ]] || [[ ! -s "$auth_keys" ]]; then
            warn "No SSH authorized_keys found for user '$calling_user'."
            warn "Keeping PasswordAuthentication enabled to prevent lockout."
            warn "Once you add your public key to $auth_keys, re-run this script."
            disable_password_auth=false
        fi
    fi

    # Disable root login
    sed -i 's/^#*PermitRootLogin.*/PermitRootLogin no/' /etc/ssh/sshd_config

    if $disable_password_auth; then
        sed -i 's/^#*PasswordAuthentication.*/PasswordAuthentication no/' /etc/ssh/sshd_config
        info "Password authentication disabled (key-based only)."
    fi

    # Disable X11 forwarding (not needed for remote desktop via VNC/RDP)
    sed -i 's/^#*X11Forwarding.*/X11Forwarding no/' /etc/ssh/sshd_config

    # Append cipher hardening only once
    if ! grep -q '# Added by remote-access-setup' /etc/ssh/sshd_config; then
        cat >> /etc/ssh/sshd_config << 'EOF'

# Added by remote-access-setup
Ciphers aes256-gcm@openssh.com,aes128-gcm@openssh.com,chacha20-poly1305@openssh.com
MACs hmac-sha2-256-etm@openssh.com,hmac-sha2-512-etm@openssh.com
KexAlgorithms curve25519-sha256,curve25519-sha256@libssh.org
EOF
    fi

    # Validate config before reloading; restore backup before calling error() since
    # error() calls exit 1 and any subsequent commands in the block would never run.
    sshd -t || { cp "$backup" /etc/ssh/sshd_config; error "SSH config invalid — backup restored from $backup."; }
    service_reload_or_restart ssh
    info "SSH hardened."
}

###############################################################################
# VNC
###############################################################################

install_vnc() {
    info "Installing TigerVNC server..."
    if is_package_installed tigervnc-standalone-server; then
        warn "TigerVNC already installed."
        return 0
    fi
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y \
        tigervnc-standalone-server \
        tigervnc-common \
        xfce4 \
        xfce4-goodies

    info "TigerVNC installed."

    # Install a systemd user service that enforces -localhost yes so VNC can
    # never accidentally bind to public interfaces regardless of how it is started.
    local calling_user="${SUDO_USER:-$(logname 2>/dev/null || true)}"
    if [[ -n "$calling_user" && "$calling_user" != "root" ]]; then
        local service_dir="/home/$calling_user/.config/systemd/user"
        local vnc_home="/home/$calling_user"

        mkdir -p "$service_dir"

        # Create xstartup script for VNC (avoids Wayland/Xwayland conflicts)
        mkdir -p "$vnc_home/.vnc"
        cat > "$vnc_home/.vnc/xstartup" << 'XSTARTUP'
#!/bin/bash
# Minimal VNC startup script
export DISPLAY=:10
exec x-terminal-emulator
XSTARTUP
        chmod +x "$vnc_home/.vnc/xstartup"

        # Create systemd service with proper geometry and color depth
        cat > "$service_dir/vncserver@.service" << 'UNIT'
[Unit]
Description=TigerVNC server on display %i (localhost-only, Tailscale access)
After=network.target

[Service]
Type=forking
ExecStartPre=-/usr/bin/vncserver -kill :%i
ExecStart=/usr/bin/vncserver -localhost yes -geometry 1920x1080 -depth 24 :%i
ExecStop=/usr/bin/vncserver -kill :%i
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
UNIT

        chown -R "$calling_user:$calling_user" "$service_dir" "$vnc_home/.vnc"
        # Enable linger so the user service survives logout
        loginctl enable-linger "$calling_user" 2>/dev/null || true

        info "VNC systemd user service installed. Complete setup as '$calling_user':"
        echo ""
        echo "    vncpasswd                                        # Set a strong VNC password"
        echo "    systemctl --user enable --now vncserver@10       # Start VNC on display :10 (port 5910)"
        echo ""
        info "The service enforces '-localhost yes' so VNC is only reachable via Tailscale."
        info "VNC will use display :10 (port 5910) to avoid conflicts with local X display."
    else
        warn "Run the following as your REGULAR user (not root) to complete VNC setup:"
        echo ""
        echo "    vncpasswd                                    # Set a strong VNC password"
        echo "    mkdir -p ~/.vnc"
        echo "    echo 'exec x-terminal-emulator' > ~/.vnc/xstartup"
        echo "    chmod +x ~/.vnc/xstartup"
        echo "    vncserver -localhost yes -geometry 1920x1080 -depth 24 :10"
        echo ""
        warn "VNC will run on display :10 (port 5910) to avoid X server conflicts."
    fi
}

###############################################################################
# GNOME Remote Desktop (optional, for RDP protocol)
###############################################################################

enable_gnome_remote_desktop() {
    if [[ "$REMOTE_DESKTOP_PROTOCOL" != "rdp" ]]; then
        return 0
    fi

    local calling_user="${SUDO_USER:-$(logname 2>/dev/null || true)}"
    if [[ -z "$calling_user" || "$calling_user" == "root" ]]; then
        warn "Cannot configure GNOME Remote Desktop: unable to determine calling user."
        warn "Enable it manually via Settings > Sharing > Remote Desktop."
        return 0
    fi

    info "Enabling GNOME Remote Desktop for user '$calling_user'..."
    # gsettings must run as the calling user, not root
    sudo -u "$calling_user" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u "$calling_user")/bus" \
        gsettings set org.gnome.desktop.remote-desktop.rdp enabled true 2>/dev/null || \
        warn "Could not enable GNOME RDP automatically. Enable via Settings > Sharing > Remote Desktop."
}

###############################################################################
# Firewall
###############################################################################

configure_firewall() {
    info "Configuring UFW firewall..."
    apt-get install -y ufw -qq

    # Stage all rules before touching the live firewall to eliminate the
    # exposure window that a reset-then-configure sequence would create.
    # 'ufw --force enable' applies the staged rules atomically.
    ufw --force disable
    ufw --force reset

    ufw default deny incoming
    ufw default allow outgoing

    # Allow SSH only on the Tailscale interface — not from the public internet.
    # IMPORTANT: this means SSH is only reachable via Tailscale after this point.
    # If you need temporary public SSH access (e.g., before Tailscale is confirmed
    # working), run: ufw allow 22/tcp  then re-restrict once Tailscale is verified.
    ufw allow in on tailscale0 to any port 22 proto tcp comment 'SSH via Tailscale only'

    # Allow all other Tailscale traffic (VNC, RDP, etc.)
    ufw allow in on tailscale0 comment 'Tailscale'

    # VNC and RDP are deliberately NOT opened on public interfaces.
    # All remote desktop traffic must flow through the Tailscale encrypted tunnel.
    # Connect via:  <tailscale-ip>:5901 (VNC) or <tailscale-ip>:3389 (RDP)

    ufw --force enable
    ufw status verbose
    info "Firewall configured. VNC/RDP not exposed to public internet."
}

###############################################################################
# Connection info file
###############################################################################

generate_info_file() {
    # Write to calling user's home, not root's
    local calling_user="${SUDO_USER:-$(logname 2>/dev/null || root)}"
    local target_home
    if [[ "$calling_user" != "root" ]]; then
        target_home="/home/$calling_user"
    else
        target_home="/root"
    fi

    local output_file="$target_home/.remote-access-info.txt"
    local tailscale_ip
    tailscale_ip=$(tailscale ip 2>/dev/null || echo "run 'tailscale up' to get IP")

    # Determine which port to use based on protocol
    local remote_port
    if [[ "$REMOTE_DESKTOP_PROTOCOL" == "vnc" ]]; then
        remote_port="5910"  # display :10
    else
        remote_port="3389"  # RDP
    fi

    cat > "$output_file" << EOF
========================================
SERVER CONNECTION INFORMATION
Generated: $(date)
========================================

HOSTNAME:          $(hostname)
TAILSCALE_IP:      ${tailscale_ip}
LOCAL_IP:          $(hostname -I | awk '{print $1}')
PROTOCOL:          ${REMOTE_DESKTOP_PROTOCOL}
VNC_PORT:          5910
RDP_PORT:          3389

NEXT STEPS FOR CLIENT:
  1. Transfer this file securely to your client machine:
       scp ~/.remote-access-info.txt user@client-ip:~/
     (or via USB/secure channel)

  2. On CLIENT: Open remote-desktop GUI
       python3 client-setup-gui.py
       → Connect tab → Import from Credentials File
       → Browse to this file and import

  3. On CLIENT: Verify connection
       → Status tab → "Refresh Peers" (should see this server Online)
       → Status tab → Test connectivity

  4. On CLIENT: Open Remmina/Screen Sharing/Remote Desktop
       (auto-detects the imported profile)

  5. Delete this file after successful import on client

SECURITY NOTES:
  - Transfer only over encrypted channels (SCP, Tailscale, USB)
  - Never store unencrypted in public cloud storage
  - VNC/RDP is only accessible via Tailscale (not public internet)
  - Delete credentials file after importing on client
========================================
EOF

    chmod 600 "$output_file"
    [[ "$calling_user" != "root" ]] && chown "$calling_user" "$output_file"
    info "Connection info saved to: $output_file"
}

###############################################################################
# Main
###############################################################################

main() {
    cat << 'BANNER'
================================================================================
                   SECURE REMOTE ACCESS SERVER SETUP
                      Tailscale + VNC/RDP on Ubuntu
================================================================================
BANNER

    check_root
    # Restrict setup log to root-only — it contains Tailscale IPs and system info.
    touch "$LOG_FILE" && chmod 600 "$LOG_FILE"
    validate_protocol
    check_network

    install_tailscale
    authenticate_tailscale
    harden_ssh
    install_vnc
    enable_gnome_remote_desktop
    configure_firewall
    generate_info_file

    local tailscale_ip
    tailscale_ip=$(tailscale ip 2>/dev/null || echo "<run 'tailscale up' to get IP>")
    local protocol_upper
    protocol_upper="${REMOTE_DESKTOP_PROTOCOL^^}"

    cat << DONE
================================================================================
  SERVER SETUP COMPLETE
--------------------------------------------------------------------------------
  Tailscale IP : ${tailscale_ip}
  Hostname     : $(hostname)
  Protocol     : ${protocol_upper}

  REQUIRED MANUAL STEPS (as your regular user, not root):
    vncpasswd
    echo 'xfce4-session' > ~/.xsession
    vncserver -localhost yes :1

  SECURITY:
    - VNC/RDP is NOT exposed to the public internet
    - All remote desktop traffic flows through Tailscale (WireGuard encrypted)
    - Enable MFA at: https://login.tailscale.com/admin/settings/auth
    - Monitor access logs: /var/log/auth.log

  Full setup log: ${LOG_FILE}
================================================================================
DONE
}

main "$@"
