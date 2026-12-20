#!/usr/bin/env bash
# k90_adapt_rom.sh — K90（annibale）HyperOS 可复现自动化流水线入口（第一阶段骨架）
# 设计依据：docs/HYPEROS_LINUX66_MASTER_PLAN.md「可复现自动化流水线」。
# 约定：未实现阶段显式报错（exit 20），不静默跳过；失败即停并保留现场。
# 文档：rules/README.md
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${K90_ROM_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
RULES_FILE="${K90_RULES_FILE:-}"
WORK_ROOT="${K90_WORK_ROOT:-$ROOT/out/adapt}"
CHECKER="$SCRIPT_DIR/k90_checks.py"
REPACK_SCRIPT="$SCRIPT_DIR/repack_erofs.sh"
REPRO_SCRIPT="$SCRIPT_DIR/k90_check_reproducible.sh"
PYTHON="${PYTHON:-python3}"
DRY_RUN="${K90_DRY_RUN:-0}"
HASH_INPUT=0
CMD=""
PARTITIONS=""
SCOPES=""
RUN_DIR=""
RUN_LOG=""
TOOLS_LOCK=""
FAIL_STATUS="FAIL"
WORK_DIR=""
APPLY_MANIFEST=""
REPACKED_DIR=""
PATCHED_INIT_BOOT=""
KSU_MODE="${K90_KSU_MODE:-}"
BUILTIN_KERNEL_DIR="${K90_BUILTIN_KERNEL_DIR:-}"

usage() {
    cat <<'EOF'
用法: k90_adapt_rom.sh [全局选项] <子命令>

子命令:
  validate   校验规则结构/版本范围、工具锁版本与哈希、OTA 大小/指纹、基线目录
  unpack     从官方镜像解包分区到 unpacked/，生成 fs_config/file_contexts/mkfs_options 与基线记录
  plan       解析 fstab overlay 有效视图，按规则生成删除/保留计划（不修改镜像）
  apply      在独立工作副本应用规则：删除/修改、悬空引用清理、元数据重生成、KernelSU 修补
  repack     读取原厂 mkfs_options 重打包改动分区 + AVB 自签重建 vbmeta/vbmeta_system
  verify     overlay/悬空引用/init/metadata/fsck/反向 diff/AVB/KernelSU/哈希复现
  package    生成线刷包（不清数据、不上锁、不切槽）

全局选项:
  --dry-run            只打印计划/命令，不执行重任务（apply/package 仍显式报未实现）
  --root DIR           指定 rom/ 根目录（默认脚本上级目录）
  --rules FILE         指定规则文件（默认 <root>/rules/rules.json）
  --hash-input         额外重算 OTA 与 extracted_imgs 的 SHA256（重 I/O，默认关闭）
  --ksu-mode MODE      KernelSU 模式：builtin（Part 2 内建内核，默认）或 lkm（修补 init_boot）
  --builtin-kernel-dir DIR  builtin 模式的外部内核产物目录（含 boot/init_boot/vendor_boot/system_dlkm/vbmeta）
  --partition a,b      仅 repack 指定分区（逗号分隔）
  --scope a,b          verify 范围：overlay,dangling,init,uuid,metadata,fsck,diff,avb,init_boot,repro（默认全部）
  -h, --help           显示帮助

KernelSU 模式也可用环境变量 K90_KSU_MODE / K90_BUILTIN_KERNEL_DIR 覆盖；
规则文件 ksu_mode 缺省时按 lkm 处理，显式 builtin 才读取 Part 2 产物。

退出码: 0 成功；1 校验失败；2 参数/环境错误；3 BLOCKED（缺少输入/基线）；20 未实现阶段
EOF
}

log() {
    printf '%s\n' "$*"
    if [[ -n "$RUN_LOG" && -d "$RUN_DIR" ]]; then
        printf '%s\n' "$*" >> "$RUN_LOG"
    fi
}

die() {
    log "[k90] ERROR: $*"
    exit 2
}

on_error() {
    local rc=$?
    local failed_cmd="${BASH_COMMAND:-unknown}"
    local bash_line="${BASH_LINENO[0]:-?}"
    if [[ -n "$RUN_DIR" && -d "$RUN_DIR" ]]; then
        {
            echo "status=$FAIL_STATUS"
            echo "stage=${CMD:-?}"
            echo "exit_code=$rc"
            echo "failed_at=$(date -Is)"
            echo "failed_command=$failed_cmd"
            echo "bash_line=$bash_line"
            echo "run_dir=$RUN_DIR"
        } > "$RUN_DIR/FAILURE.txt" 2>/dev/null || true
    fi
    printf '[k90] %s (exit=%s, stage=%s) 现场保留: %s\n' "$FAIL_STATUS" "$rc" "${CMD:-?}" "${RUN_DIR:-n/a}" >&2
    exit "$rc"
}
trap on_error ERR

require_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "缺少命令: $1"
}

need_file() {
    local path="$1" label="${2:-文件}"
    [[ -f "$path" ]] || { log "[k90] ERROR: ${label} 不存在: $path"; return 3; }
}

need_dir() {
    local path="$1" label="${2:-目录}"
    [[ -d "$path" ]] || { log "[k90] ERROR: ${label} 不存在: $path"; return 3; }
}

rules_get() {
    "$PYTHON" "$CHECKER" get --rules "$RULES_FILE" --key "$1" --format lines
}

unimplemented() {
    local stage="$1"
    shift
    local detail="$*"
    {
        echo "stage=$stage"
        echo "status=NOT_IMPLEMENTED"
        echo "detail=$detail"
        echo "at=$(date -Is)"
        echo "run_dir=$RUN_DIR"
    } > "$RUN_DIR/NOT_IMPLEMENTED.txt"
    log "[k90] 未实现: $stage"
    log "[k90] 缺口: $detail"
    log "[k90] 这是显式失败（exit 20），不是静默跳过。现场: $RUN_DIR"
    exit 20
}

