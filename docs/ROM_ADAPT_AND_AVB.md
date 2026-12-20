# ROM 精简、AVB 合链与分级刷机策略

## 1. 核心目标

- 去除多余预装应用与监测/上报组件，降低常驻进程与后台唤醒。
- 集成定制温控策略与开机服务调优，兼顾日常能耗与电池可用容量。
- 工程可复现、可审计、可回滚，确保 `boot`、`init_boot`、`vendor_boot`、`system_dlkm` 与 `vbmeta` 始终成套匹配。

## 2. 精简、温控、电池与系统规则（`rules/rules.json`）

- **预装与监测精简（`delete[]` 共 20 项）**：移除广告与上报组件（`systemAdSolution`、`xiaomi.ab`、`misightservice`、`powerinsight`、`qcc`、`perfobserve`、`uireporter`、`contentextension`、`contentcatcher`）、冗余预装与工具（`browser`、`miservice`、`hybrid`、`securityinputmethod`、`xiaomi.type`、`thirdappassistant`、`cleanmaster`、`updater`）以及小区广播及其 overlay。
- **`com.miui.analytics` 留壳禁自启与权限锁定（`mod-a12-analytics-core`）**：保留包壳与外部调用入口，通过开机 oneshot 脚本（`/system_ext/bin/k90_analytics_block.sh`）禁用 4 个自启组件（`AnalyticsReceiver`、`ApkReceiver`、`WakeupService`、`JobSchedulerService`），并用 AppOps 将 **6 项 uid 级位置权限**（`COARSE_LOCATION`、`FINE_LOCATION`、`GPS`、`WIFI_SCAN`、`MONITOR_LOCATION`、`MONITOR_HIGH_POWER_LOCATION`）与 **5 项包级后台/网络权限**（`CHANGE_WIFI_STATE`、`READ_CELL_INFO`、`RUN_IN_BACKGROUND`、`RUN_ANY_IN_BACKGROUND`、`START_FOREGROUND`）设为 `ignore`。
- **温控配置（`mod-a5-thermal-normal`）**：以自定义配置替换 `/odm/etc/thermal-normal.conf`（保留 `mi_thermald` 正常运行，通过规则文件校验原文件与目标文件 SHA256），覆盖 CPU / GPU / 充电 / 亮度等温控节点。
- **电池防老化锁容与开机调优（`mod-k90-boot-tune`）**：通过 `/system_ext/etc/init/k90_boot_tune.rc` 在 `sys.boot_completed=1` 后执行：
  - 停用 `batteryantiaging`（电池防老化锁容服务），同时保留 `batterysecret`、`PowerSaveService`、`mediaeventgatherservice-*` 与 `minetd` 等必要服务；
  - 停用低风险监测/转储服务（`misight`、`qccsyshal_aidl-service`、`vendor.qcc-vendor`、`vendor.ss_ramdump`、`traced`、`traced_probes`）并设 `persist.traced.enable=0`；
  - 开启 MGLRU：`/sys/kernel/mm/lru_gen/enabled` = `0x0007`。
- **`dtbo` 安全关机电压（`avb.hash_image_overrides`）**：以 `dtbo_safe.img`（安全关机电压 **3.10V**）覆盖 `dtbo.img`，保留原厂 salt / footer / `com.android.build.dtbo.fingerprint` 并同步更新 `vbmeta` 中的 `dtbo` 哈希描述符。
- **Google 电池优化豁免精简（`mod-a9-google-sysconfig`）**：精确移除 `/product/etc/sysconfig/google.xml` 中 7 条针对 `com.google.android.gms`、`com.google.ambient.streaming`、`com.google.android.apps.turbo`、`com.android.vending`、`com.google.android.devicelockcontroller` 的 `allow-in-power-save`、`allow-in-power-save-except-idle`、`allow-in-data-usage-save` 豁免项；保留设置向导 2 条 `bg-restriction-exemption` 及位置豁免等非电池标签（`allow-unthrottled-location`: 1、`allow-ignore-location-settings`: 2），使 Google 组件正常受系统省电与 Doze 调度约束。
- **其余系统属性与特性调整**：
  - `mod-a8-cn-google-services`：从 `/product/etc/permissions/cn.google.services.xml` 移除 `cn.google.services` 与 `com.google.android.feature.services_updater`；
  - `mod-a8-colormode`：在 `/product/etc/device_features/annibale.xml` 中设 `support_simplified_colormode=false`；
  - `mod-a7-perfinit`：在 `/system_ext/etc/perfinit.conf` 中设 `comp_algo="lz4"`、`page_cluster=0`；
  - `mod-a13-mi-ext-*`：在 `mi_ext` 的 `cust_features.xml` / `device_features.xml` 中关闭 `support_cellbroadcast` 与 `support_cellbroadcast_cn`。

## 3. 内建 KSU (`ksu_mode=builtin`) 合链

`rules/rules.json` 与 `scripts/rom/` 支持 `ksu_mode=builtin` 并关联外部内核产物目录（`builtin_kernel_dir`）：

1. 在 `builtin` 模式下保持原厂 `init_boot.img`（跳过 `ksud` 修补）；
2. 从外部内核产物提取 `init_boot` / `vendor_boot` / `system_dlkm` 描述符，更新 `boot` 与 `vbmeta_system` chain 公钥；
3. 签发 `vbmeta_system.img` 与 `vbmeta.img`，执行全链 **17/17 分区** AVB 校验（同时保留 `--ksu-mode lkm` 兼容）。

## 4. 分级刷机策略

- **同版本高层包（日常更新内核/模块/精简）**：统一发布目录与单一 `SHA256SUMS`，仅刷写所需的 `_b` 高层分区，避免无关分区写入。
- **2 分区增量包（仅更新 `vendor_boot`）**：仅包含 `vendor_boot.img` + `vbmeta.img`，适用于同版本基线下调整 GPU 降压表或 ramdisk 模块。
- **全量升级（跨版本 / 处理新包）**：涉及新版本系统（如 `4.0.7.0 → 4.0.8.0`）时，需走全量升级流程——官方全量保数据升级后叠加同版本适配的高层包，或基于新包构建独立的全量升级包。

## 5. 脚本说明

- `scripts/rom/k90_adapt_rom.sh`：总控入口（支持 `--ksu-mode builtin|lkm`、`--builtin-kernel-dir`、`--dry-run`）
- `scripts/rom/k90_apply.py`：精简规则应用
- `scripts/rom/k90_avb.py`：AVB 重签与校验（含 `--dry-run`）
- `scripts/rom/k90_checks.py`：规则与产物校验
- `scripts/rom/k90_package.py`：高层 `_b` 线刷包生成
- `scripts/rom/k90_release_bundle.py`：统一发布包与 2 分区增量包组装
- `scripts/kernel/audit_all.sh`：符号基线审计（默认基线 `protected_exports_aarch64_2026_10.txt`）
