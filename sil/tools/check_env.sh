#!/usr/bin/env bash
# Report the tools the SIL needs.  Does not install anything.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "arm-none-eabi-gcc: $(command -v arm-none-eabi-gcc || echo missing)"
echo "python3:           $(command -v python3 || echo missing)"
if [[ -n "${RENODE_BIN:-}" ]]; then
    echo "Renode:            $RENODE_BIN"
elif [[ -x "$ROOT/tmp/renode/renode" ]]; then
    echo "Renode:            $ROOT/tmp/renode/renode"
elif command -v renode >/dev/null 2>&1; then
    echo "Renode:            $(command -v renode)"
else
    echo "Renode:            missing (set RENODE_BIN)"
fi
echo "firmware ELF:      $ROOT/sil/firmware/build/sil.elf"
