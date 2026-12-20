#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""k90_package.py — build fastboot lineflash package for K90 modified ROM.

The package is intentionally changed-only: it never ships or flashes the 32
low-level firmware partitions.  KernelSU can be either the legacy LKM patch of
init_boot (ksu_mode=lkm) or an external built-in kernel artifact set
(ksu_mode=builtin) produced by the Part 2 kernel pipeline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone

SPECIAL = {"init_boot", "boot", "vendor_boot", "recovery", "dtbo", "vbmeta", "vbmeta_system", "system_dlkm"}
BUILTIN_IMAGES = ("boot", "init_boot", "vendor_boot", "system_dlkm")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fail(msg):
    print("ERROR  " + msg, file=sys.stderr)
    raise SystemExit(1)


def flash_sh(rule, boot_images, dynamic):
    boot_lines = "\n".join('flash_part %s "$IMAGES_DIR/%s.img"' % (p, p[:-2]) for p in boot_images)
    dyn_lines = " ".join(dynamic)
    return """#!/usr/bin/env bash
# K90 (annibale) modified lineflash package - slot _b
# Baseline: HyperOS @ROM@ (Android @ANDROID@)
# Flashes ONLY high-level _b partitions with fastboot flash.
# Low-level firmware partitions (xbl/abl/modem/...) are intentionally unsupported.
# Userdata is never modified; bootloader is never re-locked; slot is never switched.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMAGES_DIR="$SCRIPT_DIR/images"
FASTBOOT="${FASTBOOT:-fastboot}"

die() { echo "ERROR: $*" >&2; exit 1; }
say() { echo "[*] $*"; }

command -v "$FASTBOOT" >/dev/null 2>&1 || die "fastboot not found in PATH (set FASTBOOT=/path/to/fastboot)"
[ -d "$IMAGES_DIR" ] || die "images/ not found next to script"

say "Verifying SHA256SUMS ..."
( cd "$SCRIPT_DIR" && sha256sum -c SHA256SUMS ) || die "SHA256 verification failed"

devs="$("$FASTBOOT" devices | awk 'NF{print $1}')"
[ -n "$devs" ] || die "no fastboot device detected (boot into bootloader/fastboot mode first)"
count=$(printf '%s\n' "$devs" | wc -l)
[ "$count" -eq 1 ] || die "multiple fastboot devices detected; connect only one device"

slot="$("$FASTBOOT" getvar current-slot 2>&1 | sed -n 's/^current-slot: //p' | tr -d '\r')"
say "Current slot: ${slot:-unknown}"
[ "${slot:-}" = "b" ] || die "this package targets slot _b explicitly; current slot is '${slot:-unknown}'"
unlocked="$("$FASTBOOT" getvar unlocked 2>&1 | sed -n 's/^unlocked: //p' | tr -d '\r')"
[ "${unlocked:-}" = "yes" ] || die "bootloader must be unlocked (got '${unlocked:-unknown}')"

flash_part() {
    local p="$1" img="$2"
    [ -f "$img" ] || die "missing image: $img"
    say "fastboot flash $p $img"
    "$FASTBOOT" flash "$p" "$img" || die "failed to flash $p"
}

say "== Boot/AVB partitions (bootloader) =="
@BOOT_LINES@

say "== Reboot to fastbootd for changed dynamic partitions =="
"$FASTBOOT" reboot fastboot || die "failed to reboot to fastbootd"
ok=0
for i in $(seq 1 60); do
    sleep 2
    if "$FASTBOOT" getvar is-userspace 2>&1 | grep -q "is-userspace: yes"; then ok=1; break; fi
done
[ "$ok" -eq 1 ] || die "fastbootd did not come up"

say "== Changed dynamic partitions (fastbootd) =="
for p in \
@DYN_LINES@
do
    base="${p%_b}"
    flash_part "$p" "$IMAGES_DIR/$base.img"
done

say "All high-level partitions flashed. Low-level firmware was not touched."
say "Rebooting to system ..."
"$FASTBOOT" reboot || true
""".replace("@ROM@", rule["ota"]["rom_version"]).replace("@ANDROID@", rule["ota"]["android"]).replace("@BOOT_LINES@", boot_lines).replace("@DYN_LINES@", dyn_lines)


