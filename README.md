# REDMI K90 (`annibale`) HyperOS 4 定制脚本与经验指南

> [!IMPORTANT]
> 本仓库仅分享 **最终架构方案、自动化脚本、精简规则与模块配置方法**，**不包含任何 ROM/内核镜像成品、APK、模块压缩包、签名私钥、`keybox.xml` 或设备敏感信息**。

---

## 适用基线

| 项目 | 当前验证基线 |
|---|---|
| **设备 / SoC** | REDMI K90 (`annibale`, Qualcomm SM8750 / Oryon, `Adreno830v2`) |
| **系统版本** | Android 17 / HyperOS `OS4.0.7.0.XPKCNXM`（活动槽位 `_b`，SELinux `Enforcing`） |
| **内核基线** | `6.6.143-android15-8`（`ThinLTO` + AOSP `6.6.142` `AutoFDO` profile，完整 KMI 兼容） |
| **Root 与隐藏** | 内建官方 `KernelSU main`（GKI 模式）+ `SUSFS v2.4.0` + `Zygisk Next` + `HMA-OSS` + `TrickyStore` |

---

## 按需使用路线

不需要照搬整套方案，你可以按自己的需求选择以下三种路径之一：

1. **仅抄用户态调优与模块配置（无需编内核、无需重打包 ROM）**
   - 直接阅读 [docs/MODULES.md](docs/MODULES.md) 与 [docs/GPU_UV_AND_TUNING.md](docs/GPU_UV_AND_TUNING.md) 的 Scene V8 部分；
   - 按需套用 `scripts/runtime/` 下的开机持久化脚本模板。
2. **仅做官方 ROM 精简与自签 AVB（保留原厂内核或 LKM KSU）**
   - 阅读 [docs/ROM_ADAPT_AND_AVB.md](docs/ROM_ADAPT_AND_AVB.md) 与 [rules/README.md](rules/README.md)；
   - 使用 `scripts/rom/k90_adapt_rom.sh --ksu-mode lkm` 跑通精简、EROFS 重打包与 AVB 校验。
3. **完整方案（ROM 精简 + 自编 `6.6.143` 内建 KSU/SUSFS 内核 + GPU 13 档降压 + AVB 全链合签）**
   ```text
   1. 编译 6.6.143 内核 (boot / system_dlkm / vendor_boot[zram+zsmalloc])
        ↓
   2. 运行 k90_adapt_rom.sh --ksu-mode builtin --builtin-kernel-dir <内核产物目录>
      （保持原厂 init_boot，同步全部 17 分区 AVB 描述符并签发 vbmeta / vbmeta_system）
        ↓
   3. 同版本按需刷入 _b 高层分区（仅改 GPU 表或 ramdisk 时，只刷 vendor_boot + vbmeta 2 分区增量包）
        ↓
   4. 开机后部署 scripts/runtime/ 持久化脚本与用户态模块配置
   ```

---

## 核心特性速览

- **ROM 精简、温控与 AVB 合链**：精简 20 项冗余预装与监测/上报组件；`com.miui.analytics` 留壳禁自启并锁定 11 项 AppOps 权限；支持替换 `/odm/etc/thermal-normal.conf`、开机停用 `batteryantiaging` 及部分诊断服务、按需覆写安全关机电压 `3.10V` 的 `dtbo`；精确精简 `google.xml` 电池/流量豁免项；支持 `ksu_mode=builtin` 与外部内核产物合链签发 `vbmeta.img`，完成 **17/17 分区** AVB 校验。
- **分级刷机策略**：同版本更新内核、模块或 GPU 表时，仅刷写必要的 `_b` 高层分区或 `vendor_boot + vbmeta` 2 分区增量包，绝不触碰底层固件分区；跨版本升级时走独立全量升级流程。
- **零 KMI 漂移内核**：基于 `6.6.143`（`android15-6.6-2026-10`），合入 6 组 F2FS 上游稳定性/安全修复；内建官方 `KernelSU` 与 `SUSFS v2.4.0`；默认 `BBR` + `fq`（另启 `CAKE`）；启用 `KALLSYMS_ALL` 与 `IKHEADERS=m` 支撑 eBPF 工具。
- **ZRAM 多级重压缩与网络调优**：`vendor_boot` 成对集成 `6.6.143` 编译的 `zram.ko + zsmalloc.ko`（与原厂 `node_cache.ko` 71/71 符号无损共存），内建 `lz4kd` 与 `lz4hc`，开启 `ZRAM_MULTI_COMP` + `ZRAM_TRACK_ENTRY_ACTIME`。系统早期由 `perfinit.conf` 以 `lz4` 起步，开机完成后由 ROM 侧 `mod-k90-boot-tune`（`k90_boot_tune.rc` + `/system_ext/bin/k90_zram_tune.sh`）自动应用 `fq + bbr` 并在内存安全阈值内在线切换为主算法 `[lz4kd]` + 二级重压缩 `#1: [zstd]`（12G）；`/data/adb/service.d/` 仅需保留 `99_k90_susfs.sh`（`99_k90_tuning.sh` 保留为纯用户态参考模板）。
- **GPU 13 档降压与分场景锁频**：在 `vendor_boot` DTB `0xe8` 组集成 13 档降压表，并在 Scene V8 中对齐频点设置分场景上限与 `idle_timer`，日常切应用实测 `93.0%` 时间驻留最低档 `180 MHz`。
- **用户态模块协同**：整理「若晴 Scene LP 二改」「一键配置 HMA-OSS 黑名单」及四层 Root/BL 锁隐藏协同要点（仅配置方法，不含模块本体）。

