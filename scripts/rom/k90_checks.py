#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""k90_checks.py — K90 可复现流水线的检查/解析核心（仅标准库）。

子命令：
  get                 读取 rules.json 字段
  validate-rules      规则结构与版本范围校验
  check-tools         工具锁版本/哈希校验
  overlay             解析 fstab lowerdir，给出有效 overlay 视图来源顺序
  plan                按规则生成删除/保留计划（有效视图定位）
  dangling            悬空引用扫描（权限 XML/预装/云控/白名单/metadata 等）
  init                检查 init service 指向的二进制是否存在、是否指向已删项
  uuid                检查 UUID/压缩/时间戳是否与基线一致
  mkfs-options        解析 mkfs_options，输出 shell/json
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

PARTITION_MOUNTS = {
    "mi_ext": "/mi_ext",
    "product": "/product",
    "system": "/",
    "system_ext": "/system_ext",
    "vendor": "/vendor",
    "odm": "/odm",
    "vendor_dlkm": "/vendor_dlkm",
    "system_dlkm": "/system_dlkm",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path: str, data) -> None:
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def print_lines(lines) -> None:
    for line in lines:
        print(line)


# ---------------------------------------------------------------------------
# fstab / overlay
# ---------------------------------------------------------------------------

def parse_fstab(path: str):
    """返回 overlay 挂载条目：{mnt_point, lowerdirs, line, raw}。"""
    entries = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for lineno, line in enumerate(f, 1):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            fields = s.split()
            if len(fields) < 4 or fields[2] != "overlay":
                continue
            lowerdirs = []
            for tok in fields[3].split(","):
                if tok.startswith("lowerdir="):
                    val = tok.split("=", 1)[1].strip().strip('"').strip("'")
                    lowerdirs = [x for x in val.split(":") if x]
            if lowerdirs:
                entries.append({"mnt_point": fields[1], "lowerdirs": lowerdirs, "line": lineno, "raw": s})
    return entries


def classify_lowerdir(path: str, pangu_prefix: str) -> str:
    p = path.rstrip("/")
    if p == "/mnt/vendor/mi_ext" or p.startswith("/mnt/vendor/mi_ext/"):
        p = "/mi_ext" + p[len("/mnt/vendor/mi_ext"):]
    if p == "/mi_ext" or p.startswith("/mi_ext/"):
        return "mi_ext"
    if p == pangu_prefix or p.startswith(pangu_prefix + "/"):
        return "pangu"
    if p == "/product" or p.startswith("/product/"):
        return "mi_product"
    if p == "/system" or p.startswith("/system/"):
        return "system"
    return "other"


def map_lowerdir(path: str):
    """把 lowerdir 路径映射到 (partition, 相对路径)。"""
    if path == "/mnt/vendor/mi_ext" or path.startswith("/mnt/vendor/mi_ext/"):
        path = "/mi_ext" + path[len("/mnt/vendor/mi_ext"):]
    best = None
    for part, mnt in PARTITION_MOUNTS.items():
        if path == mnt or path.startswith(mnt.rstrip("/") + "/"):
            if best is None or len(mnt) > len(best[1]):
                best = (part, mnt)
    if best is None:
        return None, None
    part, mnt = best
    rel = path[len(mnt):].lstrip("/")
    return part, rel


def detect_roots(unpacked: str):
    roots = {}
    if not os.path.isdir(unpacked):
        return roots
    for name in sorted(os.listdir(unpacked)):
        p = os.path.join(unpacked, name)
        if name == "config" or not os.path.isdir(p):
            continue
        roots[name] = p
    return roots


def resolve_target(entries, target: str, roots, priority):
    """按 fstab overlay 解析 target 的 lowerdir 候选（按规则优先级排序）。"""
    target = target.rstrip("/") or "/"
    pangu_prefix = "/product/pangu/system"
    matches = [e for e in entries if target == e["mnt_point"] or target.startswith(e["mnt_point"].rstrip("/") + "/")]
    matches.sort(key=lambda e: len(e["mnt_point"]), reverse=True)
    candidates = []
    for e in matches:
        base = e["mnt_point"].rstrip("/")
        rel = target[len(base):].lstrip("/") if len(target) > len(base) else ""
        for ld in e["lowerdirs"]:
            cand = ld.rstrip("/") + ("/" + rel if rel else "")
            part, prel = map_lowerdir(cand)
            if part is None:
                continue
            candidates.append({
                "lowerdir": ld,
                "rank_key": classify_lowerdir(ld, pangu_prefix),
                "partition": part,
                "path": prel,
                "candidate": cand,
            })
    if not candidates:
        part, prel = map_lowerdir(target)
        if part is not None:
            candidates.append({"lowerdir": None, "rank_key": "direct", "partition": part, "path": prel, "candidate": target})
    order = {k: i for i, k in enumerate(priority)}
    candidates.sort(key=lambda c: order.get(c["rank_key"], len(order) + 1))
    seen = set()
    uniq = []
    for c in candidates:
        key = (c["partition"], c["path"])
        if key in seen:
            continue
        seen.add(key)
        c = dict(c)
        c["exists"] = bool(roots) and os.path.lexists(os.path.join(roots.get(c["partition"], ""), c["path"]))
        uniq.append(c)
    effective = None
    for c in uniq:
        if c["exists"]:
            effective = c
            break
    for c in uniq:
        c["effective"] = bool(effective is not None and c is effective)
    return uniq, effective


def priority_warnings(entries, priority):
    order = {k: i for i, k in enumerate(priority)}
    warnings = []
    for e in entries:
        ranks = [classify_lowerdir(ld, "/product/pangu/system") for ld in e["lowerdirs"]]
        vals = [order.get(r, 99) for r in ranks]
        if vals != sorted(vals):
            warnings.append("fstab 第 %d 行 %s 的 lowerdir 顺序 %s 与规则优先级 %s 不一致" % (e["line"], e["mnt_point"], ranks, priority))
    return warnings


def path_exists_in_view(entries, target, roots, priority):
    candidates, _ = resolve_target(entries, target, roots, priority)
    for c in candidates:
        if c["exists"]:
            return True
    return False


# ---------------------------------------------------------------------------
# 通用
# ---------------------------------------------------------------------------

