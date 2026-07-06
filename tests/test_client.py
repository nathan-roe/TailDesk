#!/usr/bin/env python3
"""
Integration tests for client-setup-gui.py

Tests are fully reversible: they create temporary directories and files
that are automatically cleaned up.

Run with:  cd /path/to/remote-desktop && python -m unittest discover tests/ -v
          or:  cd /path/to/remote-desktop && python tests/test_client.py
"""

import json
import subprocess
import sys
import tempfile
import unittest
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
from unittest.mock import MagicMock, patch

# Load the GUI module directly from file (avoids import path issues)
_gui_path = Path(__file__).parent.parent / "client-setup-gui.py"
_spec = spec_from_file_location("client_setup_gui", _gui_path)
_gui_module = module_from_spec(_spec)
sys.modules["client_setup_gui"] = _gui_module
_spec.loader.exec_module(_gui_module)

# Now import from the loaded module
PLATFORM = _gui_module.PLATFORM
validate_server_name = _gui_module.validate_server_name
validate_ip = _gui_module.validate_ip
validate_port = _gui_module.validate_port
detect_platform = _gui_module.detect_platform
create_connection_profile = _gui_module.create_connection_profile
import_credentials = _gui_module.import_credentials
remove_connection_profiles = _gui_module.remove_connection_profiles
remove_vnc_config = _gui_module.remove_vnc_config
get_tailscale_status = _gui_module.get_tailscale_status


# ── Unit Tests: Validation Functions ──────────────────────────────────────────

class TestValidateServerName(unittest.TestCase):
    """Test server name validation."""

    def test_valid_names(self):
        """Valid server names should pass."""
        self.assertTrue(validate_server_name("my-server"))
        self.assertTrue(validate_server_name("server123"))
        self.assertTrue(validate_server_name("srv.example"))
        self.assertTrue(validate_server_name("a"))
        self.assertTrue(validate_server_name("192_168_1_1"))

    def test_invalid_names(self):
        """Invalid server names should fail."""
        self.assertFalse(validate_server_name(""))
        self.assertFalse(validate_server_name("my server"))  # space
        self.assertFalse(validate_server_name("server/host"))  # slash
        self.assertFalse(validate_server_name("server@host"))  # @
        self.assertFalse(validate_server_name("server:5901"))  # colon


class TestValidateIP(unittest.TestCase):
    """Test IP address validation."""

    def test_valid_ips(self):
        """Valid IPs should pass."""
        self.assertTrue(validate_ip("192.168.1.1"))
        self.assertTrue(validate_ip("0.0.0.0"))
        self.assertTrue(validate_ip("255.255.255.255"))
        self.assertTrue(validate_ip("100.100.100.1"))  # Tailscale IP format

    def test_invalid_ips(self):
        """Invalid IPs should fail."""
        self.assertFalse(validate_ip(""))
        self.assertFalse(validate_ip("192.168.1"))
        self.assertFalse(validate_ip("192.168.1.256"))  # octet > 255
        self.assertFalse(validate_ip("192.168.1.1.1"))  # too many octets
        self.assertFalse(validate_ip("192.168.1.a"))
        self.assertFalse(validate_ip("not.an.ip.addr"))


class TestValidatePort(unittest.TestCase):
    """Test port number validation."""

    def test_valid_ports(self):
        """Valid ports should pass."""
        self.assertTrue(validate_port("1"))
        self.assertTrue(validate_port("5901"))
        self.assertTrue(validate_port("65535"))

    def test_invalid_ports(self):
        """Invalid ports should fail."""
        self.assertFalse(validate_port("0"))
        self.assertFalse(validate_port("65536"))
        self.assertFalse(validate_port("-1"))
        self.assertFalse(validate_port(""))
        self.assertFalse(validate_port("abc"))


class TestDetectPlatform(unittest.TestCase):
    """Test platform detection."""

    def test_current_platform_recognized(self):
        """Current platform should be recognized."""
        platform = detect_platform()
        self.assertIn(platform, ("linux", "macos", "windows", "wsl", "unknown"))


# ── Integration Tests: Profile Creation ────────────────────────────────────────

