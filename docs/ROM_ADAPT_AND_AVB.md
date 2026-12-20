# ROM 精简、AVB 合链与分级刷机策略

## 1. 核心目标

- 去除多余预装应用与监测/上报组件，降低常驻进程与后台唤醒。
- 集成可审计的温控策略与开机服务调优，兼顾日常能耗与电池可用容量。
- 工程可复现、可审计、可回滚，确保 `boot`、`init_boot`、`vendor_boot`、`system_dlkm` 与 `vbmeta` 始终成套匹配。

---

## 2. 精简、温控、电池与系统规则（`rules/rules.json`）

- **预装与监测精简（`delete[]` 共 20 项）**：移除广告与上报组件（`systemAdSolution`、`xiaomi.ab`、`misightservice`、`powerinsight`、`qcc`、`perfobserve`、`uireporter`、`contentextension`、`contentcatcher`）、冗余预装与工具（`browser`、`miservice`、`hybrid`、`securityinputmethod`、`xiaomi.type`、`thirdappassistant`、`cleanmaster`、`updater`）以及小区广播及其 overlay。
- **`com.miui.analytics` 留壳禁自启与权限锁定（`mod-a12-analytics-core`）**：保留包壳与外部调用入口避免上层异常，通过开机 oneshot 脚本（`/system_ext/bin/k90_analytics_block.sh`）禁用 4 个自启组件（`AnalyticsReceiver`、`ApkReceiver`、`WakeupService`、`JobSchedulerService`），并用 AppOps 将 **6 项 uid 级位置权限**（`COARSE_LOCATION`、`FINE_LOCATION`、`GPS`、`WIFI_SCAN`、`MONITOR_LOCATION`、`MONITOR_HIGH_POWER_LOCATION`）与 **5 项包级后台/网络权限**（`CHANGE_WIFI_STATE`、`READ_CELL_INFO`、`RUN_IN_BACKGROUND`、`RUN_ANY_IN_BACKGROUND`、`START_FOREGROUND`）设为 `ignore`。
- **温控配置（`mod-a5-thermal-normal`）**：以自定义配置替换 `/odm/etc/thermal-normal.conf`（保留 `mi_thermald` 正常运行，通过规则文件校验原文件与目标文件 SHA256），覆盖 CPU / GPU / 充电 / 亮度等温控节点。
- **电池防老化锁容与开机调优（`mod-k90-boot-tune`）**：通过 `/system_ext/etc/init/k90_boot_tune.rc` 在 `sys.boot_completed=1` 后执行：
  - 停用 `batteryantiaging`（电池防老化锁容服务），同时保留 `batterysecret`、`PowerSaveService`、`mediaeventgatherservice-*` 与 `minetd` 等必要保护服务；
  - 停用低风险监测/转储服务（`misight`、`qccsyshal_aidl-service`、`vendor.qcc-vendor`、`vendor.ss_ramdump`、`traced`、`traced_probes`）并设 `persist.traced.enable=0`；
  - 开启 MGLRU：`/sys/kernel/mm/lru_gen/enabled` = `0x0007`；
  - 配置网络拥塞控制与队列调度：`fq + bbr`（直接写入 `k90_boot_tune.rc`）；
  - 触发 `/system_ext/bin/k90_zram_tune.sh`：内置 `/proc/crypto` 兜底检测、幂等检查、内存安全阈值校验与 `/dev/kmsg` 日志，安全将 ZRAM 在线切换为 `lz4kd + #1 zstd`（12G）多级重压缩。
  - 注：上述网络与 ZRAM 调优已随 ROM 侧 `mod-k90-boot-tune` 原生固化；`/data/adb/service.d/` 下仅需保留 `99_k90_susfs.sh`。