def cmd_get(args):
    data = load_json(args.rules)
    cur = data
    for key in args.key.split("."):
        cur = cur[key]
    if args.format == "lines":
        if isinstance(cur, list):
            print("\n".join(str(x) for x in cur))
        else:
            print(cur)
    elif isinstance(cur, (dict, list)):
        print(json.dumps(cur, ensure_ascii=False))
    else:
        print(cur)
    return 0


def flatten_keep(rules):
    pkgs = []
    paths = []
    for group in rules.get("keep", []):
        pkgs.extend(group.get("packages", []))
        paths.extend(group.get("paths", []))
    return pkgs, paths


def cmd_validate_rules(args):
    errors = []
    warnings = []
    try:
        rules = load_json(args.rules)
    except Exception as exc:
        print("ERROR 无法读取规则: %s" % exc)
        return 1
    required = ["schema_version", "rule_version", "ota", "applies_to", "overlay", "delete", "modify", "keep", "dangling_refs", "init_services", "avb", "kernelsu", "repack", "reproducibility", "flash_package"]
    for key in required:
        if key not in rules:
            errors.append("缺少顶层字段: %s" % key)
    if not rules.get("rule_version"):
        errors.append("rule_version 为空")
    if not rules.get("schema_version"):
        errors.append("schema_version 为空")

    ota = rules.get("ota", {})
    for key in ["path", "size", "sha256", "fingerprint", "device", "rom_version"]:
        if not ota.get(key):
            errors.append("ota.%s 缺失" % key)
    applies = rules.get("applies_to", {})
    rng = applies.get("rom_version_range", {})
    if not rng.get("min") or not rng.get("max_exclusive"):
        errors.append("applies_to.rom_version_range 缺少 min/max_exclusive")
    globs = applies.get("ota_filename_globs", [])
    if not globs:
        errors.append("applies_to.ota_filename_globs 为空")
    if ota.get("path") and globs:
        base = os.path.basename(ota["path"])
        if not any(fnmatch.fnmatch(base, g) for g in globs):
            errors.append("OTA 文件名 %s 不匹配版本范围 glob %s" % (base, globs))
    if ota.get("rom_version") and applies.get("rom_versions") and ota["rom_version"] not in applies["rom_versions"]:
        errors.append("ota.rom_version=%s 不在 applies_to.rom_versions=%s 中" % (ota["rom_version"], applies["rom_versions"]))

    delete = rules.get("delete", [])
    if not isinstance(delete, list) or not delete:
        errors.append("delete 规则为空")
    delete_pkgs = set()
    seen_ids = set()
    for d in delete:
        did = d.get("id")
        if not did:
            errors.append("delete 条目缺少 id: %r" % d)
            continue
        if did in seen_ids:
            errors.append("delete id 重复: %s" % did)
        seen_ids.add(did)
        if not (d.get("package") or d.get("process") or d.get("path") or d.get("expect_paths")):
            errors.append("delete %s 缺少 package/process/path/expect_paths" % did)
        if d.get("package"):
            delete_pkgs.add(d["package"])
        if not d.get("expect_paths") and not d.get("path"):
            warnings.append("delete %s 未给出路径，plan 需按包名/进程定位（需要 aapt2/扫描）" % did)
    keep_pkgs, keep_paths = flatten_keep(rules)
    overlap = sorted(delete_pkgs & set(keep_pkgs))
    if overlap:
        errors.append("删除与保留冲突: %s" % overlap)

    overlay = rules.get("overlay", {})
    if not overlay.get("fstab"):
        errors.append("overlay.fstab 缺失")
    if not overlay.get("priority"):
        errors.append("overlay.priority 为空")

    dr = rules.get("dangling_refs", {})
    cats = dr.get("categories", [])
    if not cats:
        errors.append("dangling_refs.categories 为空")
    for c in cats:
        if not c.get("id") or not c.get("globs"):
            errors.append("dangling 类别缺少 id/globs: %r" % c)
        if c.get("severity") not in ("fail", "report", "warn"):
            errors.append("dangling 类别 %s severity 非法: %s" % (c.get("id"), c.get("severity")))
    if "metadata_records" not in dr:
        errors.append("dangling_refs.metadata_records 缺失")

    init = rules.get("init_services", {})
    if not init.get("rc_globs") or not init.get("binary_prefixes"):
        errors.append("init_services 缺少 rc_globs/binary_prefixes")

    avb = rules.get("avb", {})
    if avb.get("policy") not in ("self_sign_recompute", "flags3_disable_verity_verification"):
        errors.append("avb.policy 非法: %s" % avb.get("policy"))
    if not avb.get("descriptor_partitions"):
        errors.append("avb.descriptor_partitions 缺失")
    if avb.get("status") not in ("validated", "hardware_verified_flags0_pass"):
        warnings.append("avb.status=%s（AVB 策略尚未经实机验证）" % avb.get("status"))

    ksu_cfg = rules.get("kernelsu", {})
    lock_rel = ksu_cfg.get("lock_file")
    if not lock_rel:
        errors.append("kernelsu.lock_file 缺失")
    else:
        lock_path = lock_rel if os.path.isabs(lock_rel) else os.path.join(args.root, lock_rel)
        if not os.path.isfile(lock_path):
            errors.append("KernelSU 锁文件不存在: %s" % lock_path)
        else:
            try:
                ksu = load_json(lock_path)
            except Exception as exc:
                errors.append("KernelSU 锁文件解析失败: %s" % exc)
                ksu = {}
            if not ksu.get("version"):
                errors.append("KernelSU 锁文件缺少 version")
            arts = ksu.get("artifacts", [])
            if not arts:
                errors.append("KernelSU 锁文件缺少 artifacts")
            for a in arts:
                if not a.get("sha256"):
                    warnings.append("BLOCKED KernelSU 产物 %s 的 sha256 为空（首次 apply 前必须填写）" % a.get("name"))
    ksu_mode = (rules.get("ksu_mode") or "lkm").lower()
    if ksu_mode not in ("lkm", "builtin"):
        errors.append("ksu_mode 必须是 lkm 或 builtin: %s" % ksu_mode)
    if ksu_mode == "builtin":
        builtin_rel = rules.get("builtin_kernel_dir")
        if not builtin_rel:
            errors.append("ksu_mode=builtin 需要 builtin_kernel_dir")
        else:
            builtin_dir = builtin_rel if os.path.isabs(builtin_rel) else os.path.join(args.root, builtin_rel)
            if not os.path.isdir(builtin_dir):
                errors.append("builtin_kernel_dir 不存在: %s" % builtin_dir)
            else:
                for fn in ("boot.img", "init_boot.img", "vendor_boot.img", "system_dlkm.img", "vbmeta.img"):
                    if not os.path.isfile(os.path.join(builtin_dir, fn)):
                        errors.append("builtin_kernel_dir 缺少 %s" % fn)
    else:
        if ksu.get("mode") != "LKM" or ksu.get("target_partition") != "init_boot":
            errors.append("KernelSU 必须为 LKM + 修补 init_boot")

    flash = rules.get("flash_package", {})
    if flash.get("format") != "fastboot_images" or not flash.get("not_recovery_zip"):
        errors.append("flash_package 必须为 fastboot_images 且 not_recovery_zip=true")
    forbid = flash.get("forbid_commands", [])
    for must in ["fastboot -w", "fastboot erase userdata", "fastboot flashing lock", "fastboot oem lock"]:
        if must not in forbid:
            errors.append("flash_package.forbid_commands 缺少 %s" % must)
    for key in ["slot", "required_files", "manifest_fields", "rollback_required"]:
        if key not in flash:
            errors.append("flash_package.%s 缺失" % key)
    if not flash.get("rollback_required"):
        errors.append("flash_package.rollback_required 必须为 true")

    repack = rules.get("repack", {})
    if not repack.get("partitions"):
        errors.append("repack.partitions 为空")
    if int(repack.get("workers", 2)) > 2:
        warnings.append("repack.workers=%s 超过低内存建议值 2" % repack.get("workers"))
    if not repack.get("script"):
        errors.append("repack.script 缺失")

    repro = rules.get("reproducibility", {})
    for key in ["uuid", "compression", "timestamp", "image_sha256"]:
        if key not in repro.get("must_compare", []):
            errors.append("reproducibility.must_compare 缺少 %s" % key)
    if not repro.get("manifest_template"):
        errors.append("reproducibility.manifest_template 缺失")

    for m in rules.get("modify", []):
        if m.get("status") == "pending_selector_audit":
            warnings.append("modify %s 选择器待审计（apply 前必须补全）" % m.get("id"))
        if m.get("kind") in ("xml-remove-elements", "xml-set-text", "json-edit"):
            if not m.get("selector") and not m.get("ops"):
                errors.append("modify %s 缺少 selector/ops" % m.get("id"))
        if m.get("kind") == "component-disable":
            impl = m.get("implementation", {})
            if not impl.get("priority"):
                errors.append("modify %s 缺少 implementation.priority" % m.get("id"))
            if not impl.get("boot_oneshot", {}).get("components_disable"):
                errors.append("modify %s 缺少 boot_oneshot.components_disable" % m.get("id"))
        if m.get("kind") == "init-boot-tune":
            for key in ("partition", "rc_path", "rc_config_path", "rc_uid", "rc_gid", "rc_mode", "selinux_label", "actions"):
                if m.get(key) in (None, "", {}):
                    errors.append("modify %s 缺少 %s" % (m.get("id"), key))
            writes = {w.get("path"): w.get("value") for w in m.get("actions", {}).get("write", [])}
            for req in m.get("required_writes", []):
                if writes.get(req.get("path")) != req.get("value"):
                    errors.append("modify %s required_write 未满足: %s=%s" % (m.get("id"), req.get("path"), req.get("value")))
            if m.get("service") or m.get("zram"):
                errors.append("modify %s 不应再包含 service/zram（方案 B 使用 post_fs_data）" % m.get("id"))
            post = m.get("post_fs_data")
            if not isinstance(post, list) or not post:
                errors.append("modify %s 缺少 post_fs_data" % m.get("id"))
            else:
                post_map = {w.get("path"): w.get("value") for w in post}
                for w in post:
                    if not w.get("path") or not w.get("value"):
                        errors.append("modify %s post_fs_data 条目缺少 path/value" % m.get("id"))
                if post_map.get("/sys/block/zram0/comp_algorithm") != "lz4kd":
                    errors.append("modify %s post_fs_data 必须写 comp_algorithm=lz4kd" % m.get("id"))
                if post_map.get("/sys/block/zram0/recomp_algorithm") != "algo=zstd priority=1":
                    errors.append("modify %s post_fs_data 必须写 recomp_algorithm=\"algo=zstd priority=1\"" % m.get("id"))

    for w in warnings:
        print("WARN   " + w)
    for e in errors:
        print("ERROR  " + e)
    print("validate-rules: errors=%d warnings=%d rule_version=%s" % (len(errors), len(warnings), rules.get("rule_version")))
    if args.out:
        write_json(args.out, {"checked_at": now_iso(), "errors": errors, "warnings": warnings, "rule_version": rules.get("rule_version")})
    return 1 if errors else 0


