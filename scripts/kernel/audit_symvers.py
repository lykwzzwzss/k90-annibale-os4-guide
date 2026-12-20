#!/usr/bin/env python3
"""Audit a newly built kernel Module.symvers against the stock K90 module contract.

Checks, in order:
  1. every symbol required by the 629 stock modules is exported;
  2. every required symbol has the exact same CRC;
  3. export_type (GPL) is compatible with each stock module's license;
  4. namespace exports are compatible with each stock module's MODULE_IMPORT_NS;
  5. the protected-export set is identical to the baseline;
  6. optional: every symbol in an ABI list (e.g. abi_gki_aarch64_xiaomi) is exported;
  7. optional: per-.ko __versions re-check (used for both zram.ko / zsmalloc.ko variants).

Exit code 0 only when there are no errors. Warnings do not fail the audit.
"""
import argparse
import json
import os
import subprocess
import sys

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJ = os.path.dirname(WS)
ROM_TEST = os.path.join(PROJ, "rom", "test", "kernel_part2_20261219")
MODPROBE = "/usr/sbin/modprobe"


def norm_crc(v):
    return "0x%08x" % int(str(v), 16)


def read_lines(path):
    out = []
    with open(path) as f:
        for ln in f:
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            out.append(ln)
    return out


def parse_symvers(path):
    syms = {}
    with open(path) as f:
        for lineno, ln in enumerate(f, 1):
            ln = ln.rstrip("\n")
            if not ln.strip() or ln.startswith("#"):
                continue
            cols = ln.split("\t")
            if len(cols) < 4:
                raise SystemExit("ERROR: malformed Module.symvers line %d: %r" % (lineno, ln))
            crc, sym, mod, etype = cols[:4]
            ns = cols[4] if len(cols) > 4 else ""
            syms[sym] = {"crc": norm_crc(crc), "module": mod,
                         "export_type": etype.strip(), "namespace": ns.strip(),
                         "line": lineno}
    return syms


def dump_versions(ko):
    p = subprocess.run([MODPROBE, "--dump-modversions", ko],
                       capture_output=True, text=True, check=False)
    if p.returncode != 0:
        raise RuntimeError("modprobe --dump-modversions failed for %s: %s" % (ko, p.stderr.strip()))
    out = {}
    for ln in p.stdout.splitlines():
        if not ln.strip():
            continue
        crc, sym = ln.split("\t")[:2]
        out[sym] = norm_crc(crc)
    return out


