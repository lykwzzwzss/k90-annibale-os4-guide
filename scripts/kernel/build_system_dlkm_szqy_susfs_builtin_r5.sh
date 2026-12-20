#!/usr/bin/env bash
set -euo pipefail
WS="${K90_KERNEL_WS:-/path/to/k90kernel/kernel_part2_ws}"
SRC=$WS/src
ART=$WS/artifacts/szqy_1220_susfs_builtin_r5
WORK=$WS/artifacts/szqy_1220_susfs_builtin_r5_work
TARGET=$SRC/bazel-bin/common/kernel_aarch64_autofdo
ROM="${K90_ROM_WS:-/path/to/k90kernel/rom}"
SUBLEVEL=$(sed -n 's/^SUBLEVEL = //p' "$SRC/common/Makefile")
VER="6.6.${SUBLEVEL}-android15-8-szqy-1220-4k"
OLD=6.6.118-android15-8-g0908354dac1b-ab16143355-4k
MODLIST=$SRC/bazel-bin/common/android/gki_system_dlkm_modules_arm64
export TMPDIR=$WORK/tmp
mkdir -p "$ART" "$WORK" "$TMPDIR"
cp -f "$WS/artifacts/szqy_r1_work/fec" "$WORK/fec"
cp -f "$WS/artifacts/szqy_r1_work/fecgen" "$WORK/fecgen"
chmod +x "$WORK/fec" "$WORK/fecgen"
if [ ! -f "$MODLIST" ]; then echo "missing GKI module list: $MODLIST" >&2; exit 1; fi
rm -rf "$WORK/staging" "$WORK/system_dlkm_root"
mkdir -p "$WORK/staging"
tar xzf "$TARGET/modules_staging_dir.tar.gz" -C "$WORK/staging"
n=$(ls "$WORK/staging/lib/modules" | wc -l)
if [ "$n" -ne 1 ] || [ ! -d "$WORK/staging/lib/modules/$VER" ]; then echo "BAD version dir: $(ls $WORK/staging/lib/modules); expected $VER" >&2; exit 1; fi
rm -f "$WORK/staging/lib/modules/$VER/build"
ROOT=$WORK/system_dlkm_root
mkdir -p "$ROOT/lib/modules" "$ROOT/etc" "$ROOT/flatten/lib/modules"
cp -a "$WORK/staging/lib/modules/$VER" "$ROOT/lib/modules/"
cp -a "$ROM/unpacked/system_dlkm/etc/." "$ROOT/etc/"
echo "module tree ko: $(find $ROOT/lib/modules/$VER -name '*.ko' | wc -l)"
# Build modules.load from this build's modules.order filtered to the GKI system_dlkm module list.
python3 - "$ROOT/lib/modules/$VER/modules.order" "$MODLIST" "$ROOT/lib/modules/$VER/modules.load" <<'PY'
import sys
order = [l.strip() for l in open(sys.argv[1]) if l.strip()]
allowed = set()
for line in open(sys.argv[2]):
    line = line.strip()
    if line:
        allowed.add('kernel/' + line)
load = [x for x in order if x in allowed]
open(sys.argv[3], 'w').write('\n'.join(load) + '\n')
print('modules.load entries', len(load), 'of order', len(order), 'allowed', len(allowed))
PY
if ! grep -qx 'kernel/kernel/kheaders.ko' "$ROOT/lib/modules/$VER/modules.load"; then echo 'kheaders.ko missing from modules.load' >&2; exit 1; fi
find "$ROOT/lib/modules/$VER" -name '*.ko' -exec cp -a {} "$ROOT/flatten/lib/modules/" \;
echo "flatten ko: $(find $ROOT/flatten/lib/modules -name '*.ko' | wc -l)"
DEPMOD=$SRC/prebuilts/kernel-build-tools/linux-x86/bin/depmod
$DEPMOD -a -b "$ROOT" -e -F "$TARGET/System.map" "$VER" > "$WORK/system_dlkm_depmod.log" 2>&1
echo "depmod rc=$?"
cp "$ROOT/lib/modules/$VER/modules.alias" "$ROOT/lib/modules/$VER/modules.dep" "$ROOT/lib/modules/$VER/modules.load" "$ROOT/flatten/lib/modules/"
# Update stock fs_config/file_contexts, replacing the version and adding entries for new modules/dirs.
python3 "$WS/scripts/update_dlkm_configs_szqy.py" \
  --stock-fs-config "$ROM/unpacked/config/system_dlkm_fs_config" \
  --stock-file-contexts "$ROM/unpacked/config/system_dlkm_file_contexts" \
  --root "$ROOT" --old-version "$OLD" --new-version "$VER" \
  --out-fs-config "$WORK/system_dlkm_fs_config" \
  --out-file-contexts "$WORK/system_dlkm_file_contexts" > "$WORK/dlkm_config_update.log" 2>&1