def cmd_check_tools(args):
    lock = load_json(args.lock)
    errors = []
    blockers = []
    rows = []
    for t in lock.get("tools", []):
        name = t.get("name", "?")
        rel = t.get("path")
        entry = {"name": name, "path": rel, "status": "ok", "sha256_ok": None, "version_ok": None}
        if not rel:
            entry["status"] = "missing"
            blockers.append("%s: %s" % (name, t.get("blocker", "未提供路径")))
            rows.append(entry)
            continue
        path = rel if os.path.isabs(rel) else os.path.join(args.root, rel)
        if not os.path.isfile(path):
            entry["status"] = "missing"
            blockers.append("%s: 文件不存在 %s" % (name, path))
            rows.append(entry)
            continue
        actual = sha256_file(path)
        entry["sha256_ok"] = actual == t.get("sha256")
        if not entry["sha256_ok"]:
            entry["status"] = "hash_mismatch"
            errors.append("%s 哈希不匹配: expected=%s actual=%s" % (name, t.get("sha256"), actual))
        if t.get("version_cmd") and t.get("expected_version"):
            try:
                proc = subprocess.run([path] + list(t["version_cmd"]), capture_output=True, text=True, timeout=20)
                out = (proc.stdout or "") + (proc.stderr or "")
                entry["version_ok"] = t["expected_version"] in out
                if not entry["version_ok"]:
                    errors.append("%s 版本不匹配: expected=%s actual=%s" % (name, t["expected_version"], out.strip().splitlines()[:2]))
                    entry["status"] = "version_mismatch"
            except Exception as exc:
                entry["version_ok"] = False
                entry["status"] = "version_error"
                errors.append("%s 版本检测失败: %s" % (name, exc))
        rows.append(entry)
    for r in rows:
        print("%-18s %-10s sha256=%s version=%s" % (r["name"], r["status"], r["sha256_ok"], r["version_ok"]))
    for b in blockers:
        print("BLOCKER  " + b)
    for e in errors:
        print("ERROR    " + e)
    print("check-tools: errors=%d blockers=%d" % (len(errors), len(blockers)))
    if args.out:
        write_json(args.out, {"checked_at": now_iso(), "tools": rows, "errors": errors, "blockers": blockers})
    return 1 if errors else 0