check_memory() {
    local avail
    avail="$(free -m | awk 'NR==2 {print $7}')"
    if [[ ! "$avail" =~ ^[0-9]+$ ]]; then
        log "WARN 无法读取可用内存，跳过内存门禁"
        return 0
    fi
    log "内存检查: available=${avail}MB（阈值 2048MB；系统整体上限 8GB）"
    if (( avail < 2048 )); then
        log "ERROR 可用内存低于 2GB，暂停重任务"
        return 3
    fi
    return 0
}

stage_validate() {
    log "== [validate] 规则/工具/输入校验"
    need_file "$RULES_FILE" "规则文件" || return 3
    need_file "$TOOLS_LOCK" "工具锁文件" || return 3
    local rc=0

    log "-- 规则结构与版本范围"
    if ! "$PYTHON" "$CHECKER" validate-rules --rules "$RULES_FILE" --root "$ROOT" --out "$RUN_DIR/rules_validate.json" 2>&1 | tee -a "$RUN_LOG"; then
        rc=1
    fi

    log "-- 固定工具版本/哈希"
    if ! "$PYTHON" "$CHECKER" check-tools --lock "$TOOLS_LOCK" --root "$ROOT" --out "$RUN_DIR/tools_check.json" 2>&1 | tee -a "$RUN_LOG"; then
        rc=1
    fi

    log "-- 输入 OTA"
    local ota_rel ota_size ota_sha ota_path
    ota_rel="$(rules_get ota.path)"
    ota_size="$(rules_get ota.size)"
    ota_sha="$(rules_get ota.sha256)"
    ota_path="$ROOT/$ota_rel"
    if [[ ! -f "$ota_path" ]]; then
        log "ERROR OTA 不存在: $ota_path"
        rc=1
    else
        local actual_size
        actual_size="$(stat -c %s "$ota_path")"
        if [[ "$actual_size" != "$ota_size" ]]; then
            log "ERROR OTA 大小不匹配: expected=$ota_size actual=$actual_size"
            rc=1
        else
            log "PASS OTA 大小匹配: $actual_size bytes"
        fi
        if (( HASH_INPUT )); then
            log "-- OTA SHA256（--hash-input，重 I/O）"
            local actual_sha
            actual_sha="$(sha256sum "$ota_path" | awk '{print $1}')"
            if [[ "$actual_sha" != "$ota_sha" ]]; then
                log "ERROR OTA SHA256 不匹配: expected=$ota_sha actual=$actual_sha"
                rc=1
            else
                log "PASS OTA SHA256 匹配"
            fi
        else
            log "SKIP OTA SHA256（默认不做 9GB 重哈希；需要时加 --hash-input）"
        fi
    fi

    log "-- extracted_imgs 哈希清单"
    local sums="$ROOT/extracted_imgs/SHA256SUMS.txt"
    if [[ -f "$sums" ]]; then
        if (( HASH_INPUT )); then
            log "-- 校验 extracted_imgs（--hash-input）"
            if ! ( cd "$ROOT/extracted_imgs" && sha256sum -c SHA256SUMS.txt ) 2>&1 | tee -a "$RUN_LOG"; then
                rc=1
            fi
        else
            log "PASS 找到 extracted_imgs/SHA256SUMS.txt（未重算；--hash-input 可校验）"
        fi
    else
        log "WARN 缺少 extracted_imgs/SHA256SUMS.txt"
    fi

    local rom_ver base_dir
    rom_ver="$(rules_get ota.rom_version)"
    base_dir="$ROOT/baseline/$rom_ver"
    if [[ -d "$base_dir" ]]; then
        log "PASS 基线目录存在: $base_dir"
    else
        log "WARN 基线目录不存在: $base_dir（首次成功构建后记录 mkfs_options 与镜像哈希）"
    fi
    if [[ -d "$ROOT/unpacked" ]]; then
        log "PASS 找到 unpacked/"
    else
        log "WARN 未找到 unpacked/（解包阶段尚未执行；plan/verify 会报告 BLOCKED）"
    fi

    log "-- KernelSU 模式"
    log "ksu_mode=$KSU_MODE"
    if [[ "$KSU_MODE" == "builtin" ]]; then
        if need_dir "$BUILTIN_KERNEL_DIR" "builtin 内核产物目录"; then
            local bf
            for bf in boot.img init_boot.img vendor_boot.img system_dlkm.img vbmeta.img; do
                if ! need_file "$BUILTIN_KERNEL_DIR/$bf" "builtin 镜像"; then
                    rc=1
                fi
            done
            log "PASS builtin 内核产物目录: $BUILTIN_KERNEL_DIR"
        else
            rc=1
        fi
    else
        log "PASS LKM 模式（修补 init_boot；不读取 Part 2 产物）"
    fi

    log "validate: rule_version=$(rules_get rule_version)"
    log "validate: fingerprint=$(rules_get ota.fingerprint)"
    if (( rc != 0 )); then
        log "validate: FAIL"
        return 1
    fi
    log "validate: PASS（工具缺失项以 BLOCKER 报告，不静默忽略）"
    return 0
}

