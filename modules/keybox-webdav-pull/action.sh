#!/system/bin/sh
MODDIR="${0%/*}"
echo "=== Keybox WebDAV Pull ==="
/system/bin/sh "$MODDIR/pull.sh"
rc=$?
echo "=== Finished (exit $rc) ==="
exit $rc