def cmd_overlay(args):
    rules = load_json(args.rules) if args.rules else {}
    priority = rules.get("overlay", {}).get("priority", ["mi_ext", "mi_product", "pangu", "system"])
    if not os.path.isfile(args.fstab):
        print("ERROR  fstab 不存在: %s" % args.fstab)
        return 1
    entries = parse_fstab(args.fstab)
    if not entries:
        print("ERROR  fstab 中没有 overlay lowerdir 条目: %s" % args.fstab)
        return 1
    warnings = priority_warnings(entries, priority)
    roots = detect_roots(args.unpacked) if args.unpacked else {}
    result = {"checked_at": now_iso(), "fstab": args.fstab, "priority": priority, "entries": entries, "warnings": warnings}
    if args.target:
        candidates, effective = resolve_target(entries, args.target, roots, priority)
        result["target"] = args.target
        result["candidates"] = candidates
        result["effective"] = effective
        if not candidates:
            print("ERROR  target 未匹配任何 overlay/分区: %s" % args.target)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("target: %s" % args.target)
            for i, c in enumerate(candidates):
                mark = "<== effective" if c["effective"] else ""
                exists = "exists" if c["exists"] else "absent"
                print("  [%d] rank=%-10s %s (%s) %s %s" % (i, c["rank_key"], c["candidate"], exists, c["partition"], mark))
            print("effective: %s" % (effective["candidate"] if effective else "NONE"))
    else:
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            for e in entries:
                print("line %d: %s -> lowerdir=%s" % (e["line"], e["mnt_point"], ":".join(e["lowerdirs"])))
    for w in warnings:
        print("WARN   " + w)
    if args.out:
        write_json(args.out, result)
    return 0


def cmd_plan(args):
    rules = load_json(args.rules)
    priority = rules.get("overlay", {}).get("priority", ["mi_ext", "mi_product", "pangu", "system"])
    roots = detect_roots(args.unpacked)
    plan = {
        "schema_version": rules.get("schema_version"),
        "rule_version": rules.get("rule_version"),
        "generated_at": now_iso(),
        "dry_run": bool(args.dry_run),
        "rom_version": rules.get("ota", {}).get("rom_version"),
        "fingerprint": rules.get("ota", {}).get("fingerprint"),
        "inputs": {"rules": args.rules, "unpacked": args.unpacked, "fstab": args.fstab},
        "status": "ok",
        "deletes": [],
        "modify_pending": [],
        "infra_blockers": [],
        "rule_blockers": [],
        "warnings": [],
    }
    if not roots:
        plan["infra_blockers"].append("unpacked/ 下没有已解包分区目录（需要先执行解包阶段）")
    entries = []
    if os.path.isfile(args.fstab):
        entries = parse_fstab(args.fstab)
        if not entries:
            plan["infra_blockers"].append("fstab 中无 overlay lowerdir 条目: %s" % args.fstab)
    else:
        plan["infra_blockers"].append("fstab 不存在: %s" % args.fstab)
    plan["warnings"].extend(priority_warnings(entries, priority))

    if roots and entries:
        for d in rules.get("delete", []):
            rec = {"id": d.get("id"), "kind": d.get("kind"), "targets": [], "status": "unknown"}
            targets = list(d.get("expect_paths") or ([d["path"]] if d.get("path") else []))
            if not targets:
                rec["status"] = "needs_package_scan"
                rec["locate"] = d.get("locate", "package-name")
                plan["rule_blockers"].append("delete %s 未提供 expect_paths，需按包名/进程定位（aapt2/init 扫描）" % d.get("id"))
                plan["deletes"].append(rec)
                continue
            not_found = 0
            for t in targets:
                candidates, effective = resolve_target(entries, t, roots, priority)
                copies = [c["candidate"] for c in candidates if c["exists"]]
                rec["targets"].append({"target": t, "copies_in_all_lowerdirs": copies, "effective": effective["candidate"] if effective else None})
                if not copies:
                    not_found += 1
            if not_found == 0:
                rec["status"] = "found"
            elif not_found == len(targets) and d.get("optional"):
                rec["status"] = "optional_absent"
            else:
                rec["status"] = "not_found"
                plan["rule_blockers"].append("delete %s 目标未在有效视图找到: %s" % (d.get("id"), targets))
            plan["deletes"].append(rec)
    else:
        for d in rules.get("delete", []):
            plan["deletes"].append({"id": d.get("id"), "kind": d.get("kind"), "status": "blocked_no_unpacked", "targets": []})

    for m in rules.get("modify", []):
        if m.get("status") == "pending_selector_audit":
            plan["modify_pending"].append({"id": m.get("id"), "kind": m.get("kind"), "status": m.get("status")})

    hard = bool(plan["rule_blockers"])
    infra = bool(plan["infra_blockers"])
    if hard or infra:
        plan["status"] = "blocked" if infra and not hard else "failed"
    if args.out:
        write_json(args.out, plan)
    print("plan: status=%s rule_version=%s deletes=%d modify_pending=%d" % (plan["status"], plan["rule_version"], len(plan["deletes"]), len(plan["modify_pending"])))
    for rec in plan["deletes"]:
        print("  delete %-32s %s" % (rec["id"], rec["status"]))
    for b in plan["infra_blockers"]:
        print("BLOCKED " + b)
    for b in plan["rule_blockers"]:
        print("ERROR   " + b)
    for w in plan["warnings"]:
        print("WARN    " + w)
    if hard:
        return 1
    if infra and not args.dry_run:
        return 3
    return 0


# ---------------------------------------------------------------------------
# 悬空引用
# ---------------------------------------------------------------------------

