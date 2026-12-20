#!/usr/bin/env python3
"""Compare the device /proc/config.gz with the source-tree gki_defconfig.

Usage: compare_config.py <device.config> <gki_defconfig> [--json out.json]
Only explicit assignments are compared; gki_defconfig is a minimal defconfig
and relies on Kconfig defaults for absent options.  Key options are always
printed even when absent from one side.
"""
import argparse
import json
import re

KEY = [
    "CONFIG_LTO_NONE", "CONFIG_LTO_CLANG_FULL", "CONFIG_LTO_CLANG_THIN",
    "CONFIG_AUTOFDO_CLANG", "CONFIG_CFI_CLANG", "CONFIG_CFI_PERMISSIVE",
    "CONFIG_MODVERSIONS", "CONFIG_MODULE_SIG", "CONFIG_MODULE_SIG_PROTECT",
    "CONFIG_MODULE_SIG_FORCE", "CONFIG_MODULE_SIG_ALL", "CONFIG_MODULE_SIG_SHA1",
    "CONFIG_DEBUG_INFO_BTF", "CONFIG_DEBUG_INFO_BTF_MODULES",
    "CONFIG_KASAN", "CONFIG_KASAN_HW_TAGS", "CONFIG_KFENCE",
    "CONFIG_PSI", "CONFIG_MEMCG", "CONFIG_PREEMPT", "CONFIG_PREEMPT_DYNAMIC",
    "CONFIG_ANDROID_KABI_RESERVE", "CONFIG_RUST", "CONFIG_MODULE_COMPRESS_NONE",
    "CONFIG_ZRAM", "CONFIG_ZSMALLOC", "CONFIG_ZRAM_WRITEBACK",
    "CONFIG_ZRAM_MULTI_COMP", "CONFIG_MODULE_UNLOAD", "CONFIG_TRIM_UNUSED_KSYMS",
    "CONFIG_UNUSED_KSYMS_WHITELIST", "CONFIG_DEBUG_INFO",
    "CONFIG_DEBUG_INFO_DWARF5", "CONFIG_DEBUG_INFO_COMPRESSED_ZSTD",
    "CONFIG_GDB_SCRIPTS", "CONFIG_TRACING", "CONFIG_FTRACE",
    "CONFIG_FUNCTION_TRACER", "CONFIG_KPROBES", "CONFIG_BPF_SYSCALL",
    "CONFIG_KALLSYMS", "CONFIG_KALLSYMS_ALL", "CONFIG_DEBUG_KERNEL",
    "CONFIG_SLUB_DEBUG", "CONFIG_DEBUG_LIST", "CONFIG_DEBUG_SPINLOCK",
    "CONFIG_KUNIT", "CONFIG_IKCONFIG", "CONFIG_IKHEADERS",
    "CONFIG_MODULE_SIG_KEY", "CONFIG_MODULE_SIG_HASH", "CONFIG_LOCALVERSION",
    "CONFIG_CC_VERSION_TEXT", "CONFIG_CLANG_VERSION", "CONFIG_AS_VERSION",
    "CONFIG_LD_VERSION", "CONFIG_GCC_VERSION", "CONFIG_BUILD_SALT",
]


def parse(path):
    d = {}
    with open(path) as f:
        for ln in f:
            ln = ln.strip()
            if not ln:
                continue
            m = re.match(r"# (CONFIG_[A-Za-z0-9_]+) is not set", ln)
            if m:
                d[m.group(1)] = "n"
                continue
            m = re.match(r"(CONFIG_[A-Za-z0-9_]+)=(.*)", ln)
            if m:
                d[m.group(1)] = m.group(2)
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("device")
    ap.add_argument("gki")
    ap.add_argument("--json", default=None)
    args = ap.parse_args()
    dev = parse(args.device)
    gki = parse(args.gki)

    key_rows = []
    for k in KEY:
        key_rows.append({"option": k, "gki_defconfig": gki.get(k, "<absent>"),
                         "device": dev.get(k, "<absent>")})

    # All explicit options in gki_defconfig: compare against device.
    explicit = []
    for k, v in sorted(gki.items()):
        if k in ("CONFIG_CC_VERSION_TEXT", "CONFIG_GCC_VERSION", "CONFIG_AS_VERSION",
                 "CONFIG_LD_VERSION", "CONFIG_BUILD_SALT", "CONFIG_LOCALVERSION",
                 "CONFIG_LOCALVERSION_AUTO", "CONFIG_MODULE_SIG_KEY"):
            continue
        dv = dev.get(k, "<absent>")
        if dv != v:
            explicit.append({"option": k, "gki_defconfig": v, "device": dv})

    # Options enabled in device but not mentioned in gki_defconfig (informational).
    only_device = []
    for k, v in sorted(dev.items()):
        if k.startswith("CONFIG_") and k not in gki and v in ("y", "m"):
            only_device.append(k)

    out = {
        "device": args.device,
        "gki_defconfig": args.gki,
        "device_options": len(dev),
        "gki_explicit_options": len(gki),
        "key_options": key_rows,
        "gki_explicit_mismatches": explicit,
        "device_enabled_absent_from_gki_defconfig_count": len(only_device),
        "device_enabled_absent_from_gki_defconfig_sample": only_device[:80],
    }
    if args.json:
        json.dump(out, open(args.json, "w"), indent=2, sort_keys=True)
    print("device options:", len(dev), " gki explicit:", len(gki))
    print("\n== key options ==")
    for r in key_rows:
        print("%-38s gki=%-28s dev=%s" % (r["option"], r["gki_defconfig"], r["device"]))
    print("\n== explicit gki_defconfig options differing on device (%d) ==" % len(explicit))
    for r in explicit:
        print("%-38s gki=%-28s dev=%s" % (r["option"], r["gki_defconfig"], r["device"]))
    print("\ndevice-enabled options absent from gki_defconfig:", len(only_device))
    print("sample:", ", ".join(only_device[:40]))


if __name__ == "__main__":
    main()
