#!/bin/bash
set -euo pipefail
umask 077

# Non-root Xvfb needs this directory before it can create display sockets.
mkdir -p /tmp/.X11-unix 2>/dev/null || true
chmod 1777 /tmp/.X11-unix 2>/dev/null || true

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