class TestCreateConnectionProfile(unittest.TestCase):
    """Test profile creation with temporary directories."""

    def setUp(self):
        """Set up test fixtures."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.profile_dir = Path(self.temp_dir.name)

        # Patch PROFILE_DIR for all tests
        self.patcher = patch("client_setup_gui.PROFILE_DIR", self.profile_dir)
        self.patcher.start()

    def tearDown(self):
        """Clean up test fixtures."""
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_create_remmina_profile_linux(self):
        """Create a Remmina profile (Linux)."""
        if PLATFORM not in ("linux", "wsl"):
            self.skipTest("Remmina is Linux/WSL only")

        with patch("client_setup_gui.PLATFORM", "linux"):
            path = create_connection_profile(
                "test-server", "192.168.1.100", "5901", "vnc"
            )

        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".remmina")
        content = path.read_text()
        self.assertIn("protocol=VNC", content)
        self.assertIn("server=192.168.1.100:5901", content)

    def test_create_rdp_profile(self):
        """Create an RDP profile."""
        with patch("client_setup_gui.PLATFORM", "windows"):
            path = create_connection_profile(
                "test-server", "192.168.1.100", "3389", "rdp"
            )

        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".rdp")
        self.assertIn("192.168.1.100:3389", path.read_text())

    def test_invalid_server_name(self):
        """Invalid server name should raise ValueError."""
        with self.assertRaises(ValueError):
            create_connection_profile(
                "invalid server", "192.168.1.1", "5901", "vnc"
            )

    def test_invalid_ip(self):
        """Invalid IP should raise ValueError."""
        with self.assertRaises(ValueError):
            create_connection_profile(
                "my-server", "256.256.256.256", "5901", "vnc"
            )

    def test_invalid_port(self):
        """Invalid port should raise ValueError."""
        with self.assertRaises(ValueError):
            create_connection_profile(
                "my-server", "192.168.1.1", "99999", "vnc"
            )

    def test_invalid_protocol(self):
        """Invalid protocol should raise ValueError."""
        with self.assertRaises(ValueError):
            create_connection_profile(
                "my-server", "192.168.1.1", "5901", "ssh"
            )


# ── Integration Tests: Import Credentials ──────────────────────────────────────

class TestImportCredentials(unittest.TestCase):
    """Test credentials file import."""

    def setUp(self):
        """Set up test fixtures."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.profile_dir = Path(self.temp_dir.name) / "profiles"
        self.profile_dir.mkdir()
        self.creds_dir = Path(self.temp_dir.name) / "creds"
        self.creds_dir.mkdir()

        self.patcher = patch("client_setup_gui.PROFILE_DIR", self.profile_dir)
        self.patcher.start()

    def tearDown(self):
        """Clean up test fixtures."""
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_import_valid_credentials(self):
        """Import a valid credentials file."""
        creds_file = self.creds_dir / "creds.txt"
        creds_file.write_text(
            "HOSTNAME: test-server\n"
            "TAILSCALE_IP: 100.100.100.1\n"
            "PROTOCOL: vnc\n"
            "VNC_PORT: 5901\n"
        )

        with patch("client_setup_gui.PLATFORM", "linux"):
            path = import_credentials(str(creds_file))

        self.assertTrue(path.exists())

    def test_import_missing_file(self):
        """Missing credentials file should raise FileNotFoundError."""
        with self.assertRaises(FileNotFoundError):
            import_credentials("/nonexistent/file.txt")

    def test_import_missing_ip(self):
        """Missing TAILSCALE_IP should raise ValueError."""
        creds_file = self.creds_dir / "creds.txt"
        creds_file.write_text("HOSTNAME: test-server\n")

        with self.assertRaises(ValueError):
            import_credentials(str(creds_file))

    def test_import_missing_hostname(self):
        """Missing HOSTNAME should raise ValueError."""
        creds_file = self.creds_dir / "creds.txt"
        creds_file.write_text("TAILSCALE_IP: 100.100.100.1\n")

        with self.assertRaises(ValueError):
            import_credentials(str(creds_file))

    def test_import_defaults_to_vnc(self):
        """Missing PROTOCOL should default to vnc."""
        creds_file = self.creds_dir / "creds.txt"
        creds_file.write_text(
            "HOSTNAME: test-server\n"
            "TAILSCALE_IP: 100.100.100.1\n"
        )

        with patch("client_setup_gui.PLATFORM", "linux"):
            path = import_credentials(str(creds_file))

        self.assertTrue(path.exists())


# ── Integration Tests: Cleanup Functions ───────────────────────────────────────

class TestRemoveConnectionProfiles(unittest.TestCase):
    """Test profile removal (reversibility test)."""

    def setUp(self):
        """Set up test fixtures."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.profile_dir = Path(self.temp_dir.name)

        self.patcher = patch("client_setup_gui.PROFILE_DIR", self.profile_dir)
        self.patcher.start()

    def tearDown(self):
        """Clean up test fixtures."""
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_remove_profiles_linux(self):
        """Remove Remmina profiles."""
        if PLATFORM not in ("linux", "wsl"):
            self.skipTest("Remmina is Linux/WSL only")

        # Create some test profiles
        with patch("client_setup_gui.PLATFORM", "linux"):
            create_connection_profile("server1", "192.168.1.1", "5901", "vnc")
            create_connection_profile("server2", "192.168.1.2", "5901", "vnc")

        # Verify they exist
        self.assertEqual(len(list(self.profile_dir.glob("*.remmina"))), 2)

        # Remove them
        remove_connection_profiles()

        # Verify they're gone
        self.assertEqual(len(list(self.profile_dir.glob("*.remmina"))), 0)

    def test_remove_rdp_profiles(self):
        """Remove RDP profiles."""
        with patch("client_setup_gui.PLATFORM", "windows"):
            create_connection_profile("server1", "192.168.1.1", "3389", "rdp")

        # Verify it exists
        self.assertEqual(len(list(self.profile_dir.glob("*.rdp"))), 1)

        # Remove all profiles
        remove_connection_profiles()

        # Verify it's gone
        self.assertEqual(len(list(self.profile_dir.glob("*.rdp"))), 0)


class TestRemoveVNCConfig(unittest.TestCase):
    """Test VNC config removal (reversibility test)."""

    def setUp(self):
        """Set up test fixtures."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.home = Path(self.temp_dir.name)

        # Create .vnc directory
        self.vnc_dir = self.home / ".vnc"
        self.vnc_dir.mkdir()

        # Patch Path.home() to return our temp home
        self.patcher = patch("client_setup_gui.Path.home", return_value=self.home)
        self.patcher.start()

    def tearDown(self):
        """Clean up test fixtures."""
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_remove_vnc_passwd(self):
        """Remove VNC password file."""
        passwd_file = self.vnc_dir / "passwd"
        passwd_file.write_bytes(b"encrypted_password_here")

        self.assertTrue(passwd_file.exists())

        remove_vnc_config()

        self.assertFalse(passwd_file.exists())

    def test_remove_xsession(self):
        """Remove .xsession file."""
        xsession = self.home / ".xsession"
        xsession.write_text("xfce4-session\n")

        self.assertTrue(xsession.exists())

        remove_vnc_config()

        self.assertFalse(xsession.exists())

    def test_missing_files_dont_error(self):
        """Removing non-existent files should not error."""
        # Just call it - should not raise
        remove_vnc_config()


