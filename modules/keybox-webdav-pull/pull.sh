#!/system/bin/sh
# Poll WebDAV folder via PROPFIND (Depth: 1), pick the newest keybox-*.xml (or legacy keybox.xml)
# by server getlastmodified timestamp, and download only when changed.
# Atomically updates local keybox.xml only when valid XML and content changed.
# Usage: sh pull.sh [--force]

set -u

MODDIR="${0%/*}"
CONF="${KB_CONF:-/data/adb/keybox_webdav_pull.conf}"
STATE_FILE="${KB_STATE_FILE:-/data/adb/.keybox_webdav_pull.state}"
LEGACY_ETAG_FILE="${KB_LEGACY_ETAG_FILE:-/data/adb/.keybox_webdav_pull.etag}"
LOG_FILE="${KB_LOG_FILE:-/data/local/tmp/keybox_webdav_pull.log}"
LOCK_DIR="${KB_LOCK_DIR:-/dev/.keybox_webdav_pull.lock}"
PROP_FILE="${KB_PROP_FILE:-$MODDIR/module.prop}"
CONFLICT_DIR="${KB_CONFLICT_DIR:-/data/adb/modules/keybox_webdav_push}"
TMP_DIR="${KB_TMP_DIR:-/data/local/tmp}"

FORCE=0
[ "${1:-}" = "--force" ] && FORCE=1

now_short() { date '+%m-%d %H:%M' 2>/dev/null || echo "unknown"; }
now_full() { date '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo "now"; }

log_msg() {
    ts=$(now_full)
    echo "$1"
    printf '[%s] %s\n' "$ts" "$1" >> "$LOG_FILE" 2>/dev/null || true
}

trim_log() {
    [ -f "$LOG_FILE" ] || return 0
    lines=$(wc -l < "$LOG_FILE" 2>/dev/null || echo 0)
    if [ "${lines:-0}" -gt 200 ]; then
        tail -n 100 "$LOG_FILE" > "${LOG_FILE}.tmp" 2>/dev/null && mv -f "${LOG_FILE}.tmp" "$LOG_FILE" || true
    fi
}

update_desc() {
    [ -f "$PROP_FILE" ] || return 0
    msg="$1"
    tmp="${PROP_FILE}.tmp.$$"
    found=0
    while IFS= read -r line || [ -n "$line" ]; do
        case "$line" in
            description=*) printf 'description=%s\n' "$msg"; found=1 ;;
            *) printf '%s\n' "$line" ;;
        esac
    done < "$PROP_FILE" > "$tmp"
    [ "$found" -eq 1 ] || printf 'description=%s\n' "$msg" >> "$tmp"
    chmod 644 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$PROP_FILE"
}

acquire_lock() {
    if mkdir "$LOCK_DIR" 2>/dev/null; then
        echo "$$" > "$LOCK_DIR/pid"
        return 0
    fi
    oldpid=$(cat "$LOCK_DIR/pid" 2>/dev/null || true)
    if [ -z "$oldpid" ] || ! kill -0 "$oldpid" 2>/dev/null; then
        rm -rf "$LOCK_DIR"
        if mkdir "$LOCK_DIR" 2>/dev/null; then
            echo "$$" > "$LOCK_DIR/pid"
            return 0
        fi
    fi
    log_msg "Another pull is already running; skipping."
    return 1
}

TMP_XML="$TMP_DIR/.kb_pull_$$.xml"
HDR_TMP="$TMP_DIR/.kb_pull_$$.hdr"
ERR_TMP="$TMP_DIR/.kb_pull_$$.err"
PROP_TMP="$TMP_DIR/.kb_pull_$$.prop"
TOK_TMP="$TMP_DIR/.kb_pull_$$.tok"
cleanup() {
    rm -f "$TMP_XML" "$HDR_TMP" "$ERR_TMP" "$PROP_TMP" "$TOK_TMP"
    rm -rf "$LOCK_DIR"
    trim_log
}

acquire_lock || exit 0
trap cleanup EXIT

if [ -d "$CONFLICT_DIR" ] && [ ! -f "$CONFLICT_DIR/disable" ] && [ ! -f "$CONFLICT_DIR/remove" ]; then
    log_msg "Conflict: keybox_webdav_push is also active on this device; refusing to pull. Uninstall one."
    update_desc "[ERR $(now_short)] Conflict: keybox_webdav_push installed; uninstall one."
    exit 1
