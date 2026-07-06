# Remote Desktop Setup — Makefile
# Targets: run, install, uninstall, check

PYTHON     := python3
GUI_SCRIPT := client-setup-gui.py
INSTALL_DIR := $(HOME)/.local/share/remote-desktop
BIN_DIR     := $(HOME)/.local/bin
DESKTOP_DIR := $(HOME)/.local/share/applications
LAUNCHER    := $(BIN_DIR)/remote-desktop

.PHONY: run install uninstall check test test-quick

## Launch the GUI directly from the source directory
run:
	$(PYTHON) $(GUI_SCRIPT)

## Install to ~/.local (creates launcher + desktop entry)
install:
	@bash install.sh

## Remove installed files
uninstall:
	@echo "Removing installed files..."
	rm -rf  "$(INSTALL_DIR)"
	rm -f   "$(LAUNCHER)"
	rm -f   "$(DESKTOP_DIR)/remote-desktop.desktop"
	@if command -v update-desktop-database >/dev/null 2>&1; then \
	    update-desktop-database "$(DESKTOP_DIR)" 2>/dev/null || true; \
	fi
	@echo "Uninstalled."

## Check Python version and tkinter availability
check:
	@$(PYTHON) -c "import sys; assert sys.version_info >= (3,9), 'Python 3.9+ required'; print('Python', sys.version)"
	@$(PYTHON) -c "import tkinter; print('tkinter OK')"
	@$(PYTHON) -m py_compile $(GUI_SCRIPT) && echo "Syntax OK: $(GUI_SCRIPT)"

## Run all integration tests (uses Python standard library unittest)
test:
	@echo "Running integration tests..."
	@$(PYTHON) -m unittest discover tests/ -v

## Run a specific test
test-specific:
	@echo "Run: make test-specific TEST=tests.test_client.TestValidateServerName"
	@$(PYTHON) -m unittest $(TEST) -v