def flash_bat(rule, boot_images, dynamic):
    boot_calls = "\r\n".join("call :flash %s images\\%s.img" % (p, p[:-2]) for p in boot_images)
    dyn_calls = "\r\n".join("call :flash %s images\\%s.img" % (p, p[:-2]) for p in dynamic)
    return """@echo off
setlocal enabledelayedexpansion
set "SCRIPT_DIR=%~dp0"
set "FASTBOOT=fastboot"
pushd "%SCRIPT_DIR%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $root=(Get-Location).Path; Get-Content (Join-Path $root 'SHA256SUMS') | ForEach-Object { if ($_ -match '^([0-9a-fA-F]{64})\\s+\\*?(.+)$') { $f=Join-Path $root $Matches[2]; if (-not (Test-Path $f)) { Write-Error ('missing: ' + $Matches[2]); exit 1 }; $h=(Get-FileHash -Algorithm SHA256 $f).Hash.ToLower(); if ($h -ne $Matches[1].ToLower()) { Write-Error ('SHA256 mismatch: ' + $Matches[2]); exit 1 } } }"
if errorlevel 1 (echo ERROR: SHA256 verification failed & popd & exit /b 1)
for /f "tokens=2 delims=:" %%a in ('%FASTBOOT% getvar current-slot 2^>^&1 ^| findstr /i "current-slot"') do set "SLOT=%%a"
set "SLOT=!SLOT: =!"
if /I not "!SLOT!"=="b" (echo ERROR: this package targets slot _b explicitly ^(got !SLOT!^) & popd & exit /b 1)
for /f "tokens=2 delims=:" %%a in ('%FASTBOOT% getvar unlocked 2^>^&1 ^| findstr /i "unlocked"') do set "UNLOCKED=%%a"
set "UNLOCKED=!UNLOCKED: =!"
if /I not "!UNLOCKED!"=="yes" (echo ERROR: bootloader must be unlocked ^(got !UNLOCKED!^) & popd & exit /b 1)
echo [*] Boot/AVB partitions ^(bootloader^)
@BOOT_CALLS@
echo [*] Reboot to fastbootd for changed dynamic partitions
%FASTBOOT% reboot fastboot
timeout /t 10 /nobreak >nul
echo [*] Changed dynamic partitions ^(fastbootd^)
@DYN_CALLS@
echo [*] All high-level partitions flashed. Low-level firmware was not touched.
%FASTBOOT% reboot
popd
exit /b 0

:flash
echo [*] fastboot flash %1 %2
%FASTBOOT% flash %1 "%SCRIPT_DIR%%2"
if errorlevel 1 (echo ERROR: failed to flash %1 & popd & exit /b 1)
exit /b 0
""".replace("@BOOT_CALLS@", boot_calls).replace("@DYN_CALLS@", dyn_calls)


def rollback_sh():
    return """#!/usr/bin/env bash
# Restore the official OS4.0.7.0 baseline using the sibling official rollback package.
set -u
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLLBACK_DIR="${ROLLBACK_DIR:-$SCRIPT_DIR/../rollback_lineflash_4.0.7.0}"
[ -x "$ROLLBACK_DIR/flash_all.sh" ] || { echo "ERROR: official rollback package not found: $ROLLBACK_DIR" >&2; exit 1; }
echo "[*] Delegating to official rollback package: $ROLLBACK_DIR/flash_all.sh"
exec "$ROLLBACK_DIR/flash_all.sh" "$@"
"""


