# 13 档 GPU 降压表合并、Scene 锁频与瞬时功耗归因

## 1. 降压表所在位置与合并原则

- K90 (`Adreno830v2`) 的 GPU OPP 表位于 **`vendor_boot.img` 的 DTB 段**（而非 `dtbo`），`qcom,gpu-pwrlevels-2` 节点通过 `qcom,speed-bin = <0xe8>` 匹配本机熔丝。
- 若同时使用 `vendor_boot` 方案 A（配对 `6.6.143` 的 `zram.ko + zsmalloc.ko`），**切勿直接刷回旧的 KonaBess 备份镜像**，否则会冲掉 `zram.ko + zsmalloc.ko` 导致 `ZRAM_MULTI_COMP` 失效。
- **正确做法**：
  1. 以当前带 `6.6.143` `zram/zsmalloc` 的 `vendor_boot.img` 为底包，**严格保留 vendor ramdisk 不动**（校验打包前后 ramdisk SHA256 一致）；
  2. 只用 `dtc` 替换 DTB 段中 `0xe8` 组的 `qcom,gpu-pwrlevel@0..12` 与 `qcom,initial-pwrlevel = <0xb>`（保留其余 5 个 `speed-bin` 与其他 FDT 顺序不变）；
  3. 重新打包并**重签 `vbmeta.img`**，完成 AVB 17/17 校验。

### 13 档 A 表参考参数（`0xe8` 组）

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

## 2. 降压表 ≠ 限频表：配合 Scene V8 锁频

- 降压表只降低对应频率的请求电压，不阻止切换应用瞬间脉冲拉满最高档（`1114 MHz`）。
- 实测在 `6.6.143 Adreno830v2` 上：
  - `/sys/class/kgsl/kgsl-3d0/devfreq/max_freq` 为**只读**；
  - 真正可写的是 **`/sys/class/kgsl/kgsl-3d0/max_clock_mhz`**（同步 `max_gpuclk` 与 `devfreq/max_freq`），且**必须精确匹配表内频点**；
  - 保持 **`mod_percent = 100`**（降到 `75` 会导致轻负载粘在最低频发粘），把 `idle_timer` 从 `80` 收到 **`64`** 加快空闲回落；
  - 分场景上限：`powersave 684`（`inactive 348`）/ `balance 730`（`inactive 348`）/ `performance 894`（`inactive 348`）/ `fast 1114`（`inactive 448`）/ `common_gaming 1114`（`idle_timer 80`）。

## 3. 实测瞬时功耗归因（酷安 / B站 / 设置）

在插线充电（静止净电流约 `-240 mA`）下进行高频采样 + `trans_stat` / `time_in_state` 增量对比：

- **GPU 已被彻底驯服**：整轮 `酷安 + B站 + 2 次回桌面`（约 16 秒）里，GPU 驻留分布为：
  - `180 MHz`：**`93.0%`**（`15.02 s`）
  - `248 MHz`：`4.7%`（`0.76 s`）
  - `348 MHz`：`2.2%`（`0.36 s`）
  - `448 ~ 1114 MHz`：**`0 ms`**
- **瞬时功耗尖峰（相对静止突增 `~2.9–3.6 W`）主因是 CPU**：`policy0`（0–5 核）在应用启动 1–2 秒内冲到 `1152~1996 MHz`（属于正常的“快干完快回落”）。
- **额外观察**：`cpu6/7`（超大核）日常轻负载时仍处于 `online=1`、`1017 MHz` 空挂状态，但 `99.6%` 时间几乎无升频，影响较小。
