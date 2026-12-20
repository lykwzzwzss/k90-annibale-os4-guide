#!/usr/bin/env bash
set -euo pipefail
WS="${K90_KERNEL_WS:-/path/to/k90kernel/kernel_part2_ws}"
SRC=$WS/src
ART=$WS/artifacts/szqy_1220_susfs_builtin_r5
WORK=$WS/artifacts/szqy_1220_susfs_builtin_r5_work
TARGET=$SRC/bazel-bin/common/kernel_aarch64_autofdo
ROM="${K90_ROM_WS:-/path/to/k90kernel/rom}"
export TMPDIR=$WORK/tmp
mkdir -p "$ART" "$WORK" "$TMPDIR"
: > "$WORK/empty_ramdisk"
mkbootimg --header_version 4 --kernel "$TARGET/Image" --ramdisk "$WORK/empty_ramdisk" --cmdline '' -o "$WORK/boot_unsigned.img" > "$WORK/boot_mkbootimg.log" 2>&1
echo "mkbootimg rc=$? size=$(stat -c %s $WORK/boot_unsigned.img)"
cp "$WORK/boot_unsigned.img" "$WORK/boot_signed.img"
"$ROM/tools/bin/avbtool" add_hash_footer \
  --image "$WORK/boot_signed.img" \
  --partition_size 100663296 \
  --partition_name boot \
  --salt 1073400e04a4cf94871b40a230b42af0078ff3f07aa6a52bff0469f0c127195b \
  --algorithm SHA256_RSA4096 \
  --key "$ROM/keys/avb/avb_private.pem" \
  --rollback_index 1793491200 \
  --flags 0 \
  --prop 'com.android.build.boot.os_version:15' \
  --prop 'com.android.build.boot.fingerprint:Redmi/annibale/annibale:15/AQ3A.250226.002/OS4.0.7.0.XPKCN:user/release-keys' \
  --prop 'com.android.build.boot.security_patch:2026-11-01' \
  > "$WORK/boot_avb.log" 2>&1
echo "avb rc=$? size=$(stat -c %s $WORK/boot_signed.img)"
cp "$WORK/boot_signed.img" "$ART/boot.img"
"$ROM/tools/bin/avbtool" info_image --image "$ART/boot.img" > "$ART/boot_avb_info.txt" 2>&1
"$ROM/tools/bin/avbtool" verify_image --image "$ART/boot.img" > "$ART/boot_verify.txt" 2>&1
echo "verify rc=$?"
cat "$ART/boot_verify.txt"
rm -rf "$WORK/boot_unpack"
mkdir -p "$WORK/boot_unpack"
unpack_bootimg --boot_img "$ART/boot.img" --out "$WORK/boot_unpack" > "$ART/boot_unpack.txt" 2>&1 || true
head -20 "$ART/boot_unpack.txt"
fsck.erofs "$ART/system_dlkm.img" > "$ART/system_dlkm_fsck.txt" 2>&1 || true
echo "--- fsck ---"; cat "$ART/system_dlkm_fsck.txt"
