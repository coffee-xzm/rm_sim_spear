#!/usr/bin/env bash
#
# Build the demo firmware, start Renode, and run the lockstep plant until the
# requested duration elapses.  Extra arguments go to plant.renode_plant.
#
#   sil/tools/run_sil.sh --duration-ms 3000
#   sil/tools/run_sil.sh --offline            # no Renode, model only
#
# RENODE_BIN can point at a portable Renode checkout, e.g.
#   RENODE_BIN=/opt/renode/renode sil/tools/run_sil.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

OFFLINE=0
if [[ " $* " == *" --offline "* ]]; then
    OFFLINE=1
fi

RENODE_BIN="${RENODE_BIN:-}"
if [[ "$OFFLINE" -eq 0 && -z "$RENODE_BIN" ]]; then
    if [[ -x "$ROOT/tmp/renode/renode" ]]; then
        RENODE_BIN="$ROOT/tmp/renode/renode"
    elif command -v renode >/dev/null 2>&1; then
        RENODE_BIN="$(command -v renode)"
    else
        echo "Renode not found. Run sil/tools/fetch_renode.sh or set RENODE_BIN." >&2
        exit 1
    fi
fi

mkdir -p "$ROOT/sil/out"

# ccache's default temp directory is not writable under the agent sandbox.
export CCACHE_DISABLE="${CCACHE_DISABLE:-1}"
make -C "$ROOT/sil/firmware"

if [[ "$OFFLINE" -eq 1 ]]; then
    PYTHONPATH="$ROOT/sil" python3 -m plant.renode_plant \
        --log "$ROOT/sil/out/plant.csv" "$@"
    exit $?
fi

RENODE_LOG="$ROOT/sil/out/renode.log"
RENODE_HOME="$ROOT/tmp/renode-home"
mkdir -p "$RENODE_HOME/.config"
env HOME="$RENODE_HOME" XDG_CONFIG_HOME="$RENODE_HOME/.config" \
    "$RENODE_BIN" --disable-gui "$ROOT/sil/renode/sil.resc" \
    >"$RENODE_LOG" 2>&1 &
RENODE_PID=$!

cleanup() {
    kill "$RENODE_PID" 2>/dev/null || true
    wait "$RENODE_PID" 2>/dev/null || true
}
trap cleanup EXIT

# Wait for the CAN hook's TCP listener.  Renode prints nothing useful until the
# script has run, so poll the port rather than the log.
python3 - "$ROOT" <<'PY'
import socket
import sys
import time

root = sys.argv[1]
deadline = time.monotonic() + 20.0
while time.monotonic() < deadline:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        try:
            sock.connect(("127.0.0.1", 3600))
            break
        except OSError:
            time.sleep(0.1)
else:
    print(f"Renode did not open port 3600; see {root}/sil/out/renode.log",
          file=sys.stderr)
    sys.exit(1)
PY

set +e
PYTHONPATH="$ROOT/sil" python3 -m plant.renode_plant \
    --log "$ROOT/sil/out/plant.csv" "$@"
status=$?
set -e

echo "renode log: $RENODE_LOG"
echo "firmware log: $ROOT/sil/out/usart2.txt"
echo "plant csv: $ROOT/sil/out/plant.csv"
exit "$status"
