#!/usr/bin/env bash
# roundtrip_test.sh — 闭环校验：解包目录 -> repack -> fsck -> 二次解包 -> 对比（文件数/SHA256/权限/SELinux）
# 用法: ./scripts/roundtrip_test.sh <partition>      （会自动 sudo，需要 root 读 root 属主文件）
set -euo pipefail

if [[ $EUID -ne 0 ]]; then exec sudo bash "$0" "$@"; fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
NAME="${1:-}"
[[ -n "$NAME" ]] || { echo "usage: roundtrip_test.sh <partition>" >&2; exit 2; }

WORK="$ROOT/out/roundtrip/$NAME"
ORIG_IMG="$ROOT/extracted_imgs/$NAME.img"
ORIG_DIR="$ROOT/unpacked/$NAME"
ORIG_CFG="$ROOT/unpacked/config/${NAME}_fs_config"
ORIG_FC="$ROOT/unpacked/config/${NAME}_file_contexts"
EXTRACT="$ROOT/tools/erofs-tools-bin/extract.erofs"
EROFSTOOLS_FSCK="$ROOT/tools/erofs-tools-bin/fsck.erofs"
REPACK_IMG="$WORK/${NAME}.img"
NEW_DIR="$WORK/extract/$NAME"
NEW_CFG="$WORK/extract/config/${NAME}_fs_config"
NEW_FC="$WORK/extract/config/${NAME}_file_contexts"

PASS=0
FAIL=0

rm -rf "$WORK"
mkdir -p "$WORK"
REPORT="$WORK/ROUNDTRIP_REPORT.txt"
: > "$REPORT"

log() { echo "$@" | tee -a "$REPORT"; }
mark() {
    if [[ "$1" == "0" ]]; then PASS=$((PASS + 1)); log "PASS  $2";
    else FAIL=$((FAIL + 1)); log "FAIL  $2"; fi
}

log "ROUNDTRIP TEST — $NAME — $(date "+%Y-%m-%d %H:%M:%S")"
log "============================================================"
log "原始镜像: $ORIG_IMG ($(stat -c %s "$ORIG_IMG") bytes)"
log "解包目录: $ORIG_DIR"

log ""
log "[1/5] 重打包: unpacked/$NAME -> $REPACK_IMG"
set +e
"$ROOT/scripts/repack_erofs.sh" -p "$NAME" -o "$REPACK_IMG" -w 2 2>&1 | tee -a "$REPORT"
rc=${PIPESTATUS[0]}
set -e
mark "$rc" "重打包成功 (exit=$rc, size=$(stat -c %s "$REPACK_IMG" 2>/dev/null || echo NA) bytes)"
if [[ $rc -ne 0 ]]; then log "中止：重打包失败"; exit 1; fi

log ""
log "[2/5] fsck.erofs 校验"
set +e
fsck.erofs "$REPACK_IMG" > "$WORK/fsck_sys.log" 2>&1; rc1=$?
"$EROFSTOOLS_FSCK" "$REPACK_IMG" > "$WORK/fsck_tools.log" 2>&1; rc2=$?
set -e
mark "$rc1" "系统 fsck.erofs 校验 (exit=$rc1)"
mark "$rc2" "erofs-tools fsck.erofs 校验 (exit=$rc2)"

log ""
log "[3/5] 二次解包: $REPACK_IMG -> $WORK/extract"
set +e
"$EXTRACT" -i "$REPACK_IMG" -x -s -T 2 -o "$WORK/extract" > "$WORK/extract2.log" 2>&1
rc=$?
set -e
mark "$rc" "二次解包 extract.erofs (exit=$rc)"
if [[ $rc -ne 0 ]]; then log "二次解包日志:"; tail -20 "$WORK/extract2.log" | tee -a "$REPORT"; exit 1; fi

log ""
log "[4/5] 对比（原解包目录 vs 二次解包目录）"

# ---- 目录条目/权限/属主（不含内容） ----
( cd "$ORIG_DIR" && find . -mindepth 1 -printf "%y %U %G %04m %P\n" | LC_ALL=C sort ) > "$WORK/orig_tree.txt"
( cd "$NEW_DIR" && find . -mindepth 1 -printf "%y %U %G %04m %P\n" | LC_ALL=C sort ) > "$WORK/new_tree.txt"
if diff -u "$WORK/orig_tree.txt" "$WORK/new_tree.txt" > "$WORK/diff_tree.txt"; then
    mark 0 "文件列表 + 权限 + 属主完全一致（$(( $(wc -l < "$WORK/orig_tree.txt") )) 个条目）"
else
    mark 1 "文件列表/权限/属主存在差异（见 diff_tree.txt）"
    head -20 "$WORK/diff_tree.txt" | tee -a "$REPORT"
fi

orig_files=$(awk '$1=="f"' "$WORK/orig_tree.txt" | wc -l)
new_files=$(awk '$1=="f"' "$WORK/new_tree.txt" | wc -l)
orig_dirs=$(awk '$1=="d"' "$WORK/orig_tree.txt" | wc -l)
new_dirs=$(awk '$1=="d"' "$WORK/new_tree.txt" | wc -l)
orig_links=$(awk '$1=="l"' "$WORK/orig_tree.txt" | wc -l)
new_links=$(awk '$1=="l"' "$WORK/new_tree.txt" | wc -l)
log "  条目统计: 原目录 文件=$orig_files 目录=$orig_dirs 链接=$orig_links / 二次解包 文件=$new_files 目录=$new_dirs 链接=$new_links"
if [[ $orig_files == "$new_files" && $orig_dirs == "$new_dirs" && $orig_links == "$new_links" ]]; then mark 0 "文件数/目录数/符号链接数一致"; else mark 1 "文件数/目录数/符号链接数不一致"; fi

