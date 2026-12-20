# K90 可复现自动化流水线 — 规则与使用说明（0.2.0 离线闭环）

本目录与 `scripts/k90_adapt_rom.sh` 是 `docs/HYPEROS_LINUX66_MASTER_PLAN.md`「可复现自动化流水线」章节的离线实现。
0.2.0 已实现 `validate / unpack / plan / apply / repack / verify / package` 全链路（全程离线、不刷机）：apply 在 `out/work/unpacked` 工作副本执行，repack 生成 EROFS + AVB footer 并自签 `vbmeta`/`vbmeta_system`，verify 覆盖反向解包 diff/AVB/KernelSU/哈希复现，package 生成 fastboot 线刷包；rom_006 起支持 `dtbo` 等 hash-image override 与 package 的 `dtbo_b` 刷入。当前默认 `ksu_mode=builtin`，消费 Part 2 外部内核产物；显式 `--ksu-mode lkm` 可回到修补 init_boot 的旧流程。

## 1. 文件清单

| 文件 | 作用 |
|---|---|
| `rules/rules.json` | 主规则：版本范围、删除/修改/保留、overlay 优先级、悬空引用类别、AVB 策略、KernelSU 指向、repack 参数、复现要求、线刷包约束 |
| `rules/tools.lock.json` | 固定工具路径、SHA256、版本与缺失 blocker（erofs-utils、payload-dumper-go 等） |
| `rules/kernelsu.lock.json` | KernelSU 版本锁定（v3.3.2 / LKM / init_boot）与产物哈希占位 |
| `scripts/k90_adapt_rom.sh` | 统一入口：`validate / plan / apply / repack / verify / package` |
| `scripts/k90_checks.py` | 检查核心（仅 Python 标准库）：overlay、plan、悬空引用、init、uuid、工具锁、规则校验 |
| `scripts/k90_check_reproducible.sh` | 哈希复现检查（记录/校验 sha256 清单） |
| `scripts/k90_package.py` | 线刷包生成：仅高层 _b 分区，无 firmware；支持 LKM / builtin |
| `scripts/k90_release_bundle.py` | 组装 r5+r5_kb 终态统一包与 2 分区增量包，并做 AVB 全链验证 |

原有 `scripts/repack_erofs.sh`、`scripts/roundtrip_test.sh`、计划文档均未改动；本流水线通过显式参数调用 `repack_erofs.sh`。

## 2. 快速开始（轻量自检）

以下命令在 `rom/` 下执行，不触发重任务：

```bash
shellcheck -x scripts/k90_adapt_rom.sh scripts/k90_check_reproducible.sh
bash -n scripts/k90_adapt_rom.sh scripts/k90_check_reproducible.sh
python3 -m py_compile scripts/k90_checks.py
python3 -m json.tool rules/rules.json >/dev/null

bash scripts/k90_adapt_rom.sh --dry-run validate
bash scripts/k90_adapt_rom.sh --dry-run plan
bash scripts/k90_adapt_rom.sh --dry-run repack --partition product,vendor
bash scripts/k90_adapt_rom.sh --dry-run verify
```

退出码：`0` 成功；`1` 校验失败；`2` 参数/环境错误；`3` BLOCKED（缺少输入/基线）。

每次运行在 `out/adapt/<UTC时间>_<子命令>_<pid>/` 下保留 `run.log`、检查 JSON 报告与失败现场（`FAILURE.txt` 或 `NOT_IMPLEMENTED.txt`）。

## 3. 阶段说明

