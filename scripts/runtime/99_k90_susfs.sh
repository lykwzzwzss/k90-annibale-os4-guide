#!/system/bin/sh
# 开机 SUSFS v2.4.0 规则模板（放置于 /data/adb/service.d/99_k90_susfs.sh）
# 原则：不要隐藏 /data/data 或 /data/user/0（会引起 Scene 数据库闪退）
SUSFS=/data/adb/ksu/bin/ksu_susfs
[ -x "$SUSFS" ] || exit 0

"$SUSFS" hide_sus_mnts_for_non_su_procs 1
"$SUSFS" enable_avc_log_spoofing 1
"$SUSFS" set_sus_path_uid_filter "com.omarea.vtools"

for p in \
  /sdcard/Android/data/com.omarea.vtools \
  /data/media/0/Android/data/com.omarea.vtools
do
  "$SUSFS" add_sus_path_loop "$p"
done

"$SUSFS" set_priority_uid_filter "com.omarea.vtools,me.weishu.kernelsu,org.frknkrc44.hma_oss,io.github.a13e300.ksuwebui"
