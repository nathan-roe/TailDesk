# Secure Remote Desktop Setup

[![Latest Release](https://img.shields.io/github/v/release/YOUR_USERNAME/remote-desktop?include_prereleases&label=download)](https://github.com/YOUR_USERNAME/remote-desktop/releases/latest)
[![Build](https://github.com/YOUR_USERNAME/remote-desktop/actions/workflows/build.yml/badge.svg)](https://github.com/YOUR_USERNAME/remote-desktop/actions/workflows/build.yml)
![Platforms](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-blue)

Encrypted remote desktop over **Tailscale + VNC/RDP**, configured entirely through a GUI.  
Download a single executable — no Python, no dependencies, no terminal required.

> **Replace `YOUR_USERNAME`** in the badge URLs with your GitHub username after pushing.

---

## Download & Run

Go to [**Releases**](https://github.com/YOUR_USERNAME/remote-desktop/releases/latest) and grab the file for your platform:

| Platform | File |
|----------|------|
| Linux (x86-64) | `remote-desktop-linux` |
| macOS (Apple Silicon) | `remote-desktop-macos` |
| Windows (x64) | `remote-desktop-windows.exe` |

**Linux / macOS:**
```bash
chmod +x remote-desktop-linux
./remote-desktop-linux
```

**Windows:** double-click `remote-desktop-windows.exe`.

> **macOS:** right-click → **Open** on first launch to bypass the Gatekeeper warning.  
> **Windows:** click **More info → Run anyway** if SmartScreen appears.

---

## Setup Guide

You need two machines: a **server** (the machine to control remotely) and a **client** (the machine you connect from). Run the GUI on each.

### Server machine

> Server setup is Linux only. Run the GUI on the Ubuntu machine you want to access remotely.

**1. Install tab → "Install Remmina + Tailscale (APT)"**

**2. Server tab → choose a protocol → click "Run Server Setup (sudo)"**

The script will install Tailscale, TigerVNC, harden SSH, and configure the firewall. A Tailscale authentication URL will appear — open it in a browser and sign in (free account).

**3. Server tab → VNC Configuration → set a password**

Enter and confirm a VNC password (6–8 characters), then click **Set VNC Password**.

**4. Server tab → Desktop Session → click "Write ~/.xsession"**

Leave the dropdown on **Xfce4** unless you installed a different desktop.

**5. Server tab → VNC Server Control → click "Start VNC"**

The status indicator turns green: *Running on :1 (port 5901)*.

**6. *(Optional)* Click "Enable on Boot"** to keep VNC running after a reboot.

---

### Transfer credentials to the client

The server writes a credentials file to `~/.remote-access-info.txt`. Copy it to your client machine over a **secure channel** (USB drive, SCP, or encrypted share — never plain email or cloud storage).

Once copied, delete it from the server: open the GUI on the server, go to **Manage → Open Profile Directory** to locate it, or delete it from a file manager.

---

### Client machine

**1. Install tab → "Install Remmina + Tailscale (APT)"**

**2. Manage tab → "tailscale up"** — sign in with the **same Tailscale account** as the server.

**3. Status tab → "Refresh Peers"** — the server should appear as **Online**.

**4. Connect tab → Import from Credentials File → browse to the file → "Import Profile"**

**5. Open Remmina** (Linux), **Screen Sharing** (macOS), or **Remote Desktop** (Windows) and connect. Enter the VNC password when prompted.

---

## GUI Overview

| Tab | Purpose |
|-----|---------|
| **Install** | Install Remmina, Tailscale, and prerequisites |
| **Connect** | Import a credentials file or create a connection profile manually |
| **Status** | Live Tailscale peer list, one-click connectivity test |
| **Manage** | Open profile directory, tailscale up/down, clean up temp files |
| **Server** | Full server setup + VNC password, session, start/stop *(Linux only)* |

---

## Security

- VNC and RDP ports are **never exposed to the public internet** — all traffic flows through the Tailscale WireGuard tunnel.
- The firewall (UFW) blocks remote desktop ports on all public interfaces.
- SSH is restricted to Tailscale-sourced connections after setup.

**Checklist:**
- [ ] Tailscale MFA enabled at <https://login.tailscale.com/admin/settings/auth>
- [ ] VNC password is unique and stored in a password manager
- [ ] Credentials file deleted from the server after importing on the client
- [ ] SSH `authorized_keys` configured before password auth is disabled

---

## Troubleshooting

| Problem | Fix |
|---------|-----|
| VNC status shows Stopped | Server tab → Start VNC |
| Cannot connect from client | Status tab → enter server IP → Test |
| Tailscale peers not visible | Manage tab → tailscale up → authenticate |
| SSH locked out | Boot into recovery, restore `/etc/ssh/sshd_config.bak.*` |
| macOS "app is damaged" | Run: `xattr -d com.apple.quarantine ./remote-desktop-macos` |
| Windows Defender blocks exe | Click **More info → Run anyway** on first launch |
