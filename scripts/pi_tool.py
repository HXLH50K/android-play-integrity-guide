#!/usr/bin/env python3
"""PC-side one-click ADB manager for Android Play Integrity setup and keybox sync.

Standard library only (Python 3.8+). Works on Windows, macOS, and Linux.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
DEVICE_SCRIPTS_DIR = Path(__file__).resolve().parent / "device"
MODULE_SRC_DIR = REPO_ROOT / "module"
MODULE_ID = "keybox_webdav_sync"
MODULE_REMOTE_DIR = f"/data/adb/modules/{MODULE_ID}"

TRICKY_DIR = "/data/adb/tricky_store"
TRICKY_KEYBOX = "/data/adb/tricky_store/keybox.xml"
TRICKY_TARGET = "/data/adb/tricky_store/target.txt"
OMK_DIR = "/data/misc/keystore/omk"
OMK_KEYBOX = "/data/misc/keystore/omk/keybox.xml"
SERVICE_D_DIR = "/data/adb/service.d"
TUN_ROUTE_REMOTE = "/data/adb/service.d/root_tun_route.sh"
DUCKCTL_REMOTE = "/data/adb/modules/duck-toolbox-lite/bin/duckctl.sh"
PIF_DIR = "/data/adb/modules/playintegrityfix"

CORE_TARGETS = [
    "com.google.android.gms!",
    "com.google.android.gsf!",
    "com.android.vending!",
    "gr.nikolasspyr.integritycheck",
]

PLACEHOLDER_TOKENS = ("dav.example.com", "your_username", "your_app_password")


class ToolError(Exception):
    """Actionable user-facing error."""

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str


CommandRunner = Callable[[Sequence[str], int], RunResult]


def default_runner(cmd: Sequence[str], timeout: int = 30) -> RunResult:
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return RunResult(proc.returncode, proc.stdout, proc.stderr)
    except FileNotFoundError as exc:
        raise ToolError(f"找不到可执行文件: {cmd[0]} ({exc})") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"命令执行超时 ({timeout}s): {' '.join(cmd)}") from exc


def configure_console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def log_ok(msg: str) -> None:
    print(f"[OK]   {msg}")


def log_info(msg: str) -> None:
    print(f"[INFO] {msg}")


def log_warn(msg: str) -> None:
    print(f"[WARN] {msg}")


def log_err(msg: str) -> None:
    print(f"[ERR]  {msg}", file=sys.stderr)


def sh_single_quote(text: str) -> str:
    return "'" + text.replace("'", "'\"'\"'") + "'"


def normalize_lf_bytes(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


# ---------------------------------------------------------------------------
# ADB discovery and device selection
# ---------------------------------------------------------------------------


def find_adb(explicit_path: Optional[str] = None) -> str:
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    env_adb = os.environ.get("ADB")
    if env_adb:
        candidates.append(env_adb)

    for candidate in candidates:
        resolved = shutil.which(candidate) if not Path(candidate).is_file() else candidate
        if resolved and Path(resolved).is_file():
            return str(Path(resolved))
        if explicit_path and candidate == explicit_path:
            raise ToolError(f"指定的 adb 路径不存在或不可执行: {explicit_path}")

    in_path = shutil.which("adb")
    if in_path:
        return in_path

    exe = "adb.exe" if os.name == "nt" else "adb"
    fallback_paths: List[Path] = []
    for env_var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        root = os.environ.get(env_var)
        if root:
            fallback_paths.append(Path(root) / "platform-tools" / exe)

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            fallback_paths.append(Path(local_app) / "Android" / "Sdk" / "platform-tools" / exe)
        fallback_paths.append(Path("C:/Android/Sdk/platform-tools") / exe)
    else:
        home = Path.home()
        fallback_paths.append(home / "Library" / "Android" / "sdk" / "platform-tools" / exe)
        fallback_paths.append(home / "Android" / "Sdk" / "platform-tools" / exe)

    for path in fallback_paths:
        if path.is_file():
            log_info(f"PATH 未找到 adb，自动使用: {path}")
            return str(path)

    raise ToolError(
        "未检测到 adb。\n"
        "请先安装 Android SDK Platform-Tools 并将其加入系统 PATH，或通过 --adb <路径> 指定 adb。"
    )


@dataclass
class AdbDeviceEntry:
    serial: str
    state: str
    model: str = ""
    device: str = ""
    product: str = ""
    market_name: str = ""
    android_version: str = ""

    @property
    def display_name(self) -> str:
        name = self.market_name or self.model or self.product or "Unknown"
        details = []
        if self.device:
            details.append(self.device)
        if self.android_version:
            details.append(f"Android {self.android_version}")
        suffix = f" ({', '.join(details)})" if details else ""
        return f"{self.serial}  {name}{suffix}"


def parse_adb_devices(output: str) -> List[AdbDeviceEntry]:
    entries: List[AdbDeviceEntry] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial = parts[0]
        state = parts[1]
        # Handle "no permissions (...)" where state spans two words
        if state == "no" and len(parts) >= 3 and parts[2] == "permissions":
            state = "no_permissions"
            meta_parts = parts[3:]
        else:
            meta_parts = parts[2:]
        meta: Dict[str, str] = {}
        for token in meta_parts:
            if ":" in token:
                k, v = token.split(":", 1)
                meta[k] = v
        entries.append(
            AdbDeviceEntry(
                serial=serial,
                state=state,
                model=meta.get("model", ""),
                device=meta.get("device", ""),
                product=meta.get("product", ""),
            )
        )
    return entries


class AdbClient:
    def __init__(
        self,
        adb_path: str,
        runner: CommandRunner = default_runner,
        verbose: bool = False,
    ) -> None:
        self.adb_path = adb_path
        self.runner = runner
        self.verbose = verbose

    def run(self, args: Sequence[str], timeout: int = 30) -> RunResult:
        cmd = [self.adb_path, *args]
        if self.verbose:
            log_info(f"$ {' '.join(cmd)}")
        return self.runner(cmd, timeout)

    def list_devices(self) -> List[AdbDeviceEntry]:
        res = self.run(["devices", "-l"], timeout=15)
        if res.returncode != 0:
            err = (res.stderr or res.stdout).strip()
            raise ToolError(f"执行 adb devices 失败: {err}")
        return parse_adb_devices(res.stdout)

    def enrich_entry(self, entry: AdbDeviceEntry) -> AdbDeviceEntry:
        if entry.state != "device":
            return entry
        res = self.run(
            [
                "-s",
                entry.serial,
                "shell",
                "echo M=$(getprop ro.product.marketname); "
                "echo D=$(getprop ro.product.model); "
                "echo V=$(getprop ro.build.version.release)",
            ],
            timeout=8,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if line.startswith("M=") and line[2:].strip():
                    entry.market_name = line[2:].strip()
                elif line.startswith("D=") and line[2:].strip() and not entry.model:
                    entry.model = line[2:].strip()
                elif line.startswith("V=") and line[2:].strip():
                    entry.android_version = line[2:].strip()
        return entry


def is_interactive_stdin(non_interactive: bool) -> bool:
    return (not non_interactive) and sys.stdin.isatty()


def prompt_choice(
    prompt: str,
    count: int,
    input_fn: Callable[[str], str] = input,
) -> int:
    while True:
        try:
            raw = input_fn(prompt).strip()
        except EOFError as exc:
            raise ToolError("输入流结束，已取消操作。") from exc
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= count:
                return idx - 1
        print(f"请输入 1 到 {count} 之间的数字。")


def select_device(
    adb: AdbClient,
    serial: Optional[str] = None,
    non_interactive: bool = False,
    input_fn: Callable[[str], str] = input,
) -> AdbDeviceEntry:
    entries = adb.list_devices()
    if not entries:
        raise ToolError(
            "未检测到任何 ADB 设备。\n"
            "请检查: 1) 数据线是否支持数据传输  2) 手机是否开启 USB 调试。"
        )

    ready = [e for e in entries if e.state == "device"]
    non_ready = [e for e in entries if e.state != "device"]

    if serial:
        for e in ready:
            if e.serial == serial:
                return adb.enrich_entry(e)
        for e in non_ready:
            if e.serial == serial:
                raise ToolError(_format_non_ready_hint([e], f"指定设备 {serial} 当前不可用"))
        available = ", ".join(e.serial for e in ready) or "(无可用设备)"
        raise ToolError(f"未找到指定设备 {serial}。当前可用设备: {available}")

    if not ready:
        raise ToolError(_format_non_ready_hint(non_ready, "未找到可用的已授权 ADB 设备"))

    if non_ready:
        summary = ", ".join(f"{e.serial}({e.state})" for e in non_ready)
        log_warn(f"忽略未就绪设备: {summary}")

    if len(ready) == 1:
        return adb.enrich_entry(ready[0])

    enriched = [adb.enrich_entry(e) for e in ready]
    lines = ["检测到多台 ADB 设备:"]
    for i, e in enumerate(enriched, start=1):
        lines.append(f"  [{i}] {e.display_name}")

    if not is_interactive_stdin(non_interactive):
        lines.append("非交互模式下请使用 -s <serial> 指定目标设备。")
        raise ToolError("\n".join(lines), exit_code=2)

    print("\n".join(lines))
    idx = prompt_choice(f"请选择目标设备 [1-{len(enriched)}]: ", len(enriched), input_fn=input_fn)
    return enriched[idx]


def _format_non_ready_hint(non_ready: Sequence[AdbDeviceEntry], prefix: str) -> str:
    lines = [f"{prefix}:"]
    has_unauth = False
    has_offline = False
    for e in non_ready:
        lines.append(f"  - {e.serial}: {e.state}")
        if e.state == "unauthorized":
            has_unauth = True
        elif e.state == "offline":
            has_offline = True
    if has_unauth:
        lines.append("提示: 存在未授权设备，请解锁手机并点击「始终允许 USB 调试」。")
    if has_offline:
        lines.append("提示: 存在 offline 设备，请重新插拔数据线或执行 adb kill-server && adb start-server。")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Device wrapper with root check and atomic file ops
# ---------------------------------------------------------------------------


class Device:
    def __init__(self, adb: AdbClient, entry: AdbDeviceEntry) -> None:
        self.adb = adb
        self.entry = entry
        self.serial = entry.serial
        self.root_mode: Optional[str] = None  # "direct" | "su_c" | "su_0"

    def shell(self, cmd: str, timeout: int = 30) -> RunResult:
        return self.adb.run(["-s", self.serial, "shell", cmd], timeout=timeout)

    def ensure_root(self) -> str:
        if self.root_mode:
            return self.root_mode

        res_id = self.shell("id -u", timeout=10)
        if res_id.returncode == 0 and res_id.stdout.strip() == "0":
            self.root_mode = "direct"
            return self.root_mode

        res_su_c = self.shell("su -c id", timeout=10)
        if res_su_c.returncode == 0 and "uid=0" in res_su_c.stdout:
            self.root_mode = "su_c"
            return self.root_mode

        res_su_0 = self.shell("su 0 id", timeout=10)
        if res_su_0.returncode == 0 and "uid=0" in res_su_0.stdout:
            self.root_mode = "su_0"
            return self.root_mode

        combined = f"{res_su_c.stdout}\n{res_su_c.stderr}\n{res_su_0.stdout}\n{res_su_0.stderr}".lower()
        probe_su = self.shell(
            "command -v su || ls /system/bin/su /system/xbin/su /sbin/su "
            "/debug_ramdisk/su /data/adb/ksu/bin/su /data/adb/ap/bin/su 2>/dev/null",
            timeout=8,
        )
        su_exists = bool(probe_su.stdout.strip()) and "not found" not in combined

        if not su_exists and ("not found" in combined or "inaccessible" in combined or not probe_su.stdout.strip()):
            raise ToolError(
                f"设备 {self.serial} 未获取到 ADB Shell Root 权限（未检测到 su 或 su 不可访问）。\n"
                "请确认设备已刷入 KernelSU / ReSukiSU / APatch / Magisk，并在 Root 管理器中为 Shell (uid 2000) 授权。"
            )
        raise ToolError(
            f"设备 {self.serial} 的 ADB Shell (com.android.shell, uid 2000) 未获得 Root 授权。\n"
            "请在手机端 KernelSU / APatch / Magisk 管理器中为「Shell」开启超级用户权限后重试。"
        )

    def root_shell(self, cmd: str, timeout: int = 30) -> RunResult:
        mode = self.ensure_root()
        if mode == "direct":
            return self.shell(cmd, timeout=timeout)
        if mode == "su_c":
            return self.shell(f"su -c {sh_single_quote(cmd)}", timeout=timeout)
        return self.shell(f"su 0 sh -c {sh_single_quote(cmd)}", timeout=timeout)

    def run_root_script(self, script_text: str, timeout: int = 60) -> RunResult:
        self.ensure_root()
        token = uuid.uuid4().hex[:12]
        remote_tmp = f"/data/local/tmp/.pi_run_{token}.sh"
        local_tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", delete=False, suffix=".sh") as fh:
                fh.write(normalize_lf_bytes(script_text.encode("utf-8")))
                local_tmp = fh.name
            push_res = self.adb.run(["-s", self.serial, "push", local_tmp, remote_tmp], timeout=20)
            if push_res.returncode != 0:
                raise ToolError(f"推送临时脚本失败: {(push_res.stderr or push_res.stdout).strip()}")
            return self.root_shell(f"/system/bin/sh {remote_tmp}", timeout=timeout)
        finally:
            if local_tmp and os.path.exists(local_tmp):
                os.unlink(local_tmp)
            self.root_shell(f"rm -f {remote_tmp}", timeout=10)

    def push_root_file(
        self,
        data: bytes,
        remote_path: str,
        mode: str = "644",
        normalize_lf: bool = False,
        preserve_ref: bool = False,
    ) -> None:
        self.ensure_root()
        payload = normalize_lf_bytes(data) if normalize_lf else data
        token = uuid.uuid4().hex[:12]
        remote_tmp = f"/data/local/tmp/.pi_push_{token}"
        local_tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", delete=False) as fh:
                fh.write(payload)
                local_tmp = fh.name
            push_res = self.adb.run(["-s", self.serial, "push", local_tmp, remote_tmp], timeout=30)
            if push_res.returncode != 0:
                raise ToolError(f"adb push 失败: {(push_res.stderr or push_res.stdout).strip()}")

            q_target = sh_single_quote(remote_path)
            q_tmp = sh_single_quote(remote_tmp)
            preserve_block = (
                f'if [ -f {q_target} ]; then '
                f'chmod --reference={q_target} "$STAGE" 2>/dev/null || chmod {mode} "$STAGE"; '
                f'chown --reference={q_target} "$STAGE" 2>/dev/null || true; '
                f'chcon --reference={q_target} "$STAGE" 2>/dev/null || true; '
                f'else chmod {mode} "$STAGE"; fi'
                if preserve_ref
                else f'chmod {mode} "$STAGE"'
            )
            install_script = (
                "set -eu\n"
                f"TARGET={q_target}\n"
                f'TARGET_DIR=$(dirname "$TARGET")\n'
                f'mkdir -p "$TARGET_DIR"\n'
                f'STAGE="$TARGET_DIR/.pi_stage_{token}"\n'
                f'cp -f {q_tmp} "$STAGE"\n'
                f"{preserve_block}\n"
                f'mv -f "$STAGE" "$TARGET"\n'
            )
            res = self.run_root_script(install_script, timeout=30)
            if res.returncode != 0:
                raise ToolError(f"写入设备文件 {remote_path} 失败: {(res.stderr or res.stdout).strip()}")
        finally:
            if local_tmp and os.path.exists(local_tmp):
                os.unlink(local_tmp)
            self.root_shell(f"rm -f {remote_tmp}", timeout=10)

    def pull_root_file(self, remote_path: str) -> Optional[bytes]:
        self.ensure_root()
        token = uuid.uuid4().hex[:12]
        remote_tmp = f"/data/local/tmp/.pi_pull_{token}"
        local_tmp = None
        try:
            q_src = sh_single_quote(remote_path)
            prep = self.root_shell(
                f"if [ ! -f {q_src} ]; then exit 44; fi; "
                f"cp -f {q_src} {remote_tmp} && chown 2000:2000 {remote_tmp} && chmod 600 {remote_tmp}",
                timeout=15,
            )
            if prep.returncode == 44:
                return None
            if prep.returncode != 0:
                raise ToolError(f"读取设备文件 {remote_path} 失败: {(prep.stderr or prep.stdout).strip()}")

            with tempfile.NamedTemporaryFile(mode="wb", delete=False) as fh:
                local_tmp = fh.name
            pull_res = self.adb.run(["-s", self.serial, "pull", remote_tmp, local_tmp], timeout=30)
            if pull_res.returncode != 0:
                raise ToolError(f"adb pull 失败: {(pull_res.stderr or pull_res.stdout).strip()}")
            return Path(local_tmp).read_bytes()
        finally:
            if local_tmp and os.path.exists(local_tmp):
                os.unlink(local_tmp)
            self.root_shell(f"rm -f {remote_tmp}", timeout=10)


# ---------------------------------------------------------------------------
# Keybox XML validation and pure-Python X.509 validity parsing
# ---------------------------------------------------------------------------


@dataclass
class KeyboxInfo:
    sha256: str
    cert_count: int
    key_count: int
    earliest_not_after: Optional[datetime.datetime] = None

    @property
    def days_remaining(self) -> Optional[float]:
        if self.earliest_not_after is None:
            return None
        now = datetime.datetime.now(datetime.timezone.utc)
        return (self.earliest_not_after - now).total_seconds() / 86400.0


def _read_asn1_tlv(buf: bytes, offset: int) -> Tuple[int, bytes, int]:
    if offset >= len(buf):
        raise ValueError("Truncated ASN.1 tag")
    tag = buf[offset]
    offset += 1
    if offset >= len(buf):
        raise ValueError("Truncated ASN.1 length")
    first_len = buf[offset]
    offset += 1
    if first_len < 0x80:
        length = first_len
    else:
        num_octets = first_len & 0x7F
        if num_octets == 0 or offset + num_octets > len(buf):
            raise ValueError("Unsupported or truncated ASN.1 length")
        length = int.from_bytes(buf[offset : offset + num_octets], "big")
        offset += num_octets
    end = offset + length
    if end > len(buf):
        raise ValueError("Truncated ASN.1 value")
    return tag, buf[offset:end], end


def _parse_asn1_time(tag: int, value: bytes) -> datetime.datetime:
    text = value.decode("ascii")
    if tag == 0x17:  # UTCTime: YYMMDDHHMMSSZ
        yy = int(text[0:2])
        year = 2000 + yy if yy < 50 else 1900 + yy
        return datetime.datetime(
            year,
            int(text[2:4]),
            int(text[4:6]),
            int(text[6:8]),
            int(text[8:10]),
            int(text[10:12]),
            tzinfo=datetime.timezone.utc,
        )
    if tag == 0x18:  # GeneralizedTime: YYYYMMDDHHMMSSZ
        return datetime.datetime(
            int(text[0:4]),
            int(text[4:6]),
            int(text[6:8]),
            int(text[8:10]),
            int(text[10:12]),
            int(text[12:14]),
            tzinfo=datetime.timezone.utc,
        )
    raise ValueError(f"Unexpected ASN.1 time tag: {hex(tag)}")


def parse_x509_not_after(der: bytes) -> Optional[datetime.datetime]:
    try:
        tag, cert_val, _ = _read_asn1_tlv(der, 0)
        if tag != 0x30:
            return None
        tag, tbs_val, _ = _read_asn1_tlv(cert_val, 0)
        if tag != 0x30:
            return None
        pos = 0
        # Optional [0] EXPLICIT version
        if pos < len(tbs_val) and tbs_val[pos] == 0xA0:
            _, _, pos = _read_asn1_tlv(tbs_val, pos)
        # serialNumber, signature, issuer
        for _ in range(3):
            _, _, pos = _read_asn1_tlv(tbs_val, pos)
        # validity SEQUENCE { notBefore, notAfter }
        tag, validity_val, _ = _read_asn1_tlv(tbs_val, pos)
        if tag != 0x30:
            return None
        _, _, vpos = _read_asn1_tlv(validity_val, 0)
        na_tag, na_val, _ = _read_asn1_tlv(validity_val, vpos)
        return _parse_asn1_time(na_tag, na_val)
    except Exception:
        return None


PEM_CERT_RE = re.compile(
    r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----",
    re.DOTALL,
)
PEM_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(.*?)-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)


def validate_keybox_xml(data: bytes) -> KeyboxInfo:
    if not data or not data.strip():
        raise ToolError("Keybox 文件为空。")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError("Keybox 文件不是有效的 UTF-8 文本。") from exc

    if "<AndroidAttestation>" not in text or "</AndroidAttestation>" not in text:
        raise ToolError("Keybox 缺少 <AndroidAttestation> 标签，拒绝写入。")

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ToolError(f"Keybox XML 语法解析失败: {exc}") from exc

    if root.tag != "AndroidAttestation":
        raise ToolError(f"Keybox 根节点不是 AndroidAttestation（实际为 {root.tag}）。")

    certs = PEM_CERT_RE.findall(text)
    keys = PEM_KEY_RE.findall(text)
    if not certs:
        raise ToolError("Keybox 中未检测到 PEM 证书（BEGIN CERTIFICATE）。")
    if not keys:
        raise ToolError("Keybox 中未检测到 PEM 私钥（PRIVATE KEY）。")

    earliest: Optional[datetime.datetime] = None
    for b64_body in certs:
        cleaned = re.sub(r"\s+", "", b64_body)
        try:
            der = base64.b64decode(cleaned)
        except Exception:
            continue
        not_after = parse_x509_not_after(der)
        if not_after and (earliest is None or not_after < earliest):
            earliest = not_after

    digest = hashlib.sha256(data).hexdigest()
    return KeyboxInfo(
        sha256=digest,
        cert_count=len(certs),
        key_count=len(keys),
        earliest_not_after=earliest,
    )


def format_keybox_summary(info: KeyboxInfo) -> str:
    base = f"SHA256={info.sha256[:12]}..., 私钥={info.key_count}, 证书={info.cert_count}"
    if info.earliest_not_after is None:
        return base
    date_str = info.earliest_not_after.strftime("%Y-%m-%d %H:%M UTC")
    days = info.days_remaining or 0.0
    if days < 0:
        return f"{base}, 最早到期={date_str} (已过期 {-days:.1f} 天!)"
    return f"{base}, 最早到期={date_str} (剩余 {days:.1f} 天)"


# ---------------------------------------------------------------------------
# WebDAV config and HTTP helpers
# ---------------------------------------------------------------------------


@dataclass
class WebDavConfig:
    url: str
    user: str
    password: str
    role: str = "consumer"
    keybox_target: str = ""
    renew_interval_days: int = 11
    check_interval_hours: int = 6
    auto_reload_gms: bool = False
    source_path: Optional[Path] = None


def resolve_config_path(explicit: Optional[str]) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise ToolError(f"找不到配置文件: {path}")
        return path
    for candidate in (REPO_ROOT / "keybox_sync.conf", REPO_ROOT / "scripts" / "keybox_sync.conf"):
        if candidate.is_file():
            return candidate
    raise ToolError(
        "未找到 WebDAV 配置文件 keybox_sync.conf。\n"
        f"请先复制 {REPO_ROOT / 'scripts' / 'keybox_sync.conf.example'} 为 {REPO_ROOT / 'keybox_sync.conf'} 并填写真实配置（该文件已在 .gitignore 中忽略）。"
    )


def parse_shell_kv_config(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        val = raw_val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


def load_webdav_config(explicit: Optional[str] = None) -> WebDavConfig:
    path = resolve_config_path(explicit)
    kv = parse_shell_kv_config(path.read_text(encoding="utf-8"))
    url = kv.get("WEBDAV_URL", "").strip()
    user = kv.get("WEBDAV_USER", "").strip()
    password = kv.get("WEBDAV_PASS", "").strip()

    if not url or not user or not password:
        raise ToolError(f"配置文件 {path} 缺少 WEBDAV_URL / WEBDAV_USER / WEBDAV_PASS。")

    for token in PLACEHOLDER_TOKENS:
        if token in url or token == user or token == password:
            raise ToolError(f"配置文件 {path} 仍包含示例占位符（{token}），请修改为真实 WebDAV 配置。")

    if not url.startswith("https://"):
        log_warn("WEBDAV_URL 未使用 https://，强烈建议切换为 HTTPS 防止私有 keybox 明文传输。")

    days_raw = kv.get("RENEW_INTERVAL_DAYS", "11").strip()
    try:
        renew_days = max(1, int(days_raw)) if days_raw else 11
    except ValueError:
        renew_days = 11

    hours_raw = kv.get("CHECK_INTERVAL_HOURS", "6").strip()
    try:
        check_hours = max(1, int(hours_raw)) if hours_raw else 6
    except ValueError:
        check_hours = 6

    role = kv.get("ROLE", "consumer").strip().lower() or "consumer"
    if role not in ("consumer", "issuer"):
        role = "consumer"

    return WebDavConfig(
        url=url,
        user=user,
        password=password,
        role=role,
        keybox_target=kv.get("KEYBOX_TARGET", "").strip(),
        renew_interval_days=renew_days,
        check_interval_hours=check_hours,
        auto_reload_gms=kv.get("AUTO_RELOAD_GMS", "0").strip() == "1",
        source_path=path,
    )


def render_device_conf(cfg: WebDavConfig, role: Optional[str] = None) -> bytes:
    effective_role = role or cfg.role or "consumer"
    lines = [
        f"ROLE={effective_role}",
        f"WEBDAV_URL={cfg.url}",
        f"WEBDAV_USER={cfg.user}",
        f"WEBDAV_PASS={cfg.password}",
        f"KEYBOX_TARGET={cfg.keybox_target}",
        f"RENEW_INTERVAL_DAYS={cfg.renew_interval_days}",
        f"CHECK_INTERVAL_HOURS={cfg.check_interval_hours}",
        f"AUTO_RELOAD_GMS={'1' if cfg.auto_reload_gms else '0'}",
        "",
    ]
    return "\n".join(lines).encode("utf-8")


def build_module_zip(out_path: Path, embed_config: Optional[bytes] = None) -> Path:
    if not MODULE_SRC_DIR.is_dir():
        raise ToolError(f"找不到模块源码目录: {MODULE_SRC_DIR}")

    exec_names = {"update-binary", "customize.sh", "uninstall.sh", "sync.sh", "service.sh", "action.sh"}
    out_path = out_path.expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(MODULE_SRC_DIR.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(MODULE_SRC_DIR).as_posix()
            data = normalize_lf_bytes(file_path.read_bytes())
            info = zipfile.ZipInfo(rel)
            mode = 0o755 if file_path.name in exec_names else 0o644
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, data)
        if embed_config is not None:
            info = zipfile.ZipInfo("keybox_sync.conf")
            info.external_attr = (0o100000 | 0o600) << 16
            zf.writestr(info, normalize_lf_bytes(embed_config))

    return out_path


def _webdav_auth_header(cfg: WebDavConfig) -> str:
    token = base64.b64encode(f"{cfg.user}:{cfg.password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def webdav_download(cfg: WebDavConfig, timeout: int = 30) -> bytes:
    req = urllib.request.Request(
        cfg.url,
        method="GET",
        headers={
            "Authorization": _webdav_auth_header(cfg),
            "User-Agent": "android-play-integrity-tool/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise ToolError(f"WebDAV 下载失败 (HTTP {exc.code}): {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise ToolError(f"WebDAV 连接失败: {exc.reason}") from exc


def webdav_upload(cfg: WebDavConfig, data: bytes, timeout: int = 30) -> None:
    req = urllib.request.Request(
        cfg.url,
        data=data,
        method="PUT",
        headers={
            "Authorization": _webdav_auth_header(cfg),
            "Content-Type": "application/xml",
            "User-Agent": "android-play-integrity-tool/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status not in (200, 201, 204):
                raise ToolError(f"WebDAV 上传返回异常状态码: HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        raise ToolError(f"WebDAV 上传失败 (HTTP {exc.code}): {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise ToolError(f"WebDAV 连接失败: {exc.reason}") from exc


# ---------------------------------------------------------------------------
# Device inspection
# ---------------------------------------------------------------------------


@dataclass
class DeviceReport:
    serial: str
    model: str
    device_codename: str
    android_version: str
    kernel: str
    root_manager: str
    root_mode: str
    modules: Dict[str, str] = field(default_factory=dict)
    tee_backends: List[str] = field(default_factory=list)
    keybox_path: str = TRICKY_KEYBOX
    has_pif: bool = False
    pif_auto_patch: bool = False
    pif_security_patch: str = ""
    pif_model: str = ""
    has_duck: bool = False
    has_ta_enhanced: bool = False
    tun_script_installed: bool = False
    tun0_up: bool = False
    tun_rule_active: bool = False
    target_txt_exists: bool = False
    missing_core_targets: List[str] = field(default_factory=list)
    net_status: Optional[str] = None
    keybox_info: Optional[KeyboxInfo] = None
    keybox_error: Optional[str] = None


INSPECT_SCRIPT = r"""
echo "MODEL=$(/system/bin/getprop ro.product.marketname)"
echo "MODEL_FALLBACK=$(/system/bin/getprop ro.product.model)"
echo "CODENAME=$(/system/bin/getprop ro.product.device)"
echo "ANDROID=$(/system/bin/getprop ro.build.version.release)"
echo "KERNEL=$(uname -r)"