fi

find_curl() {
    for c in /system/bin/curl /data/adb/ksu/bin/curl /data/adb/ap/bin/curl /data/adb/magisk/curl; do
        [ -x "$c" ] && { echo "$c"; return 0; }
    done
    command -v curl 2>/dev/null || return 1
}

find_busybox() {
    for b in /data/adb/ksu/bin/busybox /data/adb/ap/bin/busybox /data/adb/magisk/busybox; do
        [ -x "$b" ] && { echo "$b"; return 0; }
    done
    command -v busybox 2>/dev/null || return 1
}

WEBDAV_BASE_URL=""
WEBDAV_DIR=""
WEBDAV_URL=""
WEBDAV_DIR_URL=""
FALLBACK_FILE_URL=""
WEBDAV_USER=""
WEBDAV_PASS=""
KEYBOX_PATH=""
AUTO_RELOAD_GMS="0"
NETWORK_MODE="direct"
PROXY_URL=""

build_webdav_urls() {
    if [ -n "$WEBDAV_BASE_URL" ]; then
        base="${WEBDAV_BASE_URL%/}"
        dir=$(printf '%s' "$WEBDAV_DIR" | sed 's|^/*||; s|/*$||')
        if [ -n "$dir" ]; then
            WEBDAV_DIR_URL="${base}/${dir}/"
        else
            WEBDAV_DIR_URL="${base}/"
        fi
        FALLBACK_FILE_URL="${WEBDAV_DIR_URL}keybox.xml"
    elif [ -n "$WEBDAV_URL" ]; then
        case "$WEBDAV_URL" in
            *.xml)
                WEBDAV_DIR_URL="${WEBDAV_URL%/*}/"
                FALLBACK_FILE_URL="$WEBDAV_URL"
                ;;
            *)
                WEBDAV_DIR_URL="${WEBDAV_URL%/}/"
                FALLBACK_FILE_URL="${WEBDAV_DIR_URL}keybox.xml"
                ;;
        esac
    fi
}

load_config() {
    if [ ! -f "$CONF" ]; then
        log_msg "Not configured yet ($CONF missing). Open WebUI to configure."
        update_desc "[WARN $(now_short)] Not configured. Open WebUI to set WebDAV."
        return 1
    fi
    while IFS= read -r raw || [ -n "$raw" ]; do
        raw=$(printf '%s' "$raw" | tr -d '\r')
        case "$raw" in
            ''|'#'*) continue ;;
            *'='*)
                k=$(printf '%s' "${raw%%=*}" | tr -d ' \t')
                v=${raw#*=}
                case "$v" in
                    \"*\") v=${v#\"}; v=${v%\"} ;;
                    \'*\') v=${v#\'}; v=${v%\'} ;;
                esac
                case "$k" in
                    WEBDAV_BASE_URL) WEBDAV_BASE_URL="$v" ;;
                    WEBDAV_DIR) WEBDAV_DIR="$v" ;;
                    WEBDAV_URL) WEBDAV_URL="$v" ;;
                    WEBDAV_USER) WEBDAV_USER="$v" ;;
                    WEBDAV_PASS) WEBDAV_PASS="$v" ;;
                    KEYBOX_PATH) KEYBOX_PATH="$v" ;;
                    AUTO_RELOAD_GMS) AUTO_RELOAD_GMS="$v" ;;
                    NETWORK_MODE) NETWORK_MODE="$v" ;;
                    PROXY_URL) PROXY_URL="$v" ;;
                esac
                ;;
        esac
    done < "$CONF"

    build_webdav_urls

    if [ -z "$WEBDAV_DIR_URL" ] || [ -z "$WEBDAV_USER" ] || [ -z "$WEBDAV_PASS" ]; then
        log_msg "Incomplete WebDAV config in $CONF."
        update_desc "[WARN $(now_short)] Incomplete WebDAV config. Open WebUI."
        return 1
    fi
    return 0
}

LAST_SOURCE_URL=""
LAST_SOURCE_FILE=""
LAST_SOURCE_ID=""
LAST_SOURCE_MTIME=""
LAST_SOURCE_TS=""
LAST_SOURCE_ETAG=""
LAST_LOCAL_SHA256=""
LAST_UPDATED_AT=""

