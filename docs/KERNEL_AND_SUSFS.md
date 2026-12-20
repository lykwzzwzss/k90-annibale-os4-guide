# 内核特性、SUSFS v2.4.0 与 ZRAM 多级重压缩

## 1. 基线与核心编译选项

- **基线**：`6.6.143-android15-8`
- **优化**：`ThinLTO`（`--thinlto-jobs=2`）+ `AutoFDO 6.6.142`
- **关键选项**：
  - `CONFIG_KSU=y`（官方 `KernelSU main` 内建 GKI 模式，搭配原厂 `init_boot.img`）
  - `CONFIG_KSU_SUSFS=y`（`SUSFS v2.4.0`）
  - `CONFIG_KALLSYMS_ALL=y`、`CONFIG_IKHEADERS=m`（支撑 eBPF 工具）
  - `CONFIG_CRYPTO_LZ4KD=y`、`CONFIG_CRYPTO_LZ4HC=y`
  - `CONFIG_ZRAM_MULTI_COMP=y`、`CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y`
  - `CONFIG_DEFAULT_BBR=y`、`CONFIG_NET_SCH_CAKE=y`
- **KMI 兼容性**：完整兼容（`6202` / `2026-10 protected 0/0`），原厂 `node_cache.ko` 71/71 符号校验通过并正常共存。
- **文件系统**：合入 6 组 F2FS 修复（含 `CVE-2026-139013`）。

## 2. 关键实现细节

- **`disable_seccomp()` 适配 `6.6.143`**：保留 `fake->flags |= PF_EXITING;` 并避免清空 `fake->sighand`，匹配 `android15-6.6` 的 `seccomp_filter_release()` 锁语义。
- **`Seccomp: 未启用` 提示说明**：管理器首页的该状态仅针对 KernelSU 管理器自身进程，普通应用保持正常 `Seccomp: 2`。
- **`lz4kd` 零 KMI 集成**：采用 `comp + scomp` 双注册（`lz4kd-generic`, `lz4kd-scomp`），去除多余 `EXPORT_SYMBOL` 声明，保持 `Module.symvers` 不变；动态算法需通过 **`/proc/crypto`** 检测。
- **`vendor_boot` 多级重压缩解锁**：在 vendor ramdisk 中成对集成 `6.6.143` 编译的 `zram.ko + zsmalloc.ko`，保留原厂 `node_cache.ko` 不动，提供完整的 `recomp_algorithm`、`recompress`、`backing_dev`、`writeback` 节点。
- **管理器与特性持久化**：使用同一签名重编管理器并将 `showGkiWarning` 设为 `false` 可隐藏 GKI 提示条；`selinux_hide` 通过 `ksud feature set selinux_hide 1 && ksud feature save` 持久化。

## 3. 脚本位置

- 构建与审计脚本：`scripts/kernel/`
- 开机持久化脚本模板：`scripts/runtime/99_k90_susfs.sh`、`scripts/runtime/99_k90_tuning.sh`