def collect_tokens(rules):
    tokens = set()
    deny = set(rules.get("dangling_refs", {}).get("token_denylist", []))
    for d in rules.get("delete", []):
        for key in ("package", "process"):
            if d.get(key):
                tokens.add(d[key])
        for p in d.get("expect_paths", []) or []:
            b = os.path.basename(p.rstrip("/"))
            if b and b not in deny:
                tokens.add(b)
        if d.get("path"):
            b = os.path.basename(d["path"].rstrip("/"))
            if b and b not in deny:
                tokens.add(b)
    return sorted(tokens)


def token_regex(token: str):
    return re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(token) + r"(?![A-Za-z0-9_.-])")


def read_text_limited(path: str, limit: int = 4 * 1024 * 1024):
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            if b"\x00" in head:
                return None
            f.seek(0)
            data = f.read(limit)
        return data.decode("utf-8", errors="ignore")
    except OSError:
        return None


def match_category(relpath: str, categories):
    for cat in categories:
        for g in cat.get("globs", []):
            if fnmatch.fnmatch(relpath, g):
                return cat
    return None


def cmd_dangling(args):
    rules = load_json(args.rules)
    dr = rules.get("dangling_refs", {})
    categories = dr.get("categories", [])
    exempt_paths = set(dr.get("exempt_paths", []))
    tokens = collect_tokens(rules)
    patterns = [(t, token_regex(t)) for t in tokens]
    roots = detect_roots(args.unpacked)
    findings = []
    scanned_files = 0
    if not roots:
        print("ERROR  unpacked/ 下没有已解包分区目录: %s" % args.unpacked)
        return 3

    def add_finding(f):
        if not f["file"].startswith("config/"):
            if "/" + f["file"] in exempt_paths:
                f["exempt"] = True
        findings.append(f)

    for part, root in roots.items():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                cat = match_category(rel, categories)
                if cat is None:
                    continue
                text = read_text_limited(path)
                if text is None:
                    continue
                scanned_files += 1
                count = 0
                for lineno, line in enumerate(text.splitlines(), 1):
                    for tok, rx in patterns:
                        if rx.search(line):
                            add_finding({"category": cat["id"], "severity": cat.get("severity", "report"), "file": "%s/%s" % (part, rel), "line": lineno, "token": tok, "excerpt": line.strip()[:240]})
                            count += 1
                    if count > 200:
                        break
                if count > 200:
                    add_finding({"category": cat["id"], "severity": "report", "file": "%s/%s" % (part, rel), "line": 0, "token": "*", "excerpt": "findings truncated at 200 lines"})
    meta = dr.get("metadata_records", {})
    for part in sorted(roots):
        for kind, cfg in meta.items():
            path = os.path.join(args.unpacked, "config", "%s_%s" % (part, kind))
            if not os.path.isfile(path):
                continue
            text = read_text_limited(path)
            if text is None:
                continue
            scanned_files += 1
            for lineno, line in enumerate(text.splitlines(), 1):
                for tok, rx in patterns:
                    if rx.search(line):
                        raw = line.strip().split()[0]
                        path = unescape_fc_path(raw) if kind == "file_contexts" else raw
                        mount = PARTITION_MOUNTS.get(part, "")
                        full = path if mount == "/" else mount + path
                        f = {"category": kind, "severity": cfg.get("severity", "fail"), "file": "config/%s_%s" % (part, kind), "line": lineno, "token": tok, "excerpt": line.strip()[:240]}
                        if full in exempt_paths:
                            f["exempt"] = True
                        findings.append(f)
    summary = {}
    for f in findings:
        key = "%s/%s" % (f["category"], "exempt" if f.get("exempt") else f["severity"])
        summary[key] = summary.get(key, 0) + 1
    fail_count = sum(1 for f in findings if f["severity"] == "fail" and not f.get("exempt"))
    result = {"checked_at": now_iso(), "tokens": tokens, "exempt_paths": sorted(exempt_paths), "scanned_files": scanned_files, "findings": findings, "summary": summary, "fail_count": fail_count}
    if args.out:
        write_json(args.out, result)
    print("dangling: scanned_files=%d findings=%d fail=%d exempt=%d tokens=%d" % (
        scanned_files, len(findings), fail_count,
        sum(1 for f in findings if f.get("exempt")), len(tokens)))
    for k in sorted(summary):
        print("  %-32s %d" % (k, summary[k]))
    shown = 0
    for f in findings:
        if shown >= args.max_print:
            break
        if f.get("exempt"):
            continue
        print("  [%s] %s:%s token=%s | %s" % (f["severity"], f["file"], f["line"], f["token"], f["excerpt"]))
        shown += 1
    if len(findings) > args.max_print:
        print("  ... 其余 %d 条见报告 %s" % (len(findings) - args.max_print, args.out or "(未写文件)"))
    return 1 if fail_count and not args.no_fail else 0


# ---------------------------------------------------------------------------
# init services
# ---------------------------------------------------------------------------

