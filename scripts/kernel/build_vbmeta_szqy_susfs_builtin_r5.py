#!/usr/bin/env python3
import hashlib
import importlib.util
import os
import struct
import sys

AVBTOOL = '/mnt/k90kernel/k90kernel/rom/tools/bin/avbtool'
LINE = '/mnt/k90kernel/k90kernel/rom/out/lineflash_OS4.0.7.0.XPKCNXM_0.2.0/images/vbmeta.img'
STOCK_VBMETA = '/mnt/k90kernel/k90kernel/rom/official_4.0.7.0/images/vbmeta.img'
DLKM = '/mnt/k90kernel/k90kernel/kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5/system_dlkm.img'
VENDOR_BOOT = '/mnt/k90kernel/k90kernel/kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5/vendor_boot.img'
KEY = '/mnt/k90kernel/k90kernel/rom/keys/avb/avb_private.pem'
PUB = '/mnt/k90kernel/k90kernel/rom/keys/avb/avb_public.bin'
OUT = '/mnt/k90kernel/k90kernel/kernel_part2_ws/artifacts/szqy_1220_susfs_builtin_r5/vbmeta.img'

from importlib.machinery import SourceFileLoader
spec = importlib.util.spec_from_loader('avbtool_mod', SourceFileLoader('avbtool_mod', AVBTOOL))
avb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(avb)
tool = avb.Avb()

with open(LINE, 'rb') as f:
    original = f.read()
with open(PUB, 'rb') as f:
    pubkey = f.read()
expected_pub_sha1 = os.environ.get('EXPECTED_AVB_PUBKEY_SHA1', '').strip()
if expected_pub_sha1:
    assert hashlib.sha1(pubkey).hexdigest() == expected_pub_sha1

footer, h, descs, image_size = tool._parse_image(avb.ImageHandler(LINE, read_only=True))
assert footer is None
assert h.algorithm_type == avb.ALGORITHMS['SHA256_RSA4096'].algorithm_type
assert h.release_string == 'avbtool 1.4.0'
assert h.rollback_index == 0 and h.flags == 0 and h.rollback_index_location == 0
assert len(descs) > 0

def build(descriptors):
    blob = tool._generate_vbmeta_blob(
        algorithm_name='SHA256_RSA4096',
        key_path=KEY,
        public_key_metadata_path=None,
        descriptors=descriptors,
        chain_partitions_use_ab=None,
        chain_partitions_do_not_use_ab=None,
        rollback_index=h.rollback_index,
        flags=h.flags,
        rollback_index_location=h.rollback_index_location,
        props=None,
        props_from_file=None,
        kernel_cmdlines=None,
        setup_rootfs_from_kernel=None,
        ht_desc_to_setup=None,
        include_descriptors_from_image=None,
        signing_helper=None,
        signing_helper_with_files=None,
        release_string=h.release_string,
        append_to_release_string=None,
        required_libavb_version_minor=h.required_libavb_version_minor,
    )
    return bytes(blob)

# Control: rebuild with unchanged descriptors; must be byte-identical to LINE.
control = build(descs)
print('control blob len', len(control), 'original vbmeta len', len(original))
if control == original[:len(control)]:
    print('CONTROL_IDENTICAL_PREFIX=True')
else:
    print('CONTROL_IDENTICAL_PREFIX=False')
    i = next((i for i, (a, b) in enumerate(zip(original, control)) if a != b), None)
    print('control first diff', i)

# Locate new system_dlkm hashtree descriptor.
f2, h2, descs2, _ = tool._parse_image(avb.ImageHandler(DLKM, read_only=True))
assert f2 is not None
sysdesc = [d for d in descs2 if isinstance(d, avb.AvbHashtreeDescriptor) and d.partition_name == 'system_dlkm']
assert len(sysdesc) == 1
sysdesc = sysdesc[0]

# Locate the hash descriptor from the newly repacked vendor_boot.
fv, hv, descsv, _ = tool._parse_image(avb.ImageHandler(VENDOR_BOOT, read_only=True))
assert fv is not None
vdesc = [d for d in descsv if isinstance(d, avb.AvbHashDescriptor) and d.partition_name == 'vendor_boot']
assert len(vdesc) == 1
vdesc = vdesc[0]
old_vdesc = [d for d in descs if isinstance(d, avb.AvbHashDescriptor) and d.partition_name == 'vendor_boot']
assert len(old_vdesc) == 1
assert vdesc.salt == old_vdesc[0].salt
assert len(vdesc.encode()) == len(old_vdesc[0].encode())

# For built-in KernelSU, init_boot must be the stock (unpatched) image.
# Replace the init_boot hash descriptor with the stock official one.
f3, h3, descs3, _ = tool._parse_image(avb.ImageHandler(STOCK_VBMETA, read_only=True))
initdescs = [d for d in descs3 if isinstance(d, avb.AvbHashDescriptor) and d.partition_name == 'init_boot']
assert len(initdescs) == 1
stock_init_desc = initdescs[0]

new_descs = []
boot_changed = 0
dlkm_changed = 0
init_changed = 0
vendor_boot_changed = 0
for d in descs:
    if isinstance(d, avb.AvbChainPartitionDescriptor) and d.partition_name == 'boot':
        d.public_key = pubkey
        boot_changed += 1
    if isinstance(d, avb.AvbHashtreeDescriptor) and d.partition_name == 'system_dlkm':
        d = sysdesc
        dlkm_changed += 1
    if isinstance(d, avb.AvbHashDescriptor) and d.partition_name == 'init_boot':
        assert len(d.encode()) == len(stock_init_desc.encode())
        d = stock_init_desc
        init_changed += 1
    if isinstance(d, avb.AvbHashDescriptor) and d.partition_name == 'vendor_boot':
        assert len(d.encode()) == len(vdesc.encode())
        d = vdesc
        vendor_boot_changed += 1
    new_descs.append(d)
assert boot_changed == 1 and dlkm_changed == 1 and init_changed == 1 and vendor_boot_changed == 1

blob = build(new_descs)
assert len(blob) == len(control)
out = blob + b'\x00' * (len(original) - len(blob))
assert len(out) == len(original)
with open(OUT, 'wb') as f:
    f.write(out)
print('written', OUT, 'size', len(out), 'sha256', hashlib.sha256(out).hexdigest())
print('boot chain pubkey updated:', boot_changed, 'system_dlkm hashtree replaced:', dlkm_changed,
      'init_boot hash replaced:', init_changed, 'vendor_boot hash replaced:', vendor_boot_changed)
print('vendor_boot image size', vdesc.image_size if hasattr(vdesc, 'image_size') else 'n/a')
