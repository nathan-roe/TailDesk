#!/usr/bin/env python3
"""
Remote Access Client Setup GUI
Cross-platform GUI frontend for configuring Tailscale + Remote Desktop connections.
Supports: Linux, macOS, Windows

Platforms:
  Linux  — Remmina (VNC/RDP), Tailscale via APT
  macOS  — Screen Sharing (.vncloc), Microsoft Remote Desktop (.rdp), Tailscale via brew/App Store
  Windows— mstsc (.rdp), VNC clients (.vnc), Tailscale via winget/installer
"""

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext
import tkinter as tk
from tkinter import ttk


# ── Constants ─────────────────────────────────────────────────────────────────

APP_NAME = "Remote Access Client Setup"
APP_VERSION = "1.2"

_RE_SERVER_NAME = re.compile(r'^[A-Za-z0-9._-]+$')
_RE_IP          = re.compile(r'^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$')
_RE_PORT        = re.compile(r'^\d+$')
_RE_ANSI        = re.compile(r'\033\[[0-9;]*[mK]')

# Known Ubuntu/Debian codenames — used to validate before building APT URLs
KNOWN_CODENAMES = frozenset({
    "focal", "jammy", "lunar", "mantic", "noble",   # Ubuntu 20.04–24.04
    "oracular", "plucky", "questing",               # Ubuntu 24.10–25.10
    "buster", "bullseye", "bookworm", "trixie",     # Debian 10–13
})


# ── Platform detection ────────────────────────────────────────────────────────

def detect_platform() -> str:
    system = platform.system()
    if system == "Windows":
        return "windows"
    if system == "Darwin":
        return "macos"
    if system == "Linux":
        try:
            with open("/proc/version") as fh:
                if "microsoft" in fh.read().lower():
                    return "wsl"
        except OSError:
            pass
        return "linux"
    return "unknown"


PLATFORM = detect_platform()

# When bundled with PyInstaller (--onefile), data files are extracted to
# sys._MEIPASS at startup. In normal Python execution use the script's
# directory so the shell scripts are found beside it.
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    SCRIPT_DIR = Path(sys._MEIPASS)
else:
    SCRIPT_DIR = Path(__file__).parent.resolve()

# Profile / log locations per platform
if PLATFORM == "windows":
    _base = Path(os.environ.get("APPDATA", Path.home()))
    PROFILE_DIR = _base / "RemoteDesktop" / "profiles"
    LOG_FILE    = _base / "RemoteDesktop" / "client-setup.log"
elif PLATFORM == "macos":
    PROFILE_DIR = Path.home() / "Library" / "Application Support" / "RemoteDesktop" / "profiles"
    LOG_FILE    = Path.home() / "Library" / "Logs" / "remote-client-setup.log"
else:  # linux / wsl
    PROFILE_DIR = Path.home() / ".config" / "remmina" / "servers"
    LOG_FILE    = Path.home() / ".remote-client-setup.log"


# ── Input validation ──────────────────────────────────────────────────────────

def validate_server_name(name: str) -> bool:
    return bool(name) and bool(_RE_SERVER_NAME.match(name))


def validate_ip(ip: str) -> bool:
    m = _RE_IP.match(ip)
    if not m:
        return False
    return all(0 <= int(g) <= 255 for g in m.groups())


def validate_port(port: str) -> bool:
    return bool(_RE_PORT.match(port)) and 1 <= int(port) <= 65535


# ── Subprocess helper ─────────────────────────────────────────────────────────

def run_command(args: list, output_cb=None, env=None) -> tuple[int, str]:
    """
    Run a subprocess (never via shell=True) and stream output to output_cb.
    Returns (returncode, combined_stdout).
    """
    try:
        proc = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )
        lines = []
        for line in proc.stdout:
            lines.append(line)
            if output_cb:
                output_cb(_RE_ANSI.sub("", line).rstrip())
        proc.wait()
        return proc.returncode, "".join(lines)
    except FileNotFoundError:
        msg = f"Command not found: {args[0]}"
        if output_cb:
            output_cb(f"ERROR: {msg}")
        return 1, ""
    except Exception as exc:
        if output_cb:
            output_cb(f"ERROR: {exc}")
        return 1, ""


# ── Tailscale status ──────────────────────────────────────────────────────────

def get_tailscale_status() -> dict:
    """Return {'installed', 'running', 'ip', 'peers'[{hostname, online, ip}]}."""
    result = {"installed": False, "running": False, "ip": None, "peers": []}
    if not shutil.which("tailscale"):
        return result
    result["installed"] = True
    try:
        proc = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True, text=True, timeout=6,
        )
        if proc.returncode != 0:
            return result
        data = json.loads(proc.stdout)
        result["running"] = data.get("BackendState") == "Running"
        self_node = data.get("Self", {})
        addrs = self_node.get("TailscaleIPs", [])
        result["ip"] = addrs[0] if addrs else None
        for peer_data in (data.get("Peer") or {}).values():
            ips = peer_data.get("TailscaleIPs") or [""]
            result["peers"].append({
                "hostname": peer_data.get("HostName", "Unknown"),
                "online":   peer_data.get("Online", False),
                "ip":       ips[0],
            })
    except Exception:
        pass
    return result


# ── Profile creation ──────────────────────────────────────────────────────────

def _write_remmina_profile(name: str, ip: str, port: str, protocol: str) -> Path:
    """Write a Remmina .remmina config file (Linux/WSL)."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / f"{name}.remmina"
    path.write_text(
        f"[remmina]\n"
        f"name={name}\n"
        f"protocol={protocol.upper()}\n"
        f"server={ip}:{port}\n"
        f"userid=\n"
        f"password=!\n"
        f"quality=high\n"
        f"resolution=same-as-local\n"
        f"screen_id=0\n"
        f"color_depth=default\n"
        f"compression=yes\n"
    )
    path.chmod(0o600)
    return path


def _write_rdp_file(name: str, ip: str, port: str) -> Path:
    """Write a standard .rdp file (Windows / macOS via Microsoft Remote Desktop)."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / f"{name}.rdp"
    path.write_text(
        f"full address:s:{ip}:{port}\n"
        f"username:s:\n"
        f"screen mode id:i:2\n"
        f"use multimon:i:0\n"
        f"desktopwidth:i:1920\n"
        f"desktopheight:i:1080\n"
        f"session bpp:i:32\n"
        f"compression:i:1\n"
        f"connection type:i:7\n"
        f"networkautodetect:i:1\n"
        f"bandwidthautodetect:i:1\n"
        f"bitmapcachepersistenable:i:1\n"
    )
    return path