---

## 文档导航与目录结构

| 文档 / 目录 | 说明 |
|---|---|
| [docs/ROM_ADAPT_AND_AVB.md](docs/ROM_ADAPT_AND_AVB.md) | ROM 精简规则、温控/电池调优、`ksu_mode=builtin` 合链与分级刷机策略 |
| [docs/KERNEL_AND_SUSFS.md](docs/KERNEL_AND_SUSFS.md) | `6.6.143` 内核特性、6 组 F2FS 修复、`SUSFS v2.4.0` 与 ZRAM 多级重压缩 |
| [docs/GPU_UV_AND_TUNING.md](docs/GPU_UV_AND_TUNING.md) | `Adreno830v2` 13 档 GPU 降压表、Scene V8 锁频参数与日常功耗实测 |
| [docs/MODULES.md](docs/MODULES.md) | 日常模块清单、Scene/HMA 二改要点与四层 Root/BL 隐藏方案 |
| [rules/README.md](rules/README.md) | `rules.json`、`kernelsu.lock.json`、`tools.lock.json` 规则与锁定说明 |
| `scripts/rom/` | ROM 改编、EROFS 重打包、AVB 合链校验与发布包组装脚本 |
| `scripts/kernel/` | 内核构建、KMI/WALT 符号审计、`vendor_boot`/`vbmeta` 构建与校验脚本 |
| `scripts/runtime/` | 手机端 `/data/adb/service.d/` 脚本模板（`99_k90_susfs.sh` 必用；`99_k90_tuning.sh` 为未集成 ROM 侧 `mod-k90-boot-tune` 时的用户态备选模板） |

---

## 相关仓库

- **HyperCeiler (`annibale` 适配分支)**：[lykwzzwzss/HyperCeiler-annibale](https://github.com/lykwzzwzss/HyperCeiler-annibale)

---

## 风险提示与使用边界

> [!WARNING]
> - 刷写 `boot`、`vendor_boot`、`system_dlkm`、`dtbo`、`vbmeta` 等分区存在变砖或数据丢失风险，**操作前请务必备好同版本官方全量回滚包并确认当前槽位**。
> - **GPU 降压表（`0xe8` 组）强依赖芯片熔丝（`speed-bin`）与个体体质**；**双删系统输入法仅适用已装第三方输入法的保数据更新**；**`3.10V` 关机电压与停用 `batteryantiaging` 属于高阶可选项**，请先阅读各专题文档中的风险说明再按需启用。
> - 跨版本升级（如 `4.0.7.0 → 4.0.8.0`）时，必须重新核对 `vendor_boot`、DTB、KMI、`vbmeta` 与安全补丁日期，并以全量升级方式完成切换。
> - 脚本中涉及的工作目录与密钥路径均可通过环境变量覆盖，复用前请按实际环境调整，**切勿向公开仓库提交私钥、`keybox.xml` 或官方大镜像**。

## 开源许可

本仓库原创脚本与文档采用 [MIT License](LICENSE) 开源；涉及的第三方上游项目（Linux Kernel、KernelSU、SUSFS、avbtool 等）各自遵循其原开源协议。
