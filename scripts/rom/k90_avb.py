#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""k90_avb.py — AVB self-sign rebuild/verify for K90 offline pipeline.

Builds vbmeta_system.img and vbmeta.img with flags=0 / SHA256_RSA4096 using the
locked RSA4096 key, updates hashtree footers for changed EROFS partitions and
the init_boot hash descriptor for the KernelSU-patched image, preserves all
unmodified descriptors/props, and computes the bootloader vbmeta digest.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone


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


def fail(msg):
    print("ERROR  " + msg, file=sys.stderr)
    raise SystemExit(1)


class Avb:
    def __init__(self, root, rules):
        self.root = root
        self.rules = rules
        self.tool = os.path.join(root, "tools", "bin", "avbtool")
        self.priv = os.path.join(root, rules["avb"]["private_key"])
        self.pub = os.path.join(root, rules["avb"]["public_key"])

    def run(self, args, check=True):
        proc = subprocess.run([self.tool] + args, capture_output=True, text=True)
        if check and proc.returncode != 0:
            fail("avbtool %s failed: %s\n%s" % (" ".join(args), proc.stdout, proc.stderr))
        return proc

    def info(self, image):
        proc = self.run(["info_image", "--image", image])
        return parse_info(proc.stdout)


def extract_chain_and_template(avb, official_vbmeta, outdir, exclude_partitions=None, exclude_props=None):
    """Extract raw chain public keys and a chain-free template vbmeta image."""
    os.makedirs(outdir, exist_ok=True)
    loader = SourceFileLoader("k90_avbtool_mod", avb.tool)
    spec = importlib.util.spec_from_loader("k90_avbtool_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    tool = mod.Avb()
    img = mod.ImageHandler(official_vbmeta, read_only=True)
    footer, header, descs, _ = tool._parse_image(img)
    chain = {}
    excluded_parts = set(exclude_partitions or [])
    excluded_props = set(exclude_props or [])
    filtered = []
    for d in descs:
        if isinstance(d, mod.AvbChainPartitionDescriptor):
            p = os.path.join(outdir, "chainkey_%s.bin" % d.partition_name)
            with open(p, "wb") as f:
                f.write(d.public_key)
            chain[d.partition_name] = (int(d.rollback_index_location), p)
        elif getattr(d, "partition_name", None) in excluded_parts:
            continue
        elif isinstance(d, mod.AvbPropertyDescriptor) and d.key in excluded_props:
            continue
        else:
            filtered.append(d)
    blob = tool._generate_vbmeta_blob(
        algorithm_name="NONE", key_path=None, public_key_metadata_path=None,
        descriptors=filtered, chain_partitions_use_ab=None,
        chain_partitions_do_not_use_ab=None, rollback_index=0, flags=0,
        rollback_index_location=0, props=None, props_from_file=None,
        kernel_cmdlines=None, setup_rootfs_from_kernel=None, ht_desc_to_setup=None,
        include_descriptors_from_image=None, signing_helper=None,
        signing_helper_with_files=None, release_string=None,
        append_to_release_string=None,
        required_libavb_version_minor=header.required_libavb_version_minor)
    template = os.path.join(outdir, "template_vbmeta.img")
    with open(template, "wb") as f:
        f.write(blob)
    return chain, template


def load_avbtool_module(avb):
    loader = SourceFileLoader("k90_avbtool_mod", avb.tool)
    spec = importlib.util.spec_from_loader("k90_avbtool_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def parse_image_descriptors(avb, mod, path):
    tool = mod.Avb()
    footer, header, descs, image_size = tool._parse_image(mod.ImageHandler(path, read_only=True))
    return header, descs, image_size


def find_descriptor(descs, mod, kind, name):
    cls = getattr(mod, kind)
    for d in descs:
        if isinstance(d, cls) and getattr(d, "partition_name", None) == name:
            return d
    return None


def replace_descriptor(descs, new_desc):
    name = new_desc.partition_name
    cls = type(new_desc)
    out = []
    replaced = False
    for d in descs:
        if isinstance(d, cls) and getattr(d, "partition_name", None) == name:
            if not replaced:
                out.append(new_desc)
                replaced = True
            continue
        out.append(d)
    if not replaced:
        out.append(new_desc)
    return out


def make_signed_vbmeta_blob(avb, mod, descs, header, image_size):
    tool = mod.Avb()
    blob = tool._generate_vbmeta_blob(
        algorithm_name="SHA256_RSA4096",
        key_path=avb.priv,
        public_key_metadata_path=None,
        descriptors=descs,
        chain_partitions_use_ab=None,
        chain_partitions_do_not_use_ab=None,
        rollback_index=header.rollback_index,
        flags=header.flags,
        rollback_index_location=header.rollback_index_location,
        props=None,
        props_from_file=None,
        kernel_cmdlines=None,
        setup_rootfs_from_kernel=None,
        ht_desc_to_setup=None,
        include_descriptors_from_image=None,
        signing_helper=None,
        signing_helper_with_files=None,
        release_string=header.release_string,
        append_to_release_string=None,
        required_libavb_version_minor=header.required_libavb_version_minor,
    )
    blob = bytes(blob)
    if len(blob) > image_size:
        fail("signed vbmeta blob (%d) exceeds base image size (%d)" % (len(blob), image_size))
    return blob + b"\x00" * (image_size - len(blob))


def prepare_verify_dir(official, repacked, changed, vdir):
    if os.path.isdir(vdir):
        shutil.rmtree(vdir)
    os.makedirs(vdir)
    for fn in os.listdir(official):
        if fn.endswith(".img"):
            os.symlink(os.path.join(official, fn), os.path.join(vdir, fn))
    names = set(changed) | {"init_boot", "vbmeta", "vbmeta_system"}
    for fn in os.listdir(repacked):
        if fn.endswith(".img"):
            names.add(fn[:-4])
    for name in names:
        src = os.path.join(repacked, "%s.img" % name)
        dst = os.path.join(vdir, "%s.img" % name)
        if os.path.lexists(dst):
            os.unlink(dst)
        os.symlink(src, dst)


def parse_info(text):
    result = {
        "algorithm": None, "flags": None, "rollback_index": None, "rollback_index_location": None,
        "public_key_sha1": None, "release_string": None,
        "hash_descriptors": {}, "hashtree_descriptors": {}, "chain_descriptors": {}, "props": {},
    }
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Algorithm:"):
            result["algorithm"] = s.split(":", 1)[1].strip()
        elif s.startswith("Flags:"):
            result["flags"] = int(s.split(":", 1)[1].strip())
        elif s.startswith("Rollback Index:"):
            result["rollback_index"] = int(s.split(":", 1)[1].strip())
        elif s.startswith("Rollback Index Location:"):
            result["rollback_index_location"] = int(s.split(":", 1)[1].strip())
        elif s.startswith("Public key (sha1):"):
            result["public_key_sha1"] = s.split(":", 1)[1].strip()
        elif s.startswith("Release String:"):
            result["release_string"] = s.split(":", 1)[1].strip().strip("'")
    # descriptor blocks
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^\s{4}(Chain Partition|Hash|Hashtree) descriptor:\s*$", lines[i])
        if not m:
            i += 1
            continue
        kind = m.group(1)
        fields = {}
        i += 1
        while i < len(lines):
            line = lines[i]
            if re.match(r"^\s{4}(Chain Partition|Hash|Hashtree) descriptor:\s*$", line) or re.match(r"^\s{4}Prop:", line):
                break
            fm = re.match(r"^\s{6}(.+?):\s+(.*)$", line)
            if fm:
                fields[fm.group(1).strip()] = fm.group(2).strip()
            i += 1
        name = fields.get("Partition Name")
        if not name:
            continue
        if kind == "Chain Partition":
            result["chain_descriptors"][name] = fields
        elif kind == "Hash":
            result["hash_descriptors"][name] = fields
        else:
            result["hashtree_descriptors"][name] = fields
    for line in lines:
        pm = re.match(r"^\s{4}Prop:\s+(\S+)\s+->\s+(.*)$", line)
        if pm:
            result["props"][pm.group(1)] = pm.group(2).strip().strip("'")
    return result


def descriptor_for(info, part):
    if part in info["hashtree_descriptors"]:
        return "hashtree", info["hashtree_descriptors"][part]
    if part in info["hash_descriptors"]:
        return "hash", info["hash_descriptors"][part]
    return None, None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def hash_descriptor_matches(image_path, desc):
    size = int(desc["Image Size"].split()[0])
    salt = bytes.fromhex(desc["Salt"])
    h = hashlib.sha256()
    h.update(salt)
    with open(image_path, "rb") as f:
        h.update(f.read(size))
    return h.hexdigest() == desc["Digest"], size, h.hexdigest()


def build_builtin(args):
    root = os.path.abspath(args.root)
    rules = load_json(args.rules)
    avb = Avb(root, rules)
    official = os.path.abspath(args.official)
    repacked = os.path.abspath(args.repacked)
    work = os.path.abspath(args.work)
    builtin = os.path.abspath(args.builtin_dir)
    os.makedirs(work, exist_ok=True)
    os.makedirs(repacked, exist_ok=True)
    changed = [p for p in args.changed.split(",") if p]
    if not changed:
        fail("no changed partitions")
    for fn in ("boot.img", "init_boot.img", "vendor_boot.img", "system_dlkm.img"):
        if not os.path.isfile(os.path.join(builtin, fn)):
            fail("builtin image missing: %s" % os.path.join(builtin, fn))

    base_vbmeta_src = os.path.abspath(args.base_vbmeta) if getattr(args, "base_vbmeta", None) else os.path.join(builtin, "vbmeta.img")
    if not os.path.isfile(base_vbmeta_src):
        base_vbmeta_src = os.path.join(official, "vbmeta.img")
    base_vbsys_src = os.path.abspath(args.base_vbmeta_system) if getattr(args, "base_vbmeta_system", None) else os.path.join(repacked, "vbmeta_system.img")
    if not os.path.isfile(base_vbsys_src):
        base_vbsys_src = os.path.join(official, "vbmeta_system.img")
    base_info = avb.info(base_vbmeta_src)
    base_vbsys_info = avb.info(base_vbsys_src)
    official_info = avb.info(os.path.join(official, "vbmeta.img"))

    pubkey = open(avb.pub, "rb").read()
    our_sha1 = hashlib.sha1(pubkey).hexdigest()
    boot_img = os.path.join(builtin, "boot.img")
    boot_info = avb.info(boot_img)
    if boot_info["public_key_sha1"] != our_sha1:
        fail("builtin boot.img is not signed by the locked AVB key: %s" % boot_info["public_key_sha1"])
    for name in ("boot", "init_boot", "vendor_boot", "system_dlkm"):
        avb.run(["verify_image", "--image", os.path.join(builtin, "%s.img" % name)])

    stock_init = official_info["hash_descriptors"].get("init_boot")
    if not stock_init:
        fail("official vbmeta has no init_boot hash descriptor")
    if not base_info["chain_descriptors"].get("boot"):
        fail("base vbmeta has no boot chain descriptor")
    if not base_info["chain_descriptors"].get("vbmeta_system"):
        fail("base vbmeta has no vbmeta_system chain descriptor")

    targets = {}
    for p in changed:
        kind, desc = descriptor_for(base_info, p)
        target = "vbmeta"
        if kind is None:
            kind, desc = descriptor_for(base_vbsys_info, p)
            target = "vbmeta_system"
        if kind != "hashtree":
            fail("changed partition %s has no hashtree descriptor in base vbmeta images" % p)
        targets[p] = {"target": target, "salt": desc["Salt"]}

    if getattr(args, "dry_run", False):
        print("DRY-RUN builtin: builtin_dir=%s" % builtin)
        print("DRY-RUN builtin: base_vbmeta=%s base_vbmeta_system=%s" % (base_vbmeta_src, base_vbsys_src))
        print("DRY-RUN builtin: boot chain pubkey -> %s" % our_sha1)
        print("DRY-RUN builtin: init_boot descriptor <- stock %s" % stock_init["Digest"][:16])
        for p in changed:
            print("DRY-RUN builtin: changed %s -> %s" % (p, targets[p]["target"]))
        return 0

    mod = load_avbtool_module(avb)
    base_header, base_descs, base_size = parse_image_descriptors(avb, mod, base_vbmeta_src)
    vbsys_header, vbsys_descs, vbsys_size = parse_image_descriptors(avb, mod, base_vbsys_src)
    desc_blobs = {}
    report = {"generated_at": now_iso(), "ksu_mode": "builtin", "changed_partitions": changed, "builtin_dir": builtin,
              "partitions": {}, "original": {"vbmeta": base_info, "vbmeta_system": base_vbsys_info}}
    for p in changed:
        target = targets[p]["target"]
        img = os.path.join(repacked, "%s.img" % p)
        if not os.path.isfile(img):
            fail("repacked image missing: %s" % img)
        orig_size = os.path.getsize(os.path.join(official, "%s.img" % p))
        salt = targets[p]["salt"]
        blob = os.path.join(work, "%s_desc.img" % p)
        print("== add_hashtree_footer %s (partition_size=%d salt=%s do_not_generate_fec)" % (p, orig_size, salt[:12]))
        avb.run(["add_hashtree_footer", "--image", img, "--partition_size", str(orig_size),
                 "--partition_name", p, "--hash_algorithm", "sha256", "--salt", salt,
                 "--do_not_generate_fec", "--output_vbmeta_image", blob])
        if os.path.getsize(img) != orig_size:
            fail("hashtree image size mismatch for %s: %d != %d" % (p, os.path.getsize(img), orig_size))
        _, blob_descs, _ = parse_image_descriptors(avb, mod, blob)
        new_desc = find_descriptor(blob_descs, mod, "AvbHashtreeDescriptor", p)
        if not new_desc:
            fail("cannot parse hashtree descriptor for %s" % p)
        desc_blobs[p] = {"target": target, "desc": new_desc}
        report["partitions"][p] = {"target_vbmeta": target, "image_size": orig_size, "salt": salt, "sha256": sha256_file(img)}

    override_infos = []
    for o in rules.get("avb", {}).get("hash_image_overrides", []):
        p = o["partition"]
        if p in changed:
            fail("partition %s is both a changed EROFS partition and a hash-image override" % p)
        target = o.get("target_vbmeta", "vbmeta")
        if target != "vbmeta":
            fail("hash-image override %s target_vbmeta=%s unsupported" % (p, target))
        src = os.path.join(root, o["source"])
        if not os.path.isfile(src):
            fail("hash-image override source missing: %s" % src)
        src_sha = sha256_file(src)
        if src_sha != o["sha256"]:
            fail("hash-image override sha256 mismatch for %s: expected=%s actual=%s" % (p, o["sha256"], src_sha))
        if "size" in o and os.path.getsize(src) != int(o["size"]):
            fail("hash-image override size mismatch for %s: expected=%s actual=%d" % (p, o["size"], os.path.getsize(src)))
        dest = os.path.join(repacked, "%s.img" % p)
        shutil.copy2(src, dest)
        if avb.run(["verify_image", "--image", dest], check=False).returncode != 0:
            fail("hash-image override footer verify failed: %s" % dest)
        _, ddescs, _ = parse_image_descriptors(avb, mod, dest)
        ddesc = find_descriptor(ddescs, mod, "AvbHashDescriptor", p)
        if not ddesc:
            fail("cannot parse hash descriptor for override %s" % p)
        override_infos.append({"partition": p, "dest": dest, "desc": ddesc, "sha256": src_sha})

    vbsys_new_descs = list(vbsys_descs)
    for p in changed:
        if desc_blobs[p]["target"] == "vbmeta_system":
            vbsys_new_descs = replace_descriptor(vbsys_new_descs, desc_blobs[p]["desc"])
    vbsys_out = os.path.join(repacked, "vbmeta_system.img")
    vbsys_blob = make_signed_vbmeta_blob(avb, mod, vbsys_new_descs, vbsys_header, vbsys_size)
    with open(vbsys_out, "wb") as f:
        f.write(vbsys_blob)

    vb_descs = list(base_descs)
    boot_chain = find_descriptor(vb_descs, mod, "AvbChainPartitionDescriptor", "boot")
    if not boot_chain:
        fail("base vbmeta has no boot chain descriptor")
    boot_chain = copy.deepcopy(boot_chain)
    boot_chain.public_key = pubkey
    vb_descs = replace_descriptor(vb_descs, boot_chain)
    vbsys_chain = find_descriptor(vb_descs, mod, "AvbChainPartitionDescriptor", "vbmeta_system")
    if not vbsys_chain:
        fail("base vbmeta has no vbmeta_system chain descriptor")
    vbsys_chain = copy.deepcopy(vbsys_chain)
    vbsys_chain.public_key = pubkey
    vb_descs = replace_descriptor(vb_descs, vbsys_chain)

    for name, kind in (("system_dlkm", "AvbHashtreeDescriptor"), ("init_boot", "AvbHashDescriptor"), ("vendor_boot", "AvbHashDescriptor")):
        _, descs, _ = parse_image_descriptors(avb, mod, os.path.join(builtin, "%s.img" % name))
        new_desc = find_descriptor(descs, mod, kind, name)
        if not new_desc:
            fail("cannot parse %s descriptor from builtin image" % name)
        old_desc = find_descriptor(base_descs, mod, kind, name)
        if old_desc and old_desc.salt != new_desc.salt:
            fail("salt mismatch for %s between base vbmeta and builtin image" % name)
        if name == "init_boot" and new_desc.digest.hex() != stock_init["Digest"]:
            fail("builtin init_boot is not the stock image (digest mismatch)")
        vb_descs = replace_descriptor(vb_descs, new_desc)

    for p in changed:
        if desc_blobs[p]["target"] == "vbmeta":
            vb_descs = replace_descriptor(vb_descs, desc_blobs[p]["desc"])
    for o in override_infos:
        vb_descs = replace_descriptor(vb_descs, o["desc"])

    vb_out = os.path.join(repacked, "vbmeta.img")
    vb_blob = make_signed_vbmeta_blob(avb, mod, vb_descs, base_header, base_size)
    with open(vb_out, "wb") as f:
        f.write(vb_blob)

    vdir = os.path.join(work, "verify_images")
    if os.path.isdir(vdir):
        shutil.rmtree(vdir)
    os.makedirs(vdir)
    for fn in os.listdir(official):
        if fn.endswith(".img"):
            os.symlink(os.path.join(official, fn), os.path.join(vdir, fn))
    for name in ("boot", "init_boot", "vendor_boot", "system_dlkm"):
        dst = os.path.join(vdir, "%s.img" % name)
        if os.path.lexists(dst):
            os.unlink(dst)
        os.symlink(os.path.join(builtin, "%s.img" % name), dst)
    for fn in os.listdir(repacked):
        if fn.endswith(".img"):
            dst = os.path.join(vdir, fn)
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(os.path.join(repacked, fn), dst)

    chain_keys, _ = extract_chain_and_template(avb, os.path.join(official, "vbmeta.img"), os.path.join(work, "chainkeys"))
    boot_loc = int(base_info["chain_descriptors"]["boot"]["Rollback Index Location"])
    rec_loc = int(base_info["chain_descriptors"]["recovery"]["Rollback Index Location"])
    vbsys_loc = int(base_info["chain_descriptors"]["vbmeta_system"]["Rollback Index Location"])
    exp_args = [
        "--expected_chain_partition", "boot:%d:%s" % (boot_loc, avb.pub),
        "--expected_chain_partition", "recovery:%d:%s" % (rec_loc, chain_keys["recovery"][1]),
        "--expected_chain_partition", "vbmeta_system:%d:%s" % (vbsys_loc, avb.pub),
    ]
    avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta.img"), "--key", avb.priv] + exp_args)
    avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta_system.img"), "--key", avb.priv])
    for p in changed:
        avb.run(["verify_image", "--image", os.path.join(repacked, "%s.img" % p)])
    for name in ("boot", "init_boot", "vendor_boot", "system_dlkm"):
        avb.run(["verify_image", "--image", os.path.join(builtin, "%s.img" % name)])

    digest_dir = os.path.join(work, "digest")
    if os.path.isdir(digest_dir):
        shutil.rmtree(digest_dir)
    os.makedirs(digest_dir)
    shutil.copy2(vb_out, os.path.join(digest_dir, "vbmeta.img"))
    shutil.copy2(vbsys_out, os.path.join(digest_dir, "vbmeta_system.img"))
    shutil.copy2(os.path.join(builtin, "boot.img"), os.path.join(digest_dir, "boot.img"))
    rec = os.path.join(official, "recovery.img")
    if os.path.isfile(rec):
        os.symlink(rec, os.path.join(digest_dir, "recovery.img"))
    digest = avb.run(["calculate_vbmeta_digest", "--image", os.path.join(digest_dir, "vbmeta.img"),
                      "--hash_algorithm", "sha256", "--format", "hex"]).stdout.strip()
    with open(os.path.join(repacked, "vbmeta_digest.txt"), "w", encoding="utf-8") as f:
        f.write(digest + "\n")
    report["vbmeta_digest"] = digest
    report["ok"] = True
    write_json(args.out, report)
    print("vbmeta_digest: %s" % digest)
    print("avb builtin build: PASS")
    return 0


def build(args):
    root = os.path.abspath(args.root)
    rules = load_json(args.rules)
    avb = Avb(root, rules)
    official = os.path.abspath(args.official)
    repacked = os.path.abspath(args.repacked)
    work = os.path.abspath(args.work)
    os.makedirs(work, exist_ok=True)
    os.makedirs(repacked, exist_ok=True)
    changed = [p for p in args.changed.split(",") if p]
    if not changed:
        fail("no changed partitions")
    if not args.init_boot or not os.path.isfile(args.init_boot):
        fail("patched init_boot missing: %s" % args.init_boot)

    vbmeta_orig = os.path.join(official, "vbmeta.img")
    vbsys_orig = os.path.join(official, "vbmeta_system.img")
    info_vbmeta = avb.info(vbmeta_orig)
    info_vbsys = avb.info(vbsys_orig)
    base_vbmeta_src = os.path.abspath(args.base_vbmeta) if getattr(args, "base_vbmeta", None) else vbmeta_orig
    base_vbsys_src = os.path.abspath(args.base_vbmeta_system) if getattr(args, "base_vbmeta_system", None) else vbsys_orig
    if not os.path.isfile(base_vbmeta_src) or not os.path.isfile(base_vbsys_src):
        fail("base vbmeta images missing: %s / %s" % (base_vbmeta_src, base_vbsys_src))
    # Copy bases into the work dir so make_vbmeta_image never truncates its own input
    # when output paths point at out/repacked/vbmeta*.img.
    base_vbmeta = os.path.join(work, "base_vbmeta.img")
    base_vbsys = os.path.join(work, "base_vbmeta_system.img")
    shutil.copy2(base_vbmeta_src, base_vbmeta)
    shutil.copy2(base_vbsys_src, base_vbsys)
    base_info_vbmeta = avb.info(base_vbmeta)
    base_info_vbsys = avb.info(base_vbsys)

    desc_blobs = {}
    report = {"generated_at": now_iso(), "changed_partitions": changed, "partitions": {}, "original": {"vbmeta": info_vbmeta, "vbmeta_system": info_vbsys}}

    for p in changed:
        kind, desc = descriptor_for(info_vbmeta, p)
        target = "vbmeta"
        if kind is None:
            kind, desc = descriptor_for(info_vbsys, p)
            target = "vbmeta_system"
        if kind != "hashtree":
            fail("changed partition %s has no hashtree descriptor in original vbmeta images" % p)
        img = os.path.join(repacked, "%s.img" % p)
        if not os.path.isfile(img):
            fail("repacked image missing: %s" % img)
        orig_size = os.path.getsize(os.path.join(official, "%s.img" % p))
        salt = desc["Salt"]
        blob = os.path.join(work, "%s_desc.img" % p)
        print("== add_hashtree_footer %s (partition_size=%d salt=%s do_not_generate_fec)" % (p, orig_size, salt[:12]))
        avb.run(["add_hashtree_footer", "--image", img, "--partition_size", str(orig_size),
                 "--partition_name", p, "--hash_algorithm", "sha256", "--salt", salt,
                 "--do_not_generate_fec", "--output_vbmeta_image", blob])
        if os.path.getsize(img) != orig_size:
            fail("hashtree image size mismatch for %s: %d != %d" % (p, os.path.getsize(img), orig_size))
        desc_blobs[p] = {"target": target, "blob": blob}
        report["partitions"][p] = {"target_vbmeta": target, "image_size": orig_size, "salt": salt, "sha256": sha256_file(img)}

    # init_boot hash footer + descriptor
    ib_official_size = os.path.getsize(os.path.join(official, "init_boot.img"))
    ib_desc = info_vbmeta["hash_descriptors"].get("init_boot")
    if not ib_desc:
        fail("original vbmeta has no init_boot hash descriptor")
    ib_out = os.path.join(repacked, "init_boot.img")
    shutil.copy2(args.init_boot, ib_out)
    ib_blob = os.path.join(work, "init_boot_desc.img")
    print("== add_hash_footer init_boot (partition_size=%d salt=%s)" % (ib_official_size, ib_desc["Salt"][:12]))
    avb.run(["add_hash_footer", "--image", ib_out, "--partition_size", str(ib_official_size),
             "--partition_name", "init_boot", "--hash_algorithm", "sha256", "--salt", ib_desc["Salt"],
             "--output_vbmeta_image", ib_blob])
    report["init_boot"] = {"image_size": os.path.getsize(ib_out), "sha256": sha256_file(ib_out)}

    # Hash-image overrides (e.g. dtbo): copy verified asset into repacked/ and
    # replace its hash descriptor in the target vbmeta. The image itself keeps
    # its original footer/salt/properties byte-for-byte.
    hash_overrides = rules.get("avb", {}).get("hash_image_overrides", [])
    override_infos = []
    for o in hash_overrides:
        p = o["partition"]
        if p in changed:
            fail("partition %s is both a changed EROFS partition and a hash-image override" % p)
        target = o.get("target_vbmeta", "vbmeta")
        if target != "vbmeta":
            fail("hash-image override %s target_vbmeta=%s unsupported" % (p, target))
        src = os.path.join(root, o["source"])
        if not os.path.isfile(src):
            fail("hash-image override source missing: %s" % src)
        src_sha = sha256_file(src)
        if src_sha != o["sha256"]:
            fail("hash-image override sha256 mismatch for %s: expected=%s actual=%s" % (p, o["sha256"], src_sha))
        if "size" in o and os.path.getsize(src) != int(o["size"]):
            fail("hash-image override size mismatch for %s: expected=%s actual=%d" % (p, o["size"], os.path.getsize(src)))
        kind, desc = descriptor_for(info_vbmeta, p)
        if kind != "hash":
            fail("original vbmeta has no hash descriptor for override partition %s" % p)
        dest = os.path.join(repacked, "%s.img" % p)
        shutil.copy2(src, dest)
        if sha256_file(dest) != o["sha256"]:
            fail("copied hash-image override sha256 mismatch: %s" % dest)
        proc = avb.run(["verify_image", "--image", dest], check=False)
        if proc.returncode != 0:
            fail("hash-image override footer verify failed: %s\n%s\n%s" % (dest, proc.stdout, proc.stderr))
        override_infos.append({"partition": p, "source": src, "dest": dest, "sha256": src_sha,
                               "size": os.path.getsize(dest), "target": target,
                               "prop": o.get("preserve_prop"), "original_digest": desc.get("Digest")})
        print("== hash-image override %s: %s (sha256=%s)" % (p, dest, src_sha))
    report["hash_image_overrides"] = override_infos

    # extract original chain public keys and a chain-free template vbmeta
    chain_keys, template_vbmeta = extract_chain_and_template(
        avb, base_vbmeta, work,
        exclude_partitions=[o["partition"] for o in override_infos],
        exclude_props=[o["prop"] for o in override_infos if o.get("prop")])

    # vbmeta_system
    vbsys_out = os.path.join(repacked, "vbmeta_system.img")
    vbsys_includes = [base_vbsys] + [desc_blobs[p]["blob"] for p in changed if desc_blobs[p]["target"] == "vbmeta_system"]
    vbsys_inc_args = []
    for inc in vbsys_includes:
        vbsys_inc_args += ["--include_descriptors_from_image", inc]
    print("== make_vbmeta_image vbmeta_system")
    avb.run(["make_vbmeta_image", "--output", vbsys_out, "--algorithm", "SHA256_RSA4096", "--key", avb.priv,
             "--flags", "0", "--padding_size", "4096", "--rollback_index", str(base_info_vbsys["rollback_index"]),
             ] + vbsys_inc_args)

    # vbmeta
    vbmeta_out = os.path.join(repacked, "vbmeta.img")
    vbmeta_includes = [template_vbmeta, ib_blob] + [desc_blobs[p]["blob"] for p in changed if desc_blobs[p]["target"] == "vbmeta"]
    vbmeta_includes += [o["dest"] for o in override_infos if o["target"] == "vbmeta"]
    vbmeta_inc_args = []
    for inc in vbmeta_includes:
        vbmeta_inc_args += ["--include_descriptors_from_image", inc]
    chain_args = []
    chain_specs = []
    for name in ("boot", "recovery"):
        loc, keyfile = chain_keys[name]
        chain_specs.append("--chain_partition")
        chain_specs.append("%s:%d:%s" % (name, loc, keyfile))
    vbmeta_system_loc = int(info_vbmeta["chain_descriptors"]["vbmeta_system"]["Rollback Index Location"])
    chain_specs += ["--chain_partition", "vbmeta_system:%d:%s" % (vbmeta_system_loc, avb.pub)]
    print("== make_vbmeta_image vbmeta")
    avb.run(["make_vbmeta_image", "--output", vbmeta_out, "--algorithm", "SHA256_RSA4096", "--key", avb.priv,
             "--flags", "0", "--padding_size", "4096", "--rollback_index", str(base_info_vbmeta["rollback_index"]),
             ] + chain_specs + vbmeta_inc_args)

    # verify signatures using expected chain partition keys (all images linked)
    vdir = os.path.join(work, "verify_images")
    prepare_verify_dir(official, repacked, changed, vdir)
    exp_args = []
    for name in ("boot", "recovery"):
        loc, keyfile = chain_keys[name]
        exp_args += ["--expected_chain_partition", "%s:%d:%s" % (name, loc, keyfile)]
    exp_args += ["--expected_chain_partition", "vbmeta_system:%d:%s" % (vbmeta_system_loc, avb.pub)]
    avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta.img"), "--key", avb.priv] + exp_args)
    avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta_system.img"), "--key", avb.priv])
    for p in changed:
        avb.run(["verify_image", "--image", os.path.join(repacked, "%s.img" % p)])
    avb.run(["verify_image", "--image", ib_out])

    # parse new images
    new_vbmeta = avb.info(vbmeta_out)
    new_vbsys = avb.info(vbsys_out)
    report["new"] = {"vbmeta": new_vbmeta, "vbmeta_system": new_vbsys}

    # checks
    checks = {}
    checks["vbmeta_flags0"] = new_vbmeta["flags"] == 0 and new_vbsys["flags"] == 0
    checks["algorithm_rsa4096"] = new_vbmeta["algorithm"] == "SHA256_RSA4096" and new_vbsys["algorithm"] == "SHA256_RSA4096"
    our_sha1 = hashlib.sha1(open(avb.pub, "rb").read()).hexdigest()
    checks["vbmeta_pubkey_is_ours"] = new_vbmeta["public_key_sha1"] == our_sha1
    checks["vbmeta_system_pubkey_is_ours"] = new_vbsys["public_key_sha1"] == our_sha1
    checks["chain_vbmeta_system_key_is_ours"] = new_vbmeta["chain_descriptors"].get("vbmeta_system", {}).get("Public key (sha1)") == our_sha1
    # init_boot descriptor matches image
    ib_new = new_vbmeta["hash_descriptors"].get("init_boot")
    if ib_new:
        size = int(ib_new["Image Size"].split()[0])
        salt = bytes.fromhex(ib_new["Salt"])
        h = hashlib.sha256()
        with open(ib_out, "rb") as f:
            data = f.read(size)
        h.update(salt)
        h.update(data)
        checks["init_boot_descriptor_matches_image"] = h.hexdigest() == ib_new["Digest"]
        checks["init_boot_descriptor_updated"] = ib_new["Digest"] != info_vbmeta["hash_descriptors"]["init_boot"]["Digest"]
        report["init_boot_descriptor"] = {"image_size": size, "digest": ib_new["Digest"], "original_digest": info_vbmeta["hash_descriptors"]["init_boot"]["Digest"]}
    else:
        checks["init_boot_descriptor_matches_image"] = False
    # hash-image override descriptors (dtbo)
    for o in override_infos:
        p = o["partition"]
        newdesc = new_vbmeta["hash_descriptors"].get(p, {})
        olddesc = info_vbmeta["hash_descriptors"].get(p, {})
        checks["hash_image_%s_present" % p] = bool(newdesc)
        checks["hash_image_%s_updated" % p] = bool(newdesc) and newdesc.get("Digest") != olddesc.get("Digest")
        if newdesc:
            match, _size, _digest = hash_descriptor_matches(o["dest"], newdesc)
            checks["hash_image_%s_descriptor_matches" % p] = match
        else:
            checks["hash_image_%s_descriptor_matches" % p] = False
        checks["hash_image_%s_footer_verify" % p] = avb.run(["verify_image", "--image", o["dest"]], check=False).returncode == 0
    checks["props_preserved_vbmeta"] = new_vbmeta["props"] == info_vbmeta["props"]
    checks["props_preserved_vbmeta_system"] = new_vbsys["props"] == info_vbsys["props"]
    # changed partition hashtree descriptors updated
    for p in changed:
        target = desc_blobs[p]["target"]
        newinfo = new_vbsys if target == "vbmeta_system" else new_vbmeta
        newdesc = newinfo["hashtree_descriptors"].get(p, {})
        olddesc = (info_vbsys if target == "vbmeta_system" else info_vbmeta)["hashtree_descriptors"].get(p, {})
        checks["hashtree_%s_updated" % p] = bool(newdesc) and newdesc.get("Root Digest") != olddesc.get("Root Digest")
        checks["hashtree_%s_fec_off" % p] = newdesc.get("FEC num roots") == "0" and newdesc.get("FEC size", "").startswith("0")
    # unmodified descriptors preserved
    for name, desc in base_info_vbmeta["hash_descriptors"].items():
        if name == "init_boot" or any(o["partition"] == name for o in override_infos):
            continue
        checks["preserved_hash_%s" % name] = new_vbmeta["hash_descriptors"].get(name) == desc
    for name, desc in base_info_vbmeta["hashtree_descriptors"].items():
        if name in changed:
            continue
        checks["preserved_hashtree_%s" % name] = new_vbmeta["hashtree_descriptors"].get(name) == desc
    for name, desc in base_info_vbsys["hashtree_descriptors"].items():
        if name in changed:
            continue
        checks["preserved_hashtree_%s" % name] = new_vbsys["hashtree_descriptors"].get(name) == desc
    for name, desc in base_info_vbmeta["chain_descriptors"].items():
        if name == "vbmeta_system":
            continue
        checks["preserved_chain_%s" % name] = new_vbmeta["chain_descriptors"].get(name) == desc

    # vbmeta digest (includes chain vbmeta blobs)
    digest_dir = os.path.join(work, "digest")
    if os.path.isdir(digest_dir):
        shutil.rmtree(digest_dir)
    os.makedirs(digest_dir)
    shutil.copy2(vbmeta_out, os.path.join(digest_dir, "vbmeta.img"))
    shutil.copy2(vbsys_out, os.path.join(digest_dir, "vbmeta_system.img"))
    for name in ("boot", "recovery"):
        src = os.path.join(official, "%s.img" % name)
        if os.path.isfile(src):
            os.symlink(src, os.path.join(digest_dir, "%s.img" % name))
    proc = avb.run(["calculate_vbmeta_digest", "--image", os.path.join(digest_dir, "vbmeta.img"),
                    "--hash_algorithm", "sha256", "--format", "hex"])
    digest = proc.stdout.strip()
    report["vbmeta_digest"] = digest
    report["checks"] = checks
    report["ok"] = all(checks.values())
    write_json(args.out, report)
    with open(os.path.join(repacked, "vbmeta_digest.txt"), "w", encoding="utf-8") as f:
        f.write(digest + "\n")
    print("vbmeta_digest: %s" % digest)
    for k, v in sorted(checks.items()):
        if not v:
            print("  [FAIL] %s" % k)
    print("avb build: %s" % ("PASS" if report["ok"] else "FAIL"))
    if not report["ok"]:
        raise SystemExit(1)


def verify_builtin(args):
    root = os.path.abspath(args.root)
    rules = load_json(args.rules)
    avb = Avb(root, rules)
    repacked = os.path.abspath(args.repacked)
    official = os.path.abspath(args.official)
    builtin = os.path.abspath(args.builtin_dir)
    if not args.out:
        args.out = os.path.join(repacked, "avb_builtin_verify.json")
    checks = {}
    official_vbmeta = avb.info(os.path.join(official, "vbmeta.img"))
    official_vbsys = avb.info(os.path.join(official, "vbmeta_system.img"))
    new_vbmeta = avb.info(os.path.join(repacked, "vbmeta.img"))
    new_vbsys = avb.info(os.path.join(repacked, "vbmeta_system.img"))
    our_sha1 = hashlib.sha1(open(avb.pub, "rb").read()).hexdigest()
    checks["flags0"] = new_vbmeta["flags"] == 0 and new_vbsys["flags"] == 0
    checks["rsa4096"] = new_vbmeta["algorithm"] == "SHA256_RSA4096" and new_vbsys["algorithm"] == "SHA256_RSA4096"
    checks["vbmeta_key"] = new_vbmeta["public_key_sha1"] == our_sha1
    checks["vbmeta_system_key"] = new_vbsys["public_key_sha1"] == our_sha1
    checks["chain_boot_key"] = new_vbmeta["chain_descriptors"].get("boot", {}).get("Public key (sha1)") == our_sha1
    checks["chain_vbmeta_system_key"] = new_vbmeta["chain_descriptors"].get("vbmeta_system", {}).get("Public key (sha1)") == our_sha1
    checks["chain_recovery_preserved"] = new_vbmeta["chain_descriptors"].get("recovery") == official_vbmeta["chain_descriptors"].get("recovery")
    checks["props_preserved_vbmeta"] = new_vbmeta["props"] == official_vbmeta["props"]
    checks["props_preserved_vbmeta_system"] = new_vbsys["props"] == official_vbsys["props"]

    stock_init = official_vbmeta["hash_descriptors"].get("init_boot")
    init_info = avb.info(os.path.join(builtin, "init_boot.img"))
    init_desc = new_vbmeta["hash_descriptors"].get("init_boot")
    checks["init_boot_is_stock_descriptor"] = bool(init_desc) and init_desc == stock_init
    checks["init_boot_descriptor_matches_image"] = bool(init_desc) and init_desc == init_info["hash_descriptors"].get("init_boot")
    checks["init_boot_not_patched"] = avb.run(["verify_image", "--image", os.path.join(builtin, "init_boot.img")], check=False).returncode == 0

    for name, bucket in (("vendor_boot", "hash_descriptors"), ("system_dlkm", "hashtree_descriptors")):
        info = avb.info(os.path.join(builtin, "%s.img" % name))
        checks["%s_descriptor_matches_image" % name] = new_vbmeta[bucket].get(name) == info[bucket].get(name)

    for p in [x for x in args.changed.split(",") if x]:
        img = os.path.join(repacked, "%s.img" % p)
        checks["verify_%s" % p] = os.path.isfile(img) and avb.run(["verify_image", "--image", img], check=False).returncode == 0
        if os.path.isfile(img):
            info = avb.info(img)
            target = new_vbmeta if p in new_vbmeta["hashtree_descriptors"] else new_vbsys
            checks["hashtree_%s_matches_image" % p] = target["hashtree_descriptors"].get(p) == info["hashtree_descriptors"].get(p)
        else:
            checks["hashtree_%s_matches_image" % p] = False

    for o in rules.get("avb", {}).get("hash_image_overrides", []):
        p = o["partition"]
        img = os.path.join(repacked, "%s.img" % p)
        exists = os.path.isfile(img)
        checks["hash_image_%s_exists" % p] = exists
        checks["hash_image_%s_sha256" % p] = exists and sha256_file(img) == o["sha256"]
        checks["hash_image_%s_verify" % p] = exists and avb.run(["verify_image", "--image", img], check=False).returncode == 0
        if exists:
            info = avb.info(img)
            checks["hash_image_%s_descriptor_matches" % p] = new_vbmeta["hash_descriptors"].get(p) == info["hash_descriptors"].get(p)
        else:
            checks["hash_image_%s_descriptor_matches" % p] = False

    vdir = os.path.join(os.path.dirname(os.path.abspath(args.out)), ".verify_builtin_images")
    if os.path.isdir(vdir):
        shutil.rmtree(vdir)
    os.makedirs(vdir)
    for fn in os.listdir(official):
        if fn.endswith(".img"):
            os.symlink(os.path.join(official, fn), os.path.join(vdir, fn))
    for name in ("boot", "init_boot", "vendor_boot", "system_dlkm"):
        dst = os.path.join(vdir, "%s.img" % name)
        if os.path.lexists(dst):
            os.unlink(dst)
        os.symlink(os.path.join(builtin, "%s.img" % name), dst)
    for fn in os.listdir(repacked):
        if fn.endswith(".img"):
            dst = os.path.join(vdir, fn)
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(os.path.join(repacked, fn), dst)
    chain_keys, _ = extract_chain_and_template(avb, os.path.join(official, "vbmeta.img"), os.path.join(os.path.dirname(os.path.abspath(args.out)), ".verify_builtin_chain"))
    boot_loc = int(official_vbmeta["chain_descriptors"]["boot"]["Rollback Index Location"])
    rec_loc = int(official_vbmeta["chain_descriptors"]["recovery"]["Rollback Index Location"])
    vbsys_loc = int(official_vbmeta["chain_descriptors"]["vbmeta_system"]["Rollback Index Location"])
    exp_args = [
        "--expected_chain_partition", "boot:%d:%s" % (boot_loc, avb.pub),
        "--expected_chain_partition", "recovery:%d:%s" % (rec_loc, chain_keys["recovery"][1]),
        "--expected_chain_partition", "vbmeta_system:%d:%s" % (vbsys_loc, avb.pub),
    ]
    checks["verify_vbmeta_signature"] = avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta.img"), "--key", avb.priv] + exp_args, check=False).returncode == 0
    checks["verify_vbmeta_system_signature"] = avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta_system.img"), "--key", avb.priv], check=False).returncode == 0

    digest_dir = os.path.join(os.path.dirname(os.path.abspath(args.out)), ".digest_builtin_verify")
    if os.path.isdir(digest_dir):
        shutil.rmtree(digest_dir)
    os.makedirs(digest_dir)
    shutil.copy2(os.path.join(repacked, "vbmeta.img"), os.path.join(digest_dir, "vbmeta.img"))
    shutil.copy2(os.path.join(repacked, "vbmeta_system.img"), os.path.join(digest_dir, "vbmeta_system.img"))
    shutil.copy2(os.path.join(builtin, "boot.img"), os.path.join(digest_dir, "boot.img"))
    rec = os.path.join(official, "recovery.img")
    if os.path.isfile(rec):
        os.symlink(rec, os.path.join(digest_dir, "recovery.img"))
    digest = avb.run(["calculate_vbmeta_digest", "--image", os.path.join(digest_dir, "vbmeta.img"),
                      "--hash_algorithm", "sha256", "--format", "hex"]).stdout.strip()
    recorded = None
    dfile = os.path.join(repacked, "vbmeta_digest.txt")
    if os.path.isfile(dfile):
        recorded = open(dfile, encoding="utf-8").read().strip()
    checks["digest_matches_recorded"] = recorded is None or recorded == digest
    result = {"checked_at": now_iso(), "ksu_mode": "builtin", "vbmeta_digest": digest, "recorded_digest": recorded, "checks": checks, "ok": all(checks.values())}
    if args.out:
        write_json(args.out, result)
    print("avb builtin verify: digest=%s recorded=%s" % (digest, recorded))
    for k, v in sorted(checks.items()):
        print("  %-44s %s" % (k, "PASS" if v else "FAIL"))
    print("avb builtin verify: %s" % ("PASS" if result["ok"] else "FAIL"))
    return 0 if result["ok"] else 1


def verify(args):
    root = os.path.abspath(args.root)
    rules = load_json(args.rules)
    avb = Avb(root, rules)
    repacked = os.path.abspath(args.repacked)
    official = os.path.abspath(args.official)
    checks = {}
    info_vbmeta = avb.info(os.path.join(official, "vbmeta.img"))
    info_vbsys = avb.info(os.path.join(official, "vbmeta_system.img"))
    new_vbmeta = avb.info(os.path.join(repacked, "vbmeta.img"))
    new_vbsys = avb.info(os.path.join(repacked, "vbmeta_system.img"))
    our_sha1 = hashlib.sha1(open(avb.pub, "rb").read()).hexdigest()
    checks["flags0"] = new_vbmeta["flags"] == 0 and new_vbsys["flags"] == 0
    checks["rsa4096"] = new_vbmeta["algorithm"] == "SHA256_RSA4096" and new_vbsys["algorithm"] == "SHA256_RSA4096"
    checks["vbmeta_key"] = new_vbmeta["public_key_sha1"] == our_sha1
    checks["vbmeta_system_key"] = new_vbsys["public_key_sha1"] == our_sha1
    checks["chain_key"] = new_vbmeta["chain_descriptors"].get("vbmeta_system", {}).get("Public key (sha1)") == our_sha1
    checks["chain_boot_preserved"] = new_vbmeta["chain_descriptors"].get("boot") == info_vbmeta["chain_descriptors"].get("boot")
    checks["chain_recovery_preserved"] = new_vbmeta["chain_descriptors"].get("recovery") == info_vbmeta["chain_descriptors"].get("recovery")
    checks["props_preserved_vbmeta"] = new_vbmeta["props"] == info_vbmeta["props"]
    checks["props_preserved_vbmeta_system"] = new_vbsys["props"] == info_vbsys["props"]
    checks["rollback_index_preserved"] = new_vbmeta["rollback_index"] == info_vbmeta["rollback_index"] and new_vbsys["rollback_index"] == info_vbsys["rollback_index"]
    for p in args.changed.split(","):
        if not p:
            continue
        img = os.path.join(repacked, "%s.img" % p)
        checks["verify_%s" % p] = os.path.isfile(img) and avb.run(["verify_image", "--image", img], check=False).returncode == 0
        desc = new_vbmeta["hashtree_descriptors"].get(p) or new_vbsys["hashtree_descriptors"].get(p)
        checks["hashtree_%s_present" % p] = bool(desc)
        checks["hashtree_%s_fec_off" % p] = bool(desc) and desc.get("FEC num roots") == "0"
    ib_img = os.path.join(repacked, "init_boot.img")
    checks["init_boot_verify"] = os.path.isfile(ib_img) and avb.run(["verify_image", "--image", ib_img], check=False).returncode == 0
    ib_desc = new_vbmeta["hash_descriptors"].get("init_boot")
    if ib_desc and os.path.isfile(ib_img):
        size = int(ib_desc["Image Size"].split()[0])
        salt = bytes.fromhex(ib_desc["Salt"])
        h = hashlib.sha256()
        h.update(salt)
        with open(ib_img, "rb") as f:
            h.update(f.read(size))
        checks["init_boot_descriptor_matches"] = h.hexdigest() == ib_desc["Digest"]
        checks["init_boot_descriptor_updated"] = ib_desc["Digest"] != info_vbmeta["hash_descriptors"]["init_boot"]["Digest"]
    else:
        checks["init_boot_descriptor_matches"] = False
    # hash-image overrides (dtbo): image hash, footer, and vbmeta descriptor
    for o in rules.get("avb", {}).get("hash_image_overrides", []):
        p = o["partition"]
        img = os.path.join(repacked, "%s.img" % p)
        exists = os.path.isfile(img)
        checks["hash_image_%s_exists" % p] = exists
        checks["hash_image_%s_sha256" % p] = exists and sha256_file(img) == o["sha256"]
        checks["hash_image_%s_size" % p] = exists and os.path.getsize(img) == int(o.get("size", os.path.getsize(img) if exists else -1))
        checks["hash_image_%s_verify" % p] = exists and avb.run(["verify_image", "--image", img], check=False).returncode == 0
        newdesc = new_vbmeta["hash_descriptors"].get(p)
        checks["hash_image_%s_descriptor_present" % p] = bool(newdesc)
        if newdesc and exists:
            match, _size, _digest = hash_descriptor_matches(img, newdesc)
            checks["hash_image_%s_descriptor_matches" % p] = match
            checks["hash_image_%s_descriptor_updated" % p] = newdesc.get("Digest") != info_vbmeta["hash_descriptors"].get(p, {}).get("Digest")
        else:
            checks["hash_image_%s_descriptor_matches" % p] = False
            checks["hash_image_%s_descriptor_updated" % p] = False
    # signature verification with our public key
    keydir = os.path.join(os.path.dirname(os.path.abspath(args.out)), ".verify_keys")
    if os.path.isdir(keydir):
        shutil.rmtree(keydir)
    os.makedirs(keydir)
    chain_keys, _template = extract_chain_and_template(avb, os.path.join(official, "vbmeta.img"), keydir)
    vdir = os.path.join(os.path.dirname(os.path.abspath(args.out)), ".verify_images")
    prepare_verify_dir(official, repacked, [p for p in args.changed.split(",") if p], vdir)
    exp_args = []
    for name in ("boot", "recovery"):
        loc, keyfile = chain_keys[name]
        exp_args += ["--expected_chain_partition", "%s:%d:%s" % (name, loc, keyfile)]
    vbmeta_system_loc = int(info_vbmeta["chain_descriptors"]["vbmeta_system"]["Rollback Index Location"])
    exp_args += ["--expected_chain_partition", "vbmeta_system:%d:%s" % (vbmeta_system_loc, avb.pub)]
    checks["verify_vbmeta_signature"] = avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta.img"), "--key", avb.priv] + exp_args, check=False).returncode == 0
    checks["verify_vbmeta_system_signature"] = avb.run(["verify_image", "--image", os.path.join(vdir, "vbmeta_system.img"), "--key", avb.priv], check=False).returncode == 0
    # digest
    digest_dir = os.path.join(os.path.dirname(os.path.abspath(args.out)), ".digest_verify")
    if os.path.isdir(digest_dir):
        shutil.rmtree(digest_dir)
    os.makedirs(digest_dir)
    shutil.copy2(os.path.join(repacked, "vbmeta.img"), os.path.join(digest_dir, "vbmeta.img"))
    shutil.copy2(os.path.join(repacked, "vbmeta_system.img"), os.path.join(digest_dir, "vbmeta_system.img"))
    for name in ("boot", "recovery"):
        src = os.path.join(official, "%s.img" % name)
        if os.path.isfile(src):
            os.symlink(src, os.path.join(digest_dir, "%s.img" % name))
    proc = avb.run(["calculate_vbmeta_digest", "--image", os.path.join(digest_dir, "vbmeta.img"),
                    "--hash_algorithm", "sha256", "--format", "hex"])
    digest = proc.stdout.strip()
    recorded = None
    dfile = os.path.join(repacked, "vbmeta_digest.txt")
    if os.path.isfile(dfile):
        recorded = open(dfile, encoding="utf-8").read().strip()
    checks["digest_matches_recorded"] = recorded is None or recorded == digest
    result = {"checked_at": now_iso(), "vbmeta_digest": digest, "recorded_digest": recorded, "checks": checks, "ok": all(checks.values())}
    if args.out:
        write_json(args.out, result)
    print("avb verify: digest=%s recorded=%s" % (digest, recorded))
    for k, v in sorted(checks.items()):
        print("  %-42s %s" % (k, "PASS" if v else "FAIL"))
    print("avb verify: %s" % ("PASS" if result["ok"] else "FAIL"))
    return 0 if result["ok"] else 1


def main():
    ap = argparse.ArgumentParser(description="K90 AVB rebuild/verify")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--root", required=True)
    b.add_argument("--rules", required=True)
    b.add_argument("--official", required=True)
    b.add_argument("--repacked", required=True)
    b.add_argument("--work", required=True)
    b.add_argument("--changed", required=True)
    b.add_argument("--init-boot", default=None)
    b.add_argument("--out", required=True)
    b.add_argument("--base-vbmeta", default=None)
    b.add_argument("--base-vbmeta-system", default=None)
    b.add_argument("--ksu-mode", choices=["lkm", "builtin"], default=None)
    b.add_argument("--builtin-dir", default=None)
    b.add_argument("--dry-run", action="store_true")
    b.set_defaults(func=build)
    v = sub.add_parser("verify")
    v.add_argument("--root", required=True)
    v.add_argument("--rules", required=True)
    v.add_argument("--official", required=True)
    v.add_argument("--repacked", required=True)
    v.add_argument("--changed", required=True)
    v.add_argument("--out", default=None)
    v.add_argument("--ksu-mode", choices=["lkm", "builtin"], default=None)
    v.add_argument("--builtin-dir", default=None)
    v.set_defaults(func=verify)
    args = ap.parse_args()
    mode = (getattr(args, "ksu_mode", None) or load_json(args.rules).get("ksu_mode") or "lkm").lower()
    if mode == "builtin":
        if not getattr(args, "builtin_dir", None):
            fail("ksu_mode=builtin requires --builtin-dir")
        if args.cmd == "build":
            return build_builtin(args)
        return verify_builtin(args)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