def is_gpl(license_str):
    return "GPL" in (license_str or "")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--baseline", default=os.path.join(ROM_TEST, "stock_required_symbol_crc.json"),
                    help="stock_required_symbol_crc.json")
    ap.add_argument("--symvers", required=True, help="new kernel Module.symvers")
    ap.add_argument("--usage", default=os.path.join(WS, "artifacts", "stock_symbol_usage.json"),
                    help="per-module usage map from build_stock_usage.py")
    ap.add_argument("--protected-baseline",
                    default=os.path.join(WS, "artifacts", "protected_exports_aarch64_2026_10.txt"))
    ap.add_argument("--protected-new", default=None,
                    help="new tree android/abi_gki_protected_exports_aarch64")
    ap.add_argument("--abi-list", action="append", default=[],
                    help="optional ABI symbol list to require (e.g. abi_gki_aarch64_xiaomi)")
    ap.add_argument("--check-ko", action="append", default=[],
                    help="optional stock .ko whose __versions must match Module.symvers")
    ap.add_argument("--vendor-exports", default=os.path.join(WS, "artifacts", "stock_exports.json"),
                    help="stock module export map; symbols exported by vendor_boot/vendor_dlkm are satisfied by unchanged vendor modules")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    baseline = {k: norm_crc(v) for k, v in json.load(open(args.baseline)).items()}
    syms = parse_symvers(args.symvers)
    usage = None
    if args.usage and os.path.isfile(args.usage):
        usage = json.load(open(args.usage))
    elif args.usage:
        print("WARNING: usage map not found: %s (export_type/namespace checks reduced)" % args.usage,
              file=sys.stderr)

    errors = []
    warnings = []

    vendor_exports = set()
    if args.vendor_exports and os.path.isfile(args.vendor_exports):
        vd = json.load(open(args.vendor_exports))
        for s, mods in vd.get("symbols", {}).items():
            if any(m.startswith(("vendor_boot:", "vendor_dlkm:")) for m in mods):
                vendor_exports.add(s)
    elif args.vendor_exports:
        warnings.append("vendor export map not found: %s (all baseline symbols treated as kernel-required)" % args.vendor_exports)

    module_provided = sorted(s for s in baseline if s in vendor_exports)
    required_from_kernel = {s: c for s, c in baseline.items() if s not in vendor_exports}
    missing = sorted(s for s in required_from_kernel if s not in syms)
    module_provided_not_in_symvers = sorted(s for s in module_provided if s not in syms)
    crc_diff = []
    ns_bad = []
    gpl_bad = []
    for s, crc in sorted(baseline.items()):
        if s not in syms:
            continue
        e = syms[s]
        if e["crc"] != crc:
            crc_diff.append({"symbol": s, "stock": crc, "new": e["crc"],
                             "module": e["module"]})
        if e["namespace"]:
            users = (usage or {}).get("symbols", {}).get(s, {}).get("modules", [])
            mods = (usage or {}).get("modules", {})
            bad = []
            for m in users:
                info = mods.get(m)
                if info is not None and e["namespace"] not in info.get("import_ns", []):
                    bad.append(m)
            if bad:
                ns_bad.append({"symbol": s, "namespace": e["namespace"],
                               "modules_without_import_ns": sorted(bad)})
        if e["export_type"].endswith("_GPL"):
            users = (usage or {}).get("symbols", {}).get(s, {}).get("modules", [])
            mods = (usage or {}).get("modules", {})
            bad = []
            for m in users:
                info = mods.get(m)
                if info is not None and not is_gpl(info.get("license", "")):
                    bad.append({"module": m, "license": info.get("license", "")})
            if bad:
                gpl_bad.append({"symbol": s, "non_gpl_modules": bad})
            elif users and usage is None:
                warnings.append("symbol %s is GPL-only; license check skipped (no usage map)" % s)

    protected_removed = []
    protected_added = []
    protected_missing_from_symvers = []
    if args.protected_new and os.path.isfile(args.protected_new):
        base_prot = set(read_lines(args.protected_baseline))
        new_prot = set(read_lines(args.protected_new))
        protected_removed = sorted(base_prot - new_prot)
        protected_added = sorted(new_prot - base_prot)
        protected_missing_from_symvers = sorted(s for s in new_prot if s not in syms)
    else:
        warnings.append("protected-export comparison skipped (missing --protected-new or baseline)")

    abi_missing = {}
    for abi in args.abi_list:
        if os.path.isfile(abi):
            names = []
            for ln in read_lines(abi):
                if ln.startswith("["):
                    continue
                names.append(ln.strip())
            miss = sorted(s for s in names if s not in syms)
            abi_missing[os.path.basename(abi)] = miss
        else:
            warnings.append("ABI list not found: %s" % abi)

    ko_reports = []
    for ko in args.check_ko:
        if not os.path.isfile(ko):
            warnings.append("module not found, skipped: %s" % ko)
            continue
        req = dump_versions(ko)
        kmiss_all = sorted(s for s in req if s not in syms)
        kmiss = sorted(s for s in kmiss_all if s not in vendor_exports)
        kmod = sorted(s for s in kmiss_all if s in vendor_exports)
        kdiff = sorted(s for s in req if s in syms and syms[s]["crc"] != req[s])
        ko_reports.append({"ko": ko, "required_symbols": len(req),
                           "missing": kmiss, "crc_mismatch": kdiff,
                           "module_provided": kmod})

    if missing:
        errors.append("%d kernel-required symbols missing" % len(missing))
    if crc_diff:
        errors.append("%d required symbols with CRC mismatch" % len(crc_diff))
    if ns_bad:
        errors.append("%d required symbols exported in a namespace not imported by users" % len(ns_bad))
    if gpl_bad:
        errors.append("%d GPL-only symbols used by non-GPL modules" % len(gpl_bad))
    if protected_removed:
        errors.append("%d protected exports removed" % len(protected_removed))
    if protected_added:
        errors.append("%d protected exports added (set not identical)" % len(protected_added))
    if protected_missing_from_symvers:
        warnings.append("%d protected exports are not present in Module.symvers (may be trimmed or synthetic)" % len(protected_missing_from_symvers))
    for abi, miss in abi_missing.items():
        if miss:
            warnings.append("%s: %d symbols not present in Module.symvers" % (abi, len(miss)))
    for rep in ko_reports:
        if rep["missing"] or rep["crc_mismatch"]:
            errors.append("%s: %d missing / %d CRC mismatch" % (os.path.basename(rep["ko"]),
                                                               len(rep["missing"]),
                                                               len(rep["crc_mismatch"])))

    report = {
        "symvers": os.path.abspath(args.symvers),
        "baseline_symbols": len(baseline),
        "vendor_provided_symbols": len(module_provided),
        "required_from_kernel": len(required_from_kernel),
        "new_exports": len(syms),
        "missing": missing,
        "module_provided_not_in_symvers": module_provided_not_in_symvers,
        "crc_mismatch": crc_diff,
        "namespace_incompatible": ns_bad,
        "gpl_incompatible": gpl_bad,
        "protected_removed": protected_removed,
        "protected_added": protected_added,
        "protected_missing_from_symvers": protected_missing_from_symvers,
        "abi_missing": abi_missing,
        "ko_checks": ko_reports,
        "warnings": warnings,
        "errors": errors,
        "status": "PASS" if not errors else "FAIL",
    }
    if args.json_out:
        with open(args.json_out, "w") as f:
            json.dump(report, f, indent=2, sort_keys=True)

    print("== K90 Module.symvers KMI audit ==")
    print("baseline required symbols :", len(baseline))
    print("vendor module provided    :", len(module_provided))
    print("required from kernel      :", len(required_from_kernel))
    print("new kernel exports        :", len(syms))
    print("UNRESOLVED                :", len(missing))
    print("CRC_MISMATCH              :", len(crc_diff))
    print("MODULE_PROVIDED absent    :", len(module_provided_not_in_symvers))
    print("namespace incompatible    :", len(ns_bad))
    print("GPL incompatible          :", len(gpl_bad))
    print("protected removed/added   :", len(protected_removed), "/", len(protected_added))
    print("protected not in symvers  :", len(protected_missing_from_symvers))
    for abi, miss in abi_missing.items():
        print("ABI %-28s missing: %d" % (abi, len(miss)))
    for rep in ko_reports:
        print("module %-24s req=%d missing=%d crc_mismatch=%d module_provided=%d" %
              (os.path.basename(rep["ko"]), rep["required_symbols"],
               len(rep["missing"]), len(rep["crc_mismatch"]), len(rep["module_provided"])))
    for w in warnings:
        print("WARN:", w)
    for e in errors:
        print("ERROR:", e)
    print("RESULT:", report["status"])
    if missing[:10]:
        print("first missing:", ", ".join(missing[:10]))
    if crc_diff[:5]:
        print("first CRC diff:", crc_diff[:5])
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