load_state() {
    [ -f "$STATE_FILE" ] || return 0
    while IFS= read -r raw || [ -n "$raw" ]; do
        raw=$(printf '%s' "$raw" | tr -d '\r')
        case "$raw" in
            ''|'#'*) continue ;;
            *'='*)
                k=${raw%%=*}
                v=${raw#*=}
                case "$k" in
                    SOURCE_URL) LAST_SOURCE_URL="$v" ;;
                    SOURCE_FILE) LAST_SOURCE_FILE="$v" ;;
                    SOURCE_ID) LAST_SOURCE_ID="$v" ;;
                    SOURCE_MTIME) LAST_SOURCE_MTIME="$v" ;;
                    SOURCE_TS) LAST_SOURCE_TS="$v" ;;
                    SOURCE_ETAG) LAST_SOURCE_ETAG="$v" ;;
                    LOCAL_SHA256) LAST_LOCAL_SHA256="$v" ;;
                    UPDATED_AT) LAST_UPDATED_AT="$v" ;;
                esac
                ;;
        esac
    done < "$STATE_FILE"
}

save_state() {
    tmp="${STATE_FILE}.tmp.$$"
    {
        printf 'SOURCE_URL=%s\n' "$1"
        printf 'SOURCE_FILE=%s\n' "$2"
        printf 'SOURCE_ID=%s\n' "$3"
        printf 'SOURCE_MTIME=%s\n' "$4"
        printf 'SOURCE_TS=%s\n' "$5"
        printf 'SOURCE_ETAG=%s\n' "$6"
        printf 'LOCAL_SHA256=%s\n' "$7"
        printf 'REMOTE_COUNT=%s\n' "$8"
        printf 'UPDATED_AT=%s\n' "$9"
    } > "$tmp"
    chmod 600 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$STATE_FILE"
}

detect_keybox_path() {
    if [ -n "$KEYBOX_PATH" ]; then
        echo "$KEYBOX_PATH"
        return 0
    fi
    if [ -d /data/adb/modules/tricky_store ] && [ ! -f /data/adb/modules/tricky_store/disable ]; then
        echo "/data/adb/tricky_store/keybox.xml"
    elif [ -d /data/misc/keystore/omk ]; then
        echo "/data/misc/keystore/omk/keybox.xml"
    else
        echo "/data/adb/tricky_store/keybox.xml"
    fi
}

validate_xml() {
    [ -s "$1" ] && \
    grep -q "<AndroidAttestation>" "$1" && \
    grep -q "</AndroidAttestation>" "$1" && \
    grep -q "BEGIN CERTIFICATE" "$1" && \
    grep -q "PRIVATE KEY" "$1"
}

is_keybox_filename() {
    case "$1" in
        keybox.xml) return 0 ;;
        keybox-*.xml)
            id_part=${1#keybox-}
            id_part=${id_part%.xml}
            [ -n "$id_part" ] || return 1
            case "$id_part" in
                *[!A-Za-z0-9_-]*) return 1 ;;
                *) return 0 ;;
            esac
            ;;
        *) return 1 ;;
    esac
}

extract_device_id() {
    case "$1" in
        keybox-*.xml)
            id_part=${1#keybox-}
            printf '%s' "${id_part%.xml}"
            ;;
        keybox.xml)
            printf 'legacy'
            ;;
        *)
            printf '%s' "$1"
            ;;
    esac
}

month_to_num() {
    case "$1" in
        Jan|JAN|jan) echo "01" ;;
        Feb|FEB|feb) echo "02" ;;
        Mar|MAR|mar) echo "03" ;;
        Apr|APR|apr) echo "04" ;;
        May|MAY|may) echo "05" ;;
        Jun|JUN|jun) echo "06" ;;
        Jul|JUL|jul) echo "07" ;;
        Aug|AUG|aug) echo "08" ;;
        Sep|SEP|sep) echo "09" ;;
        Oct|OCT|oct) echo "10" ;;
        Nov|NOV|nov) echo "11" ;;
        Dec|DEC|dec) echo "12" ;;
        *) echo "" ;;
    esac
}