def readme(rule, image_order, boot_images, dynamic, digest, ksu_mode, builtin_dir):
    image_list = ", ".join(image_order)
    ksu_note = (
        "Builtin KernelSU / SUSFS: boot.img、vendor_boot.img、system_dlkm.img 来自外部 Part 2 产物，init_boot.img 使用原厂 stock。"
        if ksu_mode == "builtin"
        else "KernelSU LKM: 仅修补 init_boot.img，不修改 boot.img。"
    )
    source_note = (
        "\n- 外部内核产物目录：`%s`。" % builtin_dir if ksu_mode == "builtin" else ""
    )
    return """# K90 (annibale) 官改线刷包 — {rom}

> 本包是 **fastboot 线刷包**（不是 recovery 卡刷 zip）。只执行 fastboot flash，不清用户数据、不重新上锁、不切换槽位、不重建 super。
> 槽位固定为 _b，脚本会显式校验当前槽位与解锁状态。
> **本包只刷高层分区，不提供、不刷写 32 个底层固件分区。**

## 1. 内容

- images/：{images}。
- flash_all.sh / flash_all.bat：Linux / Windows 刷入脚本，刷前执行 SHA256SUMS 校验。
- rollback_all.sh：调用同级官方回滚包 ../rollback_lineflash_4.0.7.0/flash_all.sh 恢复原厂。
- SHA256SUMS、README_FLASH.md、flash_manifest.json。

## 2. 刷入

~~~bash
chmod +x flash_all.sh
./flash_all.sh
~~~

Windows：flash_all.bat。

## 3. 回滚

~~~bash
./rollback_all.sh
# 或直接使用官方回滚包：../rollback_lineflash_4.0.7.0/flash_all.sh
~~~

## 4. AVB / KernelSU

- AVB 自签策略：flags=0、SHA256_RSA4096，RSA4096 密钥在 rom/keys/avb/（需离线备份）。
- 主机缺 fec 二进制，hashtree footer 使用 --do_not_generate_fec（已在 K90 实机 veritymode=enforcing 验证兼容）。
- 预期 ro.boot.vbmeta.digest：{digest}。
- {ksu_note}{source_note}

## 5. 安全约束

脚本不包含清数据、重新上锁、切换槽位、擦除/重建 super 的命令；只做 fastboot flash、fastboot reboot fastboot、fastboot reboot。
脚本不包含全量底层固件入口，也不包含 32 个底层固件分区。

## 6. 未在实机验证项

- 本包构建全程离线，未执行任何刷机/重启操作。
- A12 com.miui.analytics 阻断通过开机 oneshot 脚本禁用自启动组件并设置后台 appops；保留 OneTrackService/TrackService/OneTrackProvider 等外部入口。需实机验证无持续绑定失败、无上传、bugreport 正常。
- flash_all.bat 未在 Windows 实机执行。
""".format(rom=rule["ota"]["rom_version"], images=image_list, digest=digest, ksu_note=ksu_note, source_note=source_note)