stage_unpack() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local -a parts=()
    if [[ -n "$PARTITIONS" ]]; then
        IFS=',' read -r -a parts <<< "$PARTITIONS"
    else
        mapfile -t parts < <(rules_get repack.partitions)
    fi
    (( ${#parts[@]} > 0 )) || die "unpack 分区列表为空"

    local img_dir="$ROOT/official_4.0.7.0/images"
    local unpacked="$ROOT/unpacked"
    local config_dir="$unpacked/config"
    local rom_ver base_dir extract fsck dump workers
    rom_ver="$(rules_get ota.rom_version)"
    base_dir="$ROOT/baseline/$rom_ver"
    extract="$ROOT/tools/erofs-tools-bin/extract.erofs"
    fsck="$ROOT/tools/erofs-tools-bin/fsck.erofs"
    dump="$ROOT/tools/erofs-tools-bin/dump.erofs"
    workers="${K90_UNPACK_WORKERS:-2}"

    log "== [unpack] 官方镜像解包（分区: ${parts[*]}，workers=$workers，dry-run=$DRY_RUN）"
    log "== 源镜像目录: $img_dir"
    log "== 目标: $unpacked 与基线: $base_dir"
    for x in "$extract" "$fsck" "$dump"; do
        [[ -x "$x" ]] || { log "[k90] ERROR: 缺少可执行工具: $x"; return 3; }
    done
    if (( DRY_RUN )); then
        local p
        for p in "${parts[@]}"; do
            log "DRY-RUN unpack: $extract -i $img_dir/$p.img -x -s -T $workers -o <tmp> ; normalize -> $unpacked/$p ; config -> $config_dir"
        done
        log "unpack: DRY-RUN 完成"
        return 0
    fi
    check_memory || { FAIL_STATUS="BLOCKED"; return 3; }

    mkdir -p "$unpacked" "$config_dir" "$base_dir/mkfs_options" "$base_dir/superblock"
    local manifest="$unpacked/UNPACK_MANIFEST.tsv"
    if [[ ! -f "$manifest" ]]; then
        printf 'partition\timage_sha256\timage_size\ttree_files\tconfig_fs_config_sha256\tconfig_file_contexts_sha256\tconfig_mkfs_options_sha256\n' > "$manifest"
    fi

    local p img tmp tree cfg fc opt
    for p in "${parts[@]}"; do
        img="$img_dir/$p.img"
        [[ -f "$img" ]] || { log "[k90] ERROR: 官方镜像不存在: $img"; return 3; }
        [[ -e "$unpacked/$p" ]] && { log "[k90] ERROR: 目标已存在，拒绝覆盖: $unpacked/$p"; return 2; }
        check_memory || { FAIL_STATUS="BLOCKED"; return 3; }
        log "-- [$p] fsck.erofs"
        "$fsck" "$img" > "$unpacked/.fsck_$p.log" 2>&1 || { log "[k90] ERROR: fsck 失败: $p（见 $unpacked/.fsck_$p.log）"; return 1; }
        log "-- [$p] extract.erofs"
        tmp="$(mktemp -d "$unpacked/.tmp_${p}.XXXXXX")"
        if ! "$extract" -i "$img" -x -s -T "$workers" -o "$tmp" > "$unpacked/.extract_$p.log" 2>&1; then
            log "[k90] ERROR: extract 失败: $p（见 $unpacked/.extract_$p.log）"
            rm -rf -- "$tmp"
            return 1
        fi
        tree="$tmp/$p"
        if [[ ! -d "$tree" ]]; then
            log "[k90] ERROR: 解包布局异常，未找到 $tmp/$p（见 $unpacked/.extract_$p.log）"
            rm -rf -- "$tmp"
            return 1
        fi
        mv -- "$tree" "$unpacked/$p"
        for k in fs_config file_contexts mkfs_options; do
            src="$tmp/config/${p}_${k}"
            dst="$config_dir/${p}_${k}"
            if [[ ! -f "$src" ]]; then
                log "[k90] ERROR: 缺少解包配置: $src"
                rm -rf -- "$tmp"
                return 1
            fi
            mv -- "$src" "$dst"
        done
        cp -- "$config_dir/${p}_mkfs_options" "$base_dir/mkfs_options/${p}_mkfs_options"
        "$dump" -s "$img" > "$base_dir/superblock/${p}_superblock.txt" 2>&1 || log "WARN dump.erofs 失败: $p"
        sha256sum "$img" > "$base_dir/${p}_image.sha256"
        rm -rf -- "$tmp"
        cfg="$(sha256sum "$config_dir/${p}_fs_config" | awk '{print $1}')"
        fc="$(sha256sum "$config_dir/${p}_file_contexts" | awk '{print $1}')"
        opt="$(sha256sum "$config_dir/${p}_mkfs_options" | awk '{print $1}')"
        printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
            "$p" "$(sha256sum "$img" | awk '{print $1}')" "$(stat -c %s "$img")" \
            "$(find "$unpacked/$p" -mindepth 1 | wc -l)" "$cfg" "$fc" "$opt" >> "$manifest"
        log "unpack OK: $p (files=$(find "$unpacked/$p" -mindepth 1 | wc -l))"
    done
    log "unpack: 完成，清单: $manifest"
    return 0
}

stage_plan() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local fstab unpacked out
    fstab="$ROOT/$(rules_get overlay.fstab)"
    unpacked="$ROOT/unpacked"
    out="$RUN_DIR/plan.json"
    local extra=()
    if (( DRY_RUN )); then extra+=(--dry-run); fi
    log "== [plan] 有效 overlay 视图 + 规则匹配（dry-run=$DRY_RUN）"
    "$PYTHON" "$CHECKER" plan --rules "$RULES_FILE" --unpacked "$unpacked" --fstab "$fstab" --out "$out" "${extra[@]}" 2>&1 | tee -a "$RUN_LOG"
}

stage_apply() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local baseline="$ROOT/unpacked"
    local work="$ROOT/out/work"
    local unpacked="$work/unpacked"
    need_dir "$baseline" "基线 unpacked" || return 3
    log "== [apply] 独立工作副本: $unpacked（基线只读: $baseline，dry-run=$DRY_RUN）"
    if (( DRY_RUN )); then
        log "DRY-RUN apply: cp -a $baseline $unpacked"
        log "DRY-RUN apply: $PYTHON $SCRIPT_DIR/k90_apply.py --rules $RULES_FILE --unpacked $unpacked --baseline $baseline --fstab $unpacked/vendor/etc/fstab.qcom --out $work/apply_manifest.json"
        if [[ "$KSU_MODE" == "builtin" ]]; then
            log "DRY-RUN apply: builtin 模式跳过 ksud；Part 2 产物目录 $BUILTIN_KERNEL_DIR"
        else
            log "DRY-RUN apply: ksud boot-patch --kmi android15-6.6 --arch aarch64 -b $ROOT/official_4.0.7.0/images/init_boot.img -o $work/ksu_patch"
        fi
        return 0
    fi
    check_memory || { FAIL_STATUS="BLOCKED"; return 3; }
    case "$work" in
        "$ROOT"/out/work) ;;
        *) die "工作副本路径异常: $work";;
    esac
    if [[ -e "$unpacked" ]]; then
        log "-- 清理旧工作副本: $unpacked"
        rm -rf -- "$unpacked"
    fi
    mkdir -p "$work"
    log "-- 复制基线到工作副本（不修改 unpacked/）"
    cp -a -- "$baseline" "$unpacked"
    log "-- 应用删除/修改/A12/悬空引用清理"
    "$PYTHON" "$SCRIPT_DIR/k90_apply.py" --rules "$RULES_FILE" --unpacked "$unpacked" --baseline "$baseline" \
        --fstab "$unpacked/vendor/etc/fstab.qcom" --out "$work/apply_manifest.json" 2>&1 | tee -a "$RUN_LOG"
    [[ -f "$work/apply_manifest.json" ]] || { log "ERROR apply manifest 未生成"; return 1; }
    if [[ "$KSU_MODE" == "builtin" ]]; then
        log "-- KernelSU builtin：不修补 init_boot，读取 Part 2 外部内核产物"
        local bf
        for bf in boot.img init_boot.img vendor_boot.img system_dlkm.img vbmeta.img; do
            need_file "$BUILTIN_KERNEL_DIR/$bf" "builtin 镜像" || return 3
        done
        local boot_sha init_sha vendor_sha dlkm_sha vbmeta_sha
        boot_sha="$(sha256sum "$BUILTIN_KERNEL_DIR/boot.img" | awk '{print $1}')"
        init_sha="$(sha256sum "$BUILTIN_KERNEL_DIR/init_boot.img" | awk '{print $1}')"
        vendor_sha="$(sha256sum "$BUILTIN_KERNEL_DIR/vendor_boot.img" | awk '{print $1}')"
        dlkm_sha="$(sha256sum "$BUILTIN_KERNEL_DIR/system_dlkm.img" | awk '{print $1}')"
        vbmeta_sha="$(sha256sum "$BUILTIN_KERNEL_DIR/vbmeta.img" | awk '{print $1}')"
        "$PYTHON" - "$work/ksu_builtin.json" "$BUILTIN_KERNEL_DIR" "$boot_sha" "$init_sha" "$vendor_sha" "$dlkm_sha" "$vbmeta_sha" <<'PY'