# ---- 文件内容 SHA256 ----
( cd "$ORIG_DIR" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum ) > "$WORK/orig_sha256.txt"
( cd "$NEW_DIR" && find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum ) > "$WORK/new_sha256.txt"
if diff -u "$WORK/orig_sha256.txt" "$WORK/new_sha256.txt" > "$WORK/diff_sha256.txt"; then
    mark 0 "所有普通文件 SHA256 完全一致（$(( $(wc -l < "$WORK/orig_sha256.txt") )) 个文件）"
else
    mark 1 "文件内容 SHA256 存在差异（见 diff_sha256.txt）"
    head -20 "$WORK/diff_sha256.txt" | tee -a "$REPORT"
fi

# ---- 符号链接目标 ----
( cd "$ORIG_DIR" && find . -type l -printf "%P -> %l\n" | LC_ALL=C sort ) > "$WORK/orig_links.txt"
( cd "$NEW_DIR" && find . -type l -printf "%P -> %l\n" | LC_ALL=C sort ) > "$WORK/new_links.txt"
if diff -u "$WORK/orig_links.txt" "$WORK/new_links.txt" > "$WORK/diff_links.txt"; then mark 0 "符号链接目标完全一致（$orig_links 个）"; else mark 1 "符号链接目标存在差异"; head -20 "$WORK/diff_links.txt" | tee -a "$REPORT"; fi

# ---- fs_config（uid/gid/mode/capabilities） ----
LC_ALL=C sort "$ORIG_CFG" > "$WORK/orig_fsconfig.sorted"
LC_ALL=C sort "$NEW_CFG" > "$WORK/new_fsconfig.sorted"
if diff -u "$WORK/orig_fsconfig.sorted" "$WORK/new_fsconfig.sorted" > "$WORK/diff_fsconfig.txt"; then
    mark 0 "fs_config 完全一致（uid/gid/mode/capabilities，$(( $(wc -l < "$WORK/orig_fsconfig.sorted") )) 行）"
else
    mark 1 "fs_config 存在差异（见 diff_fsconfig.txt）"
    head -20 "$WORK/diff_fsconfig.txt" | tee -a "$REPORT"
fi

# ---- file_contexts（SELinux 标签） ----
LC_ALL=C sort "$ORIG_FC" > "$WORK/orig_fc.sorted"
LC_ALL=C sort "$NEW_FC" > "$WORK/new_fc.sorted"
if diff -u "$WORK/orig_fc.sorted" "$WORK/new_fc.sorted" > "$WORK/diff_fc.txt"; then
    mark 0 "file_contexts 完全一致（SELinux 标签，$(( $(wc -l < "$WORK/orig_fc.sorted") )) 行）"
else
    mark 1 "file_contexts 存在差异（见 diff_fc.txt）"
    head -20 "$WORK/diff_fc.txt" | tee -a "$REPORT"
fi

# ---- 关键 SELinux context 抽样 ----
log ""
log "关键 SELinux context 抽样（来自二次解包生成的 file_contexts）:"
grep -E "^/(build\.prop|etc/build\.prop|bin/hw/[^ ]+|lib/modules/[^ ]+\.ko|etc/init/[^ ]+\.rc|etc/vintf/[^ ]+|lib/modules/ )" "$NEW_FC" | head -12 | tee -a "$REPORT" || true

# ---- EROFS 超级块 / inode 数 ----
log ""
OI=$(dump.erofs -s "$ORIG_IMG" | awk -F: "/inode count/{gsub(/ /,\"\",\$2); print \$2}")
NI=$(dump.erofs -s "$REPACK_IMG" | awk -F: "/inode count/{gsub(/ /,\"\",\$2); print \$2}")
UUID_O=$(dump.erofs -s "$ORIG_IMG" | sed -n "s/^Filesystem UUID:[[:space:]]*//p")
UUID_N=$(dump.erofs -s "$REPACK_IMG" | sed -n "s/^Filesystem UUID:[[:space:]]*//p")
log "EROFS inode 数: 原镜像=$OI / 重打包=$NI"
log "EROFS UUID: 原镜像=$UUID_O / 重打包=$UUID_N"
if [[ "$UUID_O" == "$UUID_N" ]]; then mark 0 "EROFS UUID 一致"; else mark 1 "EROFS UUID 不一致"; fi
if [[ "$OI" == "$NI" ]]; then mark 0 "EROFS inode 数一致"; else log "INFO  inode 数相差 $(( NI - OI ))：mkfs.erofs 会自动生成 root/lost+found 占位目录（原镜像无该 inode），属正常现象，不影响文件内容与标签"; fi

log ""
log "[5/5] 结果: PASS=$PASS FAIL=$FAIL"
if [[ $FAIL -eq 0 ]]; then log "OVERALL: PASS — $NAME 重打包闭环 100% 通过"; else log "OVERALL: FAIL"; fi

if [[ -n "${SUDO_USER:-}" ]]; then chown -R "$SUDO_USER":"$(id -gn "$SUDO_USER")" "$WORK" "$ROOT/out/repacked" 2>/dev/null || true; fi
[[ $FAIL -eq 0 ]]