def resolve_builtin_dir(root, rules, cli_value):
    value = cli_value or rules.get("builtin_kernel_dir")
    if not value:
        fail("ksu_mode=builtin requires --builtin-dir or rules.builtin_kernel_dir")
    path = value if os.path.isabs(value) else os.path.join(root, value)
    path = os.path.abspath(path)
    if not os.path.isdir(path):
        fail("builtin kernel dir not found: %s" % path)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--rules", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--report", required=True)
    ap.add_argument("--ksu-mode", choices=["lkm", "builtin"], default=None)
    ap.add_argument("--builtin-dir", default=None)
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    rule = load_json(args.rules)
    apply_manifest = load_json(args.manifest)
    fp = rule["flash_package"]
    rom = rule["ota"]["rom_version"]
    rule_ver = rule["rule_version"]
    ksu_mode = (args.ksu_mode or rule.get("ksu_mode") or "lkm").lower()
    builtin_dir = resolve_builtin_dir(root, rule, args.builtin_dir) if ksu_mode == "builtin" else ""
    pkg_name = "lineflash_%s_%s" % (rom, rule_ver)
    pkg_dir = os.path.join(root, "out", pkg_name)
    if os.path.exists(pkg_dir):
        if not os.path.abspath(pkg_dir).startswith(os.path.join(root, "out") + os.sep):
            fail("unsafe package dir: %s" % pkg_dir)
        shutil.rmtree(pkg_dir)
    images_dir = os.path.join(pkg_dir, "images")
    os.makedirs(images_dir)

    repacked = os.path.join(root, "out", "repacked")
    changed = list(apply_manifest.get("changed_partitions", []))
    if os.path.isfile(os.path.join(repacked, "dtbo.img")) and "dtbo" not in changed:
        changed.append("dtbo")
    dynamic = [p for p in changed if p not in SPECIAL]
    if not dynamic:
        fail("no changed dynamic partitions in apply manifest")

    image_order = []
    for p in dynamic + ["dtbo"] + (["boot", "vendor_boot", "system_dlkm"] if ksu_mode == "builtin" else []) + ["init_boot", "vbmeta_system", "vbmeta"]:
        if p not in image_order:
            image_order.append(p)

    images = []
    for p in image_order:
        if ksu_mode == "builtin" and p in BUILTIN_IMAGES:
            src = os.path.join(builtin_dir, "%s.img" % p)
            source = "builtin_kernel_dir"
        else:
            src = os.path.join(repacked, "%s.img" % p)
            source = "repacked"
        if not os.path.isfile(src):
            fail("missing source image for %s: %s" % (p, src))
        dst = os.path.join(images_dir, "%s.img" % p)
        shutil.copy2(src, dst)
        images.append({"file": "images/%s.img" % p, "partition": p + "_b", "group": "changed", "source": source, "size": os.path.getsize(dst), "sha256": sha256_file(dst)})

    boot_images = [p for p in image_order if p in ("boot", "dtbo", "init_boot", "vendor_boot", "vbmeta_system", "vbmeta")]
    dynamic_flash = dynamic + (["system_dlkm"] if ksu_mode == "builtin" else [])

    digest_file = os.path.join(repacked, "vbmeta_digest.txt")
    digest = open(digest_file, encoding="utf-8").read().strip() if os.path.isfile(digest_file) else ""

    scripts = {
        "flash_all.sh": flash_sh(rule, boot_images, dynamic_flash),
        "flash_all.bat": flash_bat(rule, boot_images, dynamic_flash),
        "rollback_all.sh": rollback_sh(),
    }
    for name, content in scripts.items():
        path = os.path.join(pkg_dir, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.chmod(path, 0o755 if name.endswith(".sh") else 0o644)
    with open(os.path.join(pkg_dir, "README_FLASH.md"), "w", encoding="utf-8") as f:
        f.write(readme(rule, image_order, boot_images, dynamic_flash, digest, ksu_mode, builtin_dir))

    sums = ["%s  %s" % (e["sha256"], e["file"]) for e in images]
    with open(os.path.join(pkg_dir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("\n".join(sums) + "\n")

    forbid = list(fp.get("forbid_patterns", []))
    hits = []
    for name in scripts:
        text = open(os.path.join(pkg_dir, name), encoding="utf-8", errors="replace").read()
        for pat in forbid:
            if pat in text:
                hits.append({"file": name, "pattern": pat})
    if hits:
        fail("forbidden pattern found in flash scripts: %s" % hits)

    tool_versions = {}
    lock_path = os.path.join(root, "rules", "tools.lock.json")
    if os.path.isfile(lock_path):
        for t in load_json(lock_path).get("tools", []):
            if t.get("expected_version"):
                tool_versions[t["name"]] = t["expected_version"]
    ksu_lock = load_json(os.path.join(root, "rules", "kernelsu.lock.json"))
    manifest = {
        "package": pkg_name,
        "type": "k90_modified_lineflash",
        "device": rule["ota"]["device"],
        "model": rule["ota"]["model"],
        "slot": fp.get("slot", "_b"),
        "fingerprint": rule["ota"]["fingerprint"],
        "rom_version": rom,
        "rule_version": rule_ver,
        "kernelsu_version": ksu_lock.get("version"),
        "ksu_mode": ksu_mode,
        "builtin_kernel_dir": builtin_dir or None,
        "tool_versions": tool_versions,
        "built_at": now_iso(),
        "vbmeta_digest": digest,
        "images": images,
        "changed_partitions": changed,
        "dynamic_partitions": dynamic_flash,
        "boot_partitions": boot_images,
        "modes": ["changed-only"],
        "avb": {"policy": rule["avb"].get("policy"), "flags": rule["avb"].get("flags"), "algorithm": rule["avb"].get("algorithm"), "fec_mode": rule["avb"].get("fec_mode"), "digest": digest},
        "safety": {"wipes_userdata": False, "locks_bootloader": False, "switches_slot": False, "low_level_firmware": False, "forbidden_patterns_found": hits},
        "rollback": {"source": fp.get("rollback_source"), "script": "rollback_all.sh"},
        "notes": ["Built offline; no flashing executed.", "A12 analytics block via boot oneshot needs device validation."],
    }
    write_json(os.path.join(pkg_dir, "flash_manifest.json"), manifest)
    report = {"package_dir": pkg_dir, "ksu_mode": ksu_mode, "images": images, "forbidden_hits": hits, "sha256sums_lines": len(sums), "vbmeta_digest": digest}
    write_json(args.report, report)
    print("package: %s" % pkg_dir)
    print("package: ksu_mode=%s images=%d sums=%d forbidden=%d" % (ksu_mode, len(images), len(sums), len(hits)))
    print("package: vbmeta_digest=%s" % digest)


if __name__ == "__main__":
    main()