# ── Integration Tests: Tailscale Status (Mocked) ──────────────────────────────

class TestGetTailscaleStatus(unittest.TestCase):
    """Test Tailscale status detection."""

    def test_tailscale_not_installed(self):
        """When tailscale is not installed, should return empty status."""
        with patch("client_setup_gui.shutil.which", return_value=None):
            status = get_tailscale_status()

        self.assertFalse(status["installed"])
        self.assertFalse(status["running"])
        self.assertIsNone(status["ip"])
        self.assertEqual(status["peers"], [])

    def test_tailscale_running(self):
        """When tailscale is running, should return status."""
        mock_status = {
            "BackendState": "Running",
            "Self": {
                "TailscaleIPs": ["100.100.100.1"]
            },
            "Peer": {
                "peer1": {
                    "HostName": "remote-server",
                    "Online": True,
                    "TailscaleIPs": ["100.100.100.2"]
                }
            }
        }

        with patch("client_setup_gui.shutil.which", return_value="/usr/bin/tailscale"):
            with patch("client_setup_gui.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(
                    returncode=0,
                    stdout=json.dumps(mock_status)
                )
                status = get_tailscale_status()

        self.assertTrue(status["installed"])
        self.assertTrue(status["running"])
        self.assertEqual(status["ip"], "100.100.100.1")
        self.assertEqual(len(status["peers"]), 1)
        self.assertEqual(status["peers"][0]["hostname"], "remote-server")
        self.assertTrue(status["peers"][0]["online"])

    def test_tailscale_disconnected(self):
        """When tailscale is not running, should return disconnected status."""
        mock_status = {
            "BackendState": "Stopped"
        }

        with patch("client_setup_gui.shutil.which", return_value="/usr/bin/tailscale"):
            with patch("client_setup_gui.subprocess.run") as mock_run:
                mock_run.return_value = MagicMock(
                    returncode=0,
                    stdout=json.dumps(mock_status)
                )
                status = get_tailscale_status()

        self.assertTrue(status["installed"])
        self.assertFalse(status["running"])


# ── End-to-End Reversibility Test ──────────────────────────────────────────────

class TestFullReversibility(unittest.TestCase):
    """Test that operations can be fully reversed."""

    def setUp(self):
        """Set up test fixtures."""
        self.temp_dir = tempfile.TemporaryDirectory()
        self.profile_dir = Path(self.temp_dir.name)

        self.patcher = patch("client_setup_gui.PROFILE_DIR", self.profile_dir)
        self.patcher.start()

    def tearDown(self):
        """Clean up test fixtures."""
        self.patcher.stop()
        self.temp_dir.cleanup()

    def test_create_and_cleanup_profiles(self):
        """Create profiles, then clean them up completely."""
        if PLATFORM not in ("linux", "wsl"):
            self.skipTest("Remmina is Linux/WSL only")

        # Create profiles
        with patch("client_setup_gui.PLATFORM", "linux"):
            create_connection_profile("srv1", "100.100.100.1", "5901", "vnc")
            create_connection_profile("srv2", "100.100.100.2", "5901", "vnc")

        # Verify created
        initial_count = len(list(self.profile_dir.glob("*.remmina")))
        self.assertEqual(initial_count, 2)

        # Clean up
        remove_connection_profiles()

        # Verify cleaned
        final_count = len(list(self.profile_dir.glob("*.remmina")))
        self.assertEqual(final_count, 0)

        # Should be able to create again
        with patch("client_setup_gui.PLATFORM", "linux"):
            create_connection_profile("srv3", "100.100.100.3", "5901", "vnc")

        self.assertEqual(len(list(self.profile_dir.glob("*.remmina"))), 1)


if __name__ == "__main__":
    # Run with verbose output
    unittest.main(verbosity=2)