def _write_vncloc(name: str, ip: str, port: str) -> Path:
    """Write a macOS .vncloc plist (opens with Screen Sharing)."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / f"{name}.vncloc"
    path.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"'
        ' "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>'
        f'<key>URL</key><string>vnc://{ip}:{port}</string>'
        '</dict></plist>\n'
    )
    return path


def _write_vnc_config(name: str, ip: str, port: str) -> Path:
    """Write a minimal VNC client config (Windows third-party clients)."""
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    path = PROFILE_DIR / f"{name}.vnc"
    path.write_text(f"[Connection]\nHost={ip}\nPort={port}\n")
    return path


def create_connection_profile(
    name: str, ip: str, port: str, protocol: str, log_cb=None
) -> Path:
    """Create the appropriate connection profile for the current platform."""

    def log(msg, level=""):
        if log_cb:
            log_cb(msg, level)

    if not validate_server_name(name):
        raise ValueError(
            f"Invalid server name '{name}'. "
            "Use only letters, numbers, dots, dashes, underscores."
        )
    if not validate_ip(ip):
        raise ValueError(f"Invalid IP address '{ip}'.")
    if not validate_port(port):
        raise ValueError(f"Invalid port '{port}' (must be 1–65535).")

    proto = protocol.upper()
    if proto not in ("VNC", "RDP"):
        raise ValueError(f"Protocol must be VNC or RDP, got '{protocol}'.")

    if PLATFORM in ("linux", "wsl"):
        path = _write_remmina_profile(name, ip, port, proto)
        log(f"Remmina profile: {path}", "success")
        log(f"Launch with: remmina '{path}'")
        return path

    if PLATFORM == "macos":
        if proto == "VNC":
            path = _write_vncloc(name, ip, port)
            log(f"VNC location file: {path}", "success")
            log("Double-click the file, or: open '" + str(path) + "'")
        else:
            path = _write_rdp_file(name, ip, port)
            log(f"RDP file: {path}", "success")
            log("Open with Microsoft Remote Desktop (App Store).")
        return path

    if PLATFORM == "windows":
        if proto == "RDP":
            path = _write_rdp_file(name, ip, port)
            log(f"RDP file: {path}", "success")
            log(f"Launch with: mstsc '{path}'")
        else:
            path = _write_vnc_config(name, ip, port)
            log(f"VNC config: {path}", "success")
            log("Open with RealVNC, TigerVNC, or another VNC client.")
        return path

    raise RuntimeError(f"Unsupported platform: {PLATFORM}")


# ── Credential-file importer ──────────────────────────────────────────────────

def import_credentials(src_path: str, log_cb=None) -> Path:
    """
    Parse a server credentials file and call create_connection_profile.
    Expected keys: HOSTNAME, TAILSCALE_IP, PROTOCOL, VNC_PORT
    """
    def log(msg, level=""):
        if log_cb:
            log_cb(msg, level)

    path = Path(src_path)
    if not path.is_file():
        raise FileNotFoundError(f"Credentials file not found: {src_path}")

    lines = path.read_text().splitlines()

    def get_field(key: str) -> str:
        for line in lines:
            if line.startswith(f"{key}:"):
                return line.split(":", 1)[1].strip()
        return ""

    hostname     = get_field("HOSTNAME")
    tailscale_ip = get_field("TAILSCALE_IP")
    protocol     = get_field("PROTOCOL") or "vnc"
    port         = get_field("VNC_PORT") or "5901"

    # Allowlist protocol values from the file
    if protocol.lower() not in ("vnc", "rdp"):
        log(f"Unknown protocol '{protocol}' in file — defaulting to vnc.", "warn")
        protocol = "vnc"

    if not tailscale_ip or tailscale_ip.lower().startswith("run"):
        raise ValueError("Invalid or missing TAILSCALE_IP in credentials file.")
    if not hostname:
        raise ValueError("HOSTNAME is missing in credentials file.")

    return create_connection_profile(hostname, tailscale_ip, port, protocol, log_cb)


# ── Connectivity test ─────────────────────────────────────────────────────────

def test_connectivity(ip: str, port: str, log_cb=None) -> None:
    def log(msg, level=""):
        if log_cb:
            log_cb(msg, level)

    log(f"Testing {ip}:{port}…", "info")

    # ICMP ping
    ping_args = (
        ["ping", "-n", "3", ip] if PLATFORM == "windows"
        else ["ping", "-c", "3", ip]
    )
    rc, _ = run_command(ping_args)
    if rc == 0:
        log("Host reachable via ICMP.", "success")
    else:
        log("Ping failed — check Tailscale on both ends.", "warn")

    # TCP port check (no subprocess needed)
    try:
        with socket.create_connection((ip, int(port)), timeout=5):
            log(f"Port {port} is accessible.", "success")
    except (socket.timeout, ConnectionRefusedError, OSError) as exc:
        log(f"Port {port} not reachable: {exc}", "warn")


# ── Linux/WSL installer ───────────────────────────────────────────────────────

def install_linux(log_cb=None) -> None:
    """Install Remmina and Tailscale on Linux/WSL via APT."""
    def log(msg, level=""):
        if log_cb:
            log_cb(msg, level)

    log("Updating package lists…", "info")
    run_command(["sudo", "apt-get", "update", "-qq"], lambda l: log(l))

    log("Installing Remmina…", "info")
    rc, _ = run_command(
        ["sudo", "apt-get", "install", "-y",
         "remmina", "remmina-plugin-rdp", "remmina-plugin-vnc", "remmina-plugin-secret"],
        lambda l: log(l),
    )
    if rc == 0:
        log("Remmina installed.", "success")
    else:
        log("Remmina APT install failed — trying snap…", "warn")
        run_command(["sudo", "snap", "install", "remmina", "--classic"], lambda l: log(l))

    if shutil.which("tailscale"):
        log("Tailscale already installed.", "success")
        return

    # Determine distro codename and validate against allowlist before use in URL
    codename = ""
    try:
        proc = subprocess.run(["lsb_release", "-cs"], capture_output=True, text=True, timeout=5)
        codename = proc.stdout.strip()
    except Exception:
        pass

    if not codename:
        try:
            with open("/etc/os-release") as fh:
                for line in fh:
                    if line.startswith("VERSION_CODENAME="):
                        codename = line.split("=", 1)[1].strip().strip('"')
                        break
        except OSError:
            pass

    if codename not in KNOWN_CODENAMES:
        log(
            f"Unrecognised OS codename '{codename}'. "
            "Install Tailscale manually: https://tailscale.com/download/linux",
            "warn",
        )
        return

    log(f"Detected codename: {codename}", "info")

    gpg_url  = f"https://pkgs.tailscale.com/stable/ubuntu/{codename}.noarmor.gpg"
    list_url = f"https://pkgs.tailscale.com/stable/ubuntu/{codename}.tailscale-keyring.list"
    gpg_dest = "/usr/share/keyrings/tailscale-archive-keyring.gpg"
    list_dest = "/etc/apt/sources.list.d/tailscale.list"

    log("Downloading Tailscale GPG key…", "info")
    # Two-step: curl → temp file, then sudo mv (avoids shell=True pipe)
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False, suffix=".gpg") as tmp:
        tmp_path = tmp.name
    try:
        rc, _ = run_command(["curl", "-fsSL", "-o", tmp_path, gpg_url], lambda l: log(l))
        if rc != 0:
            log("Failed to download GPG key.", "error")
            return
        run_command(["sudo", "mv", tmp_path, gpg_dest], lambda l: log(l))
        run_command(["sudo", "chmod", "644", gpg_dest], lambda l: log(l))
    finally:
        if Path(tmp_path).exists():
            Path(tmp_path).unlink(missing_ok=True)

    log("Adding Tailscale APT repository…", "info")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".list", mode="w") as tmp:
        tmp_list = tmp.name
    try:
        rc, _ = run_command(["curl", "-fsSL", "-o", tmp_list, list_url], lambda l: log(l))
        if rc != 0:
            log("Failed to download keyring list.", "error")
            return
        run_command(["sudo", "mv", tmp_list, list_dest], lambda l: log(l))
    finally:
        if Path(tmp_list).exists():
            Path(tmp_list).unlink(missing_ok=True)

    run_command(["sudo", "apt-get", "update", "-qq"], lambda l: log(l))
    run_command(["sudo", "apt-get", "install", "-y", "tailscale"], lambda l: log(l))
    run_command(["sudo", "systemctl", "enable", "tailscaled"], lambda l: log(l))
    run_command(["sudo", "systemctl", "start",  "tailscaled"], lambda l: log(l))

    log("Tailscale installed. Run 'tailscale up' in the Manage tab to authenticate.", "success")


# ── Server setup runner ───────────────────────────────────────────────────────

def run_server_setup(protocol: str, auth_key: str, log_cb=None) -> None:
    """
    Run server-setup.sh via sudo on Linux/WSL.

    Environment variables are passed via sudo -E (not argv) so the auth key
    does not appear in the process argument list visible to other local users.
    sudo -E is a standard flag supported on all major Linux distros.
    """
    def log(msg, level=""):
        if log_cb:
            log_cb(msg, level)

    if PLATFORM not in ("linux", "wsl"):
        raise RuntimeError("Server setup is only supported on Linux / WSL.")

    server_script = SCRIPT_DIR / "server-setup.sh"
    if not server_script.is_file():
        raise FileNotFoundError(
            f"server-setup.sh not found in {SCRIPT_DIR}\n"
            "Keep client-setup-gui.py in the same directory as server-setup.sh."
        )

    if protocol.lower() not in ("vnc", "rdp"):
        raise ValueError(f"Protocol must be 'vnc' or 'rdp', got '{protocol}'.")

    env = os.environ.copy()
    env["REMOTE_DESKTOP_PROTOCOL"] = protocol.lower()
    if auth_key:
        env["TAILSCALE_AUTH_KEY"] = auth_key   # passed via env, not argv

    log(f"Running: sudo -E bash {server_script}", "info")
    log("You may be prompted for your sudo password in the terminal.", "warn")
    rc, _ = run_command(["sudo", "-E", "bash", str(server_script)], log_cb, env=env)
    if rc == 0:
        log("Server setup completed successfully.", "success")
    else:
        log(f"Server setup exited with code {rc}. Check the output above.", "error")


# ── VNC helpers ───────────────────────────────────────────────────────────────

def set_vnc_password(password: str, log_cb=None) -> None:
    """Write an encrypted VNC password file using vncpasswd -f (no interactive prompt)."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    if len(password) < 6:
        raise ValueError("VNC password must be at least 6 characters.")
    if len(password) > 8:
        log("Password exceeds 8 characters — VNC will only use the first 8.", "warn")

    vnc_dir = Path.home() / ".vnc"
    vnc_dir.mkdir(mode=0o700, exist_ok=True)
    passwd_file = vnc_dir / "passwd"

    # vncpasswd -f reads plaintext from stdin, writes DES-encrypted binary to stdout.
    # We use binary mode (no text=True) because the output is raw bytes.
    proc = subprocess.run(
        ["vncpasswd", "-f"],
        input=password.encode("utf-8"),
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"vncpasswd failed: {proc.stderr.decode(errors='replace')}"
        )

    passwd_file.write_bytes(proc.stdout)
    passwd_file.chmod(0o600)
    log(f"VNC password saved to {passwd_file}", "success")