def cmd_init(args):
    rules = load_json(args.rules)
    cfg = rules.get("init_services", {})
    globs = cfg.get("rc_globs", [])
    prefixes = cfg.get("binary_prefixes", [])
    priority = rules.get("overlay", {}).get("priority", ["mi_ext", "mi_product", "pangu", "system"])
    roots = detect_roots(args.unpacked)
    if not roots:
        print("ERROR  unpacked/ 下没有已解包分区目录: %s" % args.unpacked)
        return 3
    baseline_roots = detect_roots(args.baseline) if getattr(args, "baseline", None) else {}
    entries = []
    if args.fstab and os.path.isfile(args.fstab):
        entries = parse_fstab(args.fstab)
    tokens = collect_tokens(rules)
    patterns = [(t, token_regex(t)) for t in tokens]
    findings = []
    scanned = 0
    svc_re = re.compile(r"^\s*service\s+(\S+)\s+(\S+)")
    for part, root in roots.items():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                if not fn.endswith(".rc"):
                    continue
                path = os.path.join(dirpath, fn)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                if not any(fnmatch.fnmatch(rel, g) for g in globs):
                    continue
                text = read_text_limited(path)
                if text is None:
                    continue
                scanned += 1
                for lineno, line in enumerate(text.splitlines(), 1):
                    m = svc_re.match(line)
                    if not m:
                        continue
                    svc, binary = m.group(1), m.group(2)
                    if not any(binary.startswith(p) for p in prefixes):
                        continue
                    exists = path_exists_in_view(entries, binary, roots, priority) if entries else False
                    if not exists:
                        part_bin, rel_bin = map_lowerdir(binary)
                        if part_bin is not None and os.path.lexists(os.path.join(roots.get(part_bin, ""), rel_bin)):
                            exists = True
                    if not exists:
                        ref_by_token = any(rx.search(binary) for tok, rx in patterns)
                        existed_in_baseline = False
                        if baseline_roots:
                            part_bin, rel_bin = map_lowerdir(binary)
                            if part_bin is not None and os.path.lexists(os.path.join(baseline_roots.get(part_bin, ""), rel_bin)):
                                existed_in_baseline = True
                        if ref_by_token or existed_in_baseline:
                            findings.append({"severity": cfg.get("severity", "fail"), "kind": "missing_binary", "file": "%s/%s" % (part, rel), "line": lineno, "service": svc, "binary": binary, "deleted_by_rules": bool(ref_by_token), "existed_in_baseline": existed_in_baseline})
                        else:
                            findings.append({"severity": "report", "kind": "missing_binary_preexisting", "file": "%s/%s" % (part, rel), "line": lineno, "service": svc, "binary": binary})
                    for tok, rx in patterns:
                        if rx.search(line):
                            findings.append({"severity": "fail", "kind": "deleted_token_reference", "file": "%s/%s" % (part, rel), "line": lineno, "service": svc, "binary": binary, "token": tok})
    fail_count = sum(1 for f in findings if f["severity"] == "fail")
    result = {"checked_at": now_iso(), "scanned_rc_files": scanned, "findings": findings, "fail_count": fail_count}
    if args.out:
        write_json(args.out, result)
    print("init: scanned_rc=%d findings=%d fail=%d" % (scanned, len(findings), fail_count))
    for f in findings:
        if f["kind"].startswith("missing_binary"):
            print("  [%s] %s:%s service=%s binary=%s 不存在" % (f["severity"], f["file"], f["line"], f["service"], f["binary"]))
        else:
            print("  [%s] %s:%s service=%s 引用已删项 token=%s" % (f["severity"], f["file"], f["line"], f["service"], f["token"]))
    return 1 if fail_count and not args.no_fail else 0


# ---------------------------------------------------------------------------
# mkfs options / UUID
# ---------------------------------------------------------------------------

def parse_mkfs_options(path: str):
    comp = ts = uuid = None
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            if "mkfs.erofs options:" not in line:
                continue
            opts = line.split("mkfs.erofs options:", 1)[1].strip().split()
            i = 0
            while i < len(opts):
                t = opts[i]
                if t.startswith("-z"):
                    comp = t
                elif t == "-T" and i + 1 < len(opts):
                    ts = opts[i + 1]
                    i += 1
                elif t == "-U" and i + 1 < len(opts):
                    uuid = opts[i + 1]
                    i += 1
                i += 1
            break
    return {"compression": comp, "timestamp": ts, "uuid": uuid}


def cmd_mkfs_options(args):
    if not os.path.isfile(args.file):
        print("ERROR  mkfs_options 不存在: %s" % args.file, file=sys.stderr)
        return 3
    opts = parse_mkfs_options(args.file)
    if args.format == "shell":
        print("%s %s %s" % (opts["compression"] or "", opts["timestamp"] or "", opts["uuid"] or ""))
    else:
        print(json.dumps(opts, ensure_ascii=False))
    return 0


def cmd_uuid(args):
    rules = load_json(args.rules)
    parts = rules.get("repack", {}).get("partitions", [])
    findings = []
    blocked = []
    checked = 0
    uuid_re = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
    for part in parts:
        cur_path = os.path.join(args.unpacked, "config", "%s_mkfs_options" % part)
        if not os.path.isfile(cur_path):
            blocked.append("%s: 当前 mkfs_options 不存在: %s" % (part, cur_path))
            continue
        cur = parse_mkfs_options(cur_path)
        if not cur["uuid"] or not uuid_re.match(cur["uuid"]):
            findings.append({"partition": part, "field": "uuid", "severity": "fail", "detail": "当前 UUID 缺失或非法: %s" % cur["uuid"]})
        if not cur["compression"]:
            findings.append({"partition": part, "field": "compression", "severity": "fail", "detail": "当前压缩参数缺失"})
        if not cur["timestamp"]:
            findings.append({"partition": part, "field": "timestamp", "severity": "fail", "detail": "当前时间戳缺失"})
        base_path = os.path.join(args.baseline, "%s_mkfs_options" % part) if args.baseline else ""
        if not args.baseline or not os.path.isfile(base_path):
            blocked.append("%s: 基线 mkfs_options 不存在（首次成功后记录到 baseline）" % part)
            continue
        base = parse_mkfs_options(base_path)
        checked += 1
        for field in ("uuid", "compression", "timestamp"):
            if cur.get(field) != base.get(field):
                findings.append({"partition": part, "field": field, "severity": "fail", "detail": "原厂=%s 当前=%s" % (base.get(field), cur.get(field))})
    fail_count = sum(1 for f in findings if f["severity"] == "fail")
    result = {"checked_at": now_iso(), "checked": checked, "findings": findings, "blocked": blocked, "fail_count": fail_count}
    if args.out:
        write_json(args.out, result)
    print("uuid: checked=%d findings=%d fail=%d blocked=%d" % (checked, len(findings), fail_count, len(blocked)))
    for f in findings:
        print("  [%s] %s %s: %s" % (f["severity"], f["partition"], f["field"], f["detail"]))
    for b in blocked:
        print("  BLOCKED " + b)
    if fail_count:
        return 1
    if blocked and checked == 0:
        return 3
    return 0


# ---------------------------------------------------------------------------
# metadata / reverse diff / image meta
# ---------------------------------------------------------------------------

def unescape_fc_path(p: str) -> str:
    return re.sub(r"\\(.)", r"\1", p)


def tree_paths(root: str):
    entries = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            rel = os.path.relpath(os.path.join(dirpath, name), root).replace(os.sep, "/")
            entries.add("/" + rel)
    return entries


def config_paths(path: str, unescape: bool = False):
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.strip()
            if not s:
                continue
            tok = s.split()[0]
            out.append(unescape_fc_path(tok) if unescape else tok)
    return out