- **`dtbo` 安全关机电压（`avb.hash_image_overrides`）**：以自制 `dtbo_safe.img`（安全关机电压由原厂 `3.35V` 调整为 **`3.10V`**，`cc_para`/`dod_para` 拉平至新机基准）覆盖 `dtbo.img`，保留原厂 salt / footer / `com.android.build.dtbo.fingerprint` 并同步更新 `vbmeta` 中的 `dtbo` 哈希描述符。
- **Google 电池优化豁免精简（`mod-a9-google-sysconfig`）**：精确移除 `/product/etc/sysconfig/google.xml` 中 7 条针对 `com.google.android.gms`、`com.google.ambient.streaming`、`com.google.android.apps.turbo`、`com.android.vending`、`com.google.android.devicelockcontroller` 的 `allow-in-power-save`、`allow-in-power-save-except-idle`、`allow-in-data-usage-save` 豁免项；保留设置向导 2 条 `bg-restriction-exemption` 及位置豁免等非电池标签（`allow-unthrottled-location`: 1、`allow-ignore-location-settings`: 2），使 Google 组件正常受系统省电与 Doze 调度约束。
- **其余系统属性与特性调整**：
  - `mod-a8-cn-google-services`：从 `/product/etc/permissions/cn.google.services.xml` 移除 `cn.google.services` 与 `com.google.android.feature.services_updater`；
  - `mod-a8-colormode`：在 `/product/etc/device_features/annibale.xml` 中设 `support_simplified_colormode=false`；
  - `mod-a7-perfinit`：在 `/system_ext/etc/perfinit.conf` 中设 `comp_algo="lz4"`、`page_cluster=0`（用于系统早期安全起步；开机完成后由 ROM 侧 `k90_boot_tune.rc` 触发 `/system_ext/bin/k90_zram_tune.sh` 在内存安全阈值内在线切换至 `[lz4kd]` + 二级 `[zstd]`）；
  - `mod-a13-mi-ext-*`：在 `mi_ext` 的 `cust_features.xml` / `device_features.xml` 中关闭 `support_cellbroadcast` 与 `support_cellbroadcast_cn`。

> [!WARNING]
> - **双删系统输入法前提**：同时删除 `com.miui.securityinputmethod` 与 `com.xiaomi.type` 仅适用于**已安装第三方输入法的保数据更新**。如需双清/恢复出厂设置或进入安全模式，请先从删除列表移除其中之一，或自行预装备用输入法。
> - **外部二进制需自备或按需跳过**：出于安全与合规原因，本仓库**不提供** `dtbo_safe.img` 与自定义 `thermal-normal.conf` 二进制成品。复用时请基于同版本原厂文件自行修改并更新 `rules/rules.json` 校验哈希，或直接禁用对应规则项。
> - **高阶电池项风险**：`dtbo` 关机电压下调至 `3.10V` 与停用 `batteryantiaging` 属于高阶自定义项；低电量叠加高负载脉冲时可能出现提前硬掉电，建议结合自身电池健康度按需启用。

---

## 3. 内建 KSU (`ksu_mode=builtin`) 合链

`rules/rules.json` 与 `scripts/rom/` 支持 `ksu_mode=builtin` 并关联外部内核产物目录（`builtin_kernel_dir`）：

1. 在 `builtin` 模式下保持原厂纯净 `init_boot.img`（跳过 `ksud` 修补，避免与内建 KSU 冲突）；
2. 从外部内核产物提取 `init_boot` / `vendor_boot` / `system_dlkm` 描述符，更新 `boot` 与 `vbmeta_system` chain 公钥；
3. 签发 `vbmeta_system.img` 与 `vbmeta.img`，执行全链 **17/17 分区** AVB 校验（同时保留 `--ksu-mode lkm` 兼容）。

---

## 4. 分级刷机策略

- **同版本高层包（日常更新内核/模块/精简）**：统一发布目录与单一 `SHA256SUMS`，仅刷写所需的 `_b` 高层分区，绝不触碰 32 个底层固件分区。
- **2 分区增量包（仅更新 `vendor_boot`）**：仅包含 `vendor_boot.img` + `vbmeta.img`，适用于同版本基线下调整 GPU 降压表或 ramdisk 模块，出问题可秒级回滚。
- **全量升级（跨版本 / 处理新包）**：涉及新版本系统（如 `4.0.7.0 → 4.0.8.0`）时，需走全量升级流程——官方全量保数据升级后叠加同版本适配的高层包，或基于新包构建独立的全量升级包。

---

## 5. 脚本说明

| 脚本 | 作用 |
|---|---|
| `scripts/rom/k90_adapt_rom.sh` | 总控入口（支持 `--ksu-mode builtin\|lkm`、`--builtin-kernel-dir`、`--dry-run`） |
| `scripts/rom/k90_apply.py` | 精简、XML/JSON 精确编辑与规则应用引擎 |
| `scripts/rom/k90_avb.py` | 分区 hashtree/hash footer 与 `vbmeta` 合链重签、校验（含 `--dry-run`） |
| `scripts/rom/k90_checks.py` | 规则、悬空引用、metadata、EROFS 与产物一致性校验 |
| `scripts/rom/k90_package.py` | 高层 `_b` 线刷包生成 |
| `scripts/rom/k90_release_bundle.py` | 统一发布包与 2 分区增量包组装 |
| `scripts/kernel/audit_all.sh` | 内核符号基线审计（默认基线 `protected_exports_aarch64_2026_10.txt`） |