def write_xsession(session: str, log_cb=None) -> None:
    """Write ~/.xsession so VNC launches the chosen desktop session."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    allowed = {"xfce4-session", "gnome-session", "startlxde", "mate-session", "startxfce4"}
    if session not in allowed:
        raise ValueError(f"Unknown session '{session}'. Choose from: {', '.join(sorted(allowed))}")

    xsession = Path.home() / ".xsession"
    xsession.write_text(f"{session}\n")
    xsession.chmod(0o755)
    log(f"~/.xsession → {session}", "success")


def get_vnc_status(display: int = 1) -> dict:
    """Return {'running': bool, 'pid': int|None, 'port': int}."""
    port = 5900 + display
    pid = None

    # 1. Check the PID file TigerVNC writes
    pid_file = Path.home() / ".vnc" / f"{socket.gethostname()}:{display}.pid"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, 0)   # signal 0 = existence check, no actual signal sent
            return {"running": True, "pid": pid, "port": port}
        except (ValueError, ProcessLookupError, PermissionError):
            pass

    # 2. Fall back to pgrep
    proc = subprocess.run(
        ["pgrep", "-f", f"Xvnc.*:{display}"],
        capture_output=True, text=True,
    )
    if proc.returncode == 0:
        try:
            pid = int(proc.stdout.split()[0])
        except (ValueError, IndexError):
            pass
        return {"running": True, "pid": pid, "port": port}

    return {"running": False, "pid": None, "port": port}


def find_free_display(start: int = 1) -> int:
    """Return the lowest display number >= start with no X11 lock or socket."""
    for n in range(start, 20):
        lock = Path(f"/tmp/.X{n}-lock")
        sock = Path(f"/tmp/.X11-unix/X{n}")
        if not lock.exists() and not sock.exists():
            return n
    raise RuntimeError("No free X11 display found in the range :1–:19.")


def _clean_stale_vnc_locks(display: int, log_cb=None) -> None:
    """Remove stale X11 lock/socket files that prevent VNC from starting."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    stale = [
        Path(f"/tmp/.X{display}-lock"),
        Path(f"/tmp/.X11-unix/X{display}"),
    ]
    for f in stale:
        if f.exists():
            try:
                f.unlink()
                log(f"Removed stale lock: {f}", "warn")
            except OSError as exc:
                log(f"Could not remove {f}: {exc}", "warn")


def start_vnc(display: int, log_cb=None) -> int:
    """Start VNC via systemd user service if available, else directly.

    Returns the display number actually used — may differ from the requested
    one if that display was already occupied by a non-VNC X server.
    """
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    # If VNC is already genuinely running on this display, nothing to do.
    if get_vnc_status(display)["running"]:
        log(f"VNC is already running on :{display} (port {5900 + display}).", "success")
        return display

    lock = Path(f"/tmp/.X{display}-lock")
    sock = Path(f"/tmp/.X11-unix/X{display}")

    if lock.exists() or sock.exists():
        # Try removing stale files (safe only if no live process owns them).
        _clean_stale_vnc_locks(display, log_cb)

        # If files are still present after cleanup the display is owned by a
        # live non-VNC X server (e.g. the local desktop). Find a free one.
        if lock.exists() or sock.exists():
            old = display
            display = find_free_display(display + 1)
            log(
                f"Display :{old} is in use by another X server — "
                f"using :{display} (port {5900 + display}) instead.",
                "warn",
            )

    service = f"vncserver@{display}"
    check = subprocess.run(
        ["systemctl", "--user", "is-enabled", service],
        capture_output=True, text=True,
    )
    if check.returncode == 0:
        log(f"Starting {service} via systemd…", "info")
        run_command(["systemctl", "--user", "start", service], log_cb)
    else:
        log(f"Starting vncserver :{display} (port {5900 + display})…", "info")
        run_command(["vncserver", "-localhost", "yes", f":{display}"], log_cb)

    return display


def stop_vnc(display: int, log_cb=None) -> None:
    """Stop VNC on the given display."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    service = f"vncserver@{display}"
    check = subprocess.run(
        ["systemctl", "--user", "is-active", service],
        capture_output=True, text=True,
    )
    if check.returncode == 0:
        log(f"Stopping {service} via systemd…", "info")
        run_command(["systemctl", "--user", "stop", service], log_cb)
    else:
        log(f"Killing vncserver :{display}…", "info")
        run_command(["vncserver", "-kill", f":{display}"], log_cb)


def enable_vnc_on_boot(display: int, log_cb=None) -> None:
    """Enable the systemd user VNC service so it survives reboot."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)

    service = f"vncserver@{display}"
    check = subprocess.run(
        ["systemctl", "--user", "is-enabled", service],
        capture_output=True, text=True,
    )
    if check.returncode != 0:
        log(f"systemd user service '{service}' not found.", "warn")
        log("Run server setup first — it installs the service unit.", "warn")
        return
    run_command(["systemctl", "--user", "enable", service], log_cb)
    log(f"{service} will start automatically on login.", "success")


# ── Uninstall / cleanup helpers ───────────────────────────────────────────────