import json, sys
out, path, boot, init, vendor, dlkm, vbmeta = sys.argv[1:8]
json.dump({"mode": "builtin", "builtin_kernel_dir": path, "boot_sha256": boot, "init_boot_sha256": init, "vendor_boot_sha256": vendor, "system_dlkm_sha256": dlkm, "vbmeta_sha256": vbmeta, "init_boot_patched": False}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
open(out, "a", encoding="utf-8").write("\n")
PY
        log "apply: OK（builtin 模式；工作副本 $unpacked，manifest $work/apply_manifest.json）"
        return 0
    fi
    log "-- KernelSU 资产哈希核对"
    local ksud
    ksud="$("$PYTHON" "$CHECKER" check-kernelsu --lock "$ROOT/rules/kernelsu.lock.json" --root "$ROOT" --out "$RUN_DIR/kernelsu_check.json" --print-ksud 2>&1 | tee -a "$RUN_LOG" | tail -1)"
    [[ -x "$ksud" ]] || { log "ERROR ksud 不可用: $ksud"; return 1; }
    log "-- KernelSU 修补官方 init_boot.img（不触碰 boot.img）"
    local ksud_out="$work/ksu_patch"
    rm -rf -- "$ksud_out"
    mkdir -p "$ksud_out"
    "$ksud" boot-patch --kmi android15-6.6 --arch aarch64 \
        -b "$ROOT/official_4.0.7.0/images/init_boot.img" -o "$ksud_out" 2>&1 | tee -a "$RUN_LOG"
    local patched
    patched="$(find "$ksud_out" -maxdepth 1 -type f -name 'kernelsu_patched_*.img' | head -1)"
    [[ -n "$patched" ]] || { log "ERROR ksud 未生成修补镜像"; return 1; }
    cp -- "$patched" "$work/init_boot_kernelsu.img"
    local off_sha pat_sha boot_sha
    off_sha="$(sha256sum "$ROOT/official_4.0.7.0/images/init_boot.img" | awk '{print $1}')"
    pat_sha="$(sha256sum "$work/init_boot_kernelsu.img" | awk '{print $1}')"
    boot_sha="$(sha256sum "$ROOT/official_4.0.7.0/images/boot.img" | awk '{print $1}')"
    [[ "$off_sha" != "$pat_sha" ]] || { log "ERROR init_boot 修补后哈希未变化"; return 1; }
    "$PYTHON" - "$work/init_boot_patch.json" "$off_sha" "$pat_sha" "$boot_sha" "$ksud" <<'PY'
import json, sys
out, off, pat, boot, ksud = sys.argv[1:6]
json.dump({"official_init_boot_sha256": off, "patched_init_boot_sha256": pat, "official_boot_sha256": boot, "boot_patched": False, "ksud": ksud, "kmi": "android15-6.6", "arch": "aarch64", "mode": "LKM"}, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
open(out, "a", encoding="utf-8").write("\n")
PY
    log "apply: OK（工作副本 $unpacked，manifest $work/apply_manifest.json）"
    return 0
}

stage_repack() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local work="$ROOT/out/work"
    local unpacked="$work/unpacked"
    local manifest="$work/apply_manifest.json"
    need_dir "$unpacked" "apply 工作副本" || return 3
    need_file "$manifest" "apply manifest" || return 3
    local -a parts=()
    if [[ -n "$PARTITIONS" ]]; then
        IFS=',' read -r -a parts <<< "$PARTITIONS"
    else
        mapfile -t parts < <("$PYTHON" - "$manifest" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
print("\n".join(d.get("changed_partitions", [])))
PY
)
    fi
    (( ${#parts[@]} > 0 )) || die "repack 分区列表为空（先执行 apply）"
    local workers mount_point out_dir default_comp default_ts
    workers="$(rules_get repack.workers)"
    mount_point="$(rules_get repack.mount_point)"
    out_dir="$ROOT/$(rules_get repack.out_dir)"
    default_comp="$(rules_get repack.defaults.compression)"
    default_ts="$(rules_get repack.defaults.timestamp)"
    mkdir -p "$out_dir"
    log "== [repack] 调用 repack_erofs.sh（分区: ${parts[*]}，workers=$workers，dry-run=$DRY_RUN）"
    if (( ! DRY_RUN )); then
        check_memory || { FAIL_STATUS="BLOCKED"; return 3; }
    fi
    local p src cfg fc opt out comp ts uuid opts
    for p in "${parts[@]}"; do
        src="$unpacked/$p"
        cfg="$unpacked/config/${p}_fs_config"
        fc="$unpacked/config/${p}_file_contexts"
        opt="$unpacked/config/${p}_mkfs_options"
        out="$out_dir/$p.img"
        comp="$default_comp"
        ts="$default_ts"
        uuid=""
        if [[ -f "$opt" ]]; then
            opts="$("$PYTHON" "$CHECKER" mkfs-options --file "$opt" --format shell)"
            read -r comp ts uuid <<< "$opts"
            [[ -n "$comp" ]] || comp="$default_comp"
            [[ -n "$ts" ]] || ts="$default_ts"
        fi
        if (( DRY_RUN )); then
            log "DRY-RUN repack: $REPACK_SCRIPT -p $p -s $src -o $out -c $cfg -f $fc -w $workers -z ${comp:-<missing>} -T ${ts:-<missing>} -U ${uuid:-<missing>} -m $mount_point"
            continue
        fi
        need_dir "$src" "解包目录" || return 3
        need_file "$cfg" "fs_config" || return 3
        need_file "$fc" "file_contexts" || return 3
        need_file "$opt" "mkfs_options（UUID/压缩/时间戳来源）" || return 3
        [[ -n "$uuid" ]] || { log "[k90] ERROR: 缺少 UUID：$opt 未给出 -U；禁止使用随机 UUID"; return 3; }
        "$REPACK_SCRIPT" -p "$p" -s "$src" -o "$out" -c "$cfg" -f "$fc" -w "$workers" -z "$comp" -T "$ts" -U "$uuid" -m "$mount_point"
        log "repack OK: $out"
    done
    if (( DRY_RUN )); then
        log "repack: DRY-RUN 完成（未执行 mkfs.erofs）"
    else
        local changed init_boot
        changed="$(IFS=,; echo "${parts[*]}")"
        local -a ksu_avb=()
        if [[ "$KSU_MODE" == "builtin" ]]; then
            init_boot="$BUILTIN_KERNEL_DIR/init_boot.img"
            need_file "$init_boot" "builtin 原厂 init_boot" || return 3
            ksu_avb=(--ksu-mode builtin --builtin-dir "$BUILTIN_KERNEL_DIR")
            log "-- KernelSU builtin：使用 $BUILTIN_KERNEL_DIR 的 boot/vendor_boot/system_dlkm/init_boot"
        else
            init_boot="$work/init_boot_kernelsu.img"
            need_file "$init_boot" "KernelSU 修补后的 init_boot" || return 3
        fi
        local -a avb_base=()
        if [[ "$KSU_MODE" != "builtin" && -n "$PARTITIONS" && -f "$out_dir/vbmeta.img" && -f "$out_dir/vbmeta_system.img" ]]; then
            avb_base=(--base-vbmeta "$out_dir/vbmeta.img" --base-vbmeta-system "$out_dir/vbmeta_system.img")
            log "-- 增量 AVB: 以现有 out/repacked/vbmeta*.img 为 base 保留其他已改分区描述符"
        fi
        log "-- AVB 自签重建（flags=0 / SHA256_RSA4096 / do_not_generate_fec）"
        "$PYTHON" "$SCRIPT_DIR/k90_avb.py" build --root "$ROOT" --rules "$RULES_FILE" \
            --official "$ROOT/official_4.0.7.0/images" --repacked "$out_dir" \
            --work "$work/avb" --changed "$changed" --init-boot "$init_boot" \
            --out "$RUN_DIR/avb_build.json" "${ksu_avb[@]}" "${avb_base[@]}" 2>&1 | tee -a "$RUN_LOG"
        log "repack: 完成（EROFS + AVB footer + vbmeta/vbmeta_system）"
    fi
    return 0
}

stage_verify() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local -a arr=()
    if [[ -n "$SCOPES" ]]; then
        IFS=',' read -r -a arr <<< "$SCOPES"
    else
        arr=(overlay dangling init uuid metadata fsck diff avb init_boot repro)
    fi
    local fstab unpacked rom_ver rule_ver base_manifest
    unpacked="$ROOT/out/work/unpacked"
    if [[ ! -d "$unpacked" ]]; then
        unpacked="$ROOT/unpacked"
    fi
    fstab="$unpacked/vendor/etc/fstab.qcom"
    rom_ver="$(rules_get ota.rom_version)"
    rule_ver="$(rules_get rule_version)"
    base_manifest="$ROOT/baseline/$rom_ver/$rule_ver/repacked.sha256"
    local -a changed=()
    if [[ -f "$ROOT/out/work/apply_manifest.json" ]]; then
        mapfile -t changed < <("$PYTHON" - "$ROOT/out/work/apply_manifest.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
for p in d.get("changed_partitions", []):
    print(p)
PY
)
    fi
    local changed_csv=""
    if (( ${#changed[@]} > 0 )); then
        changed_csv="$(IFS=,; echo "${changed[*]}")"
    fi
    local fail=0 blocked=0 s rc
    for s in "${arr[@]}"; do
        log "== [verify:$s]"
        if (( DRY_RUN )); then
            case "$s" in
                overlay) log "DRY-RUN: overlay $fstab / $unpacked" ;;
                dangling) log "DRY-RUN: dangling $unpacked" ;;
                init) log "DRY-RUN: init $unpacked (baseline=$ROOT/unpacked)" ;;
                uuid) log "DRY-RUN: uuid $unpacked vs $ROOT/baseline/$rom_ver/mkfs_options" ;;
                metadata) log "DRY-RUN: metadata $unpacked" ;;
                fsck) log "DRY-RUN: fsck.erofs out/repacked/{$changed_csv}.img" ;;
                diff) log "DRY-RUN: reverse unpack + diff for {$changed_csv}" ;;
                avb) log "DRY-RUN: k90_avb.py verify --changed $changed_csv" ;;
                init_boot) log "DRY-RUN: init_boot KernelSU marker + hash descriptor" ;;
                repro) log "DRY-RUN: $REPRO_SCRIPT --expected $base_manifest --candidate $ROOT/out/repacked" ;;
                *) log "ERROR 未知 verify scope: $s"; fail=1 ;;
            esac
            continue
        fi
        set +e
        rc=0
        case "$s" in
            overlay)
                "$PYTHON" "$CHECKER" overlay --fstab "$fstab" --rules "$RULES_FILE" --unpacked "$unpacked" --out "$RUN_DIR/overlay.json"
                rc=$?
                ;;
            dangling)
                "$PYTHON" "$CHECKER" dangling --rules "$RULES_FILE" --unpacked "$unpacked" --out "$RUN_DIR/dangling.json" --max-print 40
                rc=$?
                ;;
            init)
                "$PYTHON" "$CHECKER" init --rules "$RULES_FILE" --unpacked "$unpacked" --fstab "$fstab" --baseline "$ROOT/unpacked" --out "$RUN_DIR/init.json"
                rc=$?
                ;;
            uuid)
                "$PYTHON" "$CHECKER" uuid --rules "$RULES_FILE" --unpacked "$unpacked" --baseline "$ROOT/baseline/$rom_ver/mkfs_options" --out "$RUN_DIR/uuid.json"
                rc=$?
                ;;
            metadata)
                "$PYTHON" "$CHECKER" metadata --rules "$RULES_FILE" --unpacked "$unpacked" --out "$RUN_DIR/metadata.json"
                rc=$?
                ;;
            fsck)
                local fsck="$ROOT/tools/erofs-tools-bin/fsck.erofs"
                local p img
                for p in "${changed[@]}"; do
                    img="$ROOT/out/repacked/$p.img"
                    if [[ ! -f "$img" ]]; then
                        log "BLOCKED 缺少重打包镜像: $img"
                        rc=3
                        break
                    fi
                    check_memory || { rc=3; break; }
                    "$fsck" "$img" > "$RUN_DIR/fsck_$p.log" 2>&1
                    local frc=$?
                    if (( frc != 0 )); then
                        log "fsck.erofs FAIL: $p (exit=$frc, 日志 $RUN_DIR/fsck_$p.log)"
                        tail -20 "$RUN_DIR/fsck_$p.log" 2>/dev/null || true
                        rc=1
                    else
                        log "fsck.erofs PASS: $p"
                    fi
                done
                ;;
            diff)
                if [[ -z "$changed_csv" || ! -f "$ROOT/out/work/apply_manifest.json" ]]; then
                    log "BLOCKED 缺少 apply manifest/改动分区，无法反向解包 diff"
                    rc=3
                else
                    local extract="$ROOT/tools/erofs-tools-bin/extract.erofs"
                    local rev="$RUN_DIR/reverse_unpacked"
                    rm -rf -- "$rev"
                    mkdir -p "$rev/config"
                    local p tmp ok=1
                    for p in "${changed[@]}"; do
                        check_memory || { ok=0; rc=3; break; }
                        tmp="$(mktemp -d "$RUN_DIR/.rev_${p}.XXXXXX")"
                        if ! "$extract" -i "$ROOT/out/repacked/$p.img" -x -s -T 2 -o "$tmp" > "$RUN_DIR/extract_rev_$p.log" 2>&1; then
                            log "反向解包失败: $p（见 $RUN_DIR/extract_rev_$p.log）"
                            rm -rf -- "$tmp"
                            ok=0
                            rc=1
                            break
                        fi
                        if [[ ! -d "$tmp/$p" ]]; then
                            log "反向解包布局异常: $p"
                            rm -rf -- "$tmp"
                            ok=0
                            rc=1
                            break
                        fi
                        mv -- "$tmp/$p" "$rev/$p"
                        local k
                        for k in fs_config file_contexts mkfs_options; do
                            if [[ -f "$tmp/config/${p}_${k}" ]]; then
                                mv -- "$tmp/config/${p}_${k}" "$rev/config/${p}_${k}"
                            fi
                        done
                        rm -rf -- "$tmp"
                        log "反向解包 OK: $p"
                    done
                    if (( ok )); then
                        "$PYTHON" "$CHECKER" diff --baseline "$ROOT/unpacked" --expected "$unpacked" \
                            --candidate "$rev" --manifest "$ROOT/out/work/apply_manifest.json" \
                            --partitions "$changed_csv" --out "$RUN_DIR/diff.json"
                        rc=$?
                    fi
                fi
                ;;
            avb)
                if [[ -z "$changed_csv" ]]; then
                    log "BLOCKED 缺少改动分区，无法验证 AVB"
                    rc=3
                else
                    local -a avb_ksu=()
                    if [[ "$KSU_MODE" == "builtin" ]]; then
                        avb_ksu=(--ksu-mode builtin --builtin-dir "$BUILTIN_KERNEL_DIR")
                    fi
                    "$PYTHON" "$SCRIPT_DIR/k90_avb.py" verify --root "$ROOT" --rules "$RULES_FILE" \
                        --official "$ROOT/official_4.0.7.0/images" --repacked "$ROOT/out/repacked" \
                        --changed "$changed_csv" --out "$RUN_DIR/avb_verify.json" "${avb_ksu[@]}"
                    rc=$?
                fi
                ;;
            init_boot)
                local off="$ROOT/official_4.0.7.0/images/init_boot.img"
                if [[ "$KSU_MODE" == "builtin" ]]; then
                    local binit="$BUILTIN_KERNEL_DIR/init_boot.img"
                    local bboot="$BUILTIN_KERNEL_DIR/boot.img"
                    if [[ ! -f "$binit" || ! -f "$bboot" ]]; then
                        log "BLOCKED 缺少 builtin init_boot/boot: $BUILTIN_KERNEL_DIR"
                        rc=3
                    else
                        local osha bsha
                        osha="$(sha256sum "$off" | awk '{print $1}')"
                        bsha="$(sha256sum "$binit" | awk '{print $1}')"
                        log "init_boot(builtin): official_sha=$osha builtin_init_sha=$bsha"
                        if [[ "$osha" != "$bsha" ]]; then log "init_boot FAIL: builtin init_boot 不是原厂 stock"; rc=1; fi
                        if grep -aq 'KernelSU' "$binit"; then log "init_boot FAIL: builtin stock init_boot 含 KernelSU 标记"; rc=1; fi
                        if ! grep -aq 'KernelSU' "$bboot"; then log "init_boot FAIL: builtin boot 未找到 KernelSU 标记"; rc=1; fi
                        if ! "$ROOT/tools/bin/avbtool" verify_image --image "$binit" > "$RUN_DIR/init_boot_verify.log" 2>&1; then
                            log "init_boot FAIL: builtin init_boot AVB footer 校验失败（见 $RUN_DIR/init_boot_verify.log）"
                            rc=1
                        fi
                        if (( rc == 0 )); then
                            log "init_boot PASS: builtin 模式使用原厂 stock init_boot，boot 含 KernelSU 标记"
                        fi
                    fi
                else
                    local pat="$ROOT/out/repacked/init_boot.img"
                    if [[ ! -f "$pat" ]]; then
                    log "BLOCKED 缺少重打包 init_boot: $pat"
                    rc=3
                    else
                    local osz psz osha psha
                    osz="$(stat -c %s "$off")"
                    psz="$(stat -c %s "$pat")"
                    osha="$(sha256sum "$off" | awk '{print $1}')"
                    psha="$(sha256sum "$pat" | awk '{print $1}')"
                    log "init_boot: official_size=$osz patched_size=$psz official_sha=$osha patched_sha=$psha"
                    if [[ "$osz" != "$psz" ]]; then log "init_boot FAIL: 大小不一致"; rc=1; fi
                    if [[ "$osha" == "$psha" ]]; then log "init_boot FAIL: 修补后哈希未变化"; rc=1; fi
                    if ! grep -aq 'KernelSU' "$pat"; then log "init_boot FAIL: 修补镜像未找到 KernelSU 标记"; rc=1; fi
                    if grep -aq 'KernelSU' "$off"; then log "init_boot FAIL: 官方镜像异常包含 KernelSU 标记"; rc=1; fi
                    if [[ -e "$ROOT/out/repacked/boot.img" ]]; then log "init_boot FAIL: 不应重打包 boot.img"; rc=1; fi
                    if ! "$ROOT/tools/bin/avbtool" verify_image --image "$pat" > "$RUN_DIR/init_boot_verify.log" 2>&1; then
                        log "init_boot FAIL: avbtool verify_image 失败（见 $RUN_DIR/init_boot_verify.log）"
                        rc=1
                    fi
                    if (( rc == 0 )); then
                        log "init_boot PASS: KernelSU 标记/哈希/AVB footer 校验通过，boot.img 未触碰"
                    fi
                    fi
                fi
                ;;
            repro)
                "$REPRO_SCRIPT" --expected "$base_manifest" --candidate "$ROOT/out/repacked"
                rc=$?
                ;;
            *)
                log "ERROR 未知 verify scope: $s"
                rc=1
                ;;
        esac
        set -e
        log "verify:$s exit=$rc"
        if (( rc == 1 )); then
            fail=1
        elif (( rc != 0 )); then
            blocked=1
        fi
    done
    if (( DRY_RUN )); then
        log "verify: DRY-RUN 完成（未执行检查）"
        return 0
    fi
    if (( fail )); then
        log "verify: FAIL（报告见 $RUN_DIR）"
        return 1
    fi
    if (( blocked )); then
        FAIL_STATUS="BLOCKED"
        log "verify: BLOCKED（缺少解包输入/基线/重打包产物，报告见 $RUN_DIR）"
        return 3
    fi
    log "verify: PASS"
    return 0
}

