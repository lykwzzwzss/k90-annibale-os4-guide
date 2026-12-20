# 模块清单与特色改法（不含任何模块本体）

> 本文档**仅分享模块列表、用途、关键配置与本机 K90 改法**，不提供任何 `.zip` / `.apk` 本体文件。请自行从各项目官方渠道获取原版。

---

## 一、特色二改与自研配置

### 1. 若晴 Scene LP 二改（8E V8 精简版）
针对 REDMI K90 (`annibale` / SM8750 / HyperOS `OS4.0.7.0` / `6.6.143`) 做了以下适配改造：

1. **开机等待缩短**：
   - 将 `service.sh` 中过长的 `sleep 180` 改为 `sleep 5`，避免重启后长时间调度未就绪。
2. **包名/路径检测修复**：
   - 修正 `Scripts/util_func.sh` 中的检测命令为 `dumpsys package com.omarea.vtools`。
3. **移除不存在的内核节点引用**：
   - 清理 3 份 `profile.json` 中 `6.6.143` 上不存在的 `/sys/module/migt/parameters/glk_disable`（保留仍有效的 `glk_freq_limit_walt`）。
4. **避免与 `AsoulOpt` 互抢游戏线程亲和性**：
   - 将 3 份 `features/cpuset.conf` 的 `in_games` 改为 `0`。
   - 分工原则：**非游戏**由 Scene V8（`use_presets=1`, `core_ctl`, 频率上限）+ 内核 `WALT` 负责；**游戏**由 `AsoulOpt`（`mode=0`）独占线程亲和性绑定，Scene 只管频率/GPU/温控。
5. **GPU 分场景锁频与响应调优（关键踩坑修复）**：
   - **坑 1**：原 `alias.gpu_max_khz` 指向 `/sys/class/kgsl/kgsl-3d0/devfreq/max_freq`，在 `6.6.143 Adreno830v2` 上是**只读**节点！
     - 改法：新增 `gpu_max_mhz` 指向 **`/sys/class/kgsl/kgsl-3d0/max_clock_mhz`**（可写，自动同步 `max_gpuclk` 与 `devfreq/max_freq`），并将 `gpu_max_khz` 指向 `/sys/class/kgsl/kgsl-3d0/max_gpuclk`。
   - **坑 2**：`max_clock_mhz` **严格要求精确匹配当前 GPU OPP 频表中的值**，写不存在的频率会被内核直接忽略。
   - **坑 3**：`/data/data/com.omarea.vtools/files/profile.json` 带有 **`chattr +i`**（防 App 覆盖），修改前需先 `chattr -i`，写完恢复属主/权限（`0644`）后再重新 `chattr +i`，并同步更新模块源目录的 V8 `profile.json`。
   - **坑 4**：不要为了压频率而把 `mod_percent` 砍到 `75`，否则轻滑动画时容易粘在最低频发粘！应保持 **`mod_percent = 100`**，靠 `max_clock_mhz` 硬上限砍掉高压尖峰，并把 `idle_timer` 从 `80` 收到 **`64`** 加快回落。
   - **对齐 13 档降压表（`1114..180 MHz`）推荐档位**：
     - `powersave`：`684 MHz`（`inactive`: `348 MHz`）
     - `balance`：`730 MHz`（`inactive`: `348 MHz`）
     - `performance`：`894 MHz`（`inactive`: `348 MHz`）
     - `fast`：`1114 MHz`（`inactive`: `448 MHz`）
     - `common_gaming`：`1114 MHz`、`mod_percent = 100`、`idle_timer = 80`
6. **SUSFS 避坑**：
   - **不要**隐藏 `/data/data` 或 `/data/user/0`（会导致 Scene 数据库 `SQLITE_CANTOPEN` 闪退）；如需隐藏 Scene 相关目录，仅配合 `set_sus_path_uid_filter "com.omarea.vtools"` 并只隐藏 `/sdcard/Android/data/com.omarea.vtools` 与 `/data/media/0/Android/data/com.omarea.vtools`。

---

### 2. 一键配置 HMA-OSS 黑名单（`hma_auto_blacklist`）
- **作用**：自动扫描已安装的可疑/敏感/Root 相关应用，一键生成 HMA-OSS 的黑名单模板/配置，省去每次装新应用后手工勾选。
- **关键改法与配置策略**：
  1. 维护 `exclude.txt` 白名单排除文件，**务必加入 `me.weishu.kernelsu`**（避免把 KernelSU 管理器误处理或引起异常交互）。
  2. **不要**在 HMA 中隐藏 `Scene` (`com.omarea.vtools`) 或 `FlClash` (`com.follow.clash`)。
  3. **改进建议（待完善项）**：在 `action.sh` 中增加检查——若 `exclude.txt` 不存在则自动从 `exclude.txt.template` 复制一份兜底，避免首次运行漏排。

---

## 二、其余日常模块清单

| 名称 | 作用 | 关键配置要点 |
|---|---|---|
| **Zygisk Next** | Zygisk 运行框架 | `memory-type anonymous`；**保持 `enforce-denylist disabled`（`0`）**，切勿设为 `just_umount`，避免与 `kernel_umount` 冲突导致断开连接；`linker builtin` |
| **Vector** | LSPosed 分支框架 | 兼容 Android 17，配合 `HyperCeiler`、`HMA-OSS` 使用 |
| **HMA-OSS (Zygisk)** | 应用列表隐藏 | 配合上述一键黑名单脚本维护名单 |
| **PlayIntegrityFork** | Play Integrity 修复 | 按官方方式更新指纹/配置 |
| **TrickyStore** | Keybox / Attestation | `security_patch.txt` 必须与系统真实补丁日期一致（`OS4.0.7.0` 为 `system=202611`, `boot=2026-11-01`, `vendor=2026-11-01`） |
| **Yurikey** | 生成 Keybox / 辅助隐藏 | **注意**：重跑后可能把 `security_patch.txt` 覆写为错误日期（例如报 `Tampered Attestation Key(26)`），改回真实日期即可 |
| **AsoulOpt (Kana)** | 游戏线程亲和性优化 | `mode=0`、`rt=0`，独占游戏线程亲和性绑定（配合 Scene `in_games=0`） |
| **hideSceneport** | eBPF 隐藏 Scene 本地端口 | `PORTS="8788 8765 14731 14754"`；依赖内核开启 `CONFIG_KALLSYMS_ALL=y` 读取 `/sys/kernel/btf/vmlinux` |

> **互斥提醒**：内建 `SUSFS` 内核**不要**再安装外挂版 `susfs_guard` LKM 或旧版 `ksu_module_susfs` 模块，两者互斥。
