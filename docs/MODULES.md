# 模块清单与配置方法（不含任何模块本体）

> [!NOTE]
> 本文档**仅分享模块列表、作用、关键配置与本机 K90 改法**，不包含任何 `.zip` / `.apk` 本体文件。请自行从各项目官方渠道获取。

---

## 一、特色二改与自研配置

### 1. 若晴 Scene LP 二改（8E V8 精简版）

面向 REDMI K90 (`annibale` / SM8750 / HyperOS `OS4.0.7.0` / `6.6.143`) 的最终配置要点：

1. **快速就绪**：`service.sh` 开机等待设置为 `sleep 5`。
2. **包检测命令**：`Scripts/util_func.sh` 使用 `dumpsys package com.omarea.vtools`。
3. **精简失效节点**：3 份 `profile.json` 仅保留 `6.6.143` 上有效的节点（如 `glk_freq_limit_walt`），移除不存在的 `migt/glk_disable`。
4. **线程亲和性分工**：3 份 `features/cpuset.conf` 设 `in_games = 0`。非游戏场景由 Scene V8（`use_presets=1`、`core_ctl`、频率上限）与内核 `WALT` 管理；游戏场景由 `AsoulOpt`（`mode=0`）独占线程亲和性绑定，Scene 负责频率、GPU 与温控。
5. **GPU 分场景锁频**：
   - `alias.gpu_max_khz` 指向 `/sys/class/kgsl/kgsl-3d0/max_gpuclk`；
   - `alias.gpu_max_mhz` 指向 **`/sys/class/kgsl/kgsl-3d0/max_clock_mhz`**（可写，且须精确匹配 OPP 表内频点）；
   - `alias.gpu_idle_timer` 指向 `/sys/class/kgsl/kgsl-3d0/idle_timer`；
   - 日常模式：`mod_percent = 100`、`idle_timer = 64`；
   - 档位上限（对齐 13 档表）：`powersave 684`（`inactive 348`）/ `balance 730`（`inactive 348`）/ `performance 894`（`inactive 348`）/ `fast 1114`（`inactive 448`）/ `common_gaming 1114`（`idle_timer 80`）；
   - **持久化提醒**：`/data/data/com.omarea.vtools/files/profile.json` 带有 **`chattr +i`**，更新时需先解锁写入、恢复 `0644` 与属主后重新加锁，并同步模块源目录中的 V8 `profile.json`。
6. **SUSFS 配合原则**：仅配合 `set_sus_path_uid_filter "com.omarea.vtools"` 隐藏外部数据目录 `/sdcard/Android/data/com.omarea.vtools` 与 `/data/media/0/Android/data/com.omarea.vtools`，**切勿隐藏 `/data/data` 与 `/data/user/0`**（会导致 Scene 数据库闪退）。

---

### 2. 一键配置 HMA-OSS 黑名单（`hma_auto_blacklist`）

- **作用**：自动扫描已安装应用并一键生成 HMA-OSS 隐藏名单，降低手动维护成本。
- **配置要点**：
  1. `exclude.txt` 中保留 `me.weishu.kernelsu`，排除 `Scene` (`com.omarea.vtools`) 与 `FlClash` (`com.follow.clash`)；
  2. 建议在 `action.sh` 中增加兜底逻辑：当 `exclude.txt` 不存在时自动从 `exclude.txt.template` 复制生成。

---

## 二、其余日常模块清单

| 名称 | 作用 | 关键配置要点 |
|---|---|---|
| **Zygisk Next** | Zygisk 运行框架 | `memory-type anonymous`；`enforce-denylist disabled`（`0`），避免与 `kernel_umount` 冲突；`linker builtin` |
| **Vector** | LSPosed 分支框架 | 兼容 Android 17，配合 [HyperCeiler-annibale](https://github.com/lykwzzwzss/HyperCeiler-annibale) 与 `HMA-OSS` |
| **HMA-OSS (Zygisk)** | 应用列表隐藏 | 配合一键黑名单脚本维护名单 |
| **PlayIntegrityFork** | Play Integrity 修复 | 按官方方式更新指纹与配置 |
| **TrickyStore** | Keybox / Attestation | `security_patch.txt` 须与当前 ROM 实际安全补丁日期保持一致（以 `OS4.0.7.0` 为例：`system=202611`、`boot=2026-11-01`、`vendor=2026-11-01`，切勿跨版本硬抄） |
| **Yurikey** | BL 锁与密钥证明隐藏 | 通过 Yurikey 配置解决 BL 解锁态检测（Attestation / Keybox）；重跑后需核对 `security_patch.txt` 是否仍与系统真实补丁日期一致 |
| **AsoulOpt (Kana)** | 游戏线程亲和性优化 | `mode=0`、`rt=0`，独占游戏线程亲和性绑定（配合 Scene `in_games=0`） |
| **hideSceneport** | eBPF 隐藏 Scene 本地端口 | `PORTS="8788 8765 14731 14754"`；依赖内核 `CONFIG_KALLSYMS_ALL=y` 读取 `/sys/kernel/btf/vmlinux` |

> [!TIP]
> 内建 `SUSFS` 内核下**不要**再安装外挂版 `susfs_guard` 或旧版 `ksu_module_susfs` 模块，避免重复挂载与规则打架。

---

## 三、Root 与 BL 锁隐藏方案（四层协同）

本机通过四层协同实现环境隐藏（规则脚本模板见 [`scripts/runtime/99_k90_susfs.sh`](../scripts/runtime/99_k90_susfs.sh)）：

1. **内核层（`KernelSU` + `SUSFS v2.4.0`）**：
   - `ksud feature set selinux_hide 1 && ksud feature save` 持久化 SELinux 隐藏；
   - `hide_sus_mnts_for_non_su_procs 1` 与 `enable_avc_log_spoofing 1` 隐藏非 Root 进程的异常挂载视图与 AVC 日志痕迹；
   - 仅配合 `set_sus_path_uid_filter "com.omarea.vtools"` 隐藏 Scene 外部数据目录（`/sdcard/Android/data/com.omarea.vtools` 与 `/data/media/0/Android/data/com.omarea.vtools`），不隐藏 `/data/data` 与 `/data/user/0`，也不隐藏 `/odm/firmware/`。
2. **框架与挂载层（`Zygisk Next`）**：
   - `memory-type anonymous`、`linker builtin`；
   - `enforce-denylist disabled`（`0`），由 KernelSU `kernel_umount` 统一负责卸载挂载，避免两套机制冲突。
3. **应用列表与本地端口层（`HMA-OSS` + `hideSceneport`）**：
   - 通过 `hma_auto_blacklist` 生成并维护 HMA-OSS 黑名单（保留 `me.weishu.kernelsu`，排除 `Scene` 与 `FlClash`）；
   - `hideSceneport` 基于 eBPF 隐藏 Scene 本地监听端口 `8788 8765 14731 14754`。
4. **BL 锁与密钥证明层（`Yurikey` + `TrickyStore` + `PlayIntegrityFork`）**：
   - 通过 **Yurikey** 配置解决 BL 解锁态检测（Attestation / Keybox）；
   - 配合 **TrickyStore**（`security_patch.txt` 严格对齐系统真实补丁日期）与 **PlayIntegrityFork** 维护完整性验证。
