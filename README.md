# REDMI K90 (`annibale`) HyperOS 4 定制经验与脚本仓库

本仓库仅分享 **方法、经验、自动化脚本、精简规则与模块改法清单**，**不包含任何 ROM/内核镜像成品、APK、模块压缩包、签名私钥或设备敏感信息**。

## 适用环境

- **设备**：REDMI K90 (`annibale`, SM8750 / Oryon)
- **系统**：Android 17 / HyperOS `OS4.0.7.0.XPKCNXM`（活动槽位 `_b`，SELinux `Enforcing`）
- **内核基线**：`6.6.143-android15-8` (`ThinLTO + AutoFDO`)，保持完整 KMI 兼容
- **Root / 隐藏方案**：内建官方 `KernelSU main` + `SUSFS v2.4.0`

## 主要特性概览

- **ROM 精简与安全合链**：去除多余预装与监测/上报组件；支持 `ksu_mode=builtin` 与外部内核产物合链签发 `vbmeta.img`；线刷脚本已移除 `MODE=full` 刷写 32 个底层固件的入口，默认只触碰必要的 `_b` 高层分区。
- **内核强化**：基于 `6.6.143`，合入 6 组 F2FS 修复（含 `CVE-2026-139013`）；内建 `KernelSU` + `SUSFS v2.4.0`（含 `disable_seccomp()` 空指针与多处审计修复）；默认 `BBR` + `fq`（另启 `CAKE`）；启用 `KALLSYMS_ALL` 与 `IKHEADERS=m`。
- **ZRAM 多级重压缩**：`vendor_boot` 成对替换 `6.6.143` 的 `zram.ko + zsmalloc.ko`（原厂 `node_cache.ko` 71/71 符号校验通过保持不动），内建 `lz4kd` 与 `lz4hc`，开启 `ZRAM_MULTI_COMP` + `ZRAM_TRACK_ENTRY_ACTIME`，运行配置为主 `[lz4kd]` + 二级 `#1: [zstd]`。
- **GPU 降压与日常锁频**：在 `vendor_boot` DTB `0xe8` 组并入 13 档降压表，并在 Scene V8 中对齐频点设置分场景上限与 `idle_timer`，实测日常切应用 `93%` 时间停在最低档。
- **特色用户态模块改法**：重点记录「若晴 Scene LP 二改」与「一键配置 HMA-OSS 黑名单」的改法思路（不含模块本体）。

## 目录导航

```text
.
├── docs/
│   ├── KERNEL_AND_SUSFS.md    # 内核构建、SUSFS v2.4.0、ZRAM 多级重压缩与避坑记录
│   ├── ROM_ADAPT_AND_AVB.md   # ROM 精简规则、vendor_boot 方案 A、AVB 合链与安全线刷
│   ├── GPU_UV_AND_TUNING.md   # 13 档 GPU 降压表合并、Scene GPU 锁频与实测功耗归因
│   └── MODULES.md             # 模块清单与改法（仅列表与改法，不含本体）
├── rules/
│   ├── README.md              # ROM 规则说明
│   ├── rules.json             # 精简 / 改编 / builtin 合链规则
│   ├── kernelsu.lock.json     # KernelSU 版本锁信息
│   └── tools.lock.json        # 工具链版本锁信息
└── scripts/
    ├── rom/                   # ROM 改编、AVB 合链、校验、安全打包脚本
    ├── kernel/                # 内核构建、符号审计、vendor_boot/vbmeta 构建与校验脚本
    └── runtime/               # 手机端开机调优脚本模板（SUSFS / BBR / ZRAM）
```

## 免责声明与安全边界

- 刷写 `boot`、`vendor_boot`、`system_dlkm`、`vbmeta` 等分区存在变砖与数据丢失风险，请务必提前保留官方全量回滚包并确保已理解 AVB 校验链。
- 跨小版本升级（如 `4.0.7.0 → 4.0.8.0`）**不能**直接混刷旧版本的高层分区，需重新核对 `vendor_boot`、DTB、KMI、`vbmeta` 与安全补丁日期。
- 仓库内脚本含少量本地目录/名称占位或参考实现，复用前请按你的实际环境修改路径与签名配置；**切勿向公开仓库提交私钥、`keybox.xml` 或官方大镜像**。
