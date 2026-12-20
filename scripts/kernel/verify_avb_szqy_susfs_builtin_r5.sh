#!/usr/bin/env bash
set -euo pipefail
WS=/mnt/k90kernel/k90kernel/kernel_part2_ws
ART=$WS/artifacts/szqy_1220_susfs_builtin_r5
WORK=$WS/artifacts/szqy_1220_susfs_builtin_r5_work
OFF=/mnt/k90kernel/k90kernel/rom/official_4.0.7.0/images
LF=/mnt/k90kernel/k90kernel/rom/out/lineflash_OS4.0.7.0.XPKCNXM_0.2.0/images
VERIFY=$WORK/verify
AVB=/mnt/k90kernel/k90kernel/rom/tools/bin/avbtool
mkdir -p "$WORK"
rm -rf "$VERIFY"
mkdir -p "$VERIFY"
ln -s "$ART/boot.img" "$VERIFY/boot.img"
ln -s "$ART/system_dlkm.img" "$VERIFY/system_dlkm.img"
ln -s "$ART/vbmeta.img" "$VERIFY/vbmeta.img"
ln -s "$ART/init_boot.img" "$VERIFY/init_boot.img"
ln -s "$ART/vendor_boot.img" "$VERIFY/vendor_boot.img"
for f in countrycode mi_product pvmfw recovery system vendor vendor_dlkm; do
  ln -s "$OFF/$f.img" "$VERIFY/$f.img"
done
for f in dtbo mi_ext odm product system_ext vbmeta_system; do
  ln -s "$LF/$f.img" "$VERIFY/$f.img"
done
cd "$VERIFY"
set +e
"$AVB" verify_image --image vbmeta.img --follow_chain_partitions > "$WORK/vbmeta_verify.txt" 2>&1
rc=$?
set -e
echo "vbmeta_verify_rc=$rc"
for p in boot recovery vbmeta_system product system system_ext countrycode dtbo init_boot pvmfw vendor_boot mi_ext mi_product odm system_dlkm vendor vendor_dlkm; do
  if [ "$p" = "vbmeta_system" ]; then
    pat='vbmeta: Successfully verified SHA256_RSA4096 vbmeta struct in vbmeta_system.img'
  else
    pat="^$p: Successfully verified"
  fi
  if grep -q "$pat" "$WORK/vbmeta_verify.txt"; then
    echo "$p: verified"
  else
    echo "$p: MISSING_OR_FAILED"
  fi
done
exit "$rc"
