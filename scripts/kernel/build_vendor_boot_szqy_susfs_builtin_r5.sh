#!/usr/bin/env bash
set -euo pipefail
WS=/mnt/k90kernel/k90kernel/kernel_part2_ws
ART=$WS/artifacts/szqy_1220_susfs_builtin_r5
WORK=$WS/artifacts/szqy_1220_susfs_builtin_r5_work
PROJ=/mnt/k90kernel/k90kernel
ROM=$PROJ/rom
TEMPLATE=$ROM/test/kernel_part2_20261219/vendor_boot
AVB=$ROM/tools/bin/avbtool
MKBOOTFS=$WS/src/prebuilts/kernel-build-tools/linux-x86/bin/mkbootfs
LZ4=/usr/bin/lz4
VER=6.6.143-android15-8-szqy-1220-4k
NEW_ZRAM=$WORK/system_dlkm_root/lib/modules/$VER/kernel/drivers/block/zram/zram.ko
NEW_ZSMALLOC=$WORK/system_dlkm_root/lib/modules/$VER/kernel/mm/zsmalloc.ko
BASE=$WORK/vendor_ramdisk_root
STOCK_VENDOR_BOOT=$ROM/official_4.0.7.0/images/vendor_boot.img
STOCK_INIT_BOOT=$ROM/official_4.0.7.0/images/init_boot.img

for f in "$NEW_ZRAM" "$NEW_ZSMALLOC" "$TEMPLATE/vendor_ramdisk.cpio" "$TEMPLATE/mkbootimg_args.txt" "$STOCK_VENDOR_BOOT" "$STOCK_INIT_BOOT"; do
  test -f "$f" || { echo "missing input: $f" >&2; exit 1; }
done
mkdir -p "$ART" "$ART/rollback" "$WORK" "$WORK/tmp"

# Back up the stock vendor_boot before any repack.
cp -f "$STOCK_VENDOR_BOOT" "$ART/rollback/vendor_boot_stock.img"
( cd "$ART/rollback" && sha256sum vendor_boot_stock.img > vendor_boot_stock.img.sha256 )
echo "463027ebd093ca504a4f1526d07d8be19e715c1a3a29b71c3b02904f02082c99  $ART/rollback/vendor_boot_stock.img" | sha256sum -c -

# Extract the stock vendor ramdisk (preserves the exact stock cpio metadata/order).
rm -rf "$BASE"
mkdir -p "$BASE"
( cd "$BASE" && cpio -idm --no-absolute-filenames --no-preserve-owner < "$TEMPLATE/vendor_ramdisk.cpio" ) > "$WORK/vendor_ramdisk_extract.log" 2>&1

# Confirm the files that must remain untouched are the expected stock artifacts.
echo "2bb0b614f71e5e226cad35e4b73176ac4f055721f8fc462f39e76bfb49fc3c62  $BASE/lib/modules/node_cache.ko" | sha256sum -c -
echo "5aa2631dc44beaed4b63173b0768ff01b555aff8bc1ebc6196532dc0fa1e0ade  $BASE/lib/modules/modules.load" | sha256sum -c -
echo "7b1782101b87a51b2873744c026a3e462cc44fe3f5be3317246c2d4566c4519e  $BASE/lib/modules/modules.dep" | sha256sum -c -
echo "03d399668d28bc96b415aca3dd2f607d70902396c1fe93246d06bf31f439750d  $BASE/lib/modules/modules.load.recovery" | sha256sum -c -
echo "a8f395d981b944b89de855fc9e8b0d75a4ba9cda67cf3c9839a89ac8cc038276  $BASE/lib/modules/zram.ko" | sha256sum -c -
echo "ba1fa80bf73cceb0d0400e3125d517c1eda2c7bd9ec2b5ed0ef01adb7a50c77f  $BASE/lib/modules/zsmalloc.ko" | sha256sum -c -
( cd "$BASE" && find . -type f -print0 | sort -z | xargs -0 sha256sum ) > "$WORK/vendor_ramdisk_base.sha256"