def cmd_metadata(args):
    rules = load_json(args.rules)
    parts = args.partitions.split(",") if args.partitions else rules.get("repack", {}).get("partitions", [])
    findings = []
    checked = []
    for part in parts:
        root = os.path.join(args.unpacked, part)
        if not os.path.isdir(root):
            findings.append({"partition": part, "kind": "missing_tree", "detail": root})
            continue
        tree = tree_paths(root)
        expected = set(tree) | {"/", "/lost+found"}
        for kind, unesc in (("fs_config", False), ("file_contexts", True)):
            cfg = os.path.join(args.unpacked, "config", "%s_%s" % (part, kind))
            if not os.path.isfile(cfg):
                findings.append({"partition": part, "kind": "missing_config", "detail": cfg})
                continue
            paths = config_paths(cfg, unescape=unesc)
            pset = set(paths)
            missing = sorted(expected - pset)
            extra = sorted(pset - expected)
            dup = len(paths) - len(pset)
            if missing or extra or dup:
                findings.append({"partition": part, "kind": kind, "tree_entries": len(tree), "config_lines": len(paths), "missing_in_config": missing[:50], "extra_in_config": extra[:50], "duplicates": dup})
        checked.append(part)
    fail = len(findings)
    result = {"checked_at": now_iso(), "checked_partitions": checked, "findings": findings, "fail_count": fail}
    if args.out:
        write_json(args.out, result)
    print("metadata: partitions=%d findings=%d" % (len(checked), fail))
    for f in findings:
        print("  [fail] %s %s tree=%s config=%s missing=%s extra=%s dup=%s" % (
            f.get("partition"), f.get("kind"), f.get("tree_entries"), f.get("config_lines"),
            len(f.get("missing_in_config", [])), len(f.get("extra_in_config", [])), f.get("duplicates")))
        for p in f.get("missing_in_config", [])[:5]:
            print("    missing: " + p)
        for p in f.get("extra_in_config", [])[:5]:
            print("    extra: " + p)
    return 1 if fail else 0


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(root: str):
    snap = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(dirnames):
            full = os.path.join(dirpath, name)
            rel = "/" + os.path.relpath(full, root).replace(os.sep, "/")
            snap[rel] = {"type": "dir"}
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = "/" + os.path.relpath(full, root).replace(os.sep, "/")
            if os.path.islink(full):
                snap[rel] = {"type": "link", "target": os.readlink(full)}
            elif os.path.isfile(full):
                snap[rel] = {"type": "file", "sha256": file_sha256(full)}
            else:
                snap[rel] = {"type": "other"}
    return snap


def cmd_diff(args):
    manifest = load_json(args.manifest) if args.manifest else {}
    allowed = manifest.get("allowed", {})
    parts = args.partitions.split(",") if args.partitions else manifest.get("changed_partitions", [])
    findings = []
    stats = {}
    for part in parts:
        base_root = os.path.join(args.baseline, part)
        exp_root = os.path.join(args.expected, part)
        cand_root = os.path.join(args.candidate, part)
        if not os.path.isdir(cand_root):
            findings.append({"partition": part, "kind": "missing_candidate_tree", "detail": cand_root})
            continue
        base = snapshot(base_root) if os.path.isdir(base_root) else {}
        exp = snapshot(exp_root)
        cand = snapshot(cand_root)
        exp_diff = []
        for path in sorted(set(exp) | set(cand)):
            if exp.get(path) != cand.get(path):
                exp_diff.append({"path": path, "expected": exp.get(path), "candidate": cand.get(path)})
        deleted = sorted(set(base) - set(cand))
        added = sorted(set(cand) - set(base))
        modified = []
        for path in sorted(set(base) & set(cand)):
            if base[path] != cand[path]:
                modified.append(path)
        a_del = set(allowed.get("deleted_paths", {}).get(part, []))
        a_add = set(allowed.get("added_paths", {}).get(part, []))
        a_mod = set(allowed.get("modified_paths", {}).get(part, []))
        unexpected = []
        for p in deleted:
            if p not in a_del:
                unexpected.append({"kind": "unexpected_deleted", "path": p})
        for p in added:
            if p not in a_add:
                unexpected.append({"kind": "unexpected_added", "path": p})
        for p in modified:
            if p not in a_mod:
                unexpected.append({"kind": "unexpected_modified", "path": p})
        missing_expected = []
        for p in a_del:
            if p not in deleted:
                missing_expected.append({"kind": "declared_deleted_absent_from_diff", "path": p})
        for p in a_add:
            if p not in added:
                missing_expected.append({"kind": "declared_added_absent_from_diff", "path": p})
        for p in a_mod:
            if p not in modified:
                missing_expected.append({"kind": "declared_modified_absent_from_diff", "path": p})
        stats[part] = {"baseline_entries": len(base), "candidate_entries": len(cand), "expected_entries": len(exp), "deleted": len(deleted), "added": len(added), "modified": len(modified), "candidate_vs_expected_diffs": len(exp_diff), "unexpected": len(unexpected), "missing_declared": len(missing_expected)}
        if exp_diff:
            findings.append({"partition": part, "kind": "candidate_vs_expected", "count": len(exp_diff), "sample": exp_diff[:20]})
        if unexpected:
            findings.append({"partition": part, "kind": "unexpected_diff", "count": len(unexpected), "sample": unexpected[:40]})
        if missing_expected:
            findings.append({"partition": part, "kind": "missing_declared_change", "count": len(missing_expected), "sample": missing_expected[:40]})
        for kind in ("fs_config", "file_contexts"):
            cpath = os.path.join(args.candidate, "config", "%s_%s" % (part, kind))
            epath = os.path.join(args.expected, "config", "%s_%s" % (part, kind))
            if os.path.isfile(cpath) and os.path.isfile(epath):
                cset = set(open(cpath, encoding="utf-8", errors="replace").read().splitlines())
                eset = set(open(epath, encoding="utf-8", errors="replace").read().splitlines())
                if cset != eset:
                    findings.append({"partition": part, "kind": "config_mismatch_" + kind, "candidate_only": len(cset - eset), "expected_only": len(eset - cset)})
            else:
                findings.append({"partition": part, "kind": "config_missing_" + kind})
    result = {"checked_at": now_iso(), "partitions": parts, "stats": stats, "findings": findings, "fail_count": len(findings)}
    if args.out:
        write_json(args.out, result)
    print("diff: partitions=%d findings=%d" % (len(parts), len(findings)))
    for p in parts:
        s = stats.get(p, {})
        print("  %-12s deleted=%s added=%s modified=%s candidate_vs_expected=%s unexpected=%s missing_declared=%s" % (
            p, s.get("deleted"), s.get("added"), s.get("modified"), s.get("candidate_vs_expected_diffs"), s.get("unexpected"), s.get("missing_declared")))
    for f in findings:
        print("  [fail] %s %s %s" % (f.get("partition"), f.get("kind"), f.get("count", f.get("candidate_only", ""))))
    return 1 if findings else 0


