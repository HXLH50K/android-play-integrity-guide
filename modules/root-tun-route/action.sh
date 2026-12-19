#!/system/bin/sh
MODDIR="${0%/*}"
echo "=== Root TUN Route ==="
/system/bin/sh "$MODDIR/route.sh" toggle
