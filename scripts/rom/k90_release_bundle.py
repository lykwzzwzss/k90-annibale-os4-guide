#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Assemble the final K90 unified lineflash package and the r5_kb 2-part increment.

This script is offline-only.  It reads the legacy lineflash 0.2.0 dynamic
images, the r5 kernel artifacts and the final r5_kb vendor_boot/vbmeta pair,
then writes new output directories.  It never modifies r5 or r5_kb.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import k90_package  # noqa: E402


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def fail(msg):
    print("ERROR  " + msg, file=sys.stderr)
    raise SystemExit(1)


def copy_image(src, dst):
    if not os.path.isfile(src):
        fail("source image missing: %s" % src)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copy2(src, dst)
    return {"size": os.path.getsize(dst), "sha256": sha256_file(dst)}


def write_text(path, text, mode=0o644):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    os.chmod(path, mode)


def run(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        fail("command failed (%d): %s\n%s\n%s" % (p.returncode, " ".join(cmd), p.stdout, p.stderr))
    return p


def verify_unified_avb(root, unified_images, label):
    avbtool = os.path.join(root, "tools", "bin", "avbtool")
    official = os.path.join(root, "official_4.0.7.0", "images")
    vdir = os.path.join(root, "out", ".release_verify_%s_%d" % (label, os.getpid()))
    if os.path.isdir(vdir):
        shutil.rmtree(vdir)
    os.makedirs(vdir)
    try:
        for fn in os.listdir(official):
            if fn.endswith(".img"):
                os.symlink(os.path.join(official, fn), os.path.join(vdir, fn))
        for name, src in unified_images.items():
            dst = os.path.join(vdir, "%s.img" % name)
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(src, dst)
        proc = subprocess.run([avbtool, "verify_image", "--image", os.path.join(vdir, "vbmeta.img"), "--follow_chain_partitions"], capture_output=True, text=True)
        return proc.returncode, proc.stdout, proc.stderr
    finally:
        shutil.rmtree(vdir, ignore_errors=True)


def calc_digest(root, images):
    avbtool = os.path.join(root, "tools", "bin", "avbtool")
    official = os.path.join(root, "official_4.0.7.0", "images")
    ddir = os.path.join(root, "out", ".release_digest_%d" % os.getpid())
    if os.path.isdir(ddir):
        shutil.rmtree(ddir)
    os.makedirs(ddir)
    try:
        shutil.copy2(images["vbmeta"], os.path.join(ddir, "vbmeta.img"))
        shutil.copy2(images["vbmeta_system"], os.path.join(ddir, "vbmeta_system.img"))
        shutil.copy2(images["boot"], os.path.join(ddir, "boot.img"))
        rec = os.path.join(official, "recovery.img")
        if os.path.isfile(rec):
            os.symlink(rec, os.path.join(ddir, "recovery.img"))
        proc = run([avbtool, "calculate_vbmeta_digest", "--image", os.path.join(ddir, "vbmeta.img"), "--hash_algorithm", "sha256", "--format", "hex"])
        return proc.stdout.strip()
    finally:
        shutil.rmtree(ddir, ignore_errors=True)


def make_incremental_flash_sh():
    return """#!/usr/bin/env bash
# K90 r5_kb 2-part increment: vendor_boot + vbmeta only, slot _b.
# Requires r5 boot / stock init_boot / r5 system_dlkm already present.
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
[ -n "$devs" ] || die "no fastboot device detected"
[ "$(printf '%s\n' "$devs" | wc -l)" -eq 1 ] || die "multiple fastboot devices detected"
slot="$("$FASTBOOT" getvar current-slot 2>&1 | sed -n 's/^current-slot: //p' | tr -d '\r')"
say "Current slot: ${slot:-unknown}"
[ "${slot:-}" = "b" ] || die "this package targets slot _b explicitly; current slot is '${slot:-unknown}'"
unlocked="$("$FASTBOOT" getvar unlocked 2>&1 | sed -n 's/^unlocked: //p' | tr -d '\r')"
[ "${unlocked:-}" = "yes" ] || die "bootloader must be unlocked (got '${unlocked:-unknown}')"
say "fastboot flash vendor_boot_b images/vendor_boot.img"
"$FASTBOOT" flash vendor_boot_b "$IMAGES_DIR/vendor_boot.img" || die "failed to flash vendor_boot_b"
say "fastboot flash vbmeta_b images/vbmeta.img"
"$FASTBOOT" flash vbmeta_b "$IMAGES_DIR/vbmeta.img" || die "failed to flash vbmeta_b"
say "2-part increment flashed. boot/init_boot/system_dlkm were not touched."
"$FASTBOOT" reboot || true
"""


def make_incremental_flash_bat():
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
echo [*] fastboot flash vendor_boot_b images/vendor_boot.img
%FASTBOOT% flash vendor_boot_b "%SCRIPT_DIR%images\\vendor_boot.img"
if errorlevel 1 (echo ERROR: failed to flash vendor_boot_b & popd & exit /b 1)
echo [*] fastboot flash vbmeta_b images/vbmeta.img
%FASTBOOT% flash vbmeta_b "%SCRIPT_DIR%images\\vbmeta.img"
if errorlevel 1 (echo ERROR: failed to flash vbmeta_b & popd & exit /b 1)
echo [*] 2-part increment flashed. boot/init_boot/system_dlkm were not touched.
%FASTBOOT% reboot
popd
exit /b 0
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--lineflash", default="out/lineflash_OS4.0.7.0.XPKCNXM_0.2.0")
    ap.add_argument("--r5", default="../kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5")
    ap.add_argument("--r5-kb", default="../kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5_kb")
    ap.add_argument("--unified-name", default="lineflash_OS4.0.7.0.XPKCNXM_r5_kb_unified")
    ap.add_argument("--incremental-name", default="incr_r5_kb_vendor_boot_vbmeta")
    ap.add_argument("--report", default=None)
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    lineflash = os.path.abspath(os.path.join(root, args.lineflash))
    r5 = os.path.abspath(os.path.join(root, args.r5))
    r5kb = os.path.abspath(os.path.join(root, args.r5_kb))
    rules = k90_package.load_json(os.path.join(root, "rules", "rules.json"))
    out_root = os.path.join(root, "out")
    unified_dir = os.path.join(out_root, args.unified_name)
    incr_dir = os.path.join(out_root, args.incremental_name)

    unified_spec = [
        ("boot", os.path.join(r5, "boot.img")),
        ("dtbo", os.path.join(lineflash, "images", "dtbo.img")),
        ("init_boot", os.path.join(r5, "init_boot.img")),
        ("vendor_boot", os.path.join(r5kb, "vendor_boot.img")),
        ("mi_ext", os.path.join(lineflash, "images", "mi_ext.img")),
        ("odm", os.path.join(lineflash, "images", "odm.img")),
        ("product", os.path.join(lineflash, "images", "product.img")),
        ("system_ext", os.path.join(lineflash, "images", "system_ext.img")),
        ("system_dlkm", os.path.join(r5, "system_dlkm.img")),
        ("vbmeta_system", os.path.join(lineflash, "images", "vbmeta_system.img")),
        ("vbmeta", os.path.join(r5kb, "vbmeta.img")),
    ]
    incr_spec = [
        ("vendor_boot", os.path.join(r5kb, "vendor_boot.img")),
        ("vbmeta", os.path.join(r5kb, "vbmeta.img")),
    ]

    for d in (unified_dir, incr_dir):
        if os.path.exists(d):
            shutil.rmtree(d)
    os.makedirs(os.path.join(unified_dir, "images"))
    os.makedirs(os.path.join(incr_dir, "images"))

    unified_images = {}
    entries = []
    for name, src in unified_spec:
        dst = os.path.join(unified_dir, "images", "%s.img" % name)
        meta = copy_image(src, dst)
        unified_images[name] = dst
        entries.append({"name": name, "file": "images/%s.img" % name, "source": src, **meta})
    incr_images = {}
    incr_entries = []
    for name, src in incr_spec:
        dst = os.path.join(incr_dir, "images", "%s.img" % name)
        meta = copy_image(src, dst)
        incr_images[name] = dst
        incr_entries.append({"name": name, "file": "images/%s.img" % name, "source": src, **meta})

    boot_images = ["boot_b", "dtbo_b", "init_boot_b", "vendor_boot_b", "vbmeta_system_b", "vbmeta_b"]
    dynamic = ["mi_ext_b", "odm_b", "product_b", "system_ext_b", "system_dlkm_b"]
    write_text(os.path.join(unified_dir, "flash_all.sh"), k90_package.flash_sh(rules, boot_images, dynamic), 0o755)
    write_text(os.path.join(unified_dir, "flash_all.bat"), k90_package.flash_bat(rules, boot_images, dynamic), 0o644)
    write_text(os.path.join(unified_dir, "rollback_all.sh"), k90_package.rollback_sh(), 0o755)
    write_text(os.path.join(incr_dir, "flash_all.sh"), make_incremental_flash_sh(), 0o755)
    write_text(os.path.join(incr_dir, "flash_all.bat"), make_incremental_flash_bat(), 0o644)

    digest = calc_digest(root, unified_images)
    rc, avb_out, avb_err = verify_unified_avb(root, unified_images, "unified")
    if rc != 0:
        fail("unified AVB full-chain verification failed:\n%s\n%s" % (avb_out, avb_err))

    with open(os.path.join(unified_dir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("\n".join("%s  %s" % (e["sha256"], e["file"]) for e in entries) + "\n")
    with open(os.path.join(incr_dir, "SHA256SUMS"), "w", encoding="utf-8") as f:
        f.write("\n".join("%s  %s" % (e["sha256"], e["file"]) for e in incr_entries) + "\n")

    unified_readme = """# K90 (annibale) 终态统一线刷包 — r5 + r5_kb

- 生成时间：{now}
- 设备：annibale / 2510DRK44C，槽位 _b
- 预期 ro.boot.vbmeta.digest：{digest}
- AVB 全链验证：PASS（avbtool verify_image --follow_chain_partitions）

## 镜像来源

| 分区 | 来源 | SHA256 |
|---|---|---|
{rows}

- boot / init_boot / system_dlkm：r5（builtin KSU + stock init_boot + r5 system_dlkm）。
- vendor_boot / vbmeta：r5_kb（最终合链：e8 GPU 表 + 更新后的 vendor_boot hash 描述符）。
- dtbo / mi_ext / odm / product / system_ext / vbmeta_system：lineflash 0.2.0 的已改高层镜像。
- 本包不包含、不刷写 32 个底层固件分区；不提供全量底层固件入口。

## 刷入

~~~bash
chmod +x flash_all.sh
./flash_all.sh
~~~

Windows：flash_all.bat。

## 回滚

~~~bash
./rollback_all.sh
# 官方回滚包：../rollback_lineflash_4.0.7.0/flash_all.sh
~~~

## 说明

- 只执行 fastboot flash；不清 userdata、不上锁、不切槽、不重建 super。
- 旧 lineflash 0.2.0（LKM 修补 init_boot + 旧 vbmeta）仅作历史产物保留，不要与本包混刷。
- 2 分区增量包：../incr_r5_kb_vendor_boot_vbmeta/（仅 vendor_boot + vbmeta）。
""".format(now=now_iso(), digest=digest, rows="\n".join("| %s | %s | %s |" % (e["name"], e["source"], e["sha256"]) for e in entries))
    write_text(os.path.join(unified_dir, "README_FLASH.md"), unified_readme)

    incr_readme = """# K90 r5_kb 2 分区增量包 — vendor_boot + vbmeta

- 生成时间：{now}
- 设备：annibale / 2510DRK44C，槽位 _b
- 预期 ro.boot.vbmeta.digest：{digest}
- 仅含 vendor_boot.img 与 vbmeta.img；boot / init_boot / system_dlkm 不在本包内。

## 前置条件

- 设备已刷入 r5 的 boot.img（builtin KSU）、原厂 stock init_boot.img、r5 system_dlkm.img。
- 若尚未刷入 r5 全套，请使用统一线刷包：../lineflash_OS4.0.7.0.XPKCNXM_r5_kb_unified/。

## 镜像

| 文件 | SHA256 |
|---|---|
{rows}

## 刷入

~~~bash
chmod +x flash_all.sh
./flash_all.sh
~~~

Windows：flash_all.bat。

## 回滚

回滚到 r5（非 r5_kb）：

~~~bash
fastboot flash vendor_boot_b <r5>/vendor_boot.img
fastboot flash vbmeta_b <r5>/vbmeta.img
fastboot reboot
~~~

r5 vendor_boot SHA256：bc4b1df6815d0b0675221fcd3702ed6aa61be0ddfe76675570848b708be49705
r5 vbmeta SHA256：6518be758ade86e13396889cd61f05b99d7ef9a35aaacfa8882f1bbe2f5c0146
""".format(now=now_iso(), digest=digest, rows="\n".join("| %s | %s |" % (e["file"], e["sha256"]) for e in incr_entries))
    write_text(os.path.join(incr_dir, "README.md"), incr_readme)

    manifest = {
        "package": args.unified_name,
        "type": "k90_unified_lineflash",
        "generated_at": now_iso(),
        "device": rules["ota"]["device"],
        "slot": "_b",
        "rom_version": rules["ota"]["rom_version"],
        "ksu_mode": "builtin",
        "vbmeta_digest": digest,
        "modes": ["changed-only"],
        "images": entries,
        "sources": {"lineflash": lineflash, "r5": r5, "r5_kb": r5kb},
        "safety": {"low_level_firmware": False, "wipes_userdata": False, "locks_bootloader": False, "switches_slot": False},
        "avb_full_chain_verify": "PASS",
        "incremental_package": os.path.join(out_root, args.incremental_name),
    }
    k90_package.write_json(os.path.join(unified_dir, "flash_manifest.json"), manifest)

    report = {
        "generated_at": now_iso(),
        "unified_dir": unified_dir,
        "incremental_dir": incr_dir,
        "vbmeta_digest": digest,
        "avb_verify_rc": rc,
        "avb_verify_stdout": avb_out,
        "unified_images": entries,
        "incremental_images": incr_entries,
    }
    report_path = os.path.abspath(args.report) if args.report else os.path.join(unified_dir, "RELEASE_BUILD_REPORT.json")
    k90_package.write_json(report_path, report)
    print("unified: %s" % unified_dir)
    print("incremental: %s" % incr_dir)
    print("vbmeta_digest: %s" % digest)
    print("avb_full_chain_verify: PASS")
    print("report: %s" % report_path)


if __name__ == "__main__":
    main()