| 子命令 | 状态 | 行为 |
|---|---|---|
| `validate` | 已实现 | 规则结构与版本范围、工具锁 SHA256/版本、OTA 大小（`--hash-input` 才重算 SHA256）、`extracted_imgs/SHA256SUMS.txt`、基线目录提示 |
| `unpack` | 已实现 | 从 `official_4.0.7.0/images/<分区>.img` 解包到 `unpacked/<分区>`，生成 `unpacked/config/<分区>_{fs_config,file_contexts,mkfs_options}`，并记录 `baseline/<rom_version>/mkfs_options`、superblock、镜像哈希；默认 workers=2，执行前做内存门禁 |
| `plan` | 已实现（需已解包） | 解析 `unpacked/vendor/etc/fstab.qcom` 的 overlay lowerdir，按 `mi_ext > mi_product > pangu > system` 定位最高优先级来源，输出删除/保留计划与规则未命中错误 |
| `apply` | 已实现 | 复制基线到 `out/work/unpacked`；删除/XML/JSON 选择器编辑、A12 开机 oneshot、`init-boot-tune` 开机动作、`file-replace` 精确替换、悬空引用清理、metadata 断言；LKM 模式修补 `init_boot`，builtin 模式跳过 ksud 并校验 Part 2 产物 |
| `repack` | 已实现 | 从工作副本 `mkfs_options` 读取原厂 `-z/-T/-U` 调用 `repack_erofs.sh`；对改动分区 `avbtool add_hashtree_footer --do_not_generate_fec`，自签 `vbmeta`/`vbmeta_system` 并计算 digest |
| `verify` | 已实现 | overlay / dangling / init / uuid / metadata / fsck / 反向 diff / avb / init_boot / repro，任一 fail 即失败；缺少输入为 BLOCKED |
| `package` | 已实现 | `images/`（改动分区+dtbo+init_boot+vbmeta*；builtin 另含 boot/vendor_boot/system_dlkm）+ `flash_all.sh/.bat` + `rollback_all.sh` + `SHA256SUMS` + `flash_manifest.json`；不包含 firmware；禁止命令扫描 |

`--dry-run` 只打印计划/命令，不执行重任务。

## 4. 规则字段与版本范围

`rules.json` 顶层字段：`schema_version`、`rule_version`、`ksu_mode`、`builtin_kernel_dir`、`ota`、`applies_to`、`overlay`、`delete`、`modify`、`keep`、`dangling_refs`、`init_services`、`avb`、`kernelsu`、`repack`、`reproducibility`、`flash_package`。

- `ksu_mode`：`builtin`（默认）或 `lkm`；也可用 `--ksu-mode` 或 `K90_KSU_MODE` 覆盖。
- `builtin_kernel_dir`：builtin 模式的外部内核产物目录，需含 `boot.img`、`init_boot.img`、`vendor_boot.img`、`system_dlkm.img`、`vbmeta.img`；当前指向 `../kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5_kb_final`。

- **版本范围**：`applies_to.rom_version_range`（min/max_exclusive）、`rom_versions`、`ota_filename_globs`。OTA 文件名或版本不在范围内，`validate` 直接失败；跨版本（如 OS4.0.8.0）必须显式更新规则，不静默套用。
- **删除项**：`delete[]` 每项带 `id`、`package`/`process`/`path`/`expect_paths`、`reason`、`source`、`status`。有 `expect_paths` 的按路径在有效视图定位；无路径的标记为 `needs_package_scan`，`plan` 会报错要求补全（依赖 `aapt2`，已在 `rom/tools/bin/` 补齐）。
- **修改项**：`modify[]` 已补全选择器：A7 `perfinit.conf`（`comp_algo=lz4` + `page_cluster=-1→0`）、A8 两项（`cn.google.services.xml` 删 2 feature；`annibale.xml` `support_simplified_colormode=false`）、A9 `google.xml` 精确删除 7 行并校验保留 2 行设置向导与位置豁免、A13 两处 `support_cellbroadcast*`、A12 `com.miui.analytics` 开机 oneshot 阻断方案；A13 `com.miui.misightservice` 同时删除 `/product/app/MiSightServiceCn` 与 `/system_ext/app/MiSightService` 两副本。rom_005 新增：A12 权限锁定扩展为 6 个 uid 级位置权限 + 5 个包级权限；`mod-k90-boot-tune` 在 `sys.boot_completed=1` 停用 6 个低风险 native 服务、关闭 traced、写 `lru_gen/enabled=0x0007`；`mod-a5-thermal-normal` 用 `file-replace` 替换 `/odm/etc/thermal-normal.conf` 并校验源/原文件 SHA256。rom_006 追加：`mod-k90-boot-tune.actions.stop` 增加 `batteryantiaging`（不动 `batterysecret`/`PowerSaveService`/`mediaeventgatherservice-*`/`minetd`）；`avb.hash_image_overrides` 将 `rules/assets/dtbo_safe.img` 复制为 `out/repacked/dtbo.img` 并更新 `vbmeta` 的 `dtbo` hash descriptor。
- **保留项**：`keep[]` 分组列出永久红线、安全链、白名单、A13 残留权限文件等；与 `delete` 的包名重叠会在 `validate` 报 ERROR。
- **来源标注**：`source` 取 `debloat-v10`、`reference-analysis`、`official`、`audit`；参考包只作方法参考，不作为安全依据。

