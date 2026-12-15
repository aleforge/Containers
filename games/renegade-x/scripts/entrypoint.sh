#!/bin/bash
set -euo pipefail
umask 077

# Non-root Xvfb needs this directory before it can create display sockets.
mkdir -p /tmp/.X11-unix 2>/dev/null || true
chmod 1777 /tmp/.X11-unix 2>/dev/null || true

# Wine yolk defaults to mscoree,mshtml= (disables Mono). UDK hard-imports mscoree.
export WINEDLLOVERRIDES="${WINEDLLOVERRIDES:-mshtml=}"
# Bare "mscoree" or "mscoree=" in the override list disables the DLL.
if printf '%s' ",${WINEDLLOVERRIDES}," | grep -Eq ',mscoree(,|=,)'; then
    export WINEDLLOVERRIDES="mshtml="
fi

case "${1:-start}" in
    start)
        exec python3 -u /opt/renegade-x/runtime.py
        ;;
    install)
        exec python3 -u /opt/renegade-x/install.py --root "${2:-/home/container}"
        ;;
    *)
        exec "$@"
        ;;
esac
