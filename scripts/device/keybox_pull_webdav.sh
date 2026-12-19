#!/system/bin/sh
# Run on consumer devices (e.g. Mi 17 / SM8850) to pull latest private keybox from WebDAV.
# Deployed via PC tool: run.bat webdav --action deploy-consumer
# Safe by design: never overwrites local keybox on download or validation failure.

set -eu

CONF="/data/adb/keybox_sync.conf"
[ -f "$CONF" ] || { echo "Missing $CONF" >&2; exit 1; }
# shellcheck source=/dev/null
. "$CONF"

case "${WEBDAV_URL:-}" in
    ""|*dav.example.com*)
        echo "WEBDAV_URL is not configured in $CONF" >&2
        exit 1
        ;;
esac

KEYBOX_TARGET="${KEYBOX_TARGET:-/data/adb/tricky_store/keybox.xml}"
TARGET_DIR=$(dirname "$KEYBOX_TARGET")
TMP_XML="/data/local/tmp/.keybox_pull_$$.xml"
trap 'rm -f "$TMP_XML"' EXIT

/system/bin/curl -fsS --connect-timeout 10 -m 30 \
    -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
    -o "$TMP_XML" \
    "$WEBDAV_URL"

# Basic structure check
grep -q "<AndroidAttestation>" "$TMP_XML" && \
grep -q "</AndroidAttestation>" "$TMP_XML" && \
grep -q "BEGIN CERTIFICATE" "$TMP_XML" && \
grep -q "PRIVATE KEY" "$TMP_XML" || {
    echo "Downloaded file is not a valid keybox XML; keeping existing." >&2
    exit 1
}

# Skip replacement if unchanged
set -- $(sha256sum "$TMP_XML")
NEW_HASH="$1"
OLD_HASH=""
if [ -f "$KEYBOX_TARGET" ]; then
    set -- $(sha256sum "$KEYBOX_TARGET")
    OLD_HASH="$1"
fi

if [ "$NEW_HASH" = "$OLD_HASH" ]; then
    echo "Keybox unchanged ($NEW_HASH)."
    exit 0
fi

# Preserve mode/owner/SELinux label (matters especially for OhMyKeymint)
mkdir -p "$TARGET_DIR"
STAGE="$TARGET_DIR/.keybox.xml.tmp.$$"
cp -f "$TMP_XML" "$STAGE"
if [ -f "$KEYBOX_TARGET" ]; then
    chmod --reference="$KEYBOX_TARGET" "$STAGE" 2>/dev/null || chmod 644 "$STAGE"
    chown --reference="$KEYBOX_TARGET" "$STAGE" 2>/dev/null || true
    chcon --reference="$KEYBOX_TARGET" "$STAGE" 2>/dev/null || true
else
    chmod 644 "$STAGE"
fi
mv -f "$STAGE" "$KEYBOX_TARGET"
echo "Updated $KEYBOX_TARGET ($NEW_HASH). Backend will hot-reload automatically."
