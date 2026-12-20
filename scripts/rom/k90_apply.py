#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""k90_apply.py — apply stage for K90 offline pipeline.

Operates ONLY on the working copy (out/work/unpacked). Refuses to touch the
read-only baseline unpacked/ tree. Implements:
  - delete rules across all overlay lowerdirs + fs_config/file_contexts sync
  - XML/JSON semantic edits with expected match counts
  - A12 boot-oneshot component-disable files (static-image landable)
  - fail-level dangling reference cleanup (exempt_paths respected)
  - metadata correspondence assertion
  - apply_manifest.json (declared diff for verify)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import k90_checks as kc  # noqa: E402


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


def safe_join(root, rel):
    full = os.path.abspath(os.path.join(root, rel))
    root_abs = os.path.abspath(root)
    if not (full == root_abs or full.startswith(root_abs + os.sep)):
        fail("path escapes partition root: %s" % full)
    return full


def cfg_path(rel):
    return "/" + rel.lstrip("/")


def read_lines(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines(keepends=True)


def write_lines(path, lines):
    tmp = path + ".k90tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(lines)
    os.replace(tmp, path)


def config_file(unpacked, part, kind):
    return os.path.join(unpacked, "config", "%s_%s" % (part, kind))


def remove_config_paths(unpacked, part, paths):
    """Remove config entries matching any config path or subtree."""
    removed = {"fs_config": 0, "file_contexts": 0}
    paths = set(paths)
    for kind, unesc in (("fs_config", False), ("file_contexts", True)):
        cpath = config_file(unpacked, part, kind)
        if not os.path.isfile(cpath):
            continue
        lines = read_lines(cpath)
        keep = []
        for line in lines:
            s = line.strip()
            if not s:
                keep.append(line)
                continue
            tok = s.split()[0]
            norm = kc.unescape_fc_path(tok) if unesc else tok
            drop = False
            for p in paths:
                if norm == p or norm.startswith(p.rstrip("/") + "/"):
                    drop = True
                    break
            if drop:
                removed[kind] += 1
            else:
                keep.append(line)
        write_lines(cpath, keep)
    return removed


def insert_config_entry(unpacked, part, kind, config_path, fields, label=None):
    """Insert a config line keeping the file sorted by path."""
    cpath = config_file(unpacked, part, kind)
    lines = read_lines(cpath)
    newline = None
    if kind == "fs_config":
        newline = "%s %s\n" % (config_path, fields)
        match_tok = config_path
        unesc = False
    else:
        # escape regex metacharacters in path
        esc = re.sub(r"([.\[\]+*()?{}|^$\\])", r"\\\1", config_path)
        newline = "%s %s\n" % (esc, label)
        match_tok = config_path
        unesc = True
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        tok = s.split()[0]
        norm = kc.unescape_fc_path(tok) if unesc else tok
        if norm == match_tok:
            fail("config entry already exists: %s %s" % (kind, config_path))
        if norm > match_tok:
            lines.insert(i, newline)
            write_lines(cpath, lines)
            return
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(newline)
    write_lines(cpath, lines)


# ---------------------------------------------------------------------------
# delete
# ---------------------------------------------------------------------------

def collect_tree_paths(full, rel):
    out = [cfg_path(rel)]
    if os.path.isdir(full) and not os.path.islink(full):
        for dirpath, dirnames, filenames in os.walk(full):
            for n in dirnames + filenames:
                sub = os.path.relpath(os.path.join(dirpath, n), full).replace(os.sep, "/")
                out.append(cfg_path(rel.rstrip("/") + "/" + sub))
    return out


def apply_deletes(rules, roots, entries, priority, unpacked, manifest):
    deleted_allowed = manifest["allowed"]["deleted_paths"]
    records = []
    changed = set()
    for d in rules.get("delete", []):
        targets = list(d.get("expect_paths") or ([d["path"]] if d.get("path") else []))
        rec = {"id": d.get("id"), "package": d.get("package"), "process": d.get("process"), "targets": [], "status": "unknown"}
        if not targets:
            fail("delete rule %s has no target paths" % d.get("id"))
        missing = []
        for t in targets:
            cands, eff = kc.resolve_target(entries, t, roots, priority)
            copies = [c for c in cands if c["exists"]]
            trec = {"target": t, "copies": []}
            if not copies:
                missing.append(t)
                trec["status"] = "absent"
                rec["targets"].append(trec)
                continue
            for c in copies:
                part, rel = c["partition"], c["path"]
                root = roots[part]
                full = safe_join(root, rel)
                removed_paths = collect_tree_paths(full, rel)
                kind = "dir" if os.path.isdir(full) and not os.path.islink(full) else "file"
                if kind == "dir":
                    shutil.rmtree(full)
                else:
                    os.unlink(full)
                removed_cfg = remove_config_paths(unpacked, part, removed_paths)
                deleted_allowed.setdefault(part, [])
                deleted_allowed[part].extend(removed_paths)
                changed.add(part)
                trec["copies"].append({"partition": part, "path": rel, "kind": kind, "config_paths": removed_paths, "config_removed": removed_cfg})
                print("  deleted [%s] %s/%s (%s, %d entries, cfg fs=%d fc=%d)" % (d.get("id"), part, rel, kind, len(removed_paths), removed_cfg["fs_config"], removed_cfg["file_contexts"]))
            trec["status"] = "removed"
            rec["targets"].append(trec)
            # assert no copy remains
            cands2, _ = kc.resolve_target(entries, t, roots, priority)
            if any(c["exists"] for c in cands2):
                fail("delete %s target still present after removal: %s" % (d.get("id"), t))
        if missing:
            if d.get("optional") and len(missing) == len(targets):
                rec["status"] = "optional_absent"
            else:
                fail("delete rule %s target not found in any lowerdir: %s" % (d.get("id"), missing))
        else:
            rec["status"] = "removed"
        records.append(rec)
    for part in deleted_allowed:
        deleted_allowed[part] = sorted(set(deleted_allowed[part]))
    return records, sorted(changed)


# ---------------------------------------------------------------------------
# modify
# ---------------------------------------------------------------------------

def effective_file(target, roots, entries, priority):
    cands, eff = kc.resolve_target(entries, target, roots, priority)
    if not eff:
        fail("modify target not found in effective view: %s" % target)
    return eff["partition"], eff["path"], safe_join(roots[eff["partition"]], eff["path"])


def do_json_edit(path, rule):
    text = open(path, "r", encoding="utf-8").read()
    lines = text.splitlines(keepends=True)
    changes = 0
    for op in rule.get("ops", []):
        kind = op["op"]
        if kind == "json-set":
            key = op["pointer"][-1]
            old = op.get("expect_old")
            new = op["new"]
            pat = re.compile(r'("' + re.escape(key) + r'"\s*:\s*)(-?\d+|"[^"]*"|true|false|null)')
            hits = 0
            for i, line in enumerate(lines):
                m = pat.search(line)
                if not m:
                    continue
                val = m.group(2)
                if val.startswith('"'):
                    val = val.strip('"')
                if str(val) != str(old):
                    fail("json-set %s: expected old=%s actual=%s" % (key, old, val))
                newval = ('"%s"' % new) if isinstance(new, str) else str(new)
                lines[i] = line[:m.start(2)] + newval + line[m.end(2):]
                hits += 1
            if hits != 1:
                fail("json-set %s: expected 1 match, got %d" % (key, hits))
            changes += hits
        elif kind == "json-insert-after":
            key = op["key"]
            after = op["after_key"]
            value = op["value"]
            if re.search(r'"' + re.escape(key) + r'"\s*:', text):
                if op.get("expect_absent"):
                    fail("json-insert-after %s: key already present" % key)
                continue
            inserted = False
            for i, line in enumerate(lines):
                if re.search(r'"' + re.escape(after) + r'"\s*:', line):
                    indent = line[:len(line) - len(line.lstrip())]
                    if not line.rstrip().endswith(","):
                        lines[i] = line.rstrip("\n") + ",\n"
                    val = ('"%s"' % value) if isinstance(value, str) else str(value)
                    lines.insert(i + 1, '%s"%s": %s,\n' % (indent, key, val))
                    inserted = True
                    changes += 1
                    break
            if not inserted:
                fail("json-insert-after %s: anchor %s not found" % (key, after))
        else:
            fail("unsupported json op: %s" % kind)
    new_text = "".join(lines)
    try:
        data = json.loads(new_text)
    except Exception as exc:
        fail("json edit produced invalid JSON for %s: %s" % (path, exc))
    for ptr, expected in rule.get("verify", {}).get("json_pointer_values", {}).items():
        cur = data
        for part in [p for p in ptr.split("/") if p]:
            cur = cur[part]
        if cur != expected:
            fail("json verify %s expected=%r actual=%r" % (ptr, expected, cur))
    expected_changes = rule.get("match", {}).get("expected_changes")
    if expected_changes is not None and changes != expected_changes:
        fail("json edit %s expected_changes=%s actual=%s" % (rule["id"], expected_changes, changes))
    write_lines(path, lines)
    return {"changes": changes, "verify": rule.get("verify", {})}


def _element_lines(lines, tag, attr, value, tag_in=None):
    """Yield (start_idx, end_idx_exclusive) for matching XML elements (line based)."""
    tags = set(tag_in) if tag_in else {tag}
    start_re = re.compile(r'^\s*<(' + "|".join(re.escape(t) for t in tags) + r')\b([^>]*)>')
    attr_re = re.compile(r'\b' + re.escape(attr) + r'\s*=\s*"([^"]*)"')
    out = []
    for i, line in enumerate(lines):
        m = start_re.match(line)
        if not m:
            continue
        am = attr_re.search(m.group(2))
        if not am:
            continue
        if am.group(1) not in value:
            continue
        t = m.group(1)
        if line.rstrip().endswith("/>"):
            out.append((i, i + 1, t))
            continue
        end = None
        for j in range(i + 1, len(lines)):
            if re.match(r'^\s*</' + re.escape(t) + r'\s*>', lines[j]):
                end = j + 1
                break
        if end is None:
            fail("unterminated XML element <%s> at line %d" % (t, i + 1))
        out.append((i, end, t))
    return out


def validate_xml(path):
    try:
        ET.parse(path)
    except Exception as exc:
        fail("XML parse failed for %s: %s" % (path, exc))


def do_xml_remove(path, rule):
    sel = rule["selector"]
    tag = sel.get("tag")
    tag_in = sel.get("tag_in")
    attr = sel["attr"]
    values = set(sel["values"])
    lines = read_lines(path)
    spans = _element_lines(lines, tag, attr, values, tag_in)
    removed = len(spans)
    for start, end, _ in reversed(spans):
        del lines[start:end]
    write_lines(path, lines)
    validate_xml(path)
    text = open(path, "r", encoding="utf-8").read()
    remaining = len(_element_lines(text.splitlines(keepends=True), tag, attr, values, tag_in))
    exp = rule.get("expect", {})
    if exp.get("removed") is not None and removed != exp["removed"]:
        fail("xml-remove %s expected removed=%s actual=%s" % (rule["id"], exp["removed"], removed))
    if exp.get("remaining_matching") is not None and remaining != exp["remaining_matching"]:
        fail("xml-remove %s expected remaining=%s actual=%s" % (rule["id"], exp["remaining_matching"], remaining))
    for t, count in exp.get("preserve_counts", {}).items():
        actual = len(re.findall(r'<' + re.escape(t) + r'\b', text))
        if actual != count:
            fail("xml-remove %s preserve count %s expected=%s actual=%s" % (rule["id"], t, count, actual))
    return {"removed": removed, "remaining": remaining}


def do_xml_set_text(path, rule):
    sel = rule["selector"]
    tag = sel["tag"]
    attr = sel["attr"]
    value = sel["value"]
    old = sel["expect_old"]
    new = sel["new"]
    lines = read_lines(path)
    start_re = re.compile(r'^(\s*<' + re.escape(tag) + r'\b[^>]*\b' + re.escape(attr) + r'="' + re.escape(value) + r'"[^>]*>)(.*?)(</' + re.escape(tag) + r'>\s*)$')
    changed = 0
    for i, line in enumerate(lines):
        m = start_re.match(line)
        if not m:
            continue
        cur = m.group(2).strip()
        if cur != old:
            fail("xml-set %s expected old=%s actual=%s" % (rule["id"], old, cur))
        lines[i] = m.group(1) + new + m.group(3) + ("\n" if line.endswith("\n") else "")
        changed += 1
    write_lines(path, lines)
    validate_xml(path)
    exp = rule.get("expect", {}).get("changed")
    if exp is not None and changed != exp:
        fail("xml-set %s expected changed=%s actual=%s" % (rule["id"], exp, changed))
    return {"changed": changed}


def analytics_script(spec):
    comp_lines = ["    %s \\" % c.split("/", 1)[1] for c in spec["components_disable"]]
    comp_lines[-1] = comp_lines[-1].rstrip(" \\") + "; do"
    lines = [
        "#!/system/bin/sh",
        "# K90 A12: disable com.miui.analytics self-start components while preserving",
        "# external binder entry points (OneTrackService/TrackService/OneTrackProvider).",
        "# Generated from rules/rules.json mod-a12-analytics-core; runs as boot oneshot.",
        'TAG="k90_analytics_block"',
        'PKG="com.miui.analytics"',
        "log_msg() {",
        '    if command -v log >/dev/null 2>&1; then log -t "$TAG" "$1"; fi',
        "}",
        "try_cmd() {",
        '    label="$1"; shift',
        '    out="$("$@" 2>&1)"; rc=$?',
        '    log_msg "$label rc=$rc out=$out"',
        '    case "$out" in',
        "        *[Ee]rror*|*[Ee]xception*|*[Uu]nknown*|*[Nn]ot\\ found*) rc=1 ;;",
        "    esac",
        '    return "$rc"',
        "}",
        "disable_component() {",
        '    comp_pkg="$1"; comp_cls="$2"; full="$comp_pkg/$comp_cls"',
        '    if try_cmd "pm disable $full" pm disable --user 0 "$full"; then return 0; fi',
        '    if try_cmd "pm disable-user $full" pm disable-user --user 0 "$full"; then return 0; fi',
        '    try_cmd "cmd package set-component-enabled $full false" cmd package set-component-enabled --user 0 "$comp_pkg" "$comp_cls" false',
        '    return "$?"',
        "}",
        "for comp in \\",
        *comp_lines,
        '    disable_component "$PKG" "$comp"',
        "done",
    ]
    for op in spec.get("appops", []):
        if op.get("scope", "package") == "uid":
            lines.append('try_cmd "appops --uid %s %s" cmd appops set --uid --user 0 "$PKG" %s %s' % (op["op"], op["mode"], op["op"], op["mode"]))
        else:
            lines.append('try_cmd "appops %s %s" cmd appops set --user 0 "$PKG" %s %s' % (op["op"], op["mode"], op["op"], op["mode"]))
    lines.append("exit 0")
    return "\n".join(lines) + "\n"


def analytics_rc(spec):
    return "\n".join([
        "# K90 A12: disable com.miui.analytics self-start components after boot.",
        "# Preserves package shell and external binder entry points.",
        "service %s /system/bin/sh %s" % (spec["service"], spec["script_path"]),
        "    user root",
        "    group root system",
        "    oneshot",
        "    disabled",
        "    seclabel u:r:shell:s0",
        "",
        "on property:sys.boot_completed=1",
        "    start %s" % spec["service"],
        "",
    ])


def do_component_disable(rule, roots, unpacked, manifest):
    spec = rule["implementation"]["boot_oneshot"]
    part = spec["partition"]
    root = roots[part]
    added = []
    files = [
        (spec["script_path"], spec["script_config_path"], analytics_script(spec), spec["script_uid"], spec["script_gid"], spec["script_mode"]),
        (spec["rc_path"], spec["rc_config_path"], analytics_rc(spec), spec["rc_uid"], spec["rc_gid"], spec["rc_mode"]),
    ]
    for target, cpath, content, uid, gid, mode in files:
        rel = target.lstrip("/")
        # target includes partition mount prefix; strip it
        mount = {"system_ext": "/system_ext/", "product": "/product/", "mi_ext": "/mi_ext/", "system": "/system/"}[part]
        if not target.startswith(mount):
            fail("A12 path %s not under mount %s" % (target, mount))
        rel = target[len(mount):]
        full = safe_join(root, rel)
        if os.path.exists(full):
            fail("A12 file already exists: %s" % full)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(full, int(mode, 8))
        insert_config_entry(unpacked, part, "fs_config", cpath, "%d %d %s" % (uid, gid, mode))
        insert_config_entry(unpacked, part, "file_contexts", cpath, None, label=spec["selinux_label"])
        manifest["allowed"]["added_paths"].setdefault(part, []).append(cpath)
        added.append({"partition": part, "path": rel, "config_path": cpath, "mode": mode, "uid": uid, "gid": gid, "label": spec["selinux_label"]})
        print("  added [%s] %s/%s" % (rule["id"], part, rel))
    return {"added": added, "components_disable": spec["components_disable"], "components_preserve": spec["components_preserve"]}


def boot_tune_rc(rule):
    acts = rule.get("actions", {})
    lines = [
        "# K90 boot tune: low-risk native service stops, traced disable, MGLRU + network tune.",
        "# Generated from rules/rules.json mod-k90-boot-tune; runs in init domain.",
        "on post-fs-data",
    ]
    for w in rule.get("post_fs_data", []):
        value = w["value"]
        if any(ch.isspace() for ch in value):
            lines.append('    write %s "%s"' % (w["path"], value))
        else:
            lines.append("    write %s %s" % (w["path"], value))
    lines.append("")
    lines.append("on property:sys.boot_completed=1")
    for sp in acts.get("setprop", []):
        lines.append("    setprop %s %s" % (sp["name"], sp["value"]))
    for svc_name in acts.get("stop", []):
        lines.append("    stop %s" % svc_name)
    for w in acts.get("write", []):
        lines.append("    write %s %s" % (w["path"], w["value"]))
    return "\n".join(lines) + "\n"


def do_init_boot_tune(rule, roots, unpacked, manifest):
    part = rule["partition"]
    root = roots[part]
    mount = {"system_ext": "/system_ext/", "product": "/product/", "mi_ext": "/mi_ext/", "system": "/system/"}[part]
    target = rule["rc_path"]
    if not target.startswith(mount):
        fail("boot tune path %s not under mount %s" % (target, mount))
    rel = target[len(mount):]
    full = safe_join(root, rel)
    if os.path.exists(full):
        fail("boot tune rc already exists: %s" % full)
    content = boot_tune_rc(rule)
    for forbidden in rule.get("forbidden_services", []):
        if forbidden in content:
            fail("boot tune rc contains forbidden service: %s" % forbidden)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(content)
    os.chmod(full, int(rule["rc_mode"], 8))
    cpath = rule["rc_config_path"]
    insert_config_entry(unpacked, part, "fs_config", cpath, "%d %d %s" % (rule["rc_uid"], rule["rc_gid"], rule["rc_mode"]))
    insert_config_entry(unpacked, part, "file_contexts", cpath, None, label=rule["selinux_label"])
    manifest["allowed"]["added_paths"].setdefault(part, []).append(cpath)
    print("  added [%s] %s/%s" % (rule["id"], part, rel))
    return {"added": [{"partition": part, "path": rel, "config_path": cpath, "mode": rule["rc_mode"], "uid": rule["rc_uid"], "gid": rule["rc_gid"], "label": rule["selinux_label"]}], "rc": content}


def do_file_replace(rule, part, rel, full, root, manifest):
    src_rel = rule.get("source")
    if not src_rel:
        fail("file-replace %s missing source" % rule["id"])
    src = os.path.join(root, src_rel)
    if not os.path.isfile(src):
        fail("file-replace source missing: %s" % src)
    src_sha = sha256_file(src)
    if rule.get("sha256") and src_sha != rule["sha256"]:
        fail("file-replace source sha256 mismatch: expected=%s actual=%s" % (rule["sha256"], src_sha))
    cur_sha = sha256_file(full)
    if cur_sha == src_sha:
        return {"changed": False, "sha256": cur_sha, "reason": "already identical"}
    exp = rule.get("expect_original_sha256")
    if exp and cur_sha != exp:
        fail("file-replace target sha256 mismatch: expected_original=%s actual=%s" % (exp, cur_sha))
    mode = os.stat(full).st_mode & 0o7777
    tmp = full + ".k90tmp"
    shutil.copyfile(src, tmp)
    os.chmod(tmp, mode)
    os.replace(tmp, full)
    new_sha = sha256_file(full)
    if rule.get("sha256") and new_sha != rule["sha256"]:
        fail("file-replace result sha256 mismatch: expected=%s actual=%s" % (rule["sha256"], new_sha))
    return {"changed": True, "sha256": new_sha, "source_sha256": src_sha, "mode": oct(mode)}


def apply_modifies(rules, roots, entries, priority, unpacked, manifest, root):
    records = []
    changed = set()
    for m in rules.get("modify", []):
        if m.get("kind") == "constraint":
            continue
        if m.get("kind") == "component-disable":
            res = do_component_disable(m, roots, unpacked, manifest)
            changed.add(m["implementation"]["boot_oneshot"]["partition"])
            records.append({"id": m["id"], "kind": m["kind"], "result": res})
            continue
        if m.get("kind") == "init-boot-tune":
            res = do_init_boot_tune(m, roots, unpacked, manifest)
            changed.add(m["partition"])
            records.append({"id": m["id"], "kind": m["kind"], "result": res})
            continue
        target = m.get("file")
        if not target:
            fail("modify rule %s missing file" % m["id"])
        part, rel, full = effective_file(target, roots, entries, priority)
        cpath = cfg_path(rel)
        kind = m["kind"]
        if kind == "json-edit":
            res = do_json_edit(full, m)
        elif kind == "xml-remove-elements":
            res = do_xml_remove(full, m)
        elif kind == "xml-set-text":
            res = do_xml_set_text(full, m)
        elif kind == "file-replace":
            res = do_file_replace(m, part, rel, full, root, manifest)
        else:
            fail("unsupported modify kind: %s" % kind)
        manifest["allowed"]["modified_paths"].setdefault(part, []).append(cpath)
        changed.add(part)
        records.append({"id": m["id"], "kind": kind, "partition": part, "path": rel, "config_path": cpath, "result": res})
        print("  modified [%s] %s/%s %s" % (m["id"], part, rel, res))
    for part in manifest["allowed"]["modified_paths"]:
        manifest["allowed"]["modified_paths"][part] = sorted(set(manifest["allowed"]["modified_paths"][part]))
    for part in manifest["allowed"]["added_paths"]:
        manifest["allowed"]["added_paths"][part] = sorted(set(manifest["allowed"]["added_paths"][part]))
    return records, sorted(changed)


# ---------------------------------------------------------------------------
# dangling cleanup
# ---------------------------------------------------------------------------

def run_dangling(rules_path, unpacked, out_json):
    proc = subprocess.run([sys.executable, os.path.join(HERE, "k90_checks.py"), "dangling",
                           "--rules", rules_path, "--unpacked", unpacked,
                           "--out", out_json, "--no-fail", "--max-print", "0"],
                          capture_output=True, text=True)
    if proc.returncode not in (0, 1):
        fail("dangling scan failed: %s %s" % (proc.stdout, proc.stderr))
    return load_json(out_json)


def remove_xml_elements_by_package(path, tokens):
    lines = read_lines(path)
    spans = []
    for i, line in enumerate(lines):
        m = re.match(r'^\s*<([A-Za-z0-9_.:-]+)\b([^>]*)>', line)
        if not m:
            continue
        am = re.search(r'\bpackage\s*=\s*"([^"]*)"', m.group(2))
        if not am or am.group(1) not in tokens:
            continue
        t = m.group(1)
        if line.rstrip().endswith("/>"):
            spans.append((i, i + 1))
            continue
        end = None
        for j in range(i + 1, len(lines)):
            if re.match(r'^\s*</' + re.escape(t) + r'\s*>', lines[j]):
                end = j + 1
                break
        if end is None:
            fail("unterminated XML element <%s> at %s:%d" % (t, path, i + 1))
        spans.append((i, end))
    for start, end in reversed(spans):
        del lines[start:end]
    write_lines(path, lines)
    try:
        ET.parse(path)
    except Exception as exc:
        fail("XML parse failed after dangling cleanup %s: %s" % (path, exc))
    return len(spans)


def remove_json_values(path, tokens):
    data = load_json(path)
    removed = 0

    def walk(node):
        nonlocal removed
        if isinstance(node, list):
            keep = []
            for x in node:
                if isinstance(x, str) and x in tokens:
                    removed += 1
                else:
                    walk(x)
                    keep.append(x)
            node[:] = keep
        elif isinstance(node, dict):
            for k in list(node.keys()):
                v = node[k]
                if isinstance(v, str) and v in tokens:
                    del node[k]
                    removed += 1
                else:
                    walk(v)
    walk(data)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return removed


def clean_dangling(rules_path, rules, unpacked, roots, out_dir, manifest):
    dr = rules.get("dangling_refs", {})
    exempt = set(dr.get("exempt_paths", []))
    cleanup_records = []
    for iteration in range(1, 5):
        report = run_dangling(rules_path, unpacked, os.path.join(out_dir, "dangling_before_clean_%d.json" % iteration))
        fails = [f for f in report["findings"] if f["severity"] == "fail" and not f.get("exempt")]
        if not fails:
            return cleanup_records, report
        by_file = {}
        for f in fails:
            by_file.setdefault(f["file"], set()).add(f["token"])
        for fpath, tokens in sorted(by_file.items()):
            if fpath.startswith("config/"):
                base = os.path.basename(fpath)
                if base.endswith("_fs_config"):
                    part = base[:-len("_fs_config")]
                    kind = "fs_config"
                elif base.endswith("_file_contexts"):
                    part = base[:-len("_file_contexts")]
                    kind = "file_contexts"
                else:
                    fail("unexpected metadata config file: %s" % fpath)
                if part not in roots:
                    fail("metadata config partition not in work tree: %s" % part)
                for f in [x for x in fails if x["file"] == fpath]:
                    raw = f["excerpt"].split()[0]
                    cpath = kc.unescape_fc_path(raw) if kind == "file_contexts" else raw
                    rel = cpath.lstrip("/")
                    full = safe_join(roots[part], rel)
                    if os.path.lexists(full):
                        removed_paths = collect_tree_paths(full, rel)
                        if os.path.isdir(full) and not os.path.islink(full):
                            shutil.rmtree(full)
                        else:
                            os.unlink(full)
                        remove_config_paths(unpacked, part, removed_paths)
                        manifest["allowed"]["deleted_paths"].setdefault(part, []).extend(removed_paths)
                        cleanup_records.append({"file": "%s/%s" % (part, rel), "category": "metadata_ancillary", "tokens": [f["token"]], "removed": len(removed_paths), "config_path": cpath})
                        print("  cleaned metadata ancillary %s/%s tokens=%s entries=%d" % (part, rel, [f["token"]], len(removed_paths)))
                    else:
                        remove_config_paths(unpacked, part, [cpath])
                        cleanup_records.append({"file": fpath, "category": "metadata_line", "tokens": [f["token"]], "removed": 1, "config_path": cpath})
                        print("  cleaned metadata line %s token=%s" % (cpath, f["token"]))
                continue
            part, rel = fpath.split("/", 1)
            if "/" + fpath in exempt:
                continue
            full = safe_join(os.path.join(unpacked, part), rel)
            if not os.path.isfile(full):
                fail("dangling report file missing: %s" % full)
            if rel.endswith(".xml"):
                n = remove_xml_elements_by_package(full, tokens)
            elif rel.endswith(".json"):
                n = remove_json_values(full, tokens)
            else:
                lines = read_lines(full)
                pats = [kc.token_regex(t) for t in tokens]
                keep = [l for l in lines if not any(p.search(l) for p in pats)]
                n = len(lines) - len(keep)
                write_lines(full, keep)
            if n == 0:
                fail("dangling cleanup made no change for %s tokens=%s" % (fpath, sorted(tokens)))
            cpath = cfg_path(rel)
            manifest["allowed"]["modified_paths"].setdefault(part, []).append(cpath)
            cleanup_records.append({"file": fpath, "category": sorted({f["category"] for f in fails if f["file"] == fpath}), "tokens": sorted(tokens), "removed": n})
            print("  cleaned dangling %s tokens=%s removed=%d" % (fpath, sorted(tokens), n))
    fail("dangling fail-level findings still remain after cleanup")
    return cleanup_records, None


# ---------------------------------------------------------------------------
# metadata assertion
# ---------------------------------------------------------------------------

def assert_metadata(rules, unpacked):
    proc = subprocess.run([sys.executable, os.path.join(HERE, "k90_checks.py"), "metadata",
                           "--rules", rules, "--unpacked", unpacked],
                          capture_output=True, text=True)
    print(proc.stdout.strip())
    if proc.returncode != 0:
        fail("metadata assertion failed")
    return proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else "ok"


def main():
    ap = argparse.ArgumentParser(description="K90 apply stage")
    ap.add_argument("--rules", required=True)
    ap.add_argument("--unpacked", required=True, help="working copy unpacked tree")
    ap.add_argument("--baseline", required=True, help="read-only baseline unpacked tree")
    ap.add_argument("--fstab", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    unpacked = os.path.abspath(args.unpacked)
    baseline = os.path.abspath(args.baseline)
    if unpacked == baseline or unpacked.startswith(baseline + os.sep):
        fail("refusing to modify read-only baseline unpacked/: %s" % unpacked)
    rules = load_json(args.rules)
    roots = kc.detect_roots(unpacked)
    if not roots:
        fail("work unpacked has no partition dirs: %s" % unpacked)
    entries = kc.parse_fstab(args.fstab)
    if not entries:
        fail("no overlay entries in fstab: %s" % args.fstab)
    priority = rules.get("overlay", {}).get("priority", ["mi_ext", "mi_product", "pangu", "system"])
    manifest = {
        "schema_version": "1.0.0",
        "rule_version": rules.get("rule_version"),
        "generated_at": now_iso(),
        "work_unpacked": unpacked,
        "baseline_unpacked": baseline,
        "changed_partitions": [],
        "deletes": [],
        "modifies": [],
        "dangling_cleanup": [],
        "allowed": {"deleted_paths": {}, "added_paths": {}, "modified_paths": {}},
        "metadata": {},
    }
    print("== apply deletes")
    deletes, changed_del = apply_deletes(rules, roots, entries, priority, unpacked, manifest)
    manifest["deletes"] = deletes
    print("== apply modifies")
    modifies, changed_mod = apply_modifies(rules, roots, entries, priority, unpacked, manifest, os.path.dirname(os.path.dirname(os.path.abspath(args.rules))))
    manifest["modifies"] = modifies
    print("== clean fail-level dangling references")
    cleanup, final_report = clean_dangling(args.rules, rules, unpacked, roots, os.path.dirname(os.path.abspath(args.out)), manifest)
    manifest["dangling_cleanup"] = cleanup
    manifest["dangling_final"] = {"findings": len(final_report["findings"]), "fail_count": final_report["fail_count"], "summary": final_report["summary"]}
    print("== metadata assertion")
    manifest["metadata"]["result"] = assert_metadata(args.rules, unpacked)
    changed = sorted(set(changed_del) | set(changed_mod) | {p for p in manifest["allowed"]["modified_paths"]} | {p for p in manifest["allowed"]["added_paths"]})
    manifest["changed_partitions"] = changed
    manifest["stats"] = {
        "delete_rules": len(deletes),
        "modify_rules": len([m for m in modifies if m.get("kind") != "component-disable"]),
        "component_disable_rules": len([m for m in modifies if m.get("kind") == "component-disable"]),
        "deleted_paths": sum(len(v) for v in manifest["allowed"]["deleted_paths"].values()),
        "modified_paths": sum(len(v) for v in manifest["allowed"]["modified_paths"].values()),
        "added_paths": sum(len(v) for v in manifest["allowed"]["added_paths"].values()),
        "dangling_cleanup_files": len(cleanup),
    }
    write_json(args.out, manifest)
    print("apply: changed_partitions=%s deleted_paths=%d modified_paths=%d added_paths=%d" % (
        ",".join(changed), manifest["stats"]["deleted_paths"], manifest["stats"]["modified_paths"], manifest["stats"]["added_paths"]))
    print("apply manifest: %s" % args.out)


if __name__ == "__main__":
    main()
