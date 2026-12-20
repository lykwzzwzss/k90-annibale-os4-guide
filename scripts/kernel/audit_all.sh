#!/usr/bin/env bash
# K90 KMI audit wrapper.
# Usage: scripts/audit_all.sh /path/to/Module.symvers [source-tree]
# The source tree defaults to kernel_part2_ws/src and is only read.
set -euo pipefail

WS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJ="$(cd "$WS/.." && pwd)"
SYMVERS="${1:?usage: audit_all.sh /path/to/Module.symvers [source-tree]}"
SRC="${2:-$WS/src}"
COMMON="$SRC/common"
shift $(( $# >= 2 ? 2 : 1 ))

STOCK="$WS/artifacts/stock_modules"

exec python3 "$WS/scripts/audit_symvers.py" \
  --baseline "$PROJ/rom/test/kernel_part2_20261219/stock_required_symbol_crc.json" \
  --symvers "$SYMVERS" \
  --usage "$WS/artifacts/stock_symbol_usage.json" \
  --vendor-exports "$WS/artifacts/stock_exports.json" \
  --protected-baseline "$WS/artifacts/protected_exports_aarch64_2026_10.txt" \
  --protected-new "$COMMON/android/abi_gki_protected_exports_aarch64" \
  --abi-list "$COMMON/android/abi_gki_aarch64_xiaomi" \
  --check-ko "$STOCK/vendor_boot_zram.ko" \
  --check-ko "$STOCK/vendor_boot_zsmalloc.ko" \
  --check-ko "$STOCK/system_dlkm_zram.ko" \
  --check-ko "$STOCK/system_dlkm_zsmalloc.ko" \
  "$@"
