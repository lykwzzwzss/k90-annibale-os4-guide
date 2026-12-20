# 内核特性、SUSFS v2.4.0 与 ZRAM 多级重压缩

## 1. 基线与核心编译选项

- **基线**：`6.6.143-android15-8`（AOSP `android15-6.6-2026-10_r6`）
- **编译优化**：`ThinLTO`（`--thinlto-jobs=2`）+ 沿用 AOSP `6.6.142` 官方 `AutoFDO` profile（`kernel.afdo`）
- **关键选项**：
  - `CONFIG_KSU=y`（官方 `KernelSU main` 内建 GKI 模式，搭配原厂纯净 `init_boot.img`）
  - `CONFIG_KSU_SUSFS=y`（`SUSFS v2.4.0`）
  - `CONFIG_KALLSYMS_ALL=y`、`CONFIG_IKHEADERS=m`（支撑 `hideSceneport` 等 eBPF 工具）
  - `CONFIG_CRYPTO_LZ4KD=y`、`CONFIG_CRYPTO_LZ4HC=y`
  - `CONFIG_ZRAM_MULTI_COMP=y`、`CONFIG_ZRAM_TRACK_ENTRY_ACTIME=y`
  - `CONFIG_DEFAULT_BBR=y`（默认拥塞控制 `bbr`）、`CONFIG_NET_SCH_CAKE=y`
- **KMI 兼容性**：完整零漂移兼容（`6202` 符号全通过 / `2026-10 protected 0/0`），`WALT`（297/297）与原厂 `node_cache.ko`（71/71）符号校验通过并正常共存。
- **文件系统（6 组 F2FS 上游修复）**：仅改动 `fs/f2fs/{data,node,super}.c`，无新增导出符号或 hook 变动：
  1. `7000891d025b`（mainline `a64a3fec11e7`）+ `c0ee298e90e8`：压缩文件强制 out-place 更新与空压缩文件 pin 守卫；
  2. `daf5987d2c48`：校验 SIT/NAT bitmap 边界；
  3. `9b862bcedc1b`：丢失 inode block 时正确返回 `-EIO`；
  4. `9dde888b2260`：正确释放已移除的 xattr node；
  5. `d524abf8d9e7`：在 cache lock 保护下读取 `ino`；
  6. `233605707409`：同步更新 superblock CRC。

---

## 2. 关键实现细节

- **`disable_seccomp()` 适配 `6.6.143`**：保留 `fake->flags |= PF_EXITING;` 并避免清空 `fake->sighand`，匹配 `android15-6.6` 的 `seccomp_filter_release()` 锁语义。
- **`Seccomp: 未启用` 提示说明**：管理器首页的该状态仅针对 KernelSU 管理器自身进程，普通应用仍保持正常 `Seccomp: 2`。
- **`lz4kd` 零 KMI 集成**：采用 `comp + scomp` 双注册（`lz4kd-generic`、`lz4kd-scomp`），移除上游 8 处多余 `EXPORT_SYMBOL` 声明，保持 `Module.symvers` 与基线逐字节一致；动态注册算法需通过 **`/proc/crypto`** 检测，而不能只看 `comp_algorithm` 初始输出。
- **`vendor_boot` 多级重压缩解锁与运行时切换**：
  - 在 vendor ramdisk 中成对集成 `6.6.143` 编译的 `zram.ko + zsmalloc.ko`，保留原厂 `node_cache.ko` 不动，完整暴露 `recomp_algorithm`、`recompress`、`backing_dev`、`writeback` 节点；
  - 系统启动早期由 `perfinit.conf` 以 `lz4` 起步，开机完成后由 ROM 侧 `mod-k90-boot-tune`（`k90_boot_tune.rc` 触发 `/system_ext/bin/k90_zram_tune.sh`，内置 `/proc/crypto` 兜底、幂等检查、内存安全阈值校验与 `/dev/kmsg` 日志）在线切换为主算法 `[lz4kd]` + 二级重压缩 `#1: [zstd]`（12G），同时在 `k90_boot_tune.rc` 中应用 `fq + bbr`。
  - 未刷入改版 ROM（仅单独使用内核）时，也可通过 [`scripts/runtime/99_k90_tuning.sh`](../scripts/runtime/99_k90_tuning.sh) 在 `/data/adb/service.d/` 下实现同等运行时调优。
- **管理器与特性持久化**：使用同一签名重编管理器并将 `showGkiWarning` 设为 `false` 可隐藏 GKI 提示条；`selinux_hide` 通过 `ksud feature set selinux_hide 1 && ksud feature save` 持久化。

---

## 3. 脚本位置

- 构建、打包与审计脚本：`scripts/kernel/`（路径均支持通过 `WS` / `ROM` 等环境变量覆写）
- 开机持久化脚本模板：[`scripts/runtime/99_k90_susfs.sh`](../scripts/runtime/99_k90_susfs.sh)（放于 `/data/adb/service.d/`）；[`scripts/runtime/99_k90_tuning.sh`](../scripts/runtime/99_k90_tuning.sh)（未并入 ROM 侧 `mod-k90-boot-tune` 时的用户态备选模板）