# Convert RFC 1123 / RFC 850 / asctime / ISO 8601 date strings to 14-digit YYYYMMDDHHMMSS.
parse_http_date() {
    set -f
    raw=$(printf '%s' "$1" | sed 's/^[ 	]*//; s/[ 	]*$//')
    [ -z "$raw" ] && { echo "00000000000000"; return 0; }

    case "$raw" in
        [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*|\
        [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' '[0-9][0-9]:[0-9][0-9]:[0-9][0-9]*)
            digits=$(printf '%s' "$raw" | sed 's/^\([0-9][0-9][0-9][0-9]\)-\([0-9][0-9]\)-\([0-9][0-9]\)[T ]\([0-9][0-9]\):\([0-9][0-9]\):\([0-9][0-9]\).*/\1\2\3\4\5\6/')
            case "$digits" in
                [0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9])
                    echo "$digits"
                    return 0
                    ;;
            esac
            ;;
    esac

    rest="$raw"
    case "$rest" in
        *,*) rest=${rest#*,} ;;
    esac
    set -- $(printf '%s' "$rest" | tr '-' ' ')
    day="${1:-}"
    mon="${2:-}"
    year="${3:-}"
    hms="${4:-}"

    case "$day" in
        [A-Za-z][A-Za-z][A-Za-z])
            mon="$1"; day="$2"; hms="$3"; year="$4"
            ;;
    esac

    mnum=$(month_to_num "$mon")
    [ -z "$mnum" ] && { echo "00000000000000"; return 0; }

    case "$day" in
        [0-9]) day="0$day" ;;
        [0-9][0-9]) ;;
        *) echo "00000000000000"; return 0 ;;
    esac

    case "$year" in
        [0-9][0-9]) year="20$year" ;;
        [0-9][0-9][0-9][0-9]) ;;
        *) echo "00000000000000"; return 0 ;;
    esac

    old_ifs="$IFS"
    IFS=":"
    set -- $hms
    IFS="$old_ifs"
    hh="${1:-}"
    mm="${2:-}"
    ss="${3:-}"
    case "$hh" in [0-9]) hh="0$hh" ;; [0-9][0-9]) ;; *) echo "00000000000000"; return 0 ;; esac
    case "$mm" in [0-9]) mm="0$mm" ;; [0-9][0-9]) ;; *) echo "00000000000000"; return 0 ;; esac
    case "$ss" in [0-9]) ss="0$ss" ;; [0-9][0-9]) ;; *) echo "00000000000000"; return 0 ;; esac

    echo "${year}${mnum}${day}${hh}${mm}${ss}"
}