def uninstall_package(package: str, purge: bool = False, log_cb=None) -> None:
    """Remove an APT package. Pass purge=True to also remove config files."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)
    args = ["sudo", "apt-get", "remove", "-y"]
    if purge:
        args.append("--purge")
    args.append(package)
    rc, _ = run_command(args, log_cb)
    if rc == 0:
        log(f"{package} removed.", "success")
    else:
        log(f"Failed to remove {package}.", "error")


def remove_connection_profiles(log_cb=None) -> None:
    """Delete all connection profiles created by this tool and remove the dir if empty."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)
    n = 0
    if PROFILE_DIR.exists():
        for pattern in ("*.remmina", "*.rdp", "*.vncloc", "*.vnc"):
            for f in PROFILE_DIR.glob(pattern):
                f.unlink(missing_ok=True)
                n += 1
        try:
            if not any(PROFILE_DIR.iterdir()):
                PROFILE_DIR.rmdir()
        except OSError:
            pass
    log(f"Removed {n} connection profile(s).", "success" if n else "warn")


def remove_vnc_config(log_cb=None) -> None:
    """Remove VNC password file and ~/.xsession (reverses VNC post-setup steps)."""
    def log(msg, level=""):
        if log_cb: log_cb(msg, level)
    targets = [
        Path.home() / ".vnc" / "passwd",
        Path.home() / ".xsession",
    ]
    for f in targets:
        if f.exists():
            f.unlink()
            log(f"Removed {f}", "success")
        else:
            log(f"{f} — not present.", "muted")


# ── Scrollable frame ──────────────────────────────────────────────────────────

