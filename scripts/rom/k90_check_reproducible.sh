#!/usr/bin/env bash
# k90_check_reproducible.sh — 哈希复现检查
# 用法：
#   记录：k90_check_reproducible.sh --record <manifest> --candidate <dir> [--force]
#   检查：k90_check_reproducible.sh --expected <manifest> --candidate <dir>
# manifest 为 sha256sum 格式：<sha256>  <相对路径>；路径相对 candidate。
# 退出码：0 一致；1 不一致/缺失；2 参数错误；3 期望清单不存在。
set -Eeuo pipefail

EXPECTED=""
CANDIDATE=""
RECORD=""
FORCE=0

usage() {
    cat <<'EOF'
用法: k90_check_reproducible.sh (--record <manifest> | --expected <manifest>) --candidate <dir> [--force]
  --record FILE     从 candidate 目录生成 sha256 清单（已存在时需 --force）
  --expected FILE   用已有清单校验 candidate 目录
  --candidate DIR   待记录/待校验的目录（如 out/repacked）
  --force           --record 时允许覆盖已存在清单
EOF
}

die() { echo "[repro] ERROR: $*" >&2; exit 2; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --record) [[ $# -ge 2 ]] || die "--record 需要参数"; RECORD="$2"; shift 2 ;;
        --expected) [[ $# -ge 2 ]] || die "--expected 需要参数"; EXPECTED="$2"; shift 2 ;;
        --candidate) [[ $# -ge 2 ]] || die "--candidate 需要参数"; CANDIDATE="$2"; shift 2 ;;
        --force) FORCE=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "未知参数: $1" ;;
    esac
done

[[ -n "$CANDIDATE" ]] || die "缺少 --candidate"
[[ -d "$CANDIDATE" ]] || die "candidate 目录不存在: $CANDIDATE"

if [[ -n "$RECORD" ]]; then
    [[ -z "$EXPECTED" ]] || die "--record 与 --expected 不能同时使用"
    if [[ -e "$RECORD" && $FORCE -eq 0 ]]; then
        die "清单已存在，拒绝覆盖（确认后加 --force）: $RECORD"
    fi
    mkdir -p "$(dirname -- "$RECORD")"
    tmp="$(mktemp)"
    trap 'rm -f "$tmp"' EXIT
    ( cd "$CANDIDATE" && find . -type f -printf '%P\0' | LC_ALL=C sort -z | xargs -0 -r sha256sum ) > "$tmp"
    count="$(wc -l < "$tmp")"
    mv "$tmp" "$RECORD"
    trap - EXIT
    echo "[repro] recorded $count files -> $RECORD"
    exit 0
fi

[[ -n "$EXPECTED" ]] || die "需要 --expected 或 --record"
if [[ ! -f "$EXPECTED" ]]; then
    echo "[repro] BLOCKED 期望清单不存在: $EXPECTED" >&2
    exit 3
fi

pass=0
fail=0
missing=0
while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" || "$line" == \#* ]] && continue
    read -r want path <<< "$line"
    path="${path#\*}"
    if [[ -z "${want:-}" || -z "${path:-}" ]]; then
        echo "[repro] FAIL 清单行格式非法: $line"
        fail=$((fail + 1))
        continue
    fi
    case "$path" in
        /*|*..*)
            echo "[repro] FAIL 清单包含不安全路径: $path"
            fail=$((fail + 1))
            continue
            ;;
    esac
    if [[ ! -f "$CANDIDATE/$path" ]]; then
        echo "[repro] MISSING $path"
        missing=$((missing + 1))
        continue
    fi
    got="$(sha256sum "$CANDIDATE/$path" | awk '{print $1}')"
    if [[ "$got" == "$want" ]]; then
        pass=$((pass + 1))
    else
        echo "[repro] FAIL $path expected=$want actual=$got"
        fail=$((fail + 1))
    fi
done < "$EXPECTED"

echo "[repro] pass=$pass fail=$fail missing=$missing manifest=$EXPECTED candidate=$CANDIDATE"
if (( fail > 0 || missing > 0 )); then
    exit 1
fi
exit 0