# Compare two 14-digit YYYYMMDDHHMMSS strings safely on both 32-bit and 64-bit POSIX shells.
is_newer_ts() {
    a_d=${1%??????}
    a_t=${1#????????}
    b_d=${2%??????}
    b_t=${2#????????}
    [ "1$a_d" -gt "1$b_d" ] && return 0
    [ "1$a_d" -eq "1$b_d" ] && [ "1$a_t" -gt "1$b_t" ] && return 0
    return 1
}

BEST_NAME=""
BEST_TS="00000000000000"
BEST_MTIME=""
BEST_ETAG=""
CAND_COUNT=0

select_latest_from_propfind() {
    BEST_NAME=""
    BEST_TS="00000000000000"
    BEST_MTIME=""
    BEST_ETAG=""
    CAND_COUNT=0

    NL='
'
    tr '\r\n\t' '   ' < "$PROP_TMP" \
        | sed "s/</\\${NL}</g; s/>/>\\${NL}/g" \
        | sed 's/^ *//; s/ *$//; /^$/d' > "$TOK_TMP"

    in_resp=0
    field=""
    r_href=""
    r_mtime=""
    r_etag=""
    r_is_col=0
    p_mtime=""
    p_etag=""
    p_status=""
    p_is_col=0

    while IFS= read -r tok || [ -n "$tok" ]; do
        case "$tok" in
            '<'*)
                raw_tag=${tok#<}
                raw_tag=${raw_tag%>}
                is_selfclose=0
                case "$raw_tag" in
                    */) is_selfclose=1; raw_tag=${raw_tag%/} ;;
                esac
                # Strip XML attributes before namespace ':' so xmlns:foo="http://..." cannot pollute tag name
                tag=${raw_tag%%' '*}
                is_close=0
                case "$tag" in
                    /*) is_close=1; tag=${tag#/} ;;
                esac
                tag=${tag##*:}
                field=""

                case "$tag" in
                    [Rr][Ee][Ss][Pp][Oo][Nn][Ss][Ee])
                        if [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ]; then
                            in_resp=1
                            r_href=""
                            r_mtime=""
                            r_etag=""
                            r_is_col=0
                            p_mtime=""
                            p_etag=""
                            p_status=""
                            p_is_col=0
                        elif [ "$is_close" -eq 1 ] && [ "$in_resp" -eq 1 ]; then
                            # Flush unclosed propstat fallback if any
                            case "$p_status" in
                                ''|*' 200'*|*'200 OK'*)
                                    [ -z "$r_mtime" ] && [ -n "$p_mtime" ] && r_mtime="$p_mtime"
                                    [ -z "$r_etag" ] && [ -n "$p_etag" ] && r_etag="$p_etag"
                                    [ "$p_is_col" -eq 1 ] && r_is_col=1
                                    ;;
                            esac
                            if [ "$r_is_col" -eq 0 ] && [ -n "$r_href" ]; then
                                href_clean=${r_href%%\?*}
                                case "$href_clean" in
                                    */) ;;
                                    *)
                                        fname=${href_clean##*/}
                                        if is_keybox_filename "$fname"; then
                                            CAND_COUNT=$((CAND_COUNT + 1))
                                            ts=$(parse_http_date "$r_mtime")
                                            take=0
                                            if [ -z "$BEST_NAME" ]; then
                                                take=1
                                            elif is_newer_ts "$ts" "$BEST_TS"; then
                                                take=1
                                            elif [ "$ts" = "$BEST_TS" ]; then
                                                if [ "$BEST_NAME" = "keybox.xml" ] && [ "$fname" != "keybox.xml" ]; then
                                                    take=1
                                                elif [ "$BEST_NAME" != "keybox.xml" ] && [ "$fname" = "keybox.xml" ]; then
                                                    take=0
                                                elif [ "$(printf '%s\n%s\n' "$fname" "$BEST_NAME" | LC_ALL=C sort | tail -n 1)" = "$fname" ]; then
                                                    take=1
                                                fi
                                            fi
                                            if [ "$take" -eq 1 ]; then
                                                BEST_NAME="$fname"
                                                BEST_TS="$ts"
                                                BEST_MTIME="$r_mtime"
                                                BEST_ETAG="$r_etag"
                                            fi
                                        fi
                                        ;;
                                esac
                            fi
                            in_resp=0
                        fi
                        ;;
                    [Pp][Rr][Oo][Pp][Ss][Tt][Aa][Tt])
                        if [ "$in_resp" -eq 1 ]; then
                            if [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ]; then
                                p_mtime=""
                                p_etag=""
                                p_status=""
                                p_is_col=0
                            elif [ "$is_close" -eq 1 ]; then
                                case "$p_status" in
                                    ''|*' 200'*|*'200 OK'*)
                                        [ -n "$p_mtime" ] && r_mtime="$p_mtime"
                                        [ -n "$p_etag" ] && r_etag="$p_etag"
                                        [ "$p_is_col" -eq 1 ] && r_is_col=1
                                        ;;
                                esac
                                p_mtime=""
                                p_etag=""
                                p_status=""
                                p_is_col=0
                            fi
                        fi
                        ;;
                    [Hh][Rr][Ee][Ff])
                        [ "$in_resp" -eq 1 ] && [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ] && field="href"
                        ;;
                    [Gg][Ee][Tt][Ll][Aa][Ss][Tt][Mm][Oo][Dd][Ii][Ff][Ii][Ee][Dd])
                        [ "$in_resp" -eq 1 ] && [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ] && field="mtime"
                        ;;
                    [Gg][Ee][Tt][Ee][Tt][Aa][Gg])
                        [ "$in_resp" -eq 1 ] && [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ] && field="etag"
                        ;;
                    [Ss][Tt][Aa][Tt][Uu][Ss])
                        [ "$in_resp" -eq 1 ] && [ "$is_close" -eq 0 ] && [ "$is_selfclose" -eq 0 ] && field="status"
                        ;;
                    [Cc][Oo][Ll][Ll][Ee][Cc][Tt][Ii][Oo][Nn])
                        [ "$in_resp" -eq 1 ] && [ "$is_close" -eq 0 ] && p_is_col=1
                        ;;
                esac
                ;;
            *)
                if [ "$in_resp" -eq 1 ]; then
                    case "$field" in
                        href) r_href="${r_href}${tok}" ;;
                        mtime) p_mtime="${p_mtime}${tok}" ;;
                        etag) p_etag="${p_etag}${tok}" ;;
                        status) p_status="${p_status}${tok}" ;;
                    esac
                fi
                ;;
        esac
    done < "$TOK_TMP"

    if [ -n "$BEST_ETAG" ]; then
        BEST_ETAG=$(printf '%s' "$BEST_ETAG" | sed 's/&quot;/"/g; s/&#34;/"/g; s/&amp;/\&/g')
    fi
}