## 5. 有效 overlay 视图解析（fstab lowerdir）

`plan`/`overlay` 读取 `unpacked/vendor/etc/fstab.qcom` 中 `type=overlay` 的条目，解析 `lowerdir=`（冒号分隔），按 fstab 挂载点做最长前缀匹配，把目标路径映射到各 lowerdir 候选，并按规则优先级 `mi_ext > mi_product > pangu > system` 排序：

```bash
python3 scripts/k90_checks.py overlay --fstab unpacked/vendor/etc/fstab.qcom \
  --rules rules/rules.json --unpacked unpacked --target /system/app/Joyose
```

输出每个候选的来源分区、是否存在与 effective 项。若 fstab 中 lowerdir 顺序与规则优先级不一致，会打印 WARN（需要人工核对 fstab 或规则）。

删除规则要求**所有 lowerdir 都没有该目标**：`plan` 的 `copies_in_all_lowerdirs` 列出全部命中副本，apply 必须逐层删除；`pangu` 不拆，若拆必须同步清 fstab lowerdir 并验证 Joyose/NFC/TMS/SystemHelper。

## 6. 悬空引用扫描

`k90_checks.py dangling` 遍历 `unpacked/<分区>/`，用 `delete[]` 的包名/进程/路径 basename 作为 token 匹配以下类别（类别定义见 `rules.json → dangling_refs.categories`）：

| 类别 | 典型路径（相对分区根） | 默认级别 |
|---|---|---|
| privapp_permissions | `etc/permissions/*.xml` | fail |
| preinstalled_packages | `etc/sysconfig/preinstalled-packages*.xml` | report |
| removable_apk_info | `etc/removable_apk_info.xml` | report |
| device_features | `etc/device_features/*.xml` | report |
| cloud_control | `etc/cloud_control/*.json` | fail |
| perf_pkgconfig | `etc/perf_pkgconfig.xml` | report |
| power_save_conf | `etc/power-save-conf.xml`、`etc/sysconfig/power-save-conf.xml` | report |
| audio_whitelist | `etc/audio_cloud_control_white_list.xml` | report |
| telephony_packages | `etc/telephony_packages.xml`、`etc/sysconfig/*telephony*.xml` | report |
| seapp_contexts | `etc/selinux/*seapp_contexts` | fail |
| app_link_whitelist | `etc/sysconfig/xiaomi_app_link_whitelist.xml` | report |
| shareduid_allowlist | `etc/sysconfig/package-shareduid-allowlist*.xml` | report |
| init_rc | `etc/init/*.rc`、`etc/init/**/*.rc` | report |
| fs_config / file_contexts | `unpacked/config/<分区>_fs_config`、`_file_contexts` | fail |

第一阶段只扫描报告，`auto_clean=false`；`fail` 级残留必须修复或显式豁免后才能 `verify` 通过。报告写入 `out/adapt/<run>/dangling.json`。

## 7. init service 对已删二进制的检查

`k90_checks.py init` 解析 `etc/init/**/*.rc` 的 `service <name> <binary>`：

- binary 不在有效视图/任何 lowerdir → `missing_binary`（fail）；
- 行内出现已删包名/进程/路径 token → `deleted_token_reference`（fail）。

删除二进制必须同步删除或禁用对应 service 定义（参考包的 `vendor.ss_ramdump`、`vendor.diag.tcpdump` 等残留即反例）。

## 8. UUID / 压缩 / 时间戳保留与基线

`repack` 从 `unpacked/config/<分区>_mkfs_options` 读取原厂 `-z`、`-T`、`-U`，禁止使用随机 UUID；`verify --scope uuid` 将当前值与 `baseline/<rom_version>/mkfs_options/` 对比，任一变化即 fail。

首次解包后记录原厂参数（轻量文件复制，可纳入版本管理）：

```bash
mkdir -p baseline/OS4.0.7.0.XPKCNXM/mkfs_options
cp unpacked/config/*_mkfs_options baseline/OS4.0.7.0.XPKCNXM/mkfs_options/
```

若基线不存在，`verify` 报 BLOCKED 而不是假装通过。

## 9. 哈希复现检查

同一 OTA + 同一规则版本 + 同一工具版本重跑应得到相同镜像哈希。首次成功构建后记录清单：