cat "$WORK/dlkm_config_update.log"
echo "fs_config old refs left: $(grep -c 'g0908354dac1b' $WORK/system_dlkm_fs_config || true)"
echo "file_contexts old refs left: $(grep -c 'g0908354dac1b' $WORK/system_dlkm_file_contexts || true)"
MKFS=$SRC/prebuilts/kernel-build-tools/linux-x86/bin/mkfs.erofs
MAX=$(PATH="$WORK:$PATH" "$ROM/tools/bin/avbtool" add_hashtree_footer --partition_size 15294464 --partition_name system_dlkm --hash_algorithm sha256 --salt 1c76278a856869ba00a95ee808a6ea424692c712276428ab29b2b2de05cad311 --block_size 4096 --fec_num_roots 2 --calc_max_image_size)
echo "max_image_size=$MAX"
$MKFS -zlz4hc -T 1230768000 -U 7ed43fff-103a-5938-9239-e6e82bcac6cb --fs-config-file="$WORK/system_dlkm_fs_config" --file-contexts="$WORK/system_dlkm_file_contexts" "$WORK/system_dlkm_plain.img" "$ROOT" > "$WORK/system_dlkm_mkfs_plain.log" 2>&1
PLAIN=$(stat -c %s "$WORK/system_dlkm_plain.img")
echo "plain_erofs_size=$PLAIN"
if [ "$PLAIN" -le "$MAX" ]; then
  echo "plain_fits_max=yes"
else
  echo "plain_fits_max=no"
fi
$MKFS -zlz4hc -Ededupe -T 1230768000 -U 7ed43fff-103a-5938-9239-e6e82bcac6cb --fs-config-file="$WORK/system_dlkm_fs_config" --file-contexts="$WORK/system_dlkm_file_contexts" "$WORK/system_dlkm_dedupe.img" "$ROOT" > "$WORK/system_dlkm_mkfs.log" 2>&1
CAND=$WORK/system_dlkm_dedupe.img
DEDUPE=$(stat -c %s "$CAND")
echo "dedupe_erofs_size=$DEDUPE"
echo "dedupe_used=yes"
if [ "$DEDUPE" -gt "$MAX" ]; then echo "dedupe image still exceeds max image size" >&2; exit 1; fi
fsck.erofs "$CAND" > "$WORK/system_dlkm_fsck.log" 2>&1; FSCK_RC=$?; echo "fsck_rc=$FSCK_RC"; if [ "$FSCK_RC" -ne 0 ]; then cat "$WORK/system_dlkm_fsck.log" >&2; exit 1; fi
cp "$CAND" "$WORK/system_dlkm_unsigned.img"
cp "$CAND" "$WORK/system_dlkm_signed.img"
PATH="$WORK:$PATH" "$ROM/tools/bin/avbtool" add_hashtree_footer \
  --image "$WORK/system_dlkm_signed.img" \
  --partition_size 15294464 \
  --partition_name system_dlkm \
  --algorithm NONE \
  --hash_algorithm sha256 \
  --salt 1c76278a856869ba00a95ee808a6ea424692c712276428ab29b2b2de05cad311 \
  --block_size 4096 \
  --fec_num_roots 2 \
  --rollback_index 0 \
  --flags 0 \
  --prop 'com.android.build.system_dlkm.os_version:15' \
  --prop 'com.android.build.system_dlkm.fingerprint:Redmi/annibale/annibale:15/AQ3A.250226.002/OS4.0.7.0.XPKCN:user/release-keys' \
  > "$WORK/system_dlkm_avb.log" 2>&1
echo "avb rc=$? size=$(stat -c %s $WORK/system_dlkm_signed.img) version=$VER"
cp "$WORK/system_dlkm_signed.img" "$ART/system_dlkm.img"
"$ROM/tools/bin/avbtool" info_image --image "$ART/system_dlkm.img" > "$ART/system_dlkm_avb_info.txt" 2>&1
"$ROM/tools/bin/avbtool" verify_image --image "$ART/system_dlkm.img" > "$ART/system_dlkm_verify.txt" 2>&1
echo "verify rc=$?"
cat "$ART/system_dlkm_verify.txt"