atomic_install() {
    src="$1"
    dst="$2"
    dst_dir=$(dirname "$dst")
    mkdir -p "$dst_dir"
    stage="$dst_dir/.keybox.xml.tmp.$$"
    cp -f "$src" "$stage"
    if [ -f "$dst" ]; then
        chmod --reference="$dst" "$stage" 2>/dev/null || chmod 644 "$stage"
        chown --reference="$dst" "$stage" 2>/dev/null || true
        chcon --reference="$dst" "$stage" 2>/dev/null || true
    else
        chmod 644 "$stage"
    fi
    mv -f "$stage" "$dst"
}

reload_gms_cache() {
    [ -d /data/adb/tricky_store/persistent_keys ] && rm -rf /data/adb/tricky_store/persistent_keys/*
    killall TEESimulator 2>/dev/null || true
    am force-stop com.android.vending 2>/dev/null || true
    for p in $(pidof com.google.android.gms.unstable com.google.android.gms 2>/dev/null); do
        kill -9 "$p" 2>/dev/null || true
    done
    rm -rf /data/user/0/com.google.android.gms/app_dg_cache/* /data/user/0/com.google.android.gms/databases/dg.db*
}

load_config || exit 1
load_state
TARGET=$(detect_keybox_path)

CURL=$(find_curl) || {
    log_msg "curl binary not found on device."
    update_desc "[ERR $(now_short)] curl binary not found."
    exit 1
}

BUSYBOX=$(find_busybox || true)
run_curl() {
    if [ "$NETWORK_MODE" = "proxy" ] && [ -n "$PROXY_URL" ]; then
        "$CURL" -x "$PROXY_URL" "$@"
    elif [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
        "$BUSYBOX" setuidgid 2000:3003 "$CURL" "$@"
    else
        "$CURL" "$@"
    fi
}

prep_curl_files() {
    for f in "$@"; do
        : > "$f"
        if [ "$NETWORK_MODE" = "direct" ] && [ -n "$BUSYBOX" ]; then
            chown 2000:2000 "$f"
            chmod 600 "$f"
        fi
    done
}

# Step 1: PROPFIND directory to find newest keybox-*.xml (or legacy keybox.xml)
PROPFIND_BODY='<?xml version="1.0" encoding="utf-8"?><d:propfind xmlns:d="DAV:"><d:prop><d:getlastmodified/><d:getetag/><d:resourcetype/></d:prop></d:propfind>'
prep_curl_files "$PROP_TMP" "$ERR_TMP"

PROP_CODE=$(run_curl -sS --connect-timeout 10 -m 30 \
    -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
    -X PROPFIND \
    -H "Depth: 1" \
    -H "Content-Type: application/xml; charset=utf-8" \
    --data "$PROPFIND_BODY" \
    -o "$PROP_TMP" -w '%{http_code}' \
    "$WEBDAV_DIR_URL" 2>"$ERR_TMP")
PROP_RC=$?

if [ "$PROP_RC" -ne 0 ]; then
    ERR_MSG=$(tail -n 2 "$ERR_TMP" 2>/dev/null | tr '\n' ' ')
    log_msg "WebDAV PROPFIND network error ($NETWORK_MODE): $ERR_MSG"
    update_desc "[ERR $(now_short)] PROPFIND network error (will retry)."
    exit 1
fi

USE_FALLBACK=0
PICK_NAME=""
PICK_URL=""
PICK_ID=""
PICK_TS="00000000000000"
PICK_MTIME=""
PICK_ETAG=""

case "$PROP_CODE" in
    207)
        select_latest_from_propfind
        ;;
    200)
        if grep -qi 'response>' "$PROP_TMP" 2>/dev/null; then
            select_latest_from_propfind
        else
            USE_FALLBACK=1
        fi
        ;;
    405|501)
        USE_FALLBACK=1
        ;;
    404)
        log_msg "WebDAV folder not found ($WEBDAV_DIR_URL, HTTP 404). Push device may not have uploaded yet."
        update_desc "[WARN $(now_short)] Remote folder 404 (not uploaded yet?)."
        exit 1
        ;;
    *)
        DETAIL=$(tr '\r\n' '  ' < "$PROP_TMP" 2>/dev/null | cut -c1-160)
        log_msg "WebDAV PROPFIND failed ($NETWORK_MODE): HTTP $PROP_CODE $DETAIL"
        update_desc "[ERR $(now_short)] PROPFIND HTTP $PROP_CODE (see WebUI log)."
        exit 1
        ;;
esac

if [ "$USE_FALLBACK" -eq 1 ]; then
    log_msg "WebDAV PROPFIND unsupported (HTTP $PROP_CODE); falling back to legacy GET ${FALLBACK_FILE_URL##*/}."
    PICK_NAME="${FALLBACK_FILE_URL##*/}"
    PICK_URL="$FALLBACK_FILE_URL"
    PICK_ID=$(extract_device_id "$PICK_NAME")
    CAND_COUNT=1
    if [ -z "$LAST_SOURCE_ETAG" ] && [ -f "$LEGACY_ETAG_FILE" ]; then
        LAST_SOURCE_ETAG=$(cat "$LEGACY_ETAG_FILE" 2>/dev/null | tr -d '\r\n' || true)
        [ -z "$LAST_SOURCE_URL" ] && LAST_SOURCE_URL="$PICK_URL"
    fi