stage_package() {
    need_file "$RULES_FILE" "规则文件" || return 3
    local manifest="$ROOT/out/work/apply_manifest.json"
    need_file "$manifest" "apply manifest" || return 3
    log "== [package] 生成 fastboot 线刷包（dry-run=$DRY_RUN）"
    local -a pkg_ksu=()
    if [[ "$KSU_MODE" == "builtin" ]]; then
        pkg_ksu=(--ksu-mode builtin --builtin-dir "$BUILTIN_KERNEL_DIR")
    else
        pkg_ksu=(--ksu-mode lkm)
    fi
    if (( DRY_RUN )); then
        log "DRY-RUN package: $PYTHON $SCRIPT_DIR/k90_package.py --root $ROOT --rules $RULES_FILE --manifest $manifest --report $RUN_DIR/package.json ${pkg_ksu[*]}"
        return 0
    fi
    check_memory || { FAIL_STATUS="BLOCKED"; return 3; }
    "$PYTHON" "$SCRIPT_DIR/k90_package.py" --root "$ROOT" --rules "$RULES_FILE" --manifest "$manifest" --report "$RUN_DIR/package.json" "${pkg_ksu[@]}" 2>&1 | tee -a "$RUN_LOG"
    [[ -f "$RUN_DIR/package.json" ]] || { log "ERROR package 报告未生成"; return 1; }
    local pkg_dir
    pkg_dir="$("$PYTHON" - "$RUN_DIR/package.json" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["package_dir"])
PY
)"
    log "-- 禁止命令静态扫描"
    local forbid_re="fastboot -w|erase userdata|format userdata|flashing lock|oem lock|set_active other|--set-active"
    local hit=0 f
    for f in "$pkg_dir/flash_all.sh" "$pkg_dir/flash_all.bat" "$pkg_dir/rollback_all.sh"; do
        if grep -Eq "$forbid_re" "$f"; then
            log "ERROR 禁止命令命中: $f"
            grep -En "$forbid_re" "$f" | tee -a "$RUN_LOG" || true
            hit=1
        fi
    done
    if (( hit )); then
        log "package: FAIL（禁止命令扫描命中）"
        return 1
    fi
    log "package: PASS（禁止命令 0 命中，产物: $pkg_dir）"
    return 0
}

