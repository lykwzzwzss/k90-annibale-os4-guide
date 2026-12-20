#!/system/bin/sh
# 开机网络 (fq + bbr) 与 ZRAM 多级重压缩 (lz4kd + zstd) 调优脚本模板
# 放置于 /data/adb/service.d/99_k90_tuning.sh
LOG=/data/adb/k90_tuning.log
echo "[$(date)] k90 tuning start" >> "$LOG"

# 1. TCP 拥塞控制与队列
sysctl -w net.core.default_qdisc=fq >> "$LOG" 2>&1
sysctl -w net.ipv4.tcp_congestion_control=bbr >> "$LOG" 2>&1

# 2. ZRAM 主算法 lz4kd + 二级重压缩 zstd（12 GB）
# 注意：动态注册的 lz4kd 需通过 /proc/crypto 检测，而非 comp_algorithm 默认列表
if [ -e /sys/block/zram0/recomp_algorithm ] && grep -qE "^name[[:space:]]*:[[:space:]]*lz4kd$" /proc/crypto; then
  MEM_AVAIL_KB=$(awk '/MemAvailable:/ {print $2}' /proc/meminfo)
  SWAP_USED_KB=$(awk '/SwapTotal:/ {t=$2} /SwapFree:/ {f=$2} END {print t-f}' /proc/meminfo)
  # 安全在线重置阈值：可用内存 > 3GB 且已用 Swap < 2.5GB
  if [ "$MEM_AVAIL_KB" -gt 3145728 ] && [ "$SWAP_USED_KB" -lt 2621440 ]; then
    swapoff /dev/block/zram0 >> "$LOG" 2>&1
    echo 1 > /sys/block/zram0/reset >> "$LOG" 2>&1
    echo lz4kd > /sys/block/zram0/comp_algorithm >> "$LOG" 2>&1
    echo "algo=zstd priority=1" > /sys/block/zram0/recomp_algorithm >> "$LOG" 2>&1
    echo 12G > /sys/block/zram0/disksize >> "$LOG" 2>&1
    mkswap /dev/block/zram0 >> "$LOG" 2>&1
    swapon -p 32758 /dev/block/zram0 >> "$LOG" 2>&1
    echo "[$(date)] zram configured: lz4kd + #1 zstd (12G)" >> "$LOG"
  else
    echo "[$(date)] zram reset skipped (MemAvail=${MEM_AVAIL_KB}KB SwapUsed=${SWAP_USED_KB}KB)" >> "$LOG"
  fi
else
  echo "[$(date)] lz4kd or recomp_algorithm unavailable" >> "$LOG"
fi