else
    if [ "$CAND_COUNT" -eq 0 ] || [ -z "$BEST_NAME" ]; then
        log_msg "No keybox-*.xml or keybox.xml found in $WEBDAV_DIR_URL."
        update_desc "[WARN $(now_short)] No keybox file in remote folder."
        exit 1
    fi
    PICK_NAME="$BEST_NAME"
    PICK_URL="${WEBDAV_DIR_URL}${BEST_NAME}"
    PICK_ID=$(extract_device_id "$PICK_NAME")
    PICK_TS="$BEST_TS"
    PICK_MTIME="$BEST_MTIME"
    PICK_ETAG="$BEST_ETAG"

    # Step 2: Skip GET completely when latest remote file matches cached state
    if [ "$FORCE" -ne 1 ] && [ -f "$TARGET" ] && [ "$PICK_URL" = "$LAST_SOURCE_URL" ]; then
        CACHE_HIT=0
        if [ -n "$PICK_ETAG" ] && [ "$PICK_ETAG" = "$LAST_SOURCE_ETAG" ]; then
            if [ "$PICK_TS" = "$LAST_SOURCE_TS" ] || [ "$PICK_TS" = "00000000000000" ]; then
                CACHE_HIT=1
            fi
        elif [ -z "$PICK_ETAG" ] && [ "$PICK_TS" != "00000000000000" ] && [ "$PICK_TS" = "$LAST_SOURCE_TS" ]; then
            CACHE_HIT=1
        fi
        if [ "$CACHE_HIT" -eq 1 ]; then
            save_state "$PICK_URL" "$PICK_NAME" "$PICK_ID" "$PICK_MTIME" "$PICK_TS" \
                "$PICK_ETAG" "$LAST_LOCAL_SHA256" "$CAND_COUNT" "${LAST_UPDATED_AT:-$(now_full)}"
            log_msg "Cloud latest unchanged via $NETWORK_MODE: $PICK_NAME (${CAND_COUNT} file(s), 0 bytes downloaded)."
            update_desc "[OK $(now_short)] unchanged ($PICK_NAME)."
            exit 0
        fi
    fi
fi

# Step 3: Download the selected latest keybox file
prep_curl_files "$TMP_XML" "$HDR_TMP" "$ERR_TMP"

SEND_ETAG=""
if [ "$FORCE" -ne 1 ] && [ -f "$TARGET" ] && [ "$PICK_URL" = "$LAST_SOURCE_URL" ] && [ -n "$LAST_SOURCE_ETAG" ]; then
    SEND_ETAG="$LAST_SOURCE_ETAG"
fi