main() {
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --dry-run) DRY_RUN=1; shift ;;
            --root) [[ $# -ge 2 ]] || die "--root 需要参数"; ROOT="$2"; shift 2 ;;
            --rules) [[ $# -ge 2 ]] || die "--rules 需要参数"; RULES_FILE="$2"; shift 2 ;;
            --hash-input) HASH_INPUT=1; shift ;;
            --ksu-mode) [[ $# -ge 2 ]] || die "--ksu-mode 需要参数"; KSU_MODE="$2"; shift 2 ;;
            --builtin-kernel-dir) [[ $# -ge 2 ]] || die "--builtin-kernel-dir 需要参数"; BUILTIN_KERNEL_DIR="$2"; shift 2 ;;
            --partition) [[ $# -ge 2 ]] || die "--partition 需要参数"; PARTITIONS="$2"; shift 2 ;;
            --scope) [[ $# -ge 2 ]] || die "--scope 需要参数"; SCOPES="$2"; shift 2 ;;
            -h|--help) usage; exit 0 ;;
            validate|unpack|plan|apply|repack|verify|package)
                [[ -z "$CMD" ]] || die "只能指定一个子命令"
                CMD="$1"
                shift
                ;;
            *) die "未知参数: $1（见 --help）" ;;
        esac
    done
    [[ -n "$CMD" ]] || { usage >&2; exit 2; }

    require_cmd "$PYTHON"
    require_cmd sha256sum
    require_cmd stat
    require_cmd awk
    [[ -f "$CHECKER" ]] || die "缺少检查器: $CHECKER"
    [[ -f "$REPACK_SCRIPT" ]] || die "缺少 repack_erofs.sh: $REPACK_SCRIPT"
    [[ -f "$REPRO_SCRIPT" ]] || die "缺少复现检查脚本: $REPRO_SCRIPT"

    ROOT="$(realpath -m "$ROOT")"
    if [[ -z "$RULES_FILE" ]]; then
        RULES_FILE="$ROOT/rules/rules.json"
    else
        RULES_FILE="$(realpath -m "$RULES_FILE")"
    fi
    if [[ -z "$KSU_MODE" ]]; then
        KSU_MODE="$("$PYTHON" - "$RULES_FILE" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("ksu_mode", ""))
except Exception:
    print("")
PY
)"
    fi
    KSU_MODE="$(printf '%s' "$KSU_MODE" | tr '[:upper:]' '[:lower:]')"
    KSU_MODE="${KSU_MODE:-lkm}"
    case "$KSU_MODE" in
        lkm|builtin) ;;
        *) die "ksu_mode 必须是 lkm 或 builtin（got $KSU_MODE）" ;;
    esac
    if [[ "$KSU_MODE" == "builtin" ]]; then
        if [[ -z "$BUILTIN_KERNEL_DIR" ]]; then
            BUILTIN_KERNEL_DIR="$("$PYTHON" - "$RULES_FILE" <<'PY'
