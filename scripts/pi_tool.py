#!/usr/bin/env python3
"""PC-side one-click ADB manager for Android Play Integrity setup and keybox sync.

Standard library only (Python 3.8+). Works on Windows, macOS, and Linux.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULES_SRC_DIR = REPO_ROOT / "modules"

MODULE_SPECS = {
    "tun": {
        "dir": "root-tun-route",
        "id": "root_tun_route",
        "zip": "root-tun-route.zip",
        "entry_script": "route.sh",
        "has_webui": False,
        "conflicts": None,
        "label": "Root TUN 路由模块 (root-tun-route)",
    },
    "push": {
        "dir": "keybox-webdav-push",
        "id": "keybox_webdav_push",
        "zip": "keybox-webdav-push.zip",
        "entry_script": "push.sh",
        "has_webui": True,
        "conflicts": "keybox_webdav_pull",
        "label": "签发机推送模块 (keybox-webdav-push)",
    },
    "pull": {
        "dir": "keybox-webdav-pull",
        "id": "keybox_webdav_pull",
        "zip": "keybox-webdav-pull.zip",
        "entry_script": "pull.sh",
        "has_webui": True,
        "conflicts": "keybox_webdav_push",
        "label": "接收机拉取模块 (keybox-webdav-pull)",
    },
}

TRICKY_DIR = "/data/adb/tricky_store"
TRICKY_KEYBOX = "/data/adb/tricky_store/keybox.xml"
TRICKY_TARGET = "/data/adb/tricky_store/target.txt"
OMK_DIR = "/data/misc/keystore/omk"
OMK_KEYBOX = "/data/misc/keystore/omk/keybox.xml"
TUN_ROUTE_LEGACY = "/data/adb/service.d/root_tun_route.sh"
DUCKCTL_REMOTE = "/data/adb/modules/duck-toolbox-lite/bin/duckctl.sh"
PIF_DIR = "/data/adb/modules/playintegrityfix"

CORE_TARGETS = [
    "com.google.android.gms!",
    "com.google.android.gsf!",
    "com.android.vending!",
    "gr.nikolasspyr.integritycheck",
]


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
# Magisk / KernelSU module packaging and zero-reboot hot install
# ---------------------------------------------------------------------------


def build_module_zip(kind: str, out_dir: Path) -> Path:
    if kind not in MODULE_SPECS:
        raise ToolError(f"未知模块类型: {kind}（可选: tun / push / pull）")
    spec = MODULE_SPECS[kind]
    src_dir = MODULES_SRC_DIR / spec["dir"]
    if not src_dir.is_dir():
        raise ToolError(f"找不到模块源码目录: {src_dir}")

    exec_names = {
        "update-binary",
        "customize.sh",
        "uninstall.sh",
        "route.sh",
        "push.sh",
        "pull.sh",
        "service.sh",
        "action.sh",
    }
    out_dir = out_dir.expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / spec["zip"]

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(src_dir).as_posix()
            data = normalize_lf_bytes(file_path.read_bytes())
            info = zipfile.ZipInfo(rel)
            mode = 0o755 if file_path.name in exec_names else 0o644
            info.external_attr = (0o100000 | mode) << 16
            zf.writestr(info, data)

    return out_path


def cmd_build_modules(out_dir: Optional[str] = None, kinds: Optional[Sequence[str]] = None) -> List[Path]:
    target_dir = Path(out_dir) if out_dir else (REPO_ROOT / ".local")
    selected = list(kinds) if kinds else ["tun", "push", "pull"]
    built: List[Path] = []
    for kind in selected:
        zp = build_module_zip(kind, target_dir)
        log_ok(f"已打包 {MODULE_SPECS[kind]['label']}: {zp}")
        built.append(zp)
    log_info("刷入手机后：root-tun-route 零配置生效；push/pull 在 KernelSU / APatch 模块列表点「WebUI」填写配置。")
    return built


def build_module_tar_bytes(kind: str) -> bytes:
    if kind not in MODULE_SPECS:
        raise ToolError(f"未知模块类型: {kind}（可选: tun / push / pull）")
    spec = MODULE_SPECS[kind]
    src_dir = MODULES_SRC_DIR / spec["dir"]
    if not src_dir.is_dir():
        raise ToolError(f"找不到模块源码目录: {src_dir}")

    module_files = [
        ("module.prop", 0o644),
        (spec["entry_script"], 0o755),
        ("service.sh", 0o755),
        ("action.sh", 0o755),
        ("uninstall.sh", 0o755),
    ]
    if spec["has_webui"]:
        module_files.append(("webroot/index.html", 0o644))

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, mode in module_files:
            src = src_dir / rel
            if not src.is_file():
                raise ToolError(f"缺少模块文件: {src}")
            payload = normalize_lf_bytes(src.read_bytes())
            ti = tarfile.TarInfo(name=rel)
            ti.size = len(payload)
            ti.mode = mode
            tf.addfile(ti, io.BytesIO(payload))
    return buf.getvalue()


def cmd_install_module(device: Device, kind: str) -> None:
    if kind not in MODULE_SPECS:
        raise ToolError(f"未知模块类型: {kind}（可选: tun / push / pull）")
    spec = MODULE_SPECS[kind]
    remote_dir = f"/data/adb/modules/{spec['id']}"
    tar_bytes = build_module_tar_bytes(kind)

    token = uuid.uuid4().hex[:12]
    remote_tar = f"/data/local/tmp/.pi_mod_{token}.tar"
    local_tar = None
    log_info(f"正在免重启热装 {spec['label']} -> {remote_dir} ...")
    try:
        with tempfile.NamedTemporaryFile(mode="wb", delete=False, suffix=".tar") as fh:
            fh.write(tar_bytes)
            local_tar = fh.name
        push_res = device.adb.run(["-s", device.serial, "push", local_tar, remote_tar], timeout=30)
        if push_res.returncode != 0:
            raise ToolError(f"推送模块包失败: {(push_res.stderr or push_res.stdout).strip()}")

        conflict_id = spec.get("conflicts")
        conflict_guard = ""
        if conflict_id:
            conflict_guard = (
                f"if ([ -d /data/adb/modules/{conflict_id} ] && [ ! -f /data/adb/modules/{conflict_id}/remove ]) "
                f"|| [ -d /data/adb/modules_update/{conflict_id} ]; then "
                f"echo 'CONFLICT:{conflict_id}' >&2; rm -f {remote_tar}; exit 2; fi; "
            )
        mkdir_part = f"mkdir -p {remote_dir}/webroot" if spec["has_webui"] else f"mkdir -p {remote_dir}"
        chmod644_part = (
            f"chmod 644 {remote_dir}/module.prop {remote_dir}/webroot/index.html"
            if spec["has_webui"]
            else f"chmod 644 {remote_dir}/module.prop"
        )
        extra_rm = f" {TUN_ROUTE_LEGACY}" if kind == "tun" else ""
        install_cmd = (
            f"{conflict_guard}"
            f"{mkdir_part} && "
            f"/system/bin/tar -xf {remote_tar} -C {remote_dir} && "
            f"chmod 755 {remote_dir}/{spec['entry_script']} {remote_dir}/service.sh "
            f"{remote_dir}/action.sh {remote_dir}/uninstall.sh && "
            f"{chmod644_part} && "
            f"rm -f {remote_dir}/disable {remote_dir}/remove {remote_tar}{extra_rm} && "
            f"/system/bin/sh {remote_dir}/service.sh"
        )
        res = device.root_shell(install_cmd, timeout=20)
        if res.returncode != 0:
            combined = f"{res.stderr}\n{res.stdout}"
            if conflict_id and f"CONFLICT:{conflict_id}" in combined:
                raise ToolError(
                    f"检测到本机已安装冲突模块 {conflict_id}（同一台设备禁止同时安装 Push 与 Pull 模块）。\n"
                    f"请先在 KernelSU / APatch / Magisk 管理器中卸载 {conflict_id} 后重试。"
                )
            device.root_shell(f"rm -f {remote_tar}", timeout=10)
            raise ToolError(f"安装并启动模块失败: {(res.stderr or res.stdout).strip()}")
    finally:
        if local_tar and os.path.exists(local_tar):
            os.unlink(local_tar)

    log_ok(f"免重启热装完成: {remote_dir}")
    if spec["has_webui"]:
        log_info("请在手机 KernelSU / APatch 模块页点开此模块的 WebUI，填写 WebDAV 地址/文件夹/凭据并保存即可。")
    else:
        log_info("零配置已生效，可在手机模块页点「操作 (Action)」随时暂停/恢复或查看 uid 0 路由。")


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

if ([ -x /data/adb/modules/root_tun_route/service.sh ] && [ ! -f /data/adb/modules/root_tun_route/disable ]) || [ -x /data/adb/service.d/root_tun_route.sh ]; then
    echo "TUN_SCRIPT=1"
else
    echo "TUN_SCRIPT=0"
fi
[ -f /data/adb/.root_tun_route.paused ] && echo "TUN_PAUSED=1" || echo "TUN_PAUSED=0"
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

    if "keybox_webdav_push" in report.modules and "keybox_webdav_pull" in report.modules:
        log_warn("检测到同时启用了 keybox_webdav_push 与 keybox_webdav_pull，同一台设备不应同时安装两者，请卸载其一。")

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
        log_warn("root_tun_route: 未部署（使用分应用白名单代理时 Root 模块可能无法联网）")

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
        log_info("正在停止并移除 root_tun_route 模块与规则 ...")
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
            f"rm -rf /data/adb/modules/root_tun_route /data/adb/.root_tun_route.paused {TUN_ROUTE_LEGACY}\n"
        )
        res = device.run_root_script(remove_script, timeout=20)
        if res.returncode != 0:
            raise ToolError(f"移除失败: {(res.stderr or res.stdout).strip()}")
        log_ok("已清理 priority 13001 规则并移除 root_tun_route。")
        return

    cmd_install_module(device, "tun")

    verify = device.root_shell(
        'sleep 1; '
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

    if kv.get("RULE"):
        log_ok(f"策略路由已激活: {kv['RULE']}")
        if kv.get("ROUTE"):
            log_info(f"uid 0 路由探测: {kv['ROUTE']}")
    elif "UP" not in kv.get("TUN", ""):
        log_info("当前未检测到开启的 tun0（VPN 未开启），开启 VPN 代理后会自动注入规则 13001。")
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


# ---------------------------------------------------------------------------
# Interactive one-click menu
# ---------------------------------------------------------------------------


def run_interactive_menu(
    adb: AdbClient,
    initial_serial: Optional[str] = None,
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
        print("  5. 本机签发私有 RKP Keybox (适用于可签发高通旧机)")
        print("  6. 安装本地 keybox.xml 并热刷新 GMS")
        print("  7. 双机 USB 直连同步 Keybox (源机 -> 目标机)")
        print("  8. KSU/Magisk 模块管理 (免重启热装 tun/push/pull 或打包三个 zip)")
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
                cmd_issue_rkp(device, out_file=out_path, reload_gms=False)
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
                print("  [a] 免重启热装 Root TUN 路由模块 (root-tun-route)")
                print("  [b] 免重启热装 签发机推送模块 (keybox-webdav-push)")
                print("  [c] 免重启热装 接收机拉取模块 (keybox-webdav-pull)")
                print("  [d] 打包全部三个可刷入 zip 至 .local/ (tun + push + pull)")
                sub = input("请选择 [a/b/c/d]: ").strip().lower()
                if sub == "a":
                    cmd_tun_route(device, remove=False)
                elif sub == "b":
                    cmd_install_module(device, "push")
                elif sub == "c":
                    cmd_install_module(device, "pull")
                elif sub == "d":
                    cmd_build_modules()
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
    sub_common.add_argument("--non-interactive", action="store_true", default=argparse.SUPPRESS, help="非交互模式")
    sub_common.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS, help="打印执行的底层 adb 命令")

    parser = argparse.ArgumentParser(
        prog="pi_tool.py",
        description="Android Play Integrity 电脑端一键 ADB 管理工具（不带子命令直接进入交互菜单）。",
    )
    parser.add_argument("-s", "--serial", default=None, help="指定 ADB 设备序列号（多设备时跳过交互选择）")
    parser.add_argument("--adb", default=None, help="手动指定 adb 可执行文件路径")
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

    p_bm = sub.add_parser("build-modules", parents=[sub_common], help="离线打包三个 KSU/Magisk 模块 zip（tun + push + pull）")
    p_bm.add_argument("--out-dir", help="输出目录（默认 .local/）")
    p_bm.add_argument("--only", choices=["tun", "push", "pull"], help="仅打包其中某一个模块")

    p_im = sub.add_parser("install-module", parents=[sub_common], help="免重启热装模块到已连接手机")
    p_im.add_argument("kind", choices=["tun", "push", "pull"], help="tun=Root TUN 路由 | push=签发机推送 | pull=接收机拉取")

    sub.add_parser("reload-gms", parents=[sub_common], help="清理 TEE 持久密钥与 GMS DroidGuard 缓存并重启 GMS / Play 商店")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    configure_console_utf8()
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "build-modules":
            kinds = [args.only] if args.only else ["tun", "push", "pull"]
            cmd_build_modules(out_dir=args.out_dir, kinds=kinds)
            return 0

        adb_path = find_adb(args.adb)
        adb = AdbClient(adb_path, verbose=args.verbose)

        if not args.command:
            run_interactive_menu(adb, initial_serial=args.serial)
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
        elif args.command == "install-module":
            cmd_install_module(device, args.kind)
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
