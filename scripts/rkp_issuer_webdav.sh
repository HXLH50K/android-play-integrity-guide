#!/system/bin/sh
# Run on an RKP-capable issuer device (e.g. Qualcomm SM8650 with Duck ToolBox Lite).
# Usage: sh /data/adb/rkp_issuer_webdav.sh [--force]

set -eu

CONF="/data/adb/keybox_sync.conf"
DUCKCTL="/data/adb/modules/duck-toolbox-lite/bin/duckctl.sh"
STATE_FILE="/data/adb/duck-toolbox-lite/.last_rkp_issue_ts"
FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

[ -f "$CONF" ] || { echo "Missing $CONF" >&2; exit 1; }
# shellcheck source=/dev/null
. "$CONF"

KEYBOX_TARGET="${KEYBOX_TARGET:-/data/adb/tricky_store/keybox.xml}"
RENEW_INTERVAL_DAYS="${RENEW_INTERVAL_DAYS:-11}"
INTERVAL_SECS=$((RENEW_INTERVAL_DAYS * 86400))
NOW=$(date +%s)

if [ "$FORCE" -ne 1 ] && [ -f "$STATE_FILE" ]; then
    LAST=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
    if [ $((NOW - LAST)) -lt "$INTERVAL_SECS" ]; then
        echo "Keybox still fresh ($(( (NOW - LAST) / 86400 ))d old < ${RENEW_INTERVAL_DAYS}d); skipping."
        exit 0
    fi
fi

TMP_XML="/data/local/tmp/.rkp_issued_$$.xml"
trap 'rm -f "$TMP_XML"' EXIT

# Provision fresh Device RKP keybox via Duck ToolBox Lite
sh "$DUCKCTL" rkp-device provision \
    --protocol auto \
    --acknowledge-limitations \
    --output "$TMP_XML" >/dev/null

# Validate basic XML integrity before touching local target or uploading
grep -q "<AndroidAttestation>" "$TMP_XML" && \
grep -q "</AndroidAttestation>" "$TMP_XML" && \
grep -q "BEGIN CERTIFICATE" "$TMP_XML" || {
    echo "Issued keybox failed basic validation" >&2
    exit 1
}

# Atomically install on issuer device
TARGET_DIR=$(dirname "$KEYBOX_TARGET")
STAGE="$TARGET_DIR/.keybox.xml.tmp.$$"
cp -f "$TMP_XML" "$STAGE"
chmod 644 "$STAGE"
mv -f "$STAGE" "$KEYBOX_TARGET"

# Upload to private WebDAV for other personal devices
/system/bin/curl -fsS --connect-timeout 10 -m 30 \
    -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
    -T "$KEYBOX_TARGET" \
    "$WEBDAV_URL"

echo "$NOW" > "$STATE_FILE"
echo "Issued, installed locally, and uploaded to WebDAV."