import json, sys
try:
    print(json.load(open(sys.argv[1], encoding="utf-8")).get("builtin_kernel_dir", ""))
except Exception:
    print("")
PY
)"
        fi
        [[ -n "$BUILTIN_KERNEL_DIR" ]] || die "builtin 模式需要 --builtin-kernel-dir 或 rules.builtin_kernel_dir"
        if [[ "$BUILTIN_KERNEL_DIR" != /* ]]; then
            BUILTIN_KERNEL_DIR="$ROOT/$BUILTIN_KERNEL_DIR"
        fi
        BUILTIN_KERNEL_DIR="$(realpath -m "$BUILTIN_KERNEL_DIR")"
    fi
    TOOLS_LOCK="$(dirname -- "$RULES_FILE")/tools.lock.json"
    WORK_DIR="$ROOT/out/work"
    APPLY_MANIFEST="$WORK_DIR/apply_manifest.json"
    PATCHED_INIT_BOOT="$WORK_DIR/init_boot_kernelsu.img"
    REPACKED_DIR="$ROOT/out/repacked"
    WORK_ROOT="$(realpath -m "$WORK_ROOT")"
    mkdir -p "$WORK_ROOT" || die "无法创建运行目录: $WORK_ROOT"
    RUN_DIR="$WORK_ROOT/$(date -u +%Y%m%dT%H%M%SZ)_${CMD}_$$"
    mkdir -p "$RUN_DIR"
    RUN_LOG="$RUN_DIR/run.log"

    log "== k90_adapt_rom cmd=$CMD dry_run=$DRY_RUN root=$ROOT"
    log "== rules=$RULES_FILE tools_lock=$TOOLS_LOCK"
    log "== ksu_mode=$KSU_MODE builtin_kernel_dir=${BUILTIN_KERNEL_DIR:-n/a}"
    log "== run_dir=$RUN_DIR"
    log "== time=$(date -Is)"
    log "== memory=$(free -m | awk 'NR==2 {printf "total=%sMB used=%sMB available=%sMB", $2, $3, $7}')（系统上限 8GB）"

    case "$CMD" in
        validate) stage_validate ;;
        unpack) stage_unpack ;;
        plan) stage_plan ;;
        apply) stage_apply ;;
        repack) stage_repack ;;
        verify) stage_verify ;;
        package) stage_package ;;
    esac
    log "== 完成: $CMD（现场: $RUN_DIR）"
}

main "$@"
