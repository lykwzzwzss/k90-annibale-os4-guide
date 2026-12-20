# REDMI K90 (`annibale`) HyperOS 4 定制脚本与经验指南

本仓库分享 **最终方案、自动化脚本、精简规则与模块配置方法**，**不包含任何 ROM/内核镜像成品、APK、模块压缩包、签名私钥或设备敏感信息**。

## 适用环境

- **设备**：REDMI K90 (`annibale`, SM8750 / Oryon)
- **系统**：Android 17 / HyperOS `OS4.0.7.0.XPKCNXM`（活动槽位 `_b`，SELinux `Enforcing`）
- **内核基线**：`6.6.143-android15-8` (`ThinLTO + AutoFDO`)，完整 KMI 兼容
- **Root / 隐藏方案**：内建官方 `KernelSU main` + `SUSFS v2.4.0`

## 核心特性

- **ROM 精简、温控与 AVB 合链**：精简 20 项冗余预装与监测/上报组件，`com.miui.analytics` 留壳禁自启并锁定 11 项 AppOps 权限；替换 `/odm/etc/thermal-normal.conf` 温控配置，开机后停用 `batteryantiaging`（电池防老化锁容）及部分诊断服务；`dtbo` 调整为安全关机电压 3.10V；精简 Google 组件省电/流量白名单（`google.xml`），保留位置与设置向导豁免；支持 `ksu_mode=builtin` 与外部内核产物合链签发 `vbmeta.img`，完成 17/17 分区 AVB 校验。
- **分级刷机策略**：同版本更新内核、模块或 GPU 表时，仅刷写必要的 `_b` 高层分区或 `vendor_boot + vbmeta` 2 分区增量包；跨小版本升级时，走独立全量升级流程。
- **内核特性**：基于 `6.6.143`，合入 6 组 F2FS 修复（含 `CVE-2026-139013`）；内建官方 `KernelSU` 与 `SUSFS v2.4.0`；默认 `BBR` + `fq`（另启 `CAKE`）；启用 `KALLSYMS_ALL` 与 `IKHEADERS=m`。
- **ZRAM 多级重压缩**：`vendor_boot` 成对集成 `6.6.143` 的 `zram.ko + zsmalloc.ko`（保持原厂 `node_cache.ko` 共存），内建 `lz4kd` 与 `lz4hc`，启用 `ZRAM_MULTI_COMP` + `ZRAM_TRACK_ENTRY_ACTIME`，默认配置主算法 `[lz4kd]` + 二级重压缩 `#1: [zstd]`。
- **GPU 降压与锁频**：在 `vendor_boot` DTB `0xe8` 组集成 13 档降压表，并在 Scene V8 中对齐频点设置分场景上限与 `idle_timer`，实测日常切应用 `93%` 时间运行在最低档。
- **用户态模块配置**：记录「若晴 Scene LP 二改」与「一键配置 HMA-OSS 黑名单」的配置方法与要点（仅列表与改法，不含模块本体）。

## 目录结构

```text
.
├── docs/
│   ├── KERNEL_AND_SUSFS.md    # 内核特性、SUSFS v2.4.0、ZRAM 多级重压缩与关键实现
│   ├── ROM_ADAPT_AND_AVB.md   # ROM 精简规则、builtin 合链与分级刷机策略
│   ├── GPU_UV_AND_TUNING.md   # 13 档 GPU 降压表、Scene 锁频参数与功耗实测
│   └── MODULES.md             # 模块清单与配置方法（不含本体）
├── rules/
│   ├── README.md              # ROM 规则说明
│   ├── rules.json             # 精简 / 改编 / builtin 合链规则
│   ├── kernelsu.lock.json     # KernelSU 版本锁信息
│   └── tools.lock.json        # 工具链版本锁信息
└── scripts/
    ├── rom/                   # ROM 改编、AVB 合链、校验与打包脚本
    ├── kernel/                # 内核构建、符号审计、vendor_boot/vbmeta 构建与校验脚本
    └── runtime/               # 手机端开机持久化调优脚本模板
```

## 相关仓库

- **HyperCeiler (`annibale` 适配分支)**：[lykwzzwzss/HyperCeiler-annibale](https://github.com/lykwzzwzss/HyperCeiler-annibale)

## 说明与边界

- 刷写 `boot`、`vendor_boot`、`system_dlkm`、`vbmeta` 等分区存在风险，操作前请备好官方全量回滚包。
- 处理新版本官方包（如 `4.0.8.0`）时，需重新核对 `vendor_boot`、DTB、KMI、`vbmeta` 与安全补丁日期，并以全量升级方式完成大/小版本切换。
- 脚本内含参考路径与参数，复用前请按实际环境调整，切勿向公开仓库提交私钥、`keybox.xml` 或官方大镜像。
