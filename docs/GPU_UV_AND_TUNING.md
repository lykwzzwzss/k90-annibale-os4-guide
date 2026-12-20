# 13 档 GPU 降压表、Scene 锁频与实测功耗

> [!WARNING]
> **切勿直接盲刷本页降压参数！**
> GPU OPP 表强绑定 **芯片熔丝（`speed-bin`）** 与 **个体体质**：
> 1. 刷入前请先确认本机实际命中的 `qcom,speed-bin`（本机为 `0xe8`）；
> 2. 不同 SM8750 个体在相同 `qcom,level` 下的稳定裕量不同，复用时请逐档测试，重点压测 **高负载游戏** 与 **低频→高频瞬时跃迁**，出现花屏、掉驱动或重启应立即回调对应档位电压。

---

## 1. GPU OPP 表集成

- K90 (`Adreno830v2`) 的 GPU OPP 表位于 **`vendor_boot.img` 的 DTB 段**，`qcom,gpu-pwrlevels-2` 通过 `qcom,speed-bin = <0xe8>` 匹配本机熔丝。
- 与 `ZRAM_MULTI_COMP` 共存的打包流程：
  1. 以含 `6.6.143` `zram.ko + zsmalloc.ko` 的 `vendor_boot.img` 为底包，保持 vendor ramdisk 逐字节不变（校验 SHA256 一致）；
  2. 使用 `dtc` 替换 DTB 段中 `0xe8` 组的 `qcom,gpu-pwrlevel@0..12` 与 `qcom,initial-pwrlevel = <0xb>`，保持其余 `speed-bin` 与 FDT 顺序不变；
  3. 重新打包并签发 `vbmeta.img`，执行 AVB 17/17 校验，产出可独立回滚的 **2 分区增量包（`vendor_boot.img` + `vbmeta.img`）**。

### 13 档降压表参数（本机 `0xe8` 组参考）

| 档位 | 频率 (MHz) | `qcom,level` | `qcom,acd-level` |
|---|---:|---:|---|
| `@0` | 1114 | 418 | `0x88295ffd` |
| `@1` | 1050 | 401 | `0x882a5ffd` |
| `@2` | 968 | 257 | `0x882a5ffd` |
| `@3` | 894 | 193 | `0x882a5ffd` |
| `@4` | 818 | 145 | `0x882a5ffd` |
| `@5` | 730 | 130 | `0x882a5ffd` |
| `@6` | 684 | 129 | `0x882c5ffd` |
| `@7` | 640 | 81 | `0xa82e5ffd` |
| `@8` | 520 | 61 | `0xc02e5ffd` |
| `@9` | 448 | 53 | `0xc8285ffd` |
| `@10` | 348 | 51 | 无 |
| `@11` | 248 | 49 | 无 |
| `@12` | 180 | 48 | 无 |

---

## 2. Scene V8 分场景 GPU 锁频参数

- **有效控制节点**：`6.6.143 Adreno830v2` 上 `/sys/class/kgsl/kgsl-3d0/devfreq/max_freq` 为只读，锁频需写入 **`/sys/class/kgsl/kgsl-3d0/max_clock_mhz`**（同步更新 `max_gpuclk` 与 `devfreq/max_freq`），且取值须精确匹配 OPP 表内频点。
- **响应与回落参数**：
  - `mod_percent = 100`（保证升频响应顺畅，不粘低频）
  - `idle_timer = 64`（日常模式加快回落至最低档；游戏模式保持 `80`）
- **分场景上限（对齐 13 档表）**：
  - `powersave`：`684 MHz`（`inactive`: `348 MHz`）
  - `balance`：`730 MHz`（`inactive`: `348 MHz`）
  - `performance`：`894 MHz`（`inactive`: `348 MHz`）
  - `fast`：`1114 MHz`（`inactive`: `448 MHz`）
  - `common_gaming`：`1114 MHz`

---

## 3. 日常切应用功耗实测（酷安 / B站 / 设置）

在插线充电（静止净电流约 `-240 mA`）下采样 `trans_stat` 与 `time_in_state` 增量：

- **GPU 驻留分布**（`酷安 + B站 + 2 次回桌面`，约 16 秒）：
  - `180 MHz`：**`93.0%`**（`15.02 s`）
  - `248 MHz`：`4.7%`（`0.76 s`）
  - `348 MHz`：`2.2%`（`0.36 s`）
  - `448 ~ 1114 MHz`：**`0 ms`**
- **瞬时功耗特征**：打开重度应用瞬间净功率突增约 `2.9–3.6 W`，主要由 `policy0`（0–5 核）冲至 `1152~1996 MHz` 持续 1–2 秒产生，符合“快干完快回落”规律。
- **超大核观察**：`cpu6/7` 在日常轻负载下常保持 `online=1`、`1017 MHz`，绝大部分时间无升频负载。
