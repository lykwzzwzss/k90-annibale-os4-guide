#!/usr/bin/env python3
import json, glob, os, sys

WS = os.environ.get("K90_KERNEL_WS", "/path/to/k90kernel/kernel_part2_ws")
SYM = WS + "/src/bazel-bin/common/kernel_aarch64_autofdo/Module.symvers"
USAGE = WS + "/artifacts/stock_symbol_usage.json"
HOOKS_DIR = WS + "/src/common/include/trace/hooks"

syms = {}
for line in open(SYM):
    c = line.rstrip("\n").split("\t")
    if len(c) >= 4:
        syms[c[1]] = c[0]
usage = json.load(open(USAGE))["modules"]

def check_module(name):
    req = usage[name]["symbols"]
    present = [s for s in req if s in syms]
    missing = [s for s in req if s not in syms]
    mism = [(s, req[s], syms[s]) for s in present if req[s] != syms[s]]
    return len(req), len(present), len(mism), missing, mism

ok = True
for name in ("sched-walt.ko", "sched-penalty.ko"):
    total, present, mism, missing, mismatch = check_module(name)
    print(f"{name}: required={total} kernel_present={present} kernel_crc_ok={present-mism} vendor_or_missing={len(missing)} crc_mismatch={mism}")
    if name == "sched-walt.ko":
        if present != 297 or mism != 0 or len(missing) != 42: ok = False
    if name == "sched-penalty.ko":
        if present != 25 or mism != 0 or len(missing) != 0: ok = False
    if mismatch:
        print("  first mismatch:", mismatch[:3])

walt = usage["sched-walt.ko"]["symbols"]
hooks = sorted(s[len("__tracepoint_"):] for s in walt if s.startswith("__tracepoint_android_"))
header_text = ""
for p in glob.glob(HOOKS_DIR + "/*.h") + glob.glob(HOOKS_DIR + "/**/*.h", recursive=True):
    try: header_text += open(p, errors="ignore").read() + "\n"
    except Exception: pass
hooks_missing = [h for h in hooks if h not in header_text]
print(f"WALT android hooks: total={len(hooks)} found_in_headers={len(hooks)-len(hooks_missing)} missing={len(hooks_missing)}")
if hooks_missing: print("  missing hooks:", hooks_missing); ok = False
if len(hooks) != 45: ok = False

tsyms = ["__tracepoint_" + h for h in hooks]
ts_present = [s for s in tsyms if s in syms]
ts_mism = [s for s in ts_present if syms[s] != walt[s]]
print(f"WALT tracepoint symbols: total={len(tsyms)} present={len(ts_present)} crc_ok={len(ts_present)-len(ts_mism)}")
if len(ts_present) != 45 or ts_mism: ok = False
print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)