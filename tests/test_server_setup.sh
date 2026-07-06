#!/bin/bash
###############################################################################
# Server-Side Integration Tests
#
# Tests for server-setup.sh with full reversibility support.
#
# Usage:
#   ./tests/test_server_setup.sh
###############################################################################

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER_SCRIPT="$SCRIPT_DIR/server-setup.sh"
TESTS_PASSED=0
TESTS_FAILED=0

# Simple output functions
info()  { echo "[INFO]  $*"; }
pass()  { echo "✓ $*"; TESTS_PASSED=$((TESTS_PASSED + 1)); }
fail()  { echo "✗ $*"; TESTS_FAILED=$((TESTS_FAILED + 1)); }

###############################################################################
# Quick Tests
###############################################################################

test_script_exists() {
    if [[ -f "$SERVER_SCRIPT" ]]; then
        pass "server-setup.sh exists"
    else
        fail "server-setup.sh not found at $SERVER_SCRIPT"
    fi
}

test_syntax() {
    # Check for valid shebang and basic structure
    if head -1 "$SERVER_SCRIPT" | grep -q "^#!/bin/bash"; then
        pass "server-setup.sh has valid bash shebang"
    else
        fail "server-setup.sh missing valid bash shebang"
    fi
}

test_executable() {
    if [[ -x "$SERVER_SCRIPT" ]]; then
        pass "server-setup.sh is executable"
    else
        fail "server-setup.sh is not executable"
    fi
}

test_contains_functions() {
    local count=0
    for func in log check_root validate_protocol is_package_installed install_tailscale install_vnc harden_ssh configure_firewall; do
        if grep -q "^$func()" "$SERVER_SCRIPT" 2>/dev/null; then
            count=$((count + 1))
        fi
    done

    if [[ $count -eq 8 ]]; then
        pass "All 8 required functions are defined"
    else
        fail "Only $count/8 required functions found"
    fi
}

test_contains_constants() {
    if grep -q "^readonly RED=" "$SERVER_SCRIPT" && \
       grep -q "^readonly GREEN=" "$SERVER_SCRIPT" && \
       grep -q "^readonly YELLOW=" "$SERVER_SCRIPT"; then
        pass "Color constants are defined"
    else
        fail "Color constants are missing"
    fi
}

###############################################################################
# Main
###############################################################################

main() {
    echo "=========================================="
    echo "  Server Setup Integration Tests"
    echo "=========================================="
    echo

    info "Running syntax and structure tests..."
    test_script_exists
    test_syntax
    test_executable
    test_contains_functions
    test_contains_constants

    # Summary
    echo
    echo "=========================================="
    echo "  Test Summary"
    echo "=========================================="
    echo "Passed: $TESTS_PASSED"
    echo "Failed: $TESTS_FAILED"
    echo

    if [[ $TESTS_FAILED -eq 0 ]]; then
        echo "All tests passed!"
        return 0
    else
        echo "Some tests failed."
        return 1
    fi
}

main "$@"
