# 模块清单与配置方法（不含任何模块本体）

> 本文档**仅分享模块列表、作用、关键配置与本机 K90 改法**，不包含任何 `.zip` / `.apk` 本体文件。请自行从各项目官方渠道获取。

---

## 一、特色二改与自研配置

### 1. 若晴 Scene LP 二改（8E V8 精简版）
面向 REDMI K90 (`annibale` / SM8750 / HyperOS `OS4.0.7.0` / `6.6.143`) 的最终配置要点：

1. **快速就绪**：`service.sh` 开机等待设置为 `sleep 5`。
2. **包检测命令**：`Scripts/util_func.sh` 使用 `dumpsys package com.omarea.vtools`。
3. **精简失效节点**：3 份 `profile.json` 仅保留 `6.6.143` 上有效的节点（如 `glk_freq_limit_walt`），不包含不存在的 `migt/glk_disable`。
4. **线程亲和性分工**：3 份 `features/cpuset.conf` 设 `in_games = 0`。非游戏场景由 Scene V8（`use_presets=1`, `core_ctl`, 频率上限）与内核 `WALT` 管理；游戏场景由 `AsoulOpt`（`mode=0`）独占线程亲和性绑定，Scene 负责频率、GPU 与温控。
5. **GPU 分场景锁频**：
   - `alias.gpu_max_khz` 指向 `/sys/class/kgsl/kgsl-3d0/max_gpuclk`；
   - `alias.gpu_max_mhz` 指向 **`/sys/class/kgsl/kgsl-3d0/max_clock_mhz`**（可写，且须精确匹配表内频点）；
   - `alias.gpu_idle_timer` 指向 `/sys/class/kgsl/kgsl-3d0/idle_timer`；
   - 日常模式：`mod_percent = 100`、`idle_timer = 64`；
   - 档位上限（对齐 13 档表）：`powersave 684`（`inactive 348`）/ `balance 730`（`inactive 348`）/ `performance 894`（`inactive 348`）/ `fast 1114`（`inactive 448`）/ `common_gaming 1114`（`idle_timer 80`）；
   - 持久化提醒：`/data/data/com.omarea.vtools/files/profile.json` 带有 **`chattr +i`**，更新时需先解锁写入、恢复 `0644` 与属主后重新加锁，并同步模块源目录中的 V8 `profile.json`。
6. **SUSFS 配合原则**：仅配合 `set_sus_path_uid_filter "com.omarea.vtools"` 隐藏外部数据目录 `/sdcard/Android/data/com.omarea.vtools` 与 `/data/media/0/Android/data/com.omarea.vtools`，不隐藏 `/data/data` 与 `/data/user/0`。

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
| **TrickyStore** | Keybox / Attestation | `security_patch.txt` 保持与系统真实补丁日期一致（`OS4.0.7.0`：`system=202611`, `boot=2026-11-01`, `vendor=2026-11-01`） |
| **Yurikey** | Keybox / 辅助隐藏 | 重跑后需核对 `security_patch.txt` 是否仍与系统真实补丁日期一致 |
| **AsoulOpt (Kana)** | 游戏线程亲和性优化 | `mode=0`、`rt=0`，独占游戏线程亲和性绑定（配合 Scene `in_games=0`） |
| **hideSceneport** | eBPF 隐藏 Scene 本地端口 | `PORTS="8788 8765 14731 14754"`；依赖内核 `CONFIG_KALLSYMS_ALL=y` 读取 `/sys/kernel/btf/vmlinux` |

> 内建 `SUSFS` 内核下不安装外挂版 `susfs_guard` 或旧版 `ksu_module_susfs` 模块。
