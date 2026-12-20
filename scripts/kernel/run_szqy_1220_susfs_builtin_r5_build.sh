#!/usr/bin/env bash
# 6.6.143 F2FS fixes + zero-KMI config build (ThinLTO + AutoFDO).
set -u
WS="${K90_KERNEL_WS:-/path/to/k90kernel/kernel_part2_ws}"
cd "$WS/src" || exit 2
export TMPDIR="$WS/artifacts/szqy_1220_susfs_builtin_r5_work/tmp"
mkdir -p "$TMPDIR"
LOG="$WS/logs/szqy_1220_susfs_builtin_r5_build.log"
MEM="$WS/logs/szqy_1220_susfs_builtin_r5_build_mem.log"
ABORT="$WS/logs/szqy_1220_susfs_builtin_r5_build_lowmem.flag"
rm -f "$ABORT" "$WS/logs/szqy_1220_susfs_builtin_r5_build_exit.txt" "$WS/logs/szqy_1220_susfs_builtin_r5_build_time.log"
{ free -m; echo ---SWAPS---; cat /proc/swaps; echo ---DISK---; df -h "$WS"; } > "$WS/logs/szqy_1220_susfs_builtin_r5_build_env.txt" 2>&1
date -u +%FT%TZ > "$WS/logs/szqy_1220_susfs_builtin_r5_build_start.txt"
start=$(date +%s)
: > "$MEM"
tools/bazel build //common:kernel_aarch64_autofdo --config=local --lto=thin --jobs=4 --make_jobs=4 --local_resources=memory=6144 >"$LOG" 2>&1 &
bpid=$!
while kill -0 "$bpid" 2>/dev/null; do
  read -r total avail stot sfree <<< "$(awk '/MemTotal:/{t=$2} /MemAvailable:/{a=$2} /SwapTotal:/{st=$2} /SwapFree:/{sf=$2} END{print t, a, st, sf}' /proc/meminfo)"
  used=$(( (total - avail) / 1024 ))
  availmb=$(( avail / 1024 ))
  swapused=$(( (stot - sfree) / 1024 ))
  swapfree=$(( sfree / 1024 ))
  echo "$(date -u +%FT%TZ) used=${used}MB avail=${availmb}MB swap_used=${swapused}MB swap_free=${swapfree}MB" >> "$MEM"
  if [ "$availmb" -lt 512 ] && [ "$swapfree" -lt 1024 ] && [ ! -f "$ABORT" ]; then
    echo "LOWMEM_ABORT used=${used}MB avail=${availmb}MB swap_used=${swapused}MB swap_free=${swapfree}MB" >> "$MEM"
    touch "$ABORT"
    tools/bazel shutdown >> "$LOG" 2>&1 &
  fi
  sleep 2
done
wait "$bpid"; rc=$?
end=$(date +%s)
echo "$rc" > "$WS/logs/szqy_1220_susfs_builtin_r5_build_exit.txt"
echo "$((end-start))" > "$WS/logs/szqy_1220_susfs_builtin_r5_build_time.log"
exit "$rc"