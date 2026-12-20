# 内核构建、SUSFS v2.4.0 与 ZRAM 多级重压缩经验

## 1. 基线与核心编译选项

- **基线**：`6.6.143-android15-8`
- **优化**：`ThinLTO`（`--thinlto-jobs=2`）+ `AutoFDO 6.6.142`
- **关键选项**：
  - `CONFIG_KSU=y`（官方 `KernelSU main` 内建 GKI 模式，不修补 `init_boot`）
  - `CONFIG_KSU_SUSFS=y`（`SUSFS v2.4.0`）
  - `CONFIG_KALLSYMS_ALL=y`、`CONFIG_IKHEADERS=m`（支撑 eBPF 工具）
  - `CONFIG_CRYPTO_LZ4KD=y`、`CONFIG_CRYPTO_LZ4HC=y`
  - `CONFIG_ZRAM_MULTI_COMP=y`、`CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y`
  - `CONFIG_DEFAULT_BBR=y`、`CONFIG_NET_SCH_CAKE=y`
- **KMI 与兼容性**：保持完整 KMI 兼容（`6202` / `2026-10 protected 0/0`），原厂 `node_cache.ko` 71/71 符号校验通过并正常共存。
- **文件系统修复**：合入 6 组 F2FS 修复（含 `CVE-2026-139013`）。

## 2. 关键踩坑与修复记录

### 2.1 `disable_seccomp()` 在 `6.6.143` 上的空指针硬复位
- **现象**：管理器启动触发 `escape_with_root_profile()` 时关中断死机/硬复位。
- **根因**：`SUSFS v2.4.0` 补丁在 `disable_seccomp()` 中同时写了 `fake->flags |= PF_EXITING;` 和 `fake->sighand = NULL;`，而 `android15-6.6` 的 `seccomp_filter_release()` 会直接 `spin_lock_irq(&tsk->sighand->siglock)`。
- **修复**：在 `6.6.143` 路径中移除 `fake->sighand = NULL;`，仅保留 `fake->flags |= PF_EXITING;`。

### 2.2 管理器 `Seccomp: 未启用` 提示
- 仅针对 KernelSU 管理器自身进程（设计如此），其他普通应用仍为 `Seccomp: 2`，不会引起环境异常。

### 2.3 内建 `lz4kd` 零 KMI 改动要点
- 采用 `comp + scomp` 双注册（`lz4kd-generic`, `lz4kd-scomp`）。
- 移除多余的 `EXPORT_SYMBOL` 声明后，`Module.symvers` 可与未加 `lz4kd` 的上一版字节级一致。
- **检测脚本注意**：动态注册的加密算法（`lz4kd`）在未选中前不会出现在 `/sys/block/zram0/comp_algorithm` 列表里，因此开机脚本必须检查 **`/proc/crypto`** 而不是 `comp_algorithm`。

### 2.4 `vendor_boot` 方案 A 解锁 `ZRAM_MULTI_COMP`
- 原厂 `vendor_boot` 附带的 `6.6.57` `zram.ko` 缺少 `recompress`，且它是小米定制 `zs_malloc_mi` 的唯一使用者。
- 原厂 `node_cache.ko` 仅导入 6 个标准 `zsmalloc` 符号（全部 71 个导入与 `6.6.143` 完全匹配）。
- 因此在 `vendor_boot` 的 vendor ramdisk 中**成对替换 `6.6.143` 编译的 `zram.ko + zsmalloc.ko`**（不动 `node_cache.ko`），即可无痛解锁 `recomp_algorithm`、`recompress`、`backing_dev`、`writeback`。

### 2.5 管理器黄条与 `selinux_hide` 持久化
- KernelSU 管理器首页的 GKI 黄条可通过修改 `HomeUiState.kt` 中 `showGkiWarning = false` 并用同一签名重编去除。
- `selinux_hide` 需执行 `ksud feature set selinux_hide 1 && ksud feature save` 才会跨重启保留。

## 3. 参考脚本

- 构建与校验脚本位于 `scripts/kernel/`（包括 `audit_all.sh`、`audit_symvers.py`、`build_*_r5.*` 等）。
- 开机持久化规则模板位于 `scripts/runtime/99_k90_susfs.sh` 与 `scripts/runtime/99_k90_tuning.sh`。