class _ScrollableFrame(tk.Frame):
    """A tk.Frame whose content scrolls vertically via an embedded Canvas."""

    def __init__(self, parent, bg: str, **kwargs):
        super().__init__(parent, bg=bg, **kwargs)
        self._canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self._sb = ttk.Scrollbar(self, orient="vertical", command=self._canvas.yview)
        self.inner = tk.Frame(self._canvas, bg=bg)

        self.inner.bind("<Configure>", lambda e: self._canvas.configure(
            scrollregion=self._canvas.bbox("all")))
        self._win = self._canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self._canvas.configure(yscrollcommand=self._sb.set)

        self._canvas.pack(side="left", fill="both", expand=True)
        self._sb.pack(side="right", fill="y")
        self._canvas.bind("<Configure>", self._on_resize)
        self.inner.bind("<Enter>", lambda e: self._canvas.bind_all("<MouseWheel>", self._scroll))
        self.inner.bind("<Leave>", lambda e: self._canvas.unbind_all("<MouseWheel>"))

    def _on_resize(self, e):
        self._canvas.itemconfig(self._win, width=e.width)

    def _scroll(self, e):
        self._canvas.yview_scroll(-1 * (e.delta // 120), "units")


# ── Sidebar nav button ────────────────────────────────────────────────────────

class _NavBtn(tk.Frame):
    """Left-sidebar navigation button with accent-bar selection indicator."""

    def __init__(self, parent, icon: str, label: str, command, colors: dict):
        c = colors
        super().__init__(parent, bg=c["sidebar"], cursor="hand2")
        self._c = c
        self._cmd = command
        self._active = False

        self._bar = tk.Frame(self, width=3, bg=c["sidebar"])
        self._bar.pack(side="left", fill="y")

        inner = tk.Frame(self, bg=c["sidebar"])
        inner.pack(side="left", fill="both", expand=True, padx=(10, 16), pady=12)

        self._icon = tk.Label(inner, text=icon, font=("Helvetica", 13),
                              bg=c["sidebar"], fg=c["muted"], width=2)
        self._icon.pack(side="left", padx=(0, 10))

        self._lbl = tk.Label(inner, text=label, font=("Helvetica", 10),
                             bg=c["sidebar"], fg=c["muted"], anchor="w")
        self._lbl.pack(side="left", fill="x", expand=True)

        self._widgets = [self, self._bar, inner, self._icon, self._lbl]
        for w in self._widgets:
            w.bind("<Button-1>", lambda e: self._cmd())
            w.bind("<Enter>",    lambda e: self._hover(True))
            w.bind("<Leave>",    lambda e: self._hover(False))

    def set_active(self, active: bool):
        self._active = active
        c = self._c
        bg  = c["nav_sel"]  if active else c["sidebar"]
        fg  = c["fg"]       if active else c["muted"]
        bar = c["accent"]   if active else c["sidebar"]
        self._bar.configure(bg=bar)
        for w in self._widgets:
            try: w.configure(bg=bg)
            except tk.TclError: pass
        self._icon.configure(fg=fg)
        self._lbl.configure(fg=fg)

    def _hover(self, entering: bool):
        if self._active:
            return
        c = self._c
        bg = c["nav_hover"] if entering else c["sidebar"]
        fg = c["fg_sub"]    if entering else c["muted"]
        for w in self._widgets:
            try: w.configure(bg=bg)
            except tk.TclError: pass
        self._icon.configure(fg=fg)
        self._lbl.configure(fg=fg)


# ── GUI ───────────────────────────────────────────────────────────────────────

class App(tk.Tk):

    PAGES = [
        ("↓", "Install", "install"),
        ("⇌", "Connect", "connect"),
        ("◉", "Status",  "status"),
        ("⚙", "Manage",  "manage"),
        ("⬡", "Server",  "server"),
    ]

    def __init__(self):
        super().__init__()
        self.title("Remote Desktop Setup")
        self.minsize(1000, 680)
        self._setup_colors()
        self._setup_ttk_styles()
        self.configure(bg=self.colors["bg"])
        self._pages = {}
        self._nav_btns = {}
        self._current_page = None
        self._build_ui()
        self._show_page("install")
        self._refresh_status()

    # ── Colors + styles ───────────────────────────────────────────────────────

    def _setup_colors(self):
        self.colors = {
            "bg":        "#0d1117",
            "sidebar":   "#010409",
            "nav_sel":   "#161b22",
            "nav_hover": "#0d1117",
            "card":      "#161b22",
            "border":    "#30363d",
            "header":    "#010409",
            "panel":     "#161b22",
            "fg":        "#e6edf3",
            "fg_sub":    "#c9d1d9",
            "muted":     "#8b949e",
            "accent":    "#58a6ff",
            "success":   "#3fb950",
            "warn":      "#d29922",
            "error":     "#f85149",
            "btn":       "#21262d",
            "btn_hover": "#30363d",
            "btn_acc":   "#238636",
            "btn_acc_h": "#2ea043",
            "input_bg":  "#0d1117",
        }

    def _setup_ttk_styles(self):
        c = self.colors
        s = ttk.Style(self)
        s.theme_use("clam")
        c = self.colors  # re-bind after setup_colors call
        # suppress the old assignment below by shadowing it with a no-op
        s.configure("TFrame",      background=c["bg"])
        s.configure("TLabel",      background=c["bg"],     foreground=c["fg"])
        s.configure("TButton",     background=c["panel"],  foreground=c["fg"],  padding=6, relief="flat")
        s.map("TButton",           background=[("active",  "#45475a")])
        s.configure("Accent.TButton", background=c["accent"], foreground="#1e1e2e", padding=6, relief="flat")
        s.map("Accent.TButton",    background=[("active",  "#74c7ec")])
        s.configure("TEntry",      fieldbackground=c["panel"], foreground=c["fg"], insertcolor=c["fg"])
        s.configure("TCombobox",   fieldbackground=c["panel"], foreground=c["fg"])
        s.configure("TNotebook",   background=c["header"], borderwidth=0)
        s.configure("TNotebook.Tab", background=c["panel"], foreground=c["fg"], padding=[14, 6])
        s.map("TNotebook.Tab",
              background=[("selected", c["accent"])],
              foreground=[("selected", "#1e1e2e")])
        s.configure("TLabelframe",       background=c["bg"],     bordercolor="#45475a")
        s.configure("TLabelframe.Label", background=c["bg"],     foreground=c["accent"])
        s.configure("Header.TLabel",     background=c["header"], foreground=c["fg"], padding=4)
        s.configure("Treeview",
                    background=c["panel"], foreground=c["fg"],
                    fieldbackground=c["panel"], rowheight=24)
        s.configure("Treeview.Heading",
                    background=c["header"], foreground=c["accent"],
                    relief="flat")
        s.map("Treeview", background=[("selected", c["accent"])],
              foreground=[("selected", "#1e1e2e")])

    # ── Page management ───────────────────────────────────────────────────────

    def _show_page(self, name: str):
        """Show the named page and hide all others. Update nav button states."""
        for page_name, frame in self._pages.items():
            frame.pack_forget()
        if name in self._pages:
            self._pages[name].pack(fill="both", expand=True, side="left")
        for btn_name, btn in self._nav_btns.items():
            btn.set_active(btn_name == name)
        self._current_page = name

    # ── Top-level layout ──────────────────────────────────────────────────────

    def _build_ui(self):
        c = self.colors

        # ── Header bar ──
        hdr = tk.Frame(self, bg=c["header"], pady=8)
        hdr.pack(fill="x")
        tk.Label(hdr, text=f"  {APP_NAME}", font=("Helvetica", 13, "bold"),
                 bg=c["header"], fg=c["accent"]).pack(side="left")
        self.ts_label = ttk.Label(hdr, text="Tailscale: checking…", style="Header.TLabel")
        self.ts_label.pack(side="right", padx=6)
        ttk.Label(hdr, text=f"Platform: {PLATFORM.upper()}", style="Header.TLabel").pack(
            side="right", padx=6)

        # ── Body: Sidebar + Content ──
        body = tk.Frame(self, bg=c["bg"])
        body.pack(fill="both", expand=True, padx=10, pady=8)

        # ── Sidebar navigation ──
        sidebar = tk.Frame(body, bg=c["sidebar"], width=180)
        sidebar.pack(side="left", fill="y", padx=(0, 8))
        sidebar.pack_propagate(False)

        for icon, label, page_name in self.PAGES:
            btn = _NavBtn(
                sidebar, icon=icon, label=label,
                command=lambda pn=page_name: self._show_page(pn),
                colors=c
            )
            btn.pack(fill="x")
            self._nav_btns[page_name] = btn

        # ── Content area ──
        content = tk.Frame(body, bg=c["bg"])
        content.pack(side="left", fill="both", expand=True)

        # ── Create pages (as ScrollableFrames) ──
        for icon, label, page_name in self.PAGES:
            page = _ScrollableFrame(content, bg=c["bg"])
            self._pages[page_name] = page
            # Don't pack yet — _show_page will handle visibility

        # ── Build tab content into the pages ──
        self._build_install_tab(self._pages["install"].inner)
        self._build_connect_tab(self._pages["connect"].inner)
        self._build_status_tab(self._pages["status"].inner)
        self._build_manage_tab(self._pages["manage"].inner)
        self._build_server_tab(self._pages["server"].inner)

        # ── Output console ──
        cf = ttk.LabelFrame(self, text="Output", padding=4)
        cf.pack(fill="x", padx=10, pady=(0, 10))

        self.console = scrolledtext.ScrolledText(
            cf, height=9, bg="#11111b", fg=c["fg"],
            font=("Courier", 10), state="disabled", wrap="word",
            insertbackground=c["fg"],
        )
        self.console.pack(fill="x")
        self.console.tag_config("info",    foreground=c["accent"])
        self.console.tag_config("success", foreground=c["success"])
        self.console.tag_config("warn",    foreground=c["warn"])
        self.console.tag_config("error",   foreground=c["error"])
        self.console.tag_config("muted",   foreground=c["muted"])

        btn_row = tk.Frame(cf, bg=c["bg"])
        btn_row.pack(fill="x", pady=(4, 0))
        ttk.Button(btn_row, text="Clear output", command=self._clear_console).pack(side="right")

    # ── Tab: Install ──────────────────────────────────────────────────────────

    def _build_install_tab(self, tab):
        ttk.Label(tab, text="Install Prerequisites", font=("Helvetica", 12, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 10))

        platform_notes = {
            "linux": (
                "Installs Remmina (VNC/RDP client) and Tailscale via APT.\n"
                "Requires sudo access."
            ),
            "wsl": (
                "Installs Remmina and Tailscale inside WSL via APT.\n"
                "Note: GUI apps require a Windows X server (e.g. VcXsrv, WSLg)."
            ),
            "macos": (
                "Tailscale: App Store or  brew install tailscale\n"
                "VNC: macOS Screen Sharing (built-in)\n"
                "RDP: Microsoft Remote Desktop (App Store)"
            ),
            "windows": (
                "Tailscale: download installer from tailscale.com or  winget install Tailscale.Tailscale\n"
                "RDP: built-in mstsc\n"
                "VNC: RealVNC Viewer, TigerVNC, or UltraVNC"
            ),
        }
        note = platform_notes.get(PLATFORM, "OS not recognised — please install manually.")
        ttk.Label(tab, text=note, wraplength=560,
                  foreground=self.colors["warn"]).grid(
            row=1, column=0, columnspan=2, sticky="w", pady=(0, 18))

        if PLATFORM in ("linux", "wsl"):
            ttk.Button(tab, text="Install Remmina + Tailscale (APT)",
                       style="Accent.TButton",
                       command=self._run_install_linux).grid(
                row=2, column=0, sticky="w", pady=4)

        if PLATFORM == "macos":
            ttk.Button(tab, text="Check for Homebrew / brew install tailscale",
                       command=lambda: self._run_brew_install("tailscale")).grid(
                row=2, column=0, sticky="w", pady=4)

        if PLATFORM == "windows":
            ttk.Button(tab, text="Install Tailscale via winget",
                       command=self._run_winget_tailscale).grid(
                row=2, column=0, sticky="w", pady=4)

        # Links
        ttk.Separator(tab, orient="horizontal").grid(
            row=10, column=0, columnspan=2, sticky="ew", pady=16)
        ttk.Label(tab, text="Download links:", font=("Helvetica", 10, "bold")).grid(
            row=11, column=0, sticky="w")
        links = [
            ("Tailscale (all platforms)",        "https://tailscale.com/download"),
            ("Remmina (Linux)",                  "https://remmina.org/how-to-install-remmina/"),
            ("Microsoft Remote Desktop (macOS)", "https://apps.apple.com/app/microsoft-remote-desktop/id1295203466"),
            ("RealVNC Viewer (Windows/macOS)",   "https://www.realvnc.com/en/connect/download/viewer/"),
        ]
        for i, (label, url) in enumerate(links, start=12):
            lk = tk.Label(tab, text=f"  • {label}", fg=self.colors["accent"],
                          bg=self.colors["bg"], cursor="hand2", anchor="w")
            lk.grid(row=i, column=0, sticky="w")
            lk.bind("<Button-1>", lambda e, u=url: webbrowser.open(u))

    # ── Tab: Connect ──────────────────────────────────────────────────────────

    def _build_connect_tab(self, tab):
        # Import from file
        imp = ttk.LabelFrame(tab, text="Import from Credentials File", padding=12)
        imp.pack(fill="x", pady=(0, 14))

        row0 = tk.Frame(imp, bg=self.colors["bg"])
        row0.pack(fill="x")
        self.import_path_var = tk.StringVar(
            value=str(Path.home() / ".remote-access-info.txt"))
        ttk.Entry(row0, textvariable=self.import_path_var, width=52).pack(side="left", padx=(0, 6))
        ttk.Button(row0, text="Browse…", command=self._browse_import).pack(side="left")

        ttk.Label(imp,
                  text="Expected fields: HOSTNAME, TAILSCALE_IP, PROTOCOL (vnc/rdp), VNC_PORT",
                  foreground=self.colors["muted"]).pack(anchor="w", pady=(6, 0))
        ttk.Button(imp, text="Import Profile", style="Accent.TButton",
                   command=self._run_import).pack(anchor="w", pady=(8, 0))

        # Manual creation
        man = ttk.LabelFrame(tab, text="Create Profile Manually", padding=12)
        man.pack(fill="x")

        fields = [
            ("Server name:",   "name_var",     "my-server"),
            ("Tailscale IP:",  "ip_var",       "100.x.y.z"),
            ("Port:",          "port_var",     "5901"),
        ]
        for row_i, (lbl, attr, ph) in enumerate(fields):
            ttk.Label(man, text=lbl).grid(row=row_i, column=0, sticky="w",
                                          padx=(0, 10), pady=4)
            var = tk.StringVar(value=ph)
            setattr(self, attr, var)
            ttk.Entry(man, textvariable=var, width=32).grid(
                row=row_i, column=1, sticky="w", pady=4)

        ttk.Label(man, text="Protocol:").grid(row=3, column=0, sticky="w",
                                              padx=(0, 10), pady=4)
        self.protocol_var = tk.StringVar(value="VNC")
        ttk.Combobox(man, textvariable=self.protocol_var,
                     values=["VNC", "RDP"], width=10,
                     state="readonly").grid(row=3, column=1, sticky="w", pady=4)

        ttk.Button(man, text="Create Profile", style="Accent.TButton",
                   command=self._run_create).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(14, 0))

    # ── Tab: Status ───────────────────────────────────────────────────────────

    def _build_status_tab(self, tab):
        top = tk.Frame(tab, bg=self.colors["bg"])
        top.pack(fill="x", pady=(0, 10))
        ttk.Button(top, text="Refresh Peers",
                   command=self._refresh_peers).pack(side="left", padx=(0, 8))
        ttk.Label(top, text="Double-click a peer to fill the test IP below.",
                  foreground=self.colors["muted"]).pack(side="left")

        cols = ("Hostname", "Status", "IP")
        frame = tk.Frame(tab, bg=self.colors["bg"])
        frame.pack(fill="both", expand=True)

        self.peers_tree = ttk.Treeview(frame, columns=cols, show="headings", height=9)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.peers_tree.yview)
        self.peers_tree.configure(yscroll=sb.set)
        self.peers_tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        for col, w in zip(cols, (240, 90, 160)):
            self.peers_tree.heading(col, text=col)
            self.peers_tree.column(col, width=w, anchor="w")

        self.peers_tree.tag_configure("online",  foreground=self.colors["success"])
        self.peers_tree.tag_configure("offline", foreground=self.colors["error"])
        self.peers_tree.bind("<Double-1>", self._peer_selected)

        # Test connectivity
        tf = ttk.LabelFrame(tab, text="Test Connectivity", padding=12)
        tf.pack(fill="x", pady=(12, 0))
        row = tk.Frame(tf, bg=self.colors["bg"])
        row.pack(fill="x")
        ttk.Label(row, text="Target IP:").pack(side="left", padx=(0, 6))
        self.test_ip_var = tk.StringVar()
        ttk.Entry(row, textvariable=self.test_ip_var, width=20).pack(side="left", padx=(0, 10))
        ttk.Label(row, text="Port:").pack(side="left", padx=(0, 4))
        self.test_port_var = tk.StringVar(value="5901")
        ttk.Entry(row, textvariable=self.test_port_var, width=8).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="Test", style="Accent.TButton",
                   command=self._run_test).pack(side="left")

    # ── Tab: Manage ───────────────────────────────────────────────────────────

    def _build_manage_tab(self, tab):
        ttk.Label(tab, text="Profile directory:", font=("Helvetica", 10, "bold")).pack(anchor="w")
        ttk.Label(tab, text=str(PROFILE_DIR),
                  foreground=self.colors["accent"]).pack(anchor="w", pady=(2, 12))

        actions = [
            ("Open Profile Directory",          self._open_profile_dir),
            ("Clean Up Backup / Temp Files",    self._run_cleanup),
            ("Open Log File",                   self._open_log),
        ]
        for label, cmd in actions:
            ttk.Button(tab, text=label, command=cmd).pack(anchor="w", pady=3)

        ts_frame = ttk.LabelFrame(tab, text="Tailscale Control", padding=12)
        ts_frame.pack(fill="x", pady=(20, 0))
        row = tk.Frame(ts_frame, bg=self.colors["bg"])
        row.pack(fill="x")
        ttk.Button(row, text="tailscale up", style="Accent.TButton",
                   command=lambda: self._run_tailscale("up")).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="tailscale down",
                   command=lambda: self._run_tailscale("down")).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="tailscale status",
                   command=lambda: self._run_tailscale("status")).pack(side="left")

    # ── Tab: Server Setup ─────────────────────────────────────────────────────

    def _build_server_tab(self, tab):
        ttk.Label(tab, text="Server Setup", font=("Helvetica", 12, "bold")).pack(anchor="w")
        ttk.Label(
            tab,
            text=(
                "Configures this Linux machine as a remote access server.\n"
                "Installs Tailscale, TigerVNC / GNOME RDP, hardens SSH, and configures UFW.\n"
                "Requires sudo — you will be prompted in the terminal that launched this GUI."
            ),
            wraplength=580,
            foreground=self.colors["muted"],
        ).pack(anchor="w", pady=(4, 16))

        if PLATFORM not in ("linux", "wsl"):
            ttk.Label(
                tab,
                text=f"Server setup is Linux-only (current platform: {PLATFORM}).",
                foreground=self.colors["error"],
            ).pack(anchor="w")
            return

        # Script presence check
        server_script = SCRIPT_DIR / "server-setup.sh"
        if not server_script.is_file():
            ttk.Label(
                tab,
                text=f"server-setup.sh not found in {SCRIPT_DIR}",
                foreground=self.colors["error"],
            ).pack(anchor="w")
            return

        # ── Protocol ──
        proto_frame = ttk.LabelFrame(tab, text="Remote Desktop Protocol", padding=12)
        proto_frame.pack(fill="x", pady=(0, 12))
        self.srv_protocol_var = tk.StringVar(value="vnc")
        for val, label in (("vnc", "VNC  (TigerVNC + Xfce4 — recommended)"),
                           ("rdp", "RDP  (GNOME Remote Desktop)")):
            ttk.Radiobutton(
                proto_frame, text=label,
                variable=self.srv_protocol_var, value=val,
            ).pack(anchor="w", pady=2)

        # ── Auth key ──
        key_frame = ttk.LabelFrame(tab, text="Tailscale Auth Key  (optional)", padding=12)
        key_frame.pack(fill="x", pady=(0, 12))

        ttk.Label(
            key_frame,
            text="Leave blank to authenticate interactively via URL in the terminal.",
            foreground=self.colors["muted"],
        ).pack(anchor="w", pady=(0, 6))

        key_row = tk.Frame(key_frame, bg=self.colors["bg"])
        key_row.pack(fill="x")
        self.srv_auth_key_var = tk.StringVar()
        self._srv_key_entry = ttk.Entry(
            key_row, textvariable=self.srv_auth_key_var,
            width=52, show="•",
        )
        self._srv_key_entry.pack(side="left", padx=(0, 6))
        self._srv_show_key = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            key_row, text="Show",
            variable=self._srv_show_key,
            command=self._toggle_key_visibility,
        ).pack(side="left")

        ttk.Label(
            key_frame,
            text=(
                "Generate auth keys at:  tailscale.com/admin/settings/keys\n"
                "The key is passed to sudo via environment variable (not process arguments)."
            ),
            foreground=self.colors["muted"],
        ).pack(anchor="w", pady=(6, 0))

        # ── Run button ──
        sep = ttk.Separator(tab, orient="horizontal")
        sep.pack(fill="x", pady=12)

        warn_label = ttk.Label(
            tab,
            text=(
                "This will modify system configuration (APT packages, firewall, SSH).\n"
                "A sudo password prompt will appear in the terminal."
            ),
            foreground=self.colors["warn"],
        )
        warn_label.pack(anchor="w", pady=(0, 10))

        ttk.Button(
            tab,
            text="Run Server Setup  (sudo)",
            style="Accent.TButton",
            command=self._run_server_setup,
        ).pack(anchor="w")

        # ── VNC Configuration (post-setup) ──
        ttk.Separator(tab, orient="horizontal").pack(fill="x", pady=16)
        self._build_vnc_section(tab)

    def _build_vnc_section(self, parent):
        vnc = ttk.LabelFrame(parent, text="VNC Configuration", padding=12)
        vnc.pack(fill="x")

        # Status row
        status_row = tk.Frame(vnc, bg=self.colors["bg"])
        status_row.pack(fill="x", pady=(0, 12))
        ttk.Label(status_row, text="Status:").pack(side="left", padx=(0, 6))
        self.vnc_status_label = ttk.Label(
            status_row, text="Unknown", foreground=self.colors["muted"]
        )
        self.vnc_status_label.pack(side="left")
        ttk.Button(
            status_row, text="Refresh",
            command=self._refresh_vnc_status,
        ).pack(side="left", padx=(12, 0))

        ttk.Separator(vnc, orient="horizontal").pack(fill="x", pady=(0, 10))

        # ── Password ──
        pwd_frame = ttk.LabelFrame(vnc, text="VNC Password", padding=10)
        pwd_frame.pack(fill="x", pady=(0, 10))

        for row_i, (lbl, attr) in enumerate(
            [("New password:", "_vnc_pwd_var"), ("Confirm:", "_vnc_confirm_var")]
        ):
            ttk.Label(pwd_frame, text=lbl).grid(
                row=row_i, column=0, sticky="w", padx=(0, 8), pady=3
            )
            var = tk.StringVar()
            setattr(self, attr, var)
            ttk.Entry(pwd_frame, textvariable=var, show="•", width=28).grid(
                row=row_i, column=1, sticky="w", pady=3
            )

        ttk.Label(
            pwd_frame,
            text="6–8 characters. VNC truncates anything longer.",
            foreground=self.colors["muted"],
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ttk.Button(
            pwd_frame, text="Set VNC Password", style="Accent.TButton",
            command=self._run_set_vnc_password,
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))

        # ── Desktop session ──
        sess_frame = ttk.LabelFrame(vnc, text="Desktop Session", padding=10)
        sess_frame.pack(fill="x", pady=(0, 10))

        ttk.Label(sess_frame, text="Session:").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        self._vnc_session_var = tk.StringVar(value="xfce4-session")
        ttk.Combobox(
            sess_frame,
            textvariable=self._vnc_session_var,
            values=["xfce4-session", "gnome-session", "startlxde",
                    "mate-session", "startxfce4"],
            width=20, state="readonly",
        ).grid(row=0, column=1, sticky="w")

        ttk.Button(
            sess_frame, text="Write ~/.xsession",
            command=self._run_write_xsession,
        ).grid(row=0, column=2, padx=(10, 0))

        ttk.Label(
            sess_frame,
            text="Sets which desktop VNC launches. Xfce4 is installed by server setup.",
            foreground=self.colors["muted"],
        ).grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # ── Start / Stop / Boot ──
        ctrl_frame = ttk.LabelFrame(vnc, text="VNC Server Control", padding=10)
        ctrl_frame.pack(fill="x")

        disp_row = tk.Frame(ctrl_frame, bg=self.colors["bg"])
        disp_row.pack(fill="x", pady=(0, 8))
        ttk.Label(disp_row, text="Display:").pack(side="left", padx=(0, 6))
        self._vnc_display_var = tk.StringVar(value="1")
        ttk.Spinbox(
            disp_row, from_=1, to=9,
            textvariable=self._vnc_display_var, width=4,
        ).pack(side="left")
        ttk.Label(
            disp_row, text="→ port 5901",
            foreground=self.colors["muted"],
        ).pack(side="left", padx=(8, 0))

        btn_row = tk.Frame(ctrl_frame, bg=self.colors["bg"])
        btn_row.pack(fill="x")
        ttk.Button(
            btn_row, text="Start VNC", style="Accent.TButton",
            command=self._run_start_vnc,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row, text="Stop VNC",
            command=self._run_stop_vnc,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            btn_row, text="Enable on Boot",
            command=self._run_enable_vnc_boot,
        ).pack(side="left")

        # Populate status immediately
        self._refresh_vnc_status()

    # ── Actions ───────────────────────────────────────────────────────────────

    def _bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _run_install_linux(self):
        self._bg(lambda: (
            self._log("Starting installation…", "info"),
            install_linux(self._log),
            self._refresh_status(),
        ))

    def _run_brew_install(self, pkg):
        def task():
            self._log(f"brew install {pkg}", "info")
            rc, _ = run_command(["brew", "install", pkg], lambda l: self._log(l))
            if rc == 0:
                self._log(f"{pkg} installed.", "success")
            else:
                self._log("brew install failed. Check Homebrew is installed.", "error")
            self._refresh_status()
        self._bg(task)

    def _run_winget_tailscale(self):
        def task():
            self._log("winget install Tailscale.Tailscale", "info")
            rc, _ = run_command(
                ["winget", "install", "--id", "Tailscale.Tailscale", "-e"],
                lambda l: self._log(l),
            )
            if rc == 0:
                self._log("Tailscale installed.", "success")
            else:
                self._log("winget install failed.", "error")
            self._refresh_status()
        self._bg(task)

    def _browse_import(self):
        path = filedialog.askopenfilename(
            title="Select credentials file",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            self.import_path_var.set(path)

    def _run_import(self):
        src = self.import_path_var.get().strip()
        if not src:
            messagebox.showerror("Error", "No file path specified.")
            return

        def task():
            self._log(f"Importing from: {src}", "info")
            try:
                profile_path = import_credentials(src, self._log)
                self._log(f"Profile created: {profile_path}", "success")
            except Exception as exc:
                self._log(f"Import failed: {exc}", "error")
        self._bg(task)

    def _run_create(self):
        name     = self.name_var.get().strip()
        ip       = self.ip_var.get().strip()
        port     = self.port_var.get().strip()
        protocol = self.protocol_var.get().strip()

        errors = []
        if not validate_server_name(name):
            errors.append("Server name: letters, numbers, dots, dashes, underscores only.")
        if not validate_ip(ip):
            errors.append("Invalid IP address.")
        if not validate_port(port):
            errors.append("Port must be 1–65535.")
        if protocol.upper() not in ("VNC", "RDP"):
            errors.append("Protocol must be VNC or RDP.")

        if errors:
            messagebox.showerror("Validation Error", "\n".join(errors))
            return

        def task():
            self._log(f"Creating profile '{name}'…", "info")
            try:
                create_connection_profile(name, ip, port, protocol, self._log)
            except Exception as exc:
                self._log(f"Failed: {exc}", "error")
        self._bg(task)

    def _run_test(self):
        ip   = self.test_ip_var.get().strip()
        port = self.test_port_var.get().strip()
        if not validate_ip(ip):
            messagebox.showerror("Error", "Invalid IP address.")
            return
        if not validate_port(port):
            messagebox.showerror("Error", "Invalid port number.")
            return
        self._bg(lambda: test_connectivity(ip, port, self._log))

    def _run_cleanup(self):
        def task():
            self._log("Cleaning up…", "info")
            n = 0
            for pattern in ("*.bak", "*.tmp"):
                for f in PROFILE_DIR.glob(pattern):
                    f.unlink(missing_ok=True)
                    n += 1
            self._log(f"Removed {n} file(s).", "success")
        self._bg(task)

    def _run_tailscale(self, subcmd: str):
        if not shutil.which("tailscale"):
            self._log("tailscale not found in PATH.", "error")
            return

        def task():
            self._log(f"tailscale {subcmd}", "info")
            rc, _ = run_command(["tailscale", subcmd], lambda l: self._log(l))
            level = "success" if rc == 0 else "warn"
            self._log(f"tailscale {subcmd} exited {rc}.", level)
            self._refresh_status()
        self._bg(task)

    def _refresh_peers(self):
        def task():
            self._log("Fetching Tailscale peers…", "info")
            status = get_tailscale_status()
            self.after(0, self._update_peers_table, status["peers"])
            if not status["installed"]:
                self._log("Tailscale not installed.", "warn")
            elif not status["running"]:
                self._log("Tailscale not connected — run 'tailscale up'.", "warn")
            else:
                self._log(f"{len(status['peers'])} peer(s) found.", "success")
        self._bg(task)

    def _update_peers_table(self, peers: list):
        for row in self.peers_tree.get_children():
            self.peers_tree.delete(row)
        for peer in peers:
            tag = "online" if peer["online"] else "offline"
            self.peers_tree.insert(
                "", "end",
                values=(peer["hostname"], "Online" if peer["online"] else "Offline", peer["ip"]),
                tags=(tag,),
            )

    def _peer_selected(self, _event):
        sel = self.peers_tree.selection()
        if sel:
            values = self.peers_tree.item(sel[0], "values")
            if values and values[2]:
                self.test_ip_var.set(values[2])
                self._show_page("status")  # jump to Status tab

    def _refresh_status(self):
        def task():
            status = get_tailscale_status()
            if not status["installed"]:
                text, color = "Tailscale: not installed", self.colors["error"]
            elif not status["running"]:
                text, color = "Tailscale: disconnected", self.colors["warn"]
            else:
                ip_str = f" ({status['ip']})" if status["ip"] else ""
                text, color = f"Tailscale: connected{ip_str}", self.colors["success"]
            self.after(0, lambda: self.ts_label.configure(text=text, foreground=color))
        self._bg(task)

    # ── Console ───────────────────────────────────────────────────────────────

    def _log(self, msg: str, level: str = ""):
        prefix = {
            "info":    "[INFO]  ",
            "success": "[DONE]  ",
            "warn":    "[WARN]  ",
            "error":   "[ERROR] ",
        }.get(level, "        ")
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"{ts}  {prefix}{msg}\n"
        tag  = level if level in ("info", "success", "warn", "error") else "muted"

        def _write():
            self.console.configure(state="normal")
            self.console.insert("end", line, tag)
            self.console.see("end")
            self.console.configure(state="disabled")
            try:
                LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
                with open(LOG_FILE, "a") as fh:
                    fh.write(line)
            except OSError:
                pass

        self.after(0, _write)

    def _clear_console(self):
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    # ── Misc ──────────────────────────────────────────────────────────────────

    def _open_profile_dir(self):
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        if PLATFORM == "windows":
            os.startfile(str(PROFILE_DIR))
        elif PLATFORM == "macos":
            subprocess.run(["open", str(PROFILE_DIR)])
        else:
            subprocess.run(["xdg-open", str(PROFILE_DIR)])

    def _refresh_vnc_status(self):
        if PLATFORM not in ("linux", "wsl"):
            return
        def task():
            try:
                display = int(self._vnc_display_var.get())
            except (AttributeError, ValueError):
                return
            s = get_vnc_status(display)
            if s["running"]:
                text  = f"Running on :{display}  (port {s['port']})"
                color = self.colors["success"]
            else:
                text  = f"Stopped  (display :{display})"
                color = self.colors["error"]
            self.after(0, lambda: self.vnc_status_label.configure(
                text=text, foreground=color))
        self._bg(task)

    def _run_set_vnc_password(self):
        pwd     = self._vnc_pwd_var.get()
        confirm = self._vnc_confirm_var.get()
        if not pwd:
            messagebox.showerror("Error", "Password cannot be empty.")
            return
        if pwd != confirm:
            messagebox.showerror("Error", "Passwords do not match.")
            return
        if len(pwd) < 6:
            messagebox.showerror("Error", "VNC password must be at least 6 characters.")
            return

        def task():
            self._log("Setting VNC password…", "info")
            try:
                set_vnc_password(pwd, self._log)
                # Clear fields after success
                self.after(0, lambda: self._vnc_pwd_var.set(""))
                self.after(0, lambda: self._vnc_confirm_var.set(""))
            except Exception as exc:
                self._log(str(exc), "error")
        self._bg(task)

    def _run_write_xsession(self):
        session = self._vnc_session_var.get()
        def task():
            self._log(f"Writing ~/.xsession ({session})…", "info")
            try:
                write_xsession(session, self._log)
            except Exception as exc:
                self._log(str(exc), "error")
        self._bg(task)

    def _run_start_vnc(self):
        try:
            display = int(self._vnc_display_var.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid display number.")
            return

        def task():
            actual = start_vnc(display, self._log)
            if actual != display:
                # Update the spinbox so Stop/Enable act on the right display
                self.after(0, lambda: self._vnc_display_var.set(str(actual)))
            self._refresh_vnc_status()
        self._bg(task)

    def _run_stop_vnc(self):
        try:
            display = int(self._vnc_display_var.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid display number.")
            return

        def task():
            stop_vnc(display, self._log)
            self._refresh_vnc_status()
        self._bg(task)

    def _run_enable_vnc_boot(self):
        try:
            display = int(self._vnc_display_var.get())
        except ValueError:
            messagebox.showerror("Error", "Invalid display number.")
            return

        def task():
            enable_vnc_on_boot(display, self._log)
        self._bg(task)

    def _toggle_key_visibility(self):
        self._srv_key_entry.configure(
            show="" if self._srv_show_key.get() else "•"
        )

    def _run_server_setup(self):
        protocol = self.srv_protocol_var.get()
        auth_key = self.srv_auth_key_var.get().strip()

        if not messagebox.askyesno(
            "Confirm Server Setup",
            f"This will run server-setup.sh with sudo.\n\n"
            f"Protocol: {protocol.upper()}\n"
            f"Auth key: {'(provided)' if auth_key else '(interactive — URL will appear in terminal)'}\n\n"
            "System packages, SSH config, and the firewall will be modified.\n\n"
            "Continue?",
        ):
            return

        def task():
            self._log("Starting server setup…", "info")
            try:
                run_server_setup(protocol, auth_key, self._log)
                self._refresh_status()
            except Exception as exc:
                self._log(str(exc), "error")

        self._bg(task)

    def _open_log(self):
        if not LOG_FILE.exists():
            messagebox.showinfo("Log", "No log file yet.")
            return
        if PLATFORM == "windows":
            os.startfile(str(LOG_FILE))
        elif PLATFORM == "macos":
            subprocess.run(["open", str(LOG_FILE)])
        else:
            subprocess.run(["xdg-open", str(LOG_FILE)])


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = App()
    app.mainloop()
