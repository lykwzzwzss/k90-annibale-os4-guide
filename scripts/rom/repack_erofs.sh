#!/usr/bin/env bash
# repack_erofs.sh — 将 unpacked/<分区>/ 重新打包为 EROFS 镜像（保留 uid/gid/mode/capabilities/SELinux）
# 用法示例:
#   sudo ./scripts/repack_erofs.sh -p vendor_dlkm -o out/repacked/vendor_dlkm.img
#   sudo ./scripts/repack_erofs.sh -p vendor -s unpacked/vendor -c unpacked/config/vendor_fs_config \
#        -f unpacked/config/vendor_file_contexts -o out/repacked/vendor.img -w 2
# 默认参数来自 unpacked/config/<分区>_mkfs_options 的 -z / -T / -U；默认 --workers 2（低内存约束）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
MKFS="$ROOT/tools/erofs-tools-bin/mkfs.erofs"
FSCK="$ROOT/tools/erofs-tools-bin/fsck.erofs"
LOGDIR="${REPACK_LOG_DIR:-$ROOT/logs}"

NAME=""
SRC=""
OUT=""
FSCFG=""
FILECTX=""
WORKERS=2
COMP=""
TS=""
UUID=""
MOUNT_POINT="/"

usage() {
    cat <<'USAGE'
Usage: repack_erofs.sh -p <partition> [options]

  -p, --partition <name>     分区名（vendor / vendor_dlkm / system_dlkm / odm ...）
  -s, --src <dir>            源目录（默认 unpacked/<name>）
  -o, --out <img>            输出镜像（默认 out/repacked/<name>.img）
  -c, --fs-config <file>     fs_config（默认 unpacked/config/<name>_fs_config）
  -f, --file-contexts <file> file_contexts（默认 unpacked/config/<name>_file_contexts）
  -w, --workers <n>          mkfs.erofs 并发线程数（默认 2，低内存）
  -z, --compression <opt>    压缩参数，默认取 mkfs_options 的 -z（如 -zlz4hc）
  -T, --timestamp <unix>     构建时间，默认取 mkfs_options 的 -T（1230768000）
  -U, --uuid <uuid>          分区 UUID，默认取 mkfs_options 的 -U（原分区 UUID）
  -m, --mount-point <path>   file_contexts 匹配挂载点（默认 /）
  -h, --help                 显示帮助

说明：
  * uid/gid/mode/capabilities 由 --fs-config-file 恢复；
  * SELinux 标签由 --file-contexts 重新写入（WSL 解包目录无法保存 security.selinux xattr）；
  * 输出镜像不含 AVB footer/hashtree，刷机前需重新签名或关闭 verity（见 docs/REPACK_AND_FLASH.md）。
USAGE
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -p|--partition) NAME="$2"; shift 2 ;;
        -s|--src) SRC="$2"; shift 2 ;;
        -o|--out) OUT="$2"; shift 2 ;;
        -c|--fs-config) FSCFG="$2"; shift 2 ;;
        -f|--file-contexts) FILECTX="$2"; shift 2 ;;
        -w|--workers) WORKERS="$2"; shift 2 ;;
        -z|--compression) COMP="$2"; shift 2 ;;
        -T|--timestamp) TS="$2"; shift 2 ;;
        -U|--uuid) UUID="$2"; shift 2 ;;
        -m|--mount-point) MOUNT_POINT="$2"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "未知参数: $1" >&2; usage >&2; exit 2 ;;
    esac
done

[[ -n "$NAME" ]] || { echo "缺少 -p <分区名>" >&2; exit 2; }
[[ -n "$SRC" ]] || SRC="$ROOT/unpacked/$NAME"
[[ -n "$OUT" ]] || OUT="$ROOT/out/repacked/$NAME.img"
[[ -n "$FSCFG" ]] || FSCFG="$ROOT/unpacked/config/${NAME}_fs_config"
[[ -n "$FILECTX" ]] || FILECTX="$ROOT/unpacked/config/${NAME}_file_contexts"

OPT_FILE="$ROOT/unpacked/config/${NAME}_mkfs_options"
if [[ -f "$OPT_FILE" ]]; then
    opts="$(sed -n "s/^mkfs\.erofs options:[[:space:]]*//p" "$OPT_FILE" | head -1)"
    read -r -a arr <<< "$opts"
    for ((i = 0; i < ${#arr[@]}; i++)); do
        tok="${arr[$i]}"
        if [[ "$tok" == -z* ]]; then
            [[ -n "$COMP" ]] || COMP="$tok"
        elif [[ "$tok" == "-T" ]]; then
            [[ -n "$TS" ]] || TS="${arr[$((i + 1))]}"
        elif [[ "$tok" == "-U" ]]; then
            [[ -n "$UUID" ]] || UUID="${arr[$((i + 1))]}"
        fi
    done
fi
COMP="${COMP:--zlz4hc}"
TS="${TS:-1230768000}"

[[ -d "$SRC" ]] || { echo "源目录不存在: $SRC" >&2; exit 3; }
[[ -f "$FSCFG" ]] || { echo "fs_config 不存在: $FSCFG" >&2; exit 3; }
[[ -f "$FILECTX" ]] || { echo "file_contexts 不存在: $FILECTX" >&2; exit 3; }
[[ -n "$UUID" ]] || { echo "缺少 UUID：请用 -U 指定，或提供 $OPT_FILE" >&2; exit 3; }
[[ -x "$MKFS" ]] || { echo "mkfs.erofs 不存在: $MKFS" >&2; exit 3; }

SRC="$(realpath "$SRC")"
FSCFG="$(realpath "$FSCFG")"
FILECTX="$(realpath "$FILECTX")"
mkdir -p "$(dirname "$OUT")" "$LOGDIR"
OUT="$(realpath -m "$OUT")"
LOG="$LOGDIR/repack_${NAME}.log"

SUDO=""
if [[ $EUID -ne 0 ]]; then SUDO="sudo"; fi

echo "[repack] name=$NAME"
echo "[repack] src=$SRC"
echo "[repack] out=$OUT"
echo "[repack] comp=$COMP ts=$TS uuid=$UUID workers=$WORKERS"
echo "[repack] fs_config=$FSCFG"
echo "[repack] file_contexts=$FILECTX"

rm -f "$OUT"
$SUDO "$MKFS" "$COMP" -T "$TS" -U "$UUID" --all-time \
    --workers "$WORKERS" --mount-point="$MOUNT_POINT" \
    --fs-config-file="$FSCFG" --file-contexts="$FILECTX" \
    "$OUT" "$SRC" > "$LOG" 2>&1 || { echo "[repack] mkfs.erofs 失败，日志:"; tail -30 "$LOG"; exit 4; }

if [[ -n "$SUDO" ]]; then $SUDO chown "$(id -u):$(id -g)" "$OUT"; fi

SIZE=$(stat -c %s "$OUT")
echo "[repack] 输出大小: $SIZE bytes"
echo "[repack] fsck 校验..."
$SUDO "$FSCK" "$OUT" > "$LOGDIR/fsck_repack_${NAME}.log" 2>&1 || { echo "[repack] fsck.erofs 失败:"; tail -20 "$LOGDIR/fsck_repack_${NAME}.log"; exit 5; }
echo "[repack] OK: $OUT"