# Replace exactly the two modules, keeping the stock file metadata (mode 0644, mtime 0).
cp -f "$NEW_ZRAM" "$BASE/lib/modules/zram.ko"
cp -f "$NEW_ZSMALLOC" "$BASE/lib/modules/zsmalloc.ko"
chmod 0644 "$BASE/lib/modules/zram.ko" "$BASE/lib/modules/zsmalloc.ko"
touch -d @0 "$BASE/lib/modules/zram.ko" "$BASE/lib/modules/zsmalloc.ko"
( cd "$BASE" && find . -type f -print0 | sort -z | xargs -0 sha256sum ) > "$WORK/vendor_ramdisk_r5.sha256"
diff -u "$WORK/vendor_ramdisk_base.sha256" "$WORK/vendor_ramdisk_r5.sha256" > "$WORK/vendor_ramdisk_manifest.diff" || true
echo "--- changed manifest entries ---"
cat "$WORK/vendor_ramdisk_manifest.diff"
echo "--- r5 module hashes ---"
sha256sum "$NEW_ZRAM" "$NEW_ZSMALLOC" "$BASE/lib/modules/zram.ko" "$BASE/lib/modules/zsmalloc.ko"
echo "--- preserved hashes after replacement ---"
sha256sum "$BASE/lib/modules/node_cache.ko" "$BASE/lib/modules/modules.load" "$BASE/lib/modules/modules.dep" "$BASE/lib/modules/modules.load.recovery"
echo "--- modes after replacement ---"
stat -c '%a %s %n' "$BASE/lib/modules/zram.ko" "$BASE/lib/modules/zsmalloc.ko" "$BASE/lib/modules/node_cache.ko"

# Rebuild the vendor ramdisk fragment byte-exactly except for the replaced module payloads.
( cd "$BASE" && "$MKBOOTFS" . > "$WORK/vendor_ramdisk_r5.cpio" )
"$LZ4" -l -12 -f "$WORK/vendor_ramdisk_r5.cpio" "$WORK/vendor_ramdisk00_r5.lz4" > "$WORK/vendor_ramdisk_lz4.log" 2>&1
echo "vendor_ramdisk_r5 cpio=$(stat -c %s "$WORK/vendor_ramdisk_r5.cpio") lz4=$(stat -c %s "$WORK/vendor_ramdisk00_r5.lz4")"

# Rebuild vendor_boot with the exact stock mkbootimg arguments, only the ramdisk fragment changed.
cd "$PROJ"
ARGS=$(sed "s#--vendor_ramdisk_fragment .*#--vendor_ramdisk_fragment $WORK/vendor_ramdisk00_r5.lz4#" "$TEMPLATE/mkbootimg_args.txt")
eval mkbootimg $ARGS --vendor_boot "$WORK/vendor_boot_unsigned.img" > "$WORK/vendor_boot_mkbootimg.log" 2>&1
echo "mkbootimg rc=$? size=$(stat -c %s "$WORK/vendor_boot_unsigned.img")"
cp -f "$WORK/vendor_boot_unsigned.img" "$WORK/vendor_boot_signed.img"
"$AVB" add_hash_footer   --image "$WORK/vendor_boot_signed.img"   --partition_size 100663296   --partition_name vendor_boot   --algorithm NONE   --hash_algorithm sha256   --salt 376060f3a250fdd9b0e4b4f7047cfaec1d3e6f8b7e0d869abcf88e04fd8d4a99   --rollback_index 0   --flags 0   --prop 'com.android.build.vendor_boot.fingerprint:Redmi/annibale/annibale:15/AQ3A.250226.002/OS4.0.7.0.XPKCN:user/release-keys'   > "$WORK/vendor_boot_avb.log" 2>&1
echo "avb rc=$? size=$(stat -c %s "$WORK/vendor_boot_signed.img")"
cp -f "$WORK/vendor_boot_signed.img" "$ART/vendor_boot.img"
"$AVB" info_image --image "$ART/vendor_boot.img" > "$ART/vendor_boot_avb_info.txt" 2>&1
"$AVB" verify_image --image "$ART/vendor_boot.img" > "$ART/vendor_boot_verify.txt" 2>&1
echo "verify rc=$?"; cat "$ART/vendor_boot_verify.txt"
mkdir -p "$ART/rollback"
cp -f "$STOCK_INIT_BOOT" "$ART/init_boot.img"
( cd "$ART" && sha256sum init_boot.img > init_boot.sha256 )
echo "init_boot sha256:"; cat "$ART/init_boot.sha256"
echo "vendor_boot sha256:"; sha256sum "$ART/vendor_boot.img"
