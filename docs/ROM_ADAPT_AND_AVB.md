# ROM 精简、AVB 合链与安全线刷思路

## 1. 核心目标

- 去除多余预装应用与监测/上报组件，减少驻留进程和后台唤醒。
- 保持工程可复现、可审计、可回滚，**杜绝混刷 `init_boot` / `vbmeta` 或误触底层固件分区**。

## 2. 内建 KSU (`ksu_mode=builtin`) 合链流程

在 `rules/rules.json` 与 `scripts/rom/` 中支持 `ksu_mode=builtin` + 外部内核产物目录（`builtin_kernel_dir`）：

1. 在 `builtin` 模式下跳过对 `init_boot.img` 的 `ksud` 修补，固定使用原厂 `init_boot.img`；
2. 从外部内核产物提取 `init_boot` / `vendor_boot` / `system_dlkm` 描述符，更新 `boot` 与 `vbmeta_system` chain 公钥；
3. 重签 `vbmeta_system.img` 与 `vbmeta.img`，完成全链 **17/17 分区**校验（同时保留 `--ksu-mode lkm` 向后兼容）。

## 3. 安全线刷与增量包策略

- **彻底移除 `MODE=full` 刷写 32 个底层固件的分支**：平时改内核/改模块/改 GPU 表时，线刷脚本（`k90_package.py` 生成的 `flash_all.sh/.bat`）只允许触碰必要的 `_b` 高层分区。
- **统一刷机清单**：合并产物输出到单一目录并生成唯一的 `SHA256SUMS`，避免把 `lineflash` 与内核产物分开放导致误刷。
- **2 分区增量包**：仅改动 `vendor_boot`（例如合并 GPU 降压表）时，可独立打成仅含 `vendor_boot.img` + `vbmeta.img` 的 2 分区增量包（前提是对应版本的 `boot` / 原厂 `init_boot` / `system_dlkm` 已在机上）。
- **跨小版本升级原则**（如 `4.0.7.0 → 4.0.8.0`）：
  - 必须走独立的全量升级流程（推荐：**官方全量保数据升级 → 再刷适配同版本的 5 件套**），切勿将旧版本高层分区直接混刷到新版本上。

## 4. 关键脚本清单

- `scripts/rom/k90_adapt_rom.sh`：总控入口（支持 `--ksu-mode builtin|lkm`、`--builtin-kernel-dir`、`--dry-run`）
- `scripts/rom/k90_apply.py`：精简规则应用
- `scripts/rom/k90_avb.py`：AVB 重签与校验（含 `--dry-run`）
- `scripts/rom/k90_checks.py`：规则与产物校验
- `scripts/rom/k90_package.py`：高层 `_b` 安全线刷包生成（已无 `MODE=full`）
- `scripts/rom/k90_release_bundle.py`：统一发布包 / 2 分区增量包组装
- `scripts/kernel/audit_all.sh`：符号基线审计（默认指向 `protected_exports_aarch64_2026_10.txt`）