```bash
scripts/k90_check_reproducible.sh \
  --record baseline/OS4.0.7.0.XPKCNXM/0.1.0-skeleton/repacked.sha256 \
  --candidate out/repacked
```

之后 `verify --scope repro` 自动比对 `baseline/<rom_version>/<rule_version>/repacked.sha256` 与 `out/repacked/`；不一致退出 1，清单不存在退出 3（BLOCKED）。
`--record` 默认拒绝覆盖已存在清单，需显式 `--force`。

## 10. 接入 repack_erofs.sh

`repack` 子命令不手写临时参数，按 `rules.json → repack` 与 `mkfs_options` 组装命令：

```bash
scripts/repack_erofs.sh -p <分区> -s unpacked/<分区> -o out/repacked/<分区>.img \
  -c unpacked/config/<分区>_fs_config \
  -f unpacked/config/<分区>_file_contexts \
  -w 2 -z <原厂 -z> -T <原厂 -T> -U <原厂 -U> -m /
```

- 分区列表默认取 `repack.partitions`，可用 `--partition a,b` 覆盖。
- `workers` 固定默认 2（低内存）；`-m /` 与生成的 file_contexts 路径格式一致。
- 非 dry-run 执行前检查 `free -m` 可用内存，低于 2048MB 返回 BLOCKED；系统整体内存上限 8GB，一次只跑一个重任务。
- `repack_erofs.sh` 输出纯 EROFS；随后流水线对改动分区加 hashtree footer（`--do_not_generate_fec`）并重建 `vbmeta_system`/`vbmeta`（`flags=0`、`SHA256_RSA4096`、同步 chain 公钥与 `init_boot` hash 描述符）。
- 完整闭环仍可用原有 `scripts/roundtrip_test.sh <分区>` 做二次解包/权限/SELinux 对比，本流水线未改动它。

## 11. 线刷包生成约束（package 阶段规范）

`package` 已实现，约束固化在 `rules.json → flash_package`：

- 成品是 **fastboot 线刷包**，不是 recovery 卡刷 zip；`images/` 放分区镜像。LKM 模式：`init_boot` 为 KernelSU 修补版，`boot` 未改则不重打包；builtin 模式：`boot`/`vendor_boot`/`system_dlkm` 来自 Part 2 产物，`init_boot` 使用原厂 stock。
- 必须包含 `flash_all.sh`、`flash_all.bat`、`rollback_all.sh`（原厂回滚镜像 + 回滚脚本）、`SHA256SUMS`、`flash_manifest.json`；AVB 回退脚本（`--disable-verity --disable-verification`）为独立可选文件并注明风险。
- **禁止清数据**：不得出现 `fastboot -w`、`fastboot erase userdata`、`fastboot format userdata`、恢复出厂等；**禁止上锁**：不得出现 `fastboot flashing lock`、`fastboot oem lock`、`fastboot flashing unlock`；**禁止切槽**：不得出现 `fastboot --set-active`、`fastboot set_active other`。脚本执行前自检并拒绝这些参数。
- 槽位固定为当前 `_b`，逐分区校验哈希后再刷；只刷高层改动分区，不提供 32 个底层固件分区入口。
- 刷机前用 `fastboot getvar` 复核解锁状态与槽位；设备侧 `getprop` 可能被 KSU 模块伪造，不作为依据。

## 12. 记录原厂指纹 / 规则版本 / 工具版本 / KernelSU 版本

这些信息写入每次运行的 `flash_manifest.json`（package 阶段）与 `out/adapt/<run>/` 报告；字段由 `flash_package.manifest_fields` 约束：

```json
{
  "device": "annibale",
  "model": "2510DRK44C",
  "slot": "_b",
  "fingerprint": "Redmi/annibale/annibale:17/CP2A.260605.016/17OS4.0.261118.214007872.QCPECN.S:user/release-keys",
  "rom_version": "OS4.0.7.0.XPKCNXM",
  "rule_version": "0.1.0-skeleton",
  "kernelsu_version": "v3.3.2",
  "tool_versions": {"mkfs.erofs": "1.9.4-gf36cadb5", "avbtool": "<锁定后填写>"},
  "built_at": "<ISO8601>",
  "images": {"product.img": "<sha256>", "init_boot.img": "<sha256>"}
}
```

