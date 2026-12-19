#!/system/bin/sh
MODDIR="${0%/*}"
echo "=== Keybox WebDAV Sync ==="
/system/bin/sh "$MODDIR/sync.sh"
rc=$?
echo "=== Finished (exit $rc) ==="
exit $rc