def parse_dump_erofs(path: str, dump_tool: str):
    proc = subprocess.run([dump_tool, "-s", path], capture_output=True, text=True)
    out = {}
    for line in (proc.stdout or "").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip()
    return out


def cmd_image_meta(args):
    rules = load_json(args.rules)
    parts = args.partitions.split(",") if args.partitions else rules.get("repack", {}).get("partitions", [])
    findings = []
    checked = []
    for part in parts:
        img = os.path.join(args.images, "%s.img" % part)
        orig = os.path.join(args.official, "%s.img" % part)
        if not os.path.isfile(img) or not os.path.isfile(orig):
            findings.append({"partition": part, "kind": "missing_image", "detail": img})
            continue
        cur = parse_dump_erofs(img, args.dump_tool)
        base = parse_dump_erofs(orig, args.dump_tool)
        checked.append(part)
        for field in ("Filesystem UUID", "Filesystem created", "Filesystem blocksize", "Filesystem sb_size"):
            if cur.get(field) != base.get(field):
                findings.append({"partition": part, "field": field, "expected": base.get(field), "actual": cur.get(field)})
    result = {"checked_at": now_iso(), "checked": checked, "findings": findings, "fail_count": len(findings)}
    if args.out:
        write_json(args.out, result)
    print("image-meta: checked=%d findings=%d" % (len(checked), len(findings)))
    for f in findings:
        print("  [fail] %s %s expected=%s actual=%s" % (f.get("partition"), f.get("field", f.get("kind")), f.get("expected"), f.get("actual")))
    return 1 if findings else 0


def cmd_check_kernelsu(args):
    lock = load_json(args.lock)
    errors = []
    rows = []
    ksud = None
    for a in lock.get("artifacts", []):
        rel = a.get("path")
        path = os.path.join(args.root, rel) if rel else None
        actual = sha256_file(path) if path and os.path.isfile(path) else None
        ok = bool(actual and a.get("sha256") and actual == a.get("sha256"))
        rows.append({"name": a.get("name"), "path": rel, "expected": a.get("sha256"), "actual": actual, "sha256_ok": ok, "role": a.get("role")})
        if not ok:
            errors.append("%s 哈希不匹配或文件缺失: expected=%s actual=%s path=%s" % (a.get("name"), a.get("sha256"), actual, rel))
        if a.get("role") == "host boot-patch":
            ksud = os.path.abspath(path) if path else None
    result = {"checked_at": now_iso(), "version": lock.get("version"), "kmi": lock.get("kmi"), "mode": lock.get("mode"), "artifacts": rows, "errors": errors, "ksud": ksud}
    if args.out:
        write_json(args.out, result)
    for r in rows:
        print("%-42s %-10s %s" % (r["name"], "ok" if r["sha256_ok"] else "FAIL", r["actual"]))
    for e in errors:
        print("ERROR  " + e)
    print("check-kernelsu: version=%s errors=%d" % (lock.get("version"), len(errors)))
    if args.print_ksud:
        print(ksud or "")
    return 1 if errors else 0


# ---------------------------------------------------------------------------
# argparse
# ---------------------------------------------------------------------------

def build_parser():
    p = argparse.ArgumentParser(description="K90 流水线检查器")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("get")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--key", required=True)
    sp.add_argument("--format", choices=["json", "lines"], default="json")
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("validate-rules")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--root", default=".")
    sp.add_argument("--ota-path", default=None)
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_validate_rules)

    sp = sub.add_parser("check-tools")
    sp.add_argument("--lock", required=True)
    sp.add_argument("--root", default=".")
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_check_tools)

    sp = sub.add_parser("overlay")
    sp.add_argument("--fstab", required=True)
    sp.add_argument("--rules", default=None)
    sp.add_argument("--unpacked", default=None)
    sp.add_argument("--target", default=None)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_overlay)

    sp = sub.add_parser("plan")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--unpacked", required=True)
    sp.add_argument("--fstab", required=True)
    sp.add_argument("--out", default=None)
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_plan)

    sp = sub.add_parser("dangling")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--unpacked", required=True)
    sp.add_argument("--out", default=None)
    sp.add_argument("--max-print", type=int, default=40)
    sp.add_argument("--no-fail", action="store_true")
    sp.set_defaults(func=cmd_dangling)

    sp = sub.add_parser("init")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--unpacked", required=True)
    sp.add_argument("--fstab", default=None)
    sp.add_argument("--baseline", default=None)
    sp.add_argument("--out", default=None)
    sp.add_argument("--no-fail", action="store_true")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("uuid")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--unpacked", required=True)
    sp.add_argument("--baseline", default=None)
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_uuid)

    sp = sub.add_parser("mkfs-options")
    sp.add_argument("--file", required=True)
    sp.add_argument("--format", choices=["shell", "json"], default="json")
    sp.set_defaults(func=cmd_mkfs_options)

    sp = sub.add_parser("check-kernelsu")
    sp.add_argument("--lock", required=True)
    sp.add_argument("--root", default=".")
    sp.add_argument("--out", default=None)
    sp.add_argument("--print-ksud", action="store_true")
    sp.set_defaults(func=cmd_check_kernelsu)

    sp = sub.add_parser("metadata")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--unpacked", required=True)
    sp.add_argument("--partitions", default=None)
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_metadata)

    sp = sub.add_parser("diff")
    sp.add_argument("--baseline", required=True)
    sp.add_argument("--expected", required=True)
    sp.add_argument("--candidate", required=True)
    sp.add_argument("--manifest", default=None)
    sp.add_argument("--partitions", default=None)
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_diff)

    sp = sub.add_parser("image-meta")
    sp.add_argument("--rules", required=True)
    sp.add_argument("--images", required=True)
    sp.add_argument("--official", required=True)
    sp.add_argument("--partitions", default=None)
    sp.add_argument("--dump-tool", default="./tools/erofs-tools-bin/dump.erofs")
    sp.add_argument("--out", default=None)
    sp.set_defaults(func=cmd_image_meta)
    return p


def main():
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