- 原厂指纹/OTA 哈希：`rules.json → ota` 与 `ROM_MANIFEST.md`；`validate` 校验 OTA 大小与文件名范围，`--hash-input` 时校验 SHA256。
- 规则版本：`rules.json → rule_version`，产物目录与复现清单按 `baseline/<rom_version>/<rule_version>/` 区分。
- 工具版本：`rules/tools.lock.json` 固定路径、SHA256 与版本字符串；`avbtool`、`fastboot`、`lpmake`、`lpunpack`、`lpdump`、`aapt2` 已安装并锁定，`check-tools` errors=0 blockers=0。
- KernelSU 版本：`rules/kernelsu.lock.json` 锁定 `v3.3.2`（LKM，修补 `init_boot`，不改 `boot`）；5 个官方资产已下载并锁定 SHA256（`status=version_and_hashes_locked_device_boot_validation_pending`），仍待实机启动验证。升级 KernelSU 视为一次显式规则变更并重跑全流程。

## 13. 失败处理与现场保留

- `set -Eeuo pipefail`；任何检查/规则未命中/重任务失败立即停止。
- ERR trap 在运行目录写 `FAILURE.txt`（stage、exit code、失败命令、时间、运行目录；行号运行时记录，不在规则或脚本逻辑中写死）。
- 不自动修改原始 OTA、`extracted_imgs`、参考包、计划文档或现有脚本；只写 `rules/`、`scripts/k90_*`、`out/adapt/`、`out/repacked/`、`baseline/`。
- 修复规则/实现后重跑；不要手工改一个镜像再补脚本。

## 14. 0.2.0 实现状态与剩余实机验证项

已实现（离线）：

1. **apply**：只在 `out/work/unpacked` 工作副本执行；按 overlay 优先级删除全部 lowerdir 副本；XML/JSON 选择器编辑并校验预期数量；A12 生成 `system_ext/bin/k90_analytics_block.sh` + `system_ext/etc/init/k90_analytics_block.rc`（组件禁用按 `pm disable` → `pm disable-user` → `cmd package set-component-enabled` 逐级回退并记录 rc/输出（含 `not found` 判定）；appops 按 scope 使用 `--uid` 或包级并固定 `--user 0`；服务沿用 `user root + seclabel u:r:shell:s0` 既有模式，脚本标签 `system_file`）；自动清理 fail 级未豁免悬空引用（含 metadata 附属资源），exempt_paths 报告但不清理；断言 `fs_config`/`file_contexts` 与文件树逐条对应；调用 `ksud boot-patch --kmi android15-6.6 --arch aarch64` 修补官方 `init_boot.img`，不触碰 `boot.img`。
2. **repack**：按改动分区重打包，保留原厂 `-z/-T/-U` 与 `-w 2`；改动分区加 `--do_not_generate_fec` hashtree footer；用 RSA4096 自签 `vbmeta_system`/`vbmeta`（flags=0），同步 `vbmeta→vbmeta_system` chain 公钥、`init_boot` hash 描述符与 `avb.hash_image_overrides`（dtbo）描述符，计算最终 vbmeta digest。
3. **verify**：fsck.erofs、反向解包 diff（candidate==expected 且 baseline diff 全部在声明集合内）、metadata 一致性、UUID/时间戳/压缩、悬空引用、init service、AVB 签名/描述符/chain、KernelSU init_boot、哈希复现。
4. **package**：fastboot 线刷包；LKM 模式 `images/` 为改动分区+修补 `init_boot`+自签 `vbmeta*`；builtin 模式另含 boot/vendor_boot/system_dlkm；不包含 firmware；`flash_all.sh/.bat` 显式 `_b`、逐镜像 SHA256、仅 changed-only；`rollback_all.sh` 引用 `out/rollback_lineflash_4.0.7.0`；禁止命令静态扫描 0 命中。

仍需实机验证（不得伪造 PASS）：

- A12 `com.miui.analytics` 开机 oneshot 阻断的实际效果：无持续绑定失败、无上传、bugreport 正常。
- 新一批删除项（A2/A12/A13/原 Tier1/Updater/perfobserve）实机开机与运行态日志。
- KernelSU v3.3.2 修补 `init_boot` 后实机开机与模块环境。
- 新 vbmeta digest（`535bacd2deda405c9df7ec5fb6ad3606a1e7a8c95f91b3e27f933276548c34ee`）实机 `ro.boot.vbmeta.digest` 与 `veritymode=enforcing` 验证。
- Windows `flash_all.bat` 与全量固件模式实机刷写验证。
- 跨版本 OTA 适配器尚未实现；版本范围外必须人工审核并显式更新规则。
