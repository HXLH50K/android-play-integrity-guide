#!/system/bin/sh
MODDIR="${0%/*}"
echo "=== Keybox WebDAV Push ==="
/system/bin/sh "$MODDIR/push.sh"
rc=$?
echo "=== Finished (exit $rc) ==="
exit $rc