if [ -n "$SEND_ETAG" ]; then
    HTTP_CODE=$(run_curl -sS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -H "If-None-Match: $SEND_ETAG" \
        -D "$HDR_TMP" -o "$TMP_XML" -w '%{http_code}' \
        "$PICK_URL" 2>"$ERR_TMP")
else
    HTTP_CODE=$(run_curl -sS --connect-timeout 10 -m 30 \
        -u "${WEBDAV_USER}:${WEBDAV_PASS}" \
        -D "$HDR_TMP" -o "$TMP_XML" -w '%{http_code}' \
        "$PICK_URL" 2>"$ERR_TMP")
fi
CURL_RC=$?

if [ "$CURL_RC" -ne 0 ]; then
    ERR_MSG=$(tail -n 2 "$ERR_TMP" 2>/dev/null | tr '\n' ' ')
    log_msg "WebDAV GET network error ($NETWORK_MODE, $PICK_NAME): $ERR_MSG"
    update_desc "[ERR $(now_short)] GET network error (will retry)."
    exit 1
fi

if [ "$HTTP_CODE" = "304" ]; then
    log_msg "Cloud keybox unchanged via $NETWORK_MODE ($PICK_NAME, HTTP 304, 0 bytes downloaded)."
    update_desc "[OK $(now_short)] 304 unchanged ($PICK_NAME)."
    exit 0
fi

if [ "$HTTP_CODE" != "200" ]; then
    DETAIL=$(tr '\r\n' '  ' < "$TMP_XML" 2>/dev/null | cut -c1-160)
    log_msg "WebDAV GET failed ($NETWORK_MODE, $PICK_NAME): HTTP $HTTP_CODE $DETAIL"
    update_desc "[ERR $(now_short)] GET HTTP $HTTP_CODE (see WebUI log)."
    exit 1
fi

if ! validate_xml "$TMP_XML"; then
    log_msg "Downloaded $PICK_NAME failed keybox XML validation; keeping existing."
    update_desc "[ERR $(now_short)] Invalid XML ($PICK_NAME); kept existing."
    exit 1
fi

HDR_ETAG=$(grep -i '^etag:' "$HDR_TMP" 2>/dev/null | tail -n 1 | sed 's/^[^:]*:[ 	]*//' | tr -d '\r\n' || true)
NEW_ETAG="${HDR_ETAG:-$PICK_ETAG}"
if [ -z "$PICK_MTIME" ]; then
    PICK_MTIME=$(grep -i '^last-modified:' "$HDR_TMP" 2>/dev/null | tail -n 1 | sed 's/^[^:]*:[ 	]*//' | tr -d '\r\n' || true)
    [ -n "$PICK_MTIME" ] && PICK_TS=$(parse_http_date "$PICK_MTIME")
fi

set -- $(sha256sum "$TMP_XML")
NEW_HASH="$1"
SHORT_HASH=$(printf '%s' "$NEW_HASH" | cut -c1-8)
OLD_HASH=""
if [ -f "$TARGET" ]; then
    set -- $(sha256sum "$TARGET")
    OLD_HASH="$1"
fi

if [ "$FORCE" -ne 1 ] && [ "$NEW_HASH" = "$OLD_HASH" ]; then
    save_state "$PICK_URL" "$PICK_NAME" "$PICK_ID" "$PICK_MTIME" "$PICK_TS" \
        "$NEW_ETAG" "$NEW_HASH" "$CAND_COUNT" "${LAST_UPDATED_AT:-$(now_full)}"
    log_msg "Keybox hash unchanged ($SHORT_HASH, source: $PICK_NAME)."
    update_desc "[OK $(now_short)] unchanged ($PICK_NAME, $SHORT_HASH)."
    exit 0
fi

atomic_install "$TMP_XML" "$TARGET"
save_state "$PICK_URL" "$PICK_NAME" "$PICK_ID" "$PICK_MTIME" "$PICK_TS" \
    "$NEW_ETAG" "$NEW_HASH" "$CAND_COUNT" "$(now_full)"
[ "$AUTO_RELOAD_GMS" = "1" ] && reload_gms_cache
log_msg "Updated $TARGET from $PICK_NAME ($SHORT_HASH, ${CAND_COUNT} file(s)). Backend will hot-reload automatically."
update_desc "[OK $(now_short)] updated ($PICK_NAME, $SHORT_HASH)."
exit 0