ROOT_MGR="Unknown"
[ -d /data/adb/ksu ] && ROOT_MGR="KernelSU"
[ -d /data/adb/ap ] && ROOT_MGR="APatch"
[ -d /data/adb/magisk ] && ROOT_MGR="Magisk"
echo "ROOT_MGR=$ROOT_MGR"

for d in /data/adb/modules/*; do
    [ -d "$d" ] || continue
    [ -f "$d/disable" ] && continue
    [ -f "$d/remove" ] && continue
    id=$(basename "$d")
    name="$id"
    if [ -f "$d/module.prop" ]; then
        n=$(sed -n 's/^name=//p' "$d/module.prop" | head -n 1)
        [ -n "$n" ] && name="$n"
    fi
    echo "MOD=${id}|${name}"
done

[ -d /data/adb/tricky_store ] && echo "DIR_TRICKY=1" || echo "DIR_TRICKY=0"
[ -d /data/misc/keystore/omk ] && echo "DIR_OMK=1" || echo "DIR_OMK=0"
[ -f /data/adb/tricky_store/pif_auto_security_patch ] && echo "PIF_AUTO_PATCH=1" || echo "PIF_AUTO_PATCH=0"
[ -f /data/adb/modules/duck-toolbox-lite/bin/duckctl.sh ] && echo "HAS_DUCK=1" || echo "HAS_DUCK=0"

if [ -f /data/adb/modules/playintegrityfix/pif.prop ]; then
    echo "PIF_PATCH=$(sed -n 's/^SECURITY_PATCH=//p' /data/adb/modules/playintegrityfix/pif.prop | head -n 1)"
    echo "PIF_MODEL=$(sed -n 's/^MODEL=//p' /data/adb/modules/playintegrityfix/pif.prop | head -n 1)"
fi

[ -x /data/adb/service.d/root_tun_route.sh ] && echo "TUN_SCRIPT=1" || echo "TUN_SCRIPT=0"
if /system/bin/ip link show dev tun0 2>/dev/null | grep -q "UP"; then
    echo "TUN0_UP=1"
else
    echo "TUN0_UP=0"
fi
if [ -n "$(/system/bin/ip rule show priority 13001 2>/dev/null)" ]; then
    echo "TUN_RULE=1"
else
    echo "TUN_RULE=0"
fi

if [ -f /data/adb/tricky_store/target.txt ]; then
    echo "TARGET_EXISTS=1"
    while IFS= read -r line; do
        echo "TARGET_LINE=$line"
    done < /data/adb/tricky_store/target.txt
else
    echo "TARGET_EXISTS=0"
fi
"""


def inspect_device(device: Device, check_net: bool = True) -> DeviceReport:
    root_mode = device.ensure_root()
    res = device.run_root_script(INSPECT_SCRIPT, timeout=30)
    if res.returncode != 0:
        raise ToolError(f"采集设备状态失败: {(res.stderr or res.stdout).strip()}")

    kv: Dict[str, str] = {}
    modules: Dict[str, str] = {}
    target_lines: List[str] = []

    for line in res.stdout.splitlines():
        if line.startswith("MOD="):
            payload = line[4:]
            if "|" in payload:
                mid, mname = payload.split("|", 1)
                modules[mid.strip()] = mname.strip()
        elif line.startswith("TARGET_LINE="):
            target_lines.append(line[12:].strip())
        elif "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    model = kv.get("MODEL") or kv.get("MODEL_FALLBACK") or device.entry.model or "Unknown"
    tee_backends: List[str] = []
    has_omk = False
    has_tricky = False
    has_ta = False

    for mid, mname in modules.items():
        low = f"{mid} {mname}".lower()
        if "ohmykeymint" in low or mid.lower() == "omk":
            has_omk = True
            tee_backends.append(f"{mname} ({mid})")
        elif mid == "tricky_store" or "teesimulator" in low or "trickystore" in low:
            has_tricky = True
            tee_backends.append(f"{mname} ({mid})")
        if "ta_enhanced" in low or "tricky_addon" in low or "tricky addon" in low:
            has_ta = True

    if has_omk and not has_tricky:
        keybox_path = OMK_KEYBOX
    elif has_tricky:
        keybox_path = TRICKY_KEYBOX
    elif kv.get("DIR_OMK") == "1" and kv.get("DIR_TRICKY") != "1":
        keybox_path = OMK_KEYBOX
    else:
        keybox_path = TRICKY_KEYBOX

    normalized_targets = {line.strip() for line in target_lines if line.strip() and not line.strip().startswith("#")}
    missing_targets = []
    for target in CORE_TARGETS:
        if target in normalized_targets:
            continue
        if not target.endswith("!") and f"{target}!" in normalized_targets:
            continue
        missing_targets.append(target)

    report = DeviceReport(
        serial=device.serial,
        model=model,
        device_codename=kv.get("CODENAME", ""),
        android_version=kv.get("ANDROID", ""),
        kernel=kv.get("KERNEL", ""),
        root_manager=kv.get("ROOT_MGR", "Unknown"),
        root_mode=root_mode,
        modules=modules,
        tee_backends=tee_backends,
        keybox_path=keybox_path,
        has_pif="playintegrityfix" in modules,
        pif_auto_patch=kv.get("PIF_AUTO_PATCH") == "1",
        pif_security_patch=kv.get("PIF_PATCH", ""),
        pif_model=kv.get("PIF_MODEL", ""),
        has_duck=kv.get("HAS_DUCK") == "1",
        has_ta_enhanced=has_ta,
        tun_script_installed=kv.get("TUN_SCRIPT") == "1",
        tun0_up=kv.get("TUN0_UP") == "1",
        tun_rule_active=kv.get("TUN_RULE") == "1",
        target_txt_exists=kv.get("TARGET_EXISTS") == "1",
        missing_core_targets=missing_targets,
    )

    kb_bytes = device.pull_root_file(keybox_path)
    if kb_bytes is not None:
        try:
            report.keybox_info = validate_keybox_xml(kb_bytes)
        except ToolError as exc:
            report.keybox_error = str(exc)

    if check_net:
        net_res = device.root_shell(
            "/system/bin/curl -sI --connect-timeout 5 -m 10 "
            "https://android.googleapis.com/attestation/status | head -n 1",
            timeout=15,
        )
        first_line = net_res.stdout.strip().splitlines()[0] if net_res.stdout.strip() else ""
        if net_res.returncode == 0 and first_line.startswith("HTTP/"):
            report.net_status = first_line
        else:
            report.net_status = "FAILED"

    return report


def merge_target_txt(existing_text: str) -> Tuple[str, List[str]]:
    """Ensure CORE_TARGETS exist in target.txt without removing existing user entries."""
    lines = existing_text.splitlines()
    # Map bare package names to line index so `com.google.android.gms` upgrades to `com.google.android.gms!`
    bare_to_idx: Dict[str, int] = {}
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        bare = stripped.rstrip("!?")
        bare_to_idx.setdefault(bare, idx)

    changed: List[str] = []
    for target in CORE_TARGETS:
        bare = target.rstrip("!?")
        if bare in bare_to_idx:
            idx = bare_to_idx[bare]
            if lines[idx].strip() != target and target.endswith("!"):
                lines[idx] = target
                changed.append(f"{bare} -> {target}")
        else:
            lines.append(target)
            changed.append(f"+ {target}")

    merged = "\n".join(lines).rstrip("\n") + "\n"
    return merged, changed


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def cmd_doctor(device: Device, check_net: bool = True) -> DeviceReport:
    report = inspect_device(device, check_net=check_net)
    print("\n=== 设备体检报告 ===")
    log_ok(
        f"设备: {report.model} ({report.device_codename}, Android {report.android_version}, "
        f"Kernel {report.kernel})"
    )
    log_ok(f"Root: {report.root_manager} (ADB Shell Root 正常: {report.root_mode})")

    # TEE backend
    if len(report.tee_backends) == 1:
        log_ok(f"TEE 后端: {report.tee_backends[0]} -> {report.keybox_path}")
    elif len(report.tee_backends) > 1:
        log_warn(f"检测到多个 TEE 后端（可能冲突，建议只保留一个）: {', '.join(report.tee_backends)}")
    else:
        log_warn("未检测到 TEESimulator-RS / OhMyKeymint 模块。")

    if report.has_ta_enhanced:
        log_warn("检测到 TA_enhanced / Tricky Addon，已知存在开机卡死与覆盖 security_patch.txt 风险，建议移除。")

    # PIF & Duck
    if report.has_pif:
        patch_note = f"SECURITY_PATCH={report.pif_security_patch or '未生成'}"
        auto_note = "已开启补丁同步" if report.pif_auto_patch else "未开启补丁同步"
        log_ok(f"PIF: 已安装 ({auto_note}, {patch_note}, MODEL={report.pif_model or '-'})")
    else:
        log_warn("未检测到 Play Integrity Fix 模块 (/data/adb/modules/playintegrityfix)。")

    if report.has_duck:
        log_ok("Duck ToolBox Lite: 已安装（可执行 RKP 签发检测）")
    else:
        log_info("Duck ToolBox Lite: 未安装（仅签发机必需）")

    # target.txt (relevant for TrickyStore / TEESimulator-RS)
    if report.keybox_path == TRICKY_KEYBOX:
        if not report.target_txt_exists:
            log_warn(f"缺少 {TRICKY_TARGET}（可执行 setup 一键补齐核心目标）")
        elif report.missing_core_targets:
            log_warn(f"{TRICKY_TARGET} 缺少核心项: {', '.join(report.missing_core_targets)}")
        else:
            log_ok(f"target.txt: 核心目标已就绪 ({TRICKY_TARGET})")

    # Root TUN route
    if report.tun_script_installed:
        rule_msg = "规则 13001 已生效" if report.tun_rule_active else (
            "tun0 在线但规则未生效" if report.tun0_up else "当前未开 VPN (tun0 关闭)，待机正常"
        )
        if report.tun0_up and not report.tun_rule_active:
            log_warn(f"root_tun_route: 已安装但 {rule_msg}（可重新执行 tun-route 激活）")
        else:
            log_ok(f"root_tun_route: 已安装 ({rule_msg})")
    else:
        log_warn("root_tun_route: 未部署（使用 v2rayNG 分应用白名单时 Root 模块可能无法联网）")

    if report.net_status is not None:
        if report.net_status.startswith("HTTP/"):
            log_ok(f"Root 联网测试 (Google CRL): {report.net_status}")
        else:
            log_warn("Root 联网测试失败（如未开启代理或未部署 root_tun_route 请先处理）")

    # Keybox
    if report.keybox_info is not None:
        summary = format_keybox_summary(report.keybox_info)
        days = report.keybox_info.days_remaining
        if days is not None and days < 3:
            log_warn(f"Keybox ({report.keybox_path}): {summary}")
        else:
            log_ok(f"Keybox ({report.keybox_path}): {summary}")
    elif report.keybox_error:
        log_warn(f"Keybox ({report.keybox_path}) 存在但校验异常: {report.keybox_error}")
    else:
        log_warn(f"未找到 Keybox: {report.keybox_path}")

    return report


def cmd_tun_route(device: Device, remove: bool = False) -> None:
    if remove:
        log_info("正在停止并移除 root_tun_route.sh ...")
        remove_script = (
            "PIDFILE=/dev/.root_tun_route.pid\n"
            'if [ -f "$PIDFILE" ]; then\n'
            '  oldpid=$(cat "$PIDFILE" 2>/dev/null || true)\n'
            '  if [ -n "$oldpid" ]; then\n'
            '    children=$(pgrep -P "$oldpid" 2>/dev/null || true)\n'
            '    [ -n "$children" ] && kill $children 2>/dev/null || true\n'
            '    kill "$oldpid" 2>/dev/null || true\n'
            "  fi\n"
            '  rm -f "$PIDFILE"\n'
            "fi\n"
            "/system/bin/ip rule del priority 13001 2>/dev/null || true\n"
            "/system/bin/ip -6 rule del priority 13001 2>/dev/null || true\n"
            f"rm -f {TUN_ROUTE_REMOTE}\n"
        )
        res = device.run_root_script(remove_script, timeout=20)
        if res.returncode != 0:
            raise ToolError(f"移除失败: {(res.stderr or res.stdout).strip()}")
        log_ok("已清理 priority 13001 规则并移除 root_tun_route.sh。")
        return

    src = DEVICE_SCRIPTS_DIR / "root_tun_route.sh"
    if not src.is_file():
        raise ToolError(f"缺少设备脚本模板: {src}")

    log_info(f"正在推送 {src.name} -> {TUN_ROUTE_REMOTE} ...")
    device.push_root_file(src.read_bytes(), TUN_ROUTE_REMOTE, mode="755", normalize_lf=True)

    log_info("正在立即启动守护并验证路由规则 ...")
    res = device.root_shell(f"/system/bin/sh {TUN_ROUTE_REMOTE} && sleep 1", timeout=20)
    if res.returncode != 0:
        raise ToolError(f"启动 root_tun_route.sh 失败: {(res.stderr or res.stdout).strip()}")

    verify = device.root_shell(
        'echo "RULE=$(/system/bin/ip rule show priority 13001 2>/dev/null)"; '
        'echo "ROUTE=$(/system/bin/ip route get 1.1.1.1 uid 0 2>/dev/null | head -n 1)"; '
        'echo "TUN=$(/system/bin/ip link show dev tun0 2>/dev/null | head -n 1)"',
        timeout=15,
    )
    kv = {}
    for line in verify.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k] = v.strip()

    log_ok(f"已部署至 {TUN_ROUTE_REMOTE}（重启后自动生效）。")
    if kv.get("RULE"):
        log_ok(f"策略路由已激活: {kv['RULE']}")
        if kv.get("ROUTE"):
            log_info(f"uid 0 路由探测: {kv['ROUTE']}")
    elif "UP" not in kv.get("TUN", ""):
        log_info("当前未检测到开启的 tun0（VPN 未开启），开启 v2rayNG 后会自动注入规则 13001。")
    else:
        log_warn("检测到 tun0 在线但规则 13001 暂未生效，请检查手机端 VPN 路由表。")


def cmd_update_pif(device: Device) -> None:
    check = device.root_shell(f"[ -d {PIF_DIR} ] && echo OK || echo MISSING", timeout=10)
    if "OK" not in check.stdout:
        raise ToolError(f"未检测到 Play Integrity Fix 模块 ({PIF_DIR})。")

    log_info("正在启用安全补丁同步并拉取最新 Canary pif.prop ...")
    script = (
        "set -e\n"
        f"if [ -f {PIF_DIR}/security_patch.sh ]; then\n"
        f"  /system/bin/sh {PIF_DIR}/security_patch.sh --enable\n"
        "fi\n"
        f"if [ -f {PIF_DIR}/autopif.sh ]; then\n"
        f"  /system/bin/sh {PIF_DIR}/autopif.sh\n"
        "else\n"
        '  echo "MISSING_AUTOPIF" >&2\n'
        "  exit 1\n"
        "fi\n"
    )
    res = device.run_root_script(script, timeout=90)
    if res.stdout.strip():
        print(res.stdout.strip())
    if res.returncode != 0:
        err = (res.stderr or res.stdout).strip()
        raise ToolError(
            f"刷新 PIF 失败: {err}\n"
            "如为网络超时，请先开启代理并执行 tun-route 部署 Root 路由。"
        )

    prop = device.root_shell(
        f"grep -E '^(MODEL|FINGERPRINT|SECURITY_PATCH)=' {PIF_DIR}/pif.prop 2>/dev/null || true",
        timeout=10,
    )
    log_ok("PIF 指纹与安全补丁已更新。")
    if prop.stdout.strip():
        print(prop.stdout.strip())


def cmd_reload_gms(device: Device) -> None:
    log_info("正在清理 TEE 持久化密钥、重启 TEESimulator 并清理 GMS DroidGuard 缓存 ...")
    script = (
        "if [ -d /data/adb/tricky_store/persistent_keys ]; then\n"
        "  rm -rf /data/adb/tricky_store/persistent_keys/*\n"
        "fi\n"
        "killall TEESimulator 2>/dev/null || true\n"
        "am force-stop com.android.vending 2>/dev/null || true\n"
        "for p in $(pidof com.google.android.gms.unstable com.google.android.gms 2>/dev/null); do\n"
        '  kill -9 "$p" 2>/dev/null || true\n'
        "done\n"
        "rm -rf /data/user/0/com.google.android.gms/app_dg_cache/* "
        "/data/user/0/com.google.android.gms/databases/dg.db*\n"
    )
    res = device.run_root_script(script, timeout=30)
    if res.returncode != 0:
        raise ToolError(f"热刷新 GMS 失败: {(res.stderr or res.stdout).strip()}")
    log_ok("已清理 DroidGuard 缓存并重启 GMS / Play 商店，可直接重新检测 Play Integrity。")


def resolve_target_keybox_path(device: Device, explicit_path: Optional[str] = None) -> str:
    if explicit_path:
        return explicit_path
    report = inspect_device(device, check_net=False)
    return report.keybox_path


def install_keybox_bytes(
    device: Device,
    data: bytes,
    target_path: Optional[str] = None,
    force: bool = False,
    reload_gms: bool = True,
) -> bool:
    info = validate_keybox_xml(data)
    log_info(f"待安装 Keybox 校验通过: {format_keybox_summary(info)}")
    if info.days_remaining is not None and info.days_remaining < 0:
        log_warn("注意: 该 Keybox 证书已过期，请确认是否使用了旧文件！")

    remote_path = resolve_target_keybox_path(device, target_path)
    existing = device.pull_root_file(remote_path)
    if existing is not None and not force:
        existing_hash = hashlib.sha256(existing).hexdigest()
        if existing_hash == info.sha256:
            log_ok(f"设备端 {remote_path} 与待安装 Keybox 完全一致 ({info.sha256[:12]}...)，跳过写入。")
            return False

    device.push_root_file(data, remote_path, mode="644", normalize_lf=False, preserve_ref=True)
    log_ok(f"已原子替换设备端 Keybox -> {remote_path}")

    if reload_gms:
        cmd_reload_gms(device)
    return True


def cmd_install_keybox(
    device: Device,
    file_path: str,
    target_path: Optional[str] = None,
    force: bool = False,
    reload_gms: bool = True,
) -> None:
    path = Path(file_path).expanduser()
    if not path.is_file():
        raise ToolError(f"找不到本地 Keybox 文件: {path}")
    install_keybox_bytes(
        device,
        path.read_bytes(),
        target_path=target_path,
        force=force,
        reload_gms=reload_gms,
    )


def cmd_issue_rkp(
    device: Device,
    out_file: Optional[str] = None,
    upload_webdav: bool = False,
    config_path: Optional[str] = None,
    target_path: Optional[str] = None,
    skip_status_check: bool = False,
    reload_gms: bool = False,
) -> bytes:
    chk = device.root_shell(f"[ -f {DUCKCTL_REMOTE} ] && echo OK || echo MISSING", timeout=10)
    if "OK" not in chk.stdout:
        raise ToolError(
            f"未在设备 {device.serial} 上检测到 Duck ToolBox Lite ({DUCKCTL_REMOTE})。\n"
            "仅具备 Device RKP 签发能力的设备（如小米 14 / SM8650）需要安装此模块。"
        )

    if not skip_status_check:
        log_info("正在检查设备 Device RKP 签发资格 (rkp-device status) ...")
        st = device.root_shell(f"/system/bin/sh {DUCKCTL_REMOTE} rkp-device status", timeout=30)
        if st.stdout.strip():
            print(st.stdout.strip())
        has_blockers = False
        try:
            parsed = json.loads(st.stdout)
            if isinstance(parsed, dict) and parsed.get("blockers"):
                has_blockers = True
        except Exception:
            low_out = f"{st.stdout}\n{st.stderr}".lower()
            if "blocker" in low_out and not any(
                ok_tok in low_out for ok_tok in ("blockers: []", "blockers: none", '"blockers": []', "no blockers")
            ):
                has_blockers = True

        if st.returncode != 0 or has_blockers:
            raise ToolError(
                "Device RKP 状态检查发现阻断条件（该平台可能不支持本机 RKP 签发，如 SM8850 / 小米 17）。\n"
                "若确定强制尝试，请附加 --skip-status-check。"
            )

    token = uuid.uuid4().hex[:12]
    remote_tmp = f"/data/local/tmp/.pi_rkp_{token}.xml"
    log_info("正在通过 Duck ToolBox Lite 向 Google RKP 签发私有 Keybox ...")
    try:
        prov = device.root_shell(
            f"/system/bin/sh {DUCKCTL_REMOTE} rkp-device provision "
            f"--protocol auto --acknowledge-limitations --output {remote_tmp}",
            timeout=90,
        )
        if prov.returncode != 0:
            err = (prov.stderr or prov.stdout).strip()
            raise ToolError(
                f"Device RKP 签发失败: {err}\n"
                "提示: 1) 新平台（如 SM8850 / 小米 17）固件已封堵此接口  "
                "2) 若为网络问题，请先开启代理并部署 root_tun_route。"
            )
        kb_bytes = device.pull_root_file(remote_tmp)
        if not kb_bytes:
            raise ToolError("签发命令成功但未生成输出文件。")
    finally:
        device.root_shell(f"rm -f {remote_tmp}", timeout=10)

    info = validate_keybox_xml(kb_bytes)
    log_ok(f"签发成功: {format_keybox_summary(info)}")

    install_keybox_bytes(
        device,
        kb_bytes,
        target_path=target_path,
        force=True,
        reload_gms=reload_gms,
    )

    if out_file:
        out_path = Path(out_file).expanduser()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(kb_bytes)
        log_ok(f"已备份私有 Keybox 至本机: {out_path}（切勿公开或提交到 Git！）")

    if upload_webdav:
        cfg = load_webdav_config(config_path)
        log_info(f"正在上传至私有 WebDAV: {cfg.url} ...")
        webdav_upload(cfg, kb_bytes)
        log_ok("已上传最新私有 Keybox 至 WebDAV。")

    return kb_bytes


def cmd_setup(
    device: Device,
    skip_tun: bool = False,
    skip_target: bool = False,
    skip_pif: bool = False,
    keybox_file: Optional[str] = None,
) -> None:
    log_info(f"开始对设备 {device.entry.display_name} 执行一键基础配置 ...")
    report = inspect_device(device, check_net=False)

    if report.has_ta_enhanced:
        log_warn("检测到 TA_enhanced，建议先卸载它以避免覆盖 security_patch.txt 或开机卡死。")

    if not skip_tun:
        cmd_tun_route(device, remove=False)

    if not skip_target and report.keybox_path == TRICKY_KEYBOX:
        existing_bytes = device.pull_root_file(TRICKY_TARGET)
        existing_text = existing_bytes.decode("utf-8", errors="replace") if existing_bytes else ""
        merged, changes = merge_target_txt(existing_text)
        if changes:
            device.push_root_file(merged.encode("utf-8"), TRICKY_TARGET, mode="644", normalize_lf=True)
            log_ok(f"已更新 {TRICKY_TARGET}: {', '.join(changes)}")
        else:
            log_ok(f"{TRICKY_TARGET} 已包含所有核心目标，无需修改。")

    if not skip_pif:
        if report.has_pif:
            cmd_update_pif(device)
        else:
            log_warn("未检测到 Play Integrity Fix 模块，已跳过 PIF 刷新。")

    if keybox_file:
        cmd_install_keybox(device, keybox_file, reload_gms=True)

    log_ok("一键基础配置完成。建议运行 doctor 复查或在手机端用 Play Integrity API Checker 验证。")


def cmd_sync_usb(
    adb: AdbClient,
    from_serial: Optional[str] = None,
    to_serials: Optional[List[str]] = None,
    provision: bool = False,
    reload_gms: bool = True,
    non_interactive: bool = False,
    input_fn: Callable[[str], str] = input,
) -> None:
    entries = adb.list_devices()
    ready = [adb.enrich_entry(e) for e in entries if e.state == "device"]
    if len(ready) < 2:
        raise ToolError(
            f"双机 USB 直连同步至少需要连接 2 台已授权 ADB 设备（当前仅检测到 {len(ready)} 台）。\n"
            "若只有一根数据线，可先对旧机执行 issue-rkp --out .local/keybox.xml，再换连新机执行 install-keybox .local/keybox.xml。"
        )

    by_serial = {e.serial: e for e in ready}
    if from_serial:
        if from_serial not in by_serial:
            raise ToolError(f"源设备 {from_serial} 不在已连接设备列表中。")
        src_entry = by_serial[from_serial]
    else:
        if not is_interactive_stdin(non_interactive):
            raise ToolError("非交互模式下请同时指定 --from <源设备> 与 --to <目标设备>。", exit_code=2)
        print("请选择 Keybox 源设备（签发机，如小米 14）:")
        for i, e in enumerate(ready, start=1):
            print(f"  [{i}] {e.display_name}")
        src_entry = ready[prompt_choice(f"源设备 [1-{len(ready)}]: ", len(ready), input_fn=input_fn)]

    others = [e for e in ready if e.serial != src_entry.serial]
    targets: List[AdbDeviceEntry] = []
    if to_serials:
        if len(to_serials) == 1 and to_serials[0].lower() == "all":
            targets = others
        else:
            for ts in to_serials:
                if ts == src_entry.serial:
                    raise ToolError("源设备与目标设备不能相同。")
                if ts not in by_serial:
                    raise ToolError(f"目标设备 {ts} 不在已连接设备列表中。")
                targets.append(by_serial[ts])
    else:
        if len(others) == 1:
            targets = others
            log_info(f"自动选定目标设备: {others[0].display_name}")
        elif not is_interactive_stdin(non_interactive):
            raise ToolError("检测到多台可选目标设备，请用 --to <serial> 或 --to all 指定。", exit_code=2)
        else:
            print("请选择目标消费设备:")
            for i, e in enumerate(others, start=1):
                print(f"  [{i}] {e.display_name}")
            print(f"  [{len(others) + 1}] 全部同步以上 {len(others)} 台设备")
            choice = prompt_choice(f"目标设备 [1-{len(others) + 1}]: ", len(others) + 1, input_fn=input_fn)
            targets = others if choice == len(others) else [others[choice]]

    src_dev = Device(adb, src_entry)
    log_info(f"检查源设备 Root: {src_entry.display_name}")
    src_dev.ensure_root()

    if provision:
        kb_bytes = cmd_issue_rkp(src_dev, reload_gms=False)
    else:
        src_path = resolve_target_keybox_path(src_dev)
        log_info(f"从源设备读取 {src_path} ...")
        kb_bytes = src_dev.pull_root_file(src_path)
        if not kb_bytes:
            raise ToolError(f"源设备 {src_entry.serial} 上不存在 {src_path}（可加 --provision 先签发）。")
        info = validate_keybox_xml(kb_bytes)
        log_ok(f"源设备 Keybox 有效: {format_keybox_summary(info)}")

    for tgt_entry in targets:
        log_info(f"正在同步到目标设备: {tgt_entry.display_name}")
        tgt_dev = Device(adb, tgt_entry)
        tgt_dev.ensure_root()
        install_keybox_bytes(tgt_dev, kb_bytes, reload_gms=reload_gms)

    log_ok(f"已完成向 {len(targets)} 台设备的 Keybox USB 同步。")


def hot_deploy_module(
    device: Device,
    cfg: WebDavConfig,
    role: str,
    run_now: bool = True,
) -> None:
    if not MODULE_SRC_DIR.is_dir():
        raise ToolError(f"找不到模块源码目录: {MODULE_SRC_DIR}")

    log_info(f"正在写入手机配置 /data/adb/keybox_sync.conf (ROLE={role}, chmod 600) ...")
    device.push_root_file(render_device_conf(cfg, role=role), "/data/adb/keybox_sync.conf", mode="600", normalize_lf=True)

    module_files = [
        ("module.prop", "644"),
        ("sync.sh", "755"),
        ("service.sh", "755"),
        ("action.sh", "755"),
        ("uninstall.sh", "755"),
        ("webroot/index.html", "644"),
    ]
    log_info(f"正在免重启热装模块至 {MODULE_REMOTE_DIR} ...")
    for rel, mode in module_files:
        src = MODULE_SRC_DIR / rel
        if not src.is_file():
            raise ToolError(f"缺少模块文件: {src}")
        device.push_root_file(src.read_bytes(), f"{MODULE_REMOTE_DIR}/{rel}", mode=mode, normalize_lf=True)

    # Remove disabled/remove flags and any legacy standalone scripts from earlier versions
    device.root_shell(
        f"rm -f {MODULE_REMOTE_DIR}/disable {MODULE_REMOTE_DIR}/remove "
        "/data/adb/service.d/keybox_sync_service.sh /data/adb/rkp_issuer_webdav.sh /data/adb/keybox_pull_webdav.sh",
        timeout=15,
    )

    log_info("正在立即拉起后台守护进程（无需重启手机）...")
    svc_res = device.root_shell(f"/system/bin/sh {MODULE_REMOTE_DIR}/service.sh", timeout=20)
    if svc_res.returncode != 0:
        raise ToolError(f"启动后台守护失败: {(svc_res.stderr or svc_res.stdout).strip()}")

    if run_now:
        log_info("正在执行首次同步验证 ...")
        run_res = device.root_shell(f"/system/bin/sh {MODULE_REMOTE_DIR}/sync.sh", timeout=90)
        if run_res.stdout.strip():
            print(run_res.stdout.strip())
        if run_res.returncode != 0:
            err = (run_res.stderr or run_res.stdout).strip()
            log_warn(f"首次同步未成功（守护已运行，后续会按周期自动重试）: {err}")
        else:
            log_ok("首次同步验证通过！")

    log_ok(
        f"免重启热装完成: {MODULE_REMOTE_DIR}（已入驻 KSU/APatch/Magisk 模块列表，支持 WebUI 配置与 Action 手动触发，每 {cfg.check_interval_hours} 小时自动检查）。"
    )


def cmd_webdav_build_zip(
    out_file: Optional[str] = None,
    embed_config: bool = False,
    config_path: Optional[str] = None,
    role: Optional[str] = None,
) -> Path:
    default_name = "keybox-webdav-sync-private.zip" if embed_config else "keybox-webdav-sync.zip"
    target = Path(out_file) if out_file else (REPO_ROOT / ".local" / default_name)
    embedded_bytes: Optional[bytes] = None
    if embed_config:
        cfg = load_webdav_config(config_path)
        embedded_bytes = render_device_conf(cfg, role=role)
    built = build_module_zip(target, embed_config=embedded_bytes)
    if embed_config:
        log_ok(f"已打包个人私有模块 zip（内含配置，切勿外传）: {built}")
    else:
        log_ok(f"已打包通用可刷入模块 zip（刷入后在 KernelSU/APatch WebUI 中填写配置）: {built}")
    return built


def cmd_webdav(
    device: Device,
    action: str,
    config_path: Optional[str] = None,
    local_file: Optional[str] = None,
    reload_gms: bool = True,
    run_now: bool = True,
    force: bool = False,
) -> None:
    cfg = load_webdav_config(config_path)

    if action == "pull":
        log_info(f"正在从 WebDAV 拉取 Keybox: {cfg.url} ...")
        data = webdav_download(cfg)
        install_keybox_bytes(
            device,
            data,
            target_path=cfg.keybox_target or None,
            force=force,
            reload_gms=reload_gms,
        )
        return

    if action == "push":
        if local_file:
            path = Path(local_file).expanduser()
            if not path.is_file():
                raise ToolError(f"找不到本地文件: {path}")
            data = path.read_bytes()
        else:
            src_path = resolve_target_keybox_path(device, cfg.keybox_target or None)
            log_info(f"正在从设备读取 {src_path} ...")
            data = device.pull_root_file(src_path)
            if not data:
                raise ToolError(f"设备上不存在 {src_path}。")
        info = validate_keybox_xml(data)
        log_info(f"校验通过 ({format_keybox_summary(info)})，正在上传至 WebDAV ...")
        webdav_upload(cfg, data)
        log_ok("已上传 Keybox 至私有 WebDAV。")
        return

    if action in ("deploy-issuer", "deploy-consumer"):
        role = "issuer" if action == "deploy-issuer" else "consumer"
        hot_deploy_module(device, cfg, role=role, run_now=run_now)
        return

    raise ToolError(f"未知的 webdav action: {action}")


# ---------------------------------------------------------------------------
# Interactive one-click menu
# ---------------------------------------------------------------------------


def run_interactive_menu(
    adb: AdbClient,
    initial_serial: Optional[str] = None,
    config_path: Optional[str] = None,
) -> None:
    entry = select_device(adb, serial=initial_serial, non_interactive=False)
    device = Device(adb, entry)
    root_mode = device.ensure_root()
    log_ok(f"预检通过: {entry.display_name} | ADB Shell Root ({root_mode})")

    while True:
        print("\n" + "=" * 54)
        print("  Android Play Integrity 电脑端一键工具")
        print(f"  当前设备: {device.entry.display_name}")
        print("=" * 54)
        print("  1. 环境与状态体检 (doctor)")
        print("  2. 一键基础配置 (root_tun_route + target.txt + 刷新 PIF)")
        print("  3. 部署/验证 Root 走代理路由 (root_tun_route)")
        print("  4. 刷新 PIF 指纹与安全补丁 (update-pif)")
        print("  5. 本机签发私有 RKP Keybox (适用于小米 14 等旧机)")
        print("  6. 安装本地 keybox.xml 并热刷新 GMS")
        print("  7. 双机 USB 直连同步 Keybox (源机 -> 目标机)")
        print("  8. WebDAV 同步 (电脑拉取/上传 或 部署手机端自动同步)")
        print("  9. 清理 GMS DroidGuard 缓存并热重载 (修复 -100)")
        print("  s. 切换目标设备")
        print("  0. 退出")

        try:
            choice = input("\n请选择操作 [0-9/s]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            return

        if choice in ("0", "q", "exit"):
            print("已退出。")
            return

        try:
            if choice == "1":
                cmd_doctor(device, check_net=True)
            elif choice == "2":
                kb = input("如需同时安装本地 keybox.xml 请输入路径（留空跳过）: ").strip().strip('"')
                cmd_setup(device, keybox_file=kb or None)
            elif choice == "3":
                sub = input("输入 [i] 安装/验证（默认），或 [r] 卸载移除: ").strip().lower()
                cmd_tun_route(device, remove=(sub == "r"))
            elif choice == "4":
                cmd_update_pif(device)
            elif choice == "5":
                backup = input("是否同时备份到本机 .local/keybox.xml? [Y/n]: ").strip().lower()
                out_path = str(REPO_ROOT / ".local" / "keybox.xml") if backup != "n" else None
                up = input("签发后是否同时上传到 WebDAV? [y/N]: ").strip().lower() == "y"
                cmd_issue_rkp(
                    device,
                    out_file=out_path,
                    upload_webdav=up,
                    config_path=config_path,
                    reload_gms=False,
                )
            elif choice == "6":
                default_kb = REPO_ROOT / ".local" / "keybox.xml"
                hint = f" (回车默认 {default_kb})" if default_kb.is_file() else ""
                raw_path = input(f"请输入本地 keybox.xml 路径{hint}: ").strip().strip('"')
                if not raw_path and default_kb.is_file():
                    raw_path = str(default_kb)
                if not raw_path:
                    log_warn("未输入路径，已取消。")
                else:
                    cmd_install_keybox(device, raw_path, reload_gms=True)
            elif choice == "7":
                prov = input("同步前是否在源机重新签发一次新 RKP? [y/N]: ").strip().lower() == "y"
                cmd_sync_usb(adb, provision=prov, reload_gms=True, non_interactive=False)
            elif choice == "8":
                print("  [a] 从 WebDAV 拉取并安装到当前手机（电脑中转，手机不存密码）")
                print("  [b] 从当前手机读取 Keybox 并上传到 WebDAV")
                print("  [c] 免重启热装自动同步模块（签发机：自动续签 + WebUI + Action）")
                print("  [d] 免重启热装自动同步模块（消费机：自动拉取 + WebUI + Action）")
                print("  [e] 打包可刷入 Magisk/KSU 模块 zip（支持内嵌配置或刷后 WebUI 填写）")
                sub = input("请选择 [a/b/c/d/e]: ").strip().lower()
                action_map = {
                    "a": "pull",
                    "b": "push",
                    "c": "deploy-issuer",
                    "d": "deploy-consumer",
                }
                if sub in action_map:
                    cmd_webdav(device, action_map[sub], config_path=config_path)
                elif sub == "e":
                    embed = input("是否把本机 keybox_sync.conf 内嵌进私有 zip? [y/N]: ").strip().lower() == "y"
                    role_val = None
                    if embed:
                        r = input("内嵌角色 [consumer/issuer，默认 consumer]: ").strip().lower()
                        role_val = "issuer" if r == "issuer" else "consumer"
                    cmd_webdav_build_zip(embed_config=embed, config_path=config_path, role=role_val)
                else:
                    log_warn("无效选项，已返回主菜单。")
            elif choice == "9":
                cmd_reload_gms(device)
            elif choice == "s":
                new_entry = select_device(adb, serial=None, non_interactive=False)
                new_dev = Device(adb, new_entry)
                new_dev.ensure_root()
                device = new_dev
                log_ok(f"已切换至设备: {device.entry.display_name}")
            else:
                log_warn("无效选项，请输入 0-9 或 s。")
        except ToolError as exc:
            log_err(str(exc))
        except KeyboardInterrupt:
            print("\n操作已中断。")


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument("-s", "--serial", default=argparse.SUPPRESS, help="指定 ADB 设备序列号（多设备时跳过交互选择）")
    sub_common.add_argument("--adb", default=argparse.SUPPRESS, help="手动指定 adb 可执行文件路径")
    sub_common.add_argument("--config", default=argparse.SUPPRESS, help="指定 WebDAV 配置文件路径")
    sub_common.add_argument("--non-interactive", action="store_true", default=argparse.SUPPRESS, help="非交互模式")
    sub_common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="打印执行的底层 adb 命令")

    parser = argparse.ArgumentParser(
        prog="pi_tool.py",
        description="Android Play Integrity 电脑端一键 ADB 管理工具（不带子命令直接进入交互菜单）。",
    )
    parser.add_argument("-s", "--serial", default=None, help="指定 ADB 设备序列号（多设备时跳过交互选择）")
    parser.add_argument("--adb", default=None, help="手动指定 adb 可执行文件路径")
    parser.add_argument("--config", default=None, help="指定 WebDAV 配置文件路径（默认查找仓库根目录 keybox_sync.conf）")
    parser.add_argument("--non-interactive", action="store_true", default=False, help="非交互模式（遇多设备时不提示输入直接返回错误）")
    parser.add_argument("-v", "--verbose", action="store_true", default=False, help="打印执行的底层 adb 命令")

    sub = parser.add_subparsers(dest="command")

    p_doc = sub.add_parser("doctor", aliases=["check", "status"], parents=[sub_common], help="体检 ADB / Root / 模块 / 路由 / Keybox 状态")
    p_doc.add_argument("--no-net", action="store_true", help="跳过 Root 联网测试")

    p_setup = sub.add_parser("setup", parents=[sub_common], help="一键基础配置（root_tun_route + target.txt + 刷新 PIF）")
    p_setup.add_argument("--skip-tun", action="store_true", help="跳过部署 root_tun_route")
    p_setup.add_argument("--skip-target", action="store_true", help="跳过更新 target.txt")
    p_setup.add_argument("--skip-pif", action="store_true", help="跳过刷新 PIF")
    p_setup.add_argument("--keybox", help="可选：同时安装指定本地 keybox.xml 并热刷新 GMS")

    p_tun = sub.add_parser("tun-route", parents=[sub_common], help="一键部署并启动 root_tun_route.sh（或 --remove 卸载）")
    p_tun.add_argument("--remove", action="store_true", help="停止守护、清理规则 13001 并删除脚本")

    sub.add_parser("update-pif", parents=[sub_common], help="一键启用安全补丁同步并刷新 Canary pif.prop")

    p_rkp = sub.add_parser("issue-rkp", parents=[sub_common], help="在可签发旧机上通过 Duck ToolBox Lite 签发私有 RKP Keybox")
    p_rkp.add_argument("--out", help="可选：将签发结果备份到电脑本地路径")
    p_rkp.add_argument("--upload", action="store_true", help="签发后同时上传至 WebDAV")
    p_rkp.add_argument("--target-path", help="覆盖设备端 keybox.xml 目标路径")
    p_rkp.add_argument("--skip-status-check", action="store_true", help="跳过 rkp-device status 预检")
    p_rkp.add_argument("--reload", action="store_true", help="签发并安装后同时清理 GMS 缓存热重载")

    p_inst = sub.add_parser("install-keybox", parents=[sub_common], help="校验并原子安装本地 keybox.xml 到手机")
    p_inst.add_argument("file", help="本地 keybox.xml 文件路径")
    p_inst.add_argument("--target-path", help="覆盖设备端 keybox.xml 目标路径（默认自动识别 TEE 后端）")
    p_inst.add_argument("--force", action="store_true", help="即使 SHA256 相同也强制覆盖")
    p_inst.add_argument("--no-reload", action="store_true", help="安装后不自动清理 GMS 缓存")

    p_usb = sub.add_parser("sync-usb", parents=[sub_common], help="双机/多机 USB 直连同步 Keybox（源机 -> 目标机）")
    p_usb.add_argument("--from", dest="from_serial", help="源设备序列号（如小米 14）")
    p_usb.add_argument("--to", dest="to_serials", action="append", help="目标设备序列号（可多次指定，或传 all）")
    p_usb.add_argument("--provision", action="store_true", help="同步前先在源设备重新签发新 RKP Keybox")
    p_usb.add_argument("--no-reload", action="store_true", help="同步后不在目标机清理 GMS 缓存")

    p_dav = sub.add_parser("webdav", parents=[sub_common], help="WebDAV 同步 / 免重启热装模块 / 打包可刷入 zip")
    p_dav.add_argument(
        "--action",
        required=True,
        choices=["pull", "push", "deploy-issuer", "deploy-consumer", "build-zip"],
        help="pull/push=电脑中转 | deploy-issuer/consumer=免重启热装模块 | build-zip=打包可刷入模块 zip",
    )
    p_dav.add_argument("--file", help="配合 --action push 时，直接上传指定本地 keybox.xml")
    p_dav.add_argument("--force", action="store_true", help="配合 pull 时强制覆盖相同哈希的 keybox")
    p_dav.add_argument("--no-reload", action="store_true", help="配合 pull 时跳过 GMS 热刷新")
    p_dav.add_argument("--no-run", action="store_true", help="配合 deploy-* 时跳过部署后的首次同步测试")
    p_dav.add_argument("--embed-config", action="store_true", help="配合 build-zip 时将本地 keybox_sync.conf 内嵌进私有 zip")
    p_dav.add_argument("--role", choices=["consumer", "issuer"], help="配合 build-zip --embed-config 指定设备角色")
    p_dav.add_argument("--out", help="配合 build-zip 指定输出 zip 路径（默认 .local/keybox-webdav-sync*.zip）")

    sub.add_parser("reload-gms", parents=[sub_common], help="清理 TEE 持久密钥与 GMS DroidGuard 缓存并重启 GMS / Play 商店")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    configure_console_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        # Offline action: building the flashable module zip does not require ADB or a connected device
        if args.command == "webdav" and args.action == "build-zip":
            cmd_webdav_build_zip(
                out_file=args.out,
                embed_config=args.embed_config,
                config_path=args.config,
                role=args.role,
            )
            return 0

        adb_path = find_adb(args.adb)
        adb = AdbClient(adb_path, verbose=args.verbose)

        if not args.command:
            run_interactive_menu(adb, initial_serial=args.serial, config_path=args.config)
            return 0

        if args.command == "sync-usb":
            cmd_sync_usb(
                adb,
                from_serial=args.from_serial,
                to_serials=args.to_serials,
                provision=args.provision,
                reload_gms=not args.no_reload,
                non_interactive=args.non_interactive,
            )
            return 0

        entry = select_device(adb, serial=args.serial, non_interactive=args.non_interactive)
        device = Device(adb, entry)
        device.ensure_root()

        if args.command in ("doctor", "check", "status"):
            cmd_doctor(device, check_net=not args.no_net)
        elif args.command == "setup":
            cmd_setup(
                device,
                skip_tun=args.skip_tun,
                skip_target=args.skip_target,
                skip_pif=args.skip_pif,
                keybox_file=args.keybox,
            )
        elif args.command == "tun-route":
            cmd_tun_route(device, remove=args.remove)
        elif args.command == "update-pif":
            cmd_update_pif(device)
        elif args.command == "issue-rkp":
            cmd_issue_rkp(
                device,
                out_file=args.out,
                upload_webdav=args.upload,
                config_path=args.config,
                target_path=args.target_path,
                skip_status_check=args.skip_status_check,
                reload_gms=args.reload,
            )
        elif args.command == "install-keybox":
            cmd_install_keybox(
                device,
                file_path=args.file,
                target_path=args.target_path,
                force=args.force,
                reload_gms=not args.no_reload,
            )
        elif args.command == "webdav":
            cmd_webdav(
                device,
                action=args.action,
                config_path=args.config,
                local_file=args.file,
                reload_gms=not args.no_reload,
                run_now=not args.no_run,
                force=args.force,
            )
        elif args.command == "reload-gms":
            cmd_reload_gms(device)
        else:
            parser.print_help()
            return 2

        return 0
    except ToolError as exc:
        log_err(str(exc))
        return exc.exit_code
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
