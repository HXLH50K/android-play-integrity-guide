from __future__ import annotations

import base64
import datetime
import hashlib
import http.server
import io
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import pi_tool as pt


def _der_tlv(tag: int, content: bytes) -> bytes:
    n = len(content)
    if n < 0x80:
        length = bytes([n])
    else:
        len_bytes = n.to_bytes((n.bit_length() + 7) // 8, "big")
        length = bytes([0x80 | len(len_bytes)]) + len_bytes
    return bytes([tag]) + length + content


def _make_minimal_cert_pem(not_before: bytes, not_after: bytes, time_tag: int = 0x17) -> str:
    # Minimal X.509 DER structure sufficient for Validity parsing:
    # Certificate ::= SEQUENCE { tbsCertificate SEQUENCE { [0] v3, serial, sigAlg, issuer, validity } }
    version = _der_tlv(0xA0, _der_tlv(0x02, b"\x02"))
    serial = _der_tlv(0x02, b"\x01")
    sig_alg = _der_tlv(0x30, b"")
    issuer = _der_tlv(0x30, b"")
    validity = _der_tlv(0x30, _der_tlv(time_tag, not_before) + _der_tlv(time_tag, not_after))
    tbs = _der_tlv(0x30, version + serial + sig_alg + issuer + validity)
    cert_der = _der_tlv(0x30, tbs)
    b64 = base64.encodebytes(cert_der).decode("ascii").strip()
    return f"-----BEGIN CERTIFICATE-----\n{b64}\n-----END CERTIFICATE-----"


def _make_keybox_xml(not_after: bytes = b"300101000000Z", time_tag: int = 0x17) -> bytes:
    pem_cert = _make_minimal_cert_pem(b"250101000000Z", not_after, time_tag=time_tag)
    xml = f"""<?xml version="1.0"?>
<AndroidAttestation>
  <NumberOfKeyboxes>1</NumberOfKeyboxes>
  <Keybox DeviceID="test">
    <Key algorithm="ecdsa">
      <PrivateKey format="pem">
-----BEGIN EC PRIVATE KEY-----
MHcCAQEEIA==
-----END EC PRIVATE KEY-----
      </PrivateKey>
      <CertificateChain>
        <NumberOfCertificates>1</NumberOfCertificates>
        <Certificate format="pem">
{pem_cert}
        </Certificate>
      </CertificateChain>
    </Key>
  </Keybox>
</AndroidAttestation>
"""
    return xml.encode("utf-8")


class AdbDiscoveryTests(unittest.TestCase):
    def test_explicit_missing_adb_raises(self) -> None:
        with self.assertRaises(pt.ToolError) as ctx:
            pt.find_adb("C:/nonexistent/path/adb.exe")
        self.assertIn("指定的 adb 路径不存在", str(ctx.exception))

    def test_missing_adb_everywhere_raises_actionable_error(self) -> None:
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch("shutil.which", return_value=None),
            mock.patch.object(Path, "is_file", return_value=False),
        ):
            with self.assertRaises(pt.ToolError) as ctx:
                pt.find_adb()
        self.assertIn("未检测到 adb", str(ctx.exception))


class DeviceSelectionTests(unittest.TestCase):
    def _client_with_output(self, devices_out: str, prop_map=None) -> pt.AdbClient:
        prop_map = prop_map or {}

        def fake_runner(cmd, timeout):
            if cmd[1:3] == ["devices", "-l"]:
                return pt.RunResult(0, devices_out, "")
            if "-s" in cmd and "shell" in cmd:
                serial = cmd[cmd.index("-s") + 1]
                return pt.RunResult(0, prop_map.get(serial, ""), "")
            return pt.RunResult(1, "", "unexpected")

        return pt.AdbClient("adb", runner=fake_runner)

    def test_no_devices_raises(self) -> None:
        adb = self._client_with_output("List of devices attached\n\n")
        with self.assertRaises(pt.ToolError) as ctx:
            pt.select_device(adb)
        self.assertIn("未检测到任何 ADB 设备", str(ctx.exception))

    def test_unauthorized_only_gives_specific_hint(self) -> None:
        out = "List of devices attached\nSER123 unauthorized usb:1-1\n"
        adb = self._client_with_output(out)
        with self.assertRaises(pt.ToolError) as ctx:
            pt.select_device(adb)
        self.assertIn("始终允许 USB 调试", str(ctx.exception))

    def test_single_ready_device_auto_selected(self) -> None:
        out = "List of devices attached\nSER123 device model:23127PN0CC device:houji\n"
        adb = self._client_with_output(out, {"SER123": "M=Xiaomi 14\nD=23127PN0CC\nV=15\n"})
        entry = pt.select_device(adb, non_interactive=True)
        self.assertEqual(entry.serial, "SER123")
        self.assertEqual(entry.market_name, "Xiaomi 14")
        self.assertEqual(entry.android_version, "15")

    def test_multiple_devices_non_interactive_fails_with_hint(self) -> None:
        out = (
            "List of devices attached\n"
            "SER1 device model:Mi14 device:houji\n"
            "SER2 device model:Mi17 device:newdev\n"
        )
        adb = self._client_with_output(out)
        with self.assertRaises(pt.ToolError) as ctx:
            pt.select_device(adb, non_interactive=True)
        self.assertEqual(ctx.exception.exit_code, 2)
        self.assertIn("SER1", str(ctx.exception))
        self.assertIn("SER2", str(ctx.exception))
        self.assertIn("-s <serial>", str(ctx.exception))

    def test_multiple_devices_interactive_picker(self) -> None:
        out = (
            "List of devices attached\n"
            "SER1 device model:Mi14 device:houji\n"
            "SER2 device model:Mi17 device:newdev\n"
        )
        adb = self._client_with_output(out)
        with mock.patch("pi_tool.is_interactive_stdin", return_value=True):
            entry = pt.select_device(adb, non_interactive=False, input_fn=lambda _: "2")
        self.assertEqual(entry.serial, "SER2")

    def test_explicit_serial_selects_target(self) -> None:
        out = (
            "List of devices attached\n"
            "SER1 device model:Mi14\n"
            "SER2 device model:Mi17\n"
        )
        adb = self._client_with_output(out)
        entry = pt.select_device(adb, serial="SER1", non_interactive=True)
        self.assertEqual(entry.serial, "SER1")

    def test_parse_no_permissions_state(self) -> None:
        out = "List of devices attached\nSER9 no permissions (user in plugdev group)\n"
        entries = pt.parse_adb_devices(out)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0].state, "no_permissions")


class RootCheckTests(unittest.TestCase):
    def _make_device(self, handler) -> pt.Device:
        adb = pt.AdbClient("adb", runner=handler)
        return pt.Device(adb, pt.AdbDeviceEntry(serial="SER1", state="device"))

    def test_direct_uid0_root(self) -> None:
        def runner(cmd, timeout):
            if cmd[-1] == "id -u":
                return pt.RunResult(0, "0\n", "")
            return pt.RunResult(1, "", "")

        dev = self._make_device(runner)
        self.assertEqual(dev.ensure_root(), "direct")

    def test_su_c_root(self) -> None:
        def runner(cmd, timeout):
            if cmd[-1] == "id -u":
                return pt.RunResult(0, "2000\n", "")
            if cmd[-1] == "su -c id":
                return pt.RunResult(0, "uid=0(root) gid=0(root)\n", "")
            return pt.RunResult(1, "", "")

        dev = self._make_device(runner)
        self.assertEqual(dev.ensure_root(), "su_c")

    def test_su_0_fallback(self) -> None:
        def runner(cmd, timeout):
            if cmd[-1] == "id -u":
                return pt.RunResult(0, "2000\n", "")
            if cmd[-1] == "su -c id":
                return pt.RunResult(1, "", "invalid option -c")
            if cmd[-1] == "su 0 id":
                return pt.RunResult(0, "uid=0(root)\n", "")
            return pt.RunResult(1, "", "")

        dev = self._make_device(runner)
        self.assertEqual(dev.ensure_root(), "su_0")

    def test_no_root_gives_clear_guidance(self) -> None:
        def runner(cmd, timeout):
            if cmd[-1] == "id -u":
                return pt.RunResult(0, "2000\n", "")
            if "su" in cmd[-1]:
                return pt.RunResult(127, "", "sh: su: inaccessible or not found")
            return pt.RunResult(1, "", "")

        dev = self._make_device(runner)
        with self.assertRaises(pt.ToolError) as ctx:
            dev.ensure_root()
        self.assertIn("Shell", str(ctx.exception))
        self.assertIn("KernelSU", str(ctx.exception))


class KeyboxAndConfigTests(unittest.TestCase):
    def test_valid_keybox_utctime_and_generalized_time(self) -> None:
        kb = _make_keybox_xml(b"300615120000Z", time_tag=0x17)
        info = pt.validate_keybox_xml(kb)
        self.assertEqual(info.cert_count, 1)
        self.assertEqual(info.key_count, 1)
        self.assertEqual(
            info.earliest_not_after,
            datetime.datetime(2030, 6, 15, 12, 0, 0, tzinfo=datetime.timezone.utc),
        )

        kb_gen = _make_keybox_xml(b"20510102030405Z", time_tag=0x18)
        info_gen = pt.validate_keybox_xml(kb_gen)
        self.assertEqual(
            info_gen.earliest_not_after,
            datetime.datetime(2051, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
        )

    def test_invalid_keybox_rejected(self) -> None:
        with self.assertRaises(pt.ToolError):
            pt.validate_keybox_xml(b"<NotAttestation/>")
        with self.assertRaises(pt.ToolError):
            pt.validate_keybox_xml(b"<AndroidAttestation><broken></AndroidAttestation>")
        with self.assertRaises(pt.ToolError):
            pt.validate_keybox_xml(b"<AndroidAttestation>no pem here</AndroidAttestation>")

    def test_merge_target_txt_preserves_user_entries_and_upgrades_gms(self) -> None:
        existing = "# my apps\ncom.example.bank!\ncom.google.android.gms\n"
        merged, changes = pt.merge_target_txt(existing)
        self.assertIn("# my apps", merged)
        self.assertIn("com.example.bank!", merged)
        self.assertIn("com.google.android.gms!", merged)
        self.assertIn("com.google.android.gsf!", merged)
        self.assertIn("com.android.vending!", merged)
        self.assertIn("gr.nikolasspyr.integritycheck", merged)
        self.assertTrue(any("com.google.android.gms -> com.google.android.gms!" in c for c in changes))

        merged2, changes2 = pt.merge_target_txt(merged)
        self.assertEqual(changes2, [])
        self.assertEqual(merged2, merged)

    def test_normalize_lf(self) -> None:
        self.assertEqual(pt.normalize_lf_bytes(b"#!/system/bin/sh\r\necho hi\r\n"), b"#!/system/bin/sh\necho hi\n")

    def test_sync_usb_requires_two_devices(self) -> None:
        adb = pt.AdbClient(
            "adb",
            runner=lambda cmd, t: pt.RunResult(0, "List of devices attached\nSER1 device\n", ""),
        )
        with self.assertRaises(pt.ToolError) as ctx:
            pt.cmd_sync_usb(adb, non_interactive=True)
        self.assertIn("至少需要连接 2 台", str(ctx.exception))

    def test_install_keybox_skips_when_hash_unchanged(self) -> None:
        kb = _make_keybox_xml()
        dev = pt.Device(pt.AdbClient("adb"), pt.AdbDeviceEntry("SER1", "device"))
        with (
            mock.patch.object(dev, "pull_root_file", return_value=kb),
            mock.patch.object(dev, "push_root_file") as mock_push,
        ):
            changed = pt.install_keybox_bytes(dev, kb, target_path=pt.TRICKY_KEYBOX, reload_gms=False)
        self.assertFalse(changed)
        mock_push.assert_not_called()

    def test_global_flags_accepted_before_and_after_subcommand(self) -> None:
        parser = pt.build_parser()
        a1 = parser.parse_args(["-s", "SER1", "doctor", "--no-net"])
        a2 = parser.parse_args(["doctor", "-s", "SER1", "--non-interactive", "--no-net"])
        self.assertEqual(a1.serial, "SER1")
        self.assertFalse(a1.non_interactive)
        self.assertEqual(a2.serial, "SER1")
        self.assertTrue(a2.non_interactive)

    def test_build_all_three_module_zips(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            built = pt.cmd_build_modules(out_dir=td)
            self.assertEqual(len(built), 3)
            for kind, expected_script, expect_webui in (
                ("tun", "route.sh", False),
                ("push", "push.sh", True),
                ("pull", "pull.sh", True),
            ):
                zp = Path(td) / pt.MODULE_SPECS[kind]["zip"]
                self.assertTrue(zp.is_file())
                with zipfile.ZipFile(zp, "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn("META-INF/com/google/android/update-binary", names)
                    self.assertIn("module.prop", names)
                    self.assertIn("service.sh", names)
                    self.assertIn("action.sh", names)
                    self.assertIn(expected_script, names)
                    if expect_webui:
                        self.assertIn("webroot/index.html", names)
                    else:
                        self.assertNotIn("webroot/index.html", names)
                    for n in names:
                        self.assertNotIn(b"\r", zf.read(n), f"CR found in {kind} zip entry {n}")
                    mode = (zf.getinfo(expected_script).external_attr >> 16) & 0o777
                    self.assertEqual(mode, 0o755)

    def test_install_module_hot_deploys_and_starts_service(self) -> None:
        for kind, mod_id, script_name in (
            ("tun", "root_tun_route", "route.sh"),
            ("push", "keybox_webdav_push", "push.sh"),
            ("pull", "keybox_webdav_pull", "pull.sh"),
        ):
            adb_calls = []
            cmds = []

            def fake_run(args, timeout=30):
                adb_calls.append(list(args))
                return pt.RunResult(0, "", "")

            adb = pt.AdbClient("adb")
            dev = pt.Device(adb, pt.AdbDeviceEntry("SER1", "device"))
            with (
                mock.patch.object(adb, "run", side_effect=fake_run),
                mock.patch.object(dev, "root_shell", side_effect=lambda cmd, timeout=30: (cmds.append(cmd), pt.RunResult(0, "ok", ""))[1]),
            ):
                pt.cmd_install_module(dev, kind)

            self.assertEqual(len(adb_calls), 1)
            self.assertEqual(adb_calls[0][2], "push")
            self.assertEqual(len(cmds), 1)
            remote_dir = f"/data/adb/modules/{mod_id}"
            self.assertIn("/system/bin/tar -xf ", cmds[0])
            self.assertIn(f"{remote_dir}/{script_name}", cmds[0])
            self.assertIn(f"/system/bin/sh {remote_dir}/service.sh", cmds[0])
            conflict_id = pt.MODULE_SPECS[kind]["conflicts"]
            if conflict_id:
                self.assertIn(f"/data/adb/modules/{conflict_id}", cmds[0])
                self.assertIn(f"/data/adb/modules_update/{conflict_id}", cmds[0])
            else:
                self.assertNotIn("CONFLICT:", cmds[0])

    def test_install_module_rejects_conflicting_push_pull(self) -> None:
        for kind, conflict_id in (
            ("push", "keybox_webdav_pull"),
            ("pull", "keybox_webdav_push"),
        ):
            adb = pt.AdbClient("adb")
            dev = pt.Device(adb, pt.AdbDeviceEntry("SER1", "device"))
            with (
                mock.patch.object(adb, "run", return_value=pt.RunResult(0, "", "")),
                mock.patch.object(
                    dev,
                    "root_shell",
                    return_value=pt.RunResult(2, "", f"CONFLICT:{conflict_id}\n"),
                ),
            ):
                with self.assertRaises(pt.ToolError) as ctx:
                    pt.cmd_install_module(dev, kind)
            self.assertIn(conflict_id, str(ctx.exception))
            self.assertIn("禁止同时安装", str(ctx.exception))

    def test_doctor_warns_when_push_and_pull_both_active(self) -> None:
        report = pt.DeviceReport(
            serial="SER1",
            model="Xiaomi 14",
            device_codename="houji",
            android_version="15",
            kernel="6.1",
            root_manager="KernelSU",
            root_mode="su_c",
            modules={
                "tricky_store": "TEESimulator-RS",
                "playintegrityfix": "PIF",
                "keybox_webdav_push": "Keybox WebDAV Push",
                "keybox_webdav_pull": "Keybox WebDAV Pull",
            },
            tee_backends=["TEESimulator-RS (tricky_store)"],
            has_pif=True,
            tun_script_installed=True,
            target_txt_exists=True,
        )
        dev = pt.Device(pt.AdbClient("adb"), pt.AdbDeviceEntry("SER1", "device"))
        buf = io.StringIO()
        with (
            mock.patch("pi_tool.inspect_device", return_value=report),
            mock.patch("sys.stdout", buf),
        ):
            pt.cmd_doctor(dev, check_net=False)
        self.assertIn("keybox_webdav_push 与 keybox_webdav_pull", buf.getvalue())


def _find_posix_sh() -> str | None:
    if os.name == "nt":
        for cand in (
            r"C:\Program Files\Git\usr\bin\sh.exe",
            r"C:\Program Files\Git\bin\sh.exe",
        ):
            if os.path.isfile(cand):
                return cand
    return shutil.which("sh")


def _to_posix_path(path: Path) -> str:
    s = str(path.resolve())
    if os.name == "nt" and len(s) >= 2 and s[1] == ":":
        return f"/{s[0].lower()}{s[2:].replace(os.sep, '/')}"
    return s


class _MockWebDavServer:
    """Minimal in-memory WebDAV server for end-to-end push.sh & pull.sh tests."""

    def __init__(self, propfind_mode: str = "jianguoyun") -> None:
        self.propfind_mode = propfind_mode  # "jianguoyun" | "nextcloud_inline" | "unsupported_405"
        self.dirs = {"/dav"}
        self.files: dict[str, dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.next_mtime: str | None = None
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _record(self):
                parent.requests.append((self.command, self.path))

            def do_MKCOL(self):
                self._record()
                p = self.path.rstrip("/")
                parent.dirs.add(p)
                self.send_response(201)
                self.end_headers()

            def do_PUT(self):
                self._record()
                parent_dir = self.path.rsplit("/", 1)[0] or "/"
                if parent_dir not in parent.dirs:
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                mtime = parent.next_mtime or "Sat, 19 Dec 2026 05:30:00 GMT"
                etag = f'"{hashlib.md5(body).hexdigest()[:12]}"'
                parent.files[self.path] = {"body": body, "mtime": mtime, "etag": etag}
                self.send_response(201)
                self.send_header("ETag", etag)
                self.end_headers()

            def do_PROPFIND(self):
                self._record()
                if parent.propfind_mode == "unsupported_405":
                    self.send_response(405)
                    self.end_headers()
                    return
                dir_path = self.path.rstrip("/")
                if dir_path not in parent.dirs:
                    self.send_response(404)
                    self.end_headers()
                    return
                prefix = dir_path + "/"
                if parent.propfind_mode == "nextcloud_inline":
                    parts = [
                        '<?xml version="1.0" encoding="utf-8"?>',
                        '<D:multistatus xmlns:D="DAV:" xmlns:s="http://example.com/ns">',
                        f'<D:response xmlns:lp1="DAV:"><D:href>{prefix}</D:href>'
                        '<D:propstat><D:prop><D:resourcetype><D:collection/></D:resourcetype></D:prop>'
                        '<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>',
                        f'<D:response><D:href>{prefix}notes.txt</D:href>'
                        '<D:propstat><D:prop><D:getlastmodified>Wed, 30 Dec 2026 23:59:59 GMT</D:getlastmodified></D:prop>'
                        '<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>',
                    ]
                    for path, meta in parent.files.items():
                        if not path.startswith(prefix) or "/" in path[len(prefix):]:
                            continue
                        etag_xml = meta["etag"].replace('"', "&quot;")
                        parts.append(
                            f'<D:response xmlns:s="http://ns.test/x"><D:href>{path}</D:href>'
                            f'<D:propstat><D:prop><D:getlastmodified>{meta["mtime"]}</D:getlastmodified>'
                            f'<D:getetag>{etag_xml}</D:getetag><D:resourcetype/></D:prop>'
                            '<D:status>HTTP/1.1 200 OK</D:status></D:propstat>'
                            '<D:propstat><D:prop><D:getetag/></D:prop>'
                            '<D:status>HTTP/1.1 404 Not Found</D:status></D:propstat></D:response>'
                        )
                    parts.append("</D:multistatus>")
                    xml_bytes = "".join(parts).encode("utf-8")
                else:
                    lines = [
                        '<?xml version="1.0" encoding="utf-8"?>',
                        '<d:multistatus xmlns:d="DAV:" xmlns:s="http://ns.jianguoyun.com">',
                        f'  <d:response><d:href>{prefix}</d:href><d:propstat><d:prop>'
                        '<d:resourcetype><d:collection/></d:resourcetype></d:prop>'
                        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
                        f'  <d:response><d:href>{prefix}keybox-folder.xml</d:href><d:propstat><d:prop>'
                        '<d:getlastmodified>Thu, 31 Dec 2026 23:59:59 GMT</d:getlastmodified>'
                        '<d:resourcetype><d:collection /></d:resourcetype></d:prop>'
                        '<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>',
                    ]
                    for path, meta in parent.files.items():
                        if not path.startswith(prefix) or "/" in path[len(prefix):]:
                            continue
                        lines.append(
                            f'  <d:response>\n'
                            f'    <d:href>{path}</d:href>\n'
                            f'    <d:propstat>\n'
                            f'      <d:prop>\n'
                            f'        <d:getlastmodified>{meta["mtime"]}</d:getlastmodified>\n'
                            f'        <d:getetag>{meta["etag"]}</d:getetag>\n'
                            f'        <d:resourcetype/>\n'
                            f'      </d:prop>\n'
                            f'      <d:status>HTTP/1.1 200 OK</d:status>\n'
                            f'    </d:propstat>\n'
                            f'  </d:response>'
                        )
                    lines.append("</d:multistatus>")
                    xml_bytes = "\n".join(lines).encode("utf-8")
                self.send_response(207)
                self.send_header("Content-Type", "application/xml; charset=utf-8")
                self.send_header("Content-Length", str(len(xml_bytes)))
                self.end_headers()
                self.wfile.write(xml_bytes)

            def do_GET(self):
                self._record()
                meta = parent.files.get(self.path)
                if not meta:
                    self.send_response(404)
                    self.end_headers()
                    return
                if self.headers.get("If-None-Match") == meta["etag"]:
                    self.send_response(304)
                    self.send_header("ETag", meta["etag"])
                    self.end_headers()
                    return
                body = meta["body"]
                self.send_response(200)
                self.send_header("ETag", meta["etag"])
                self.send_header("Last-Modified", meta["mtime"])
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}/dav/"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


class WebDavModuleShellTests(unittest.TestCase):
    SH = _find_posix_sh()

    def setUp(self) -> None:
        if not self.SH:
            self.skipTest("POSIX sh not available")
        self.td = Path(tempfile.mkdtemp(prefix="kb_sh_test_"))
        self.addCleanup(shutil.rmtree, self.td, True)

    def _make_mock_getprop(self, name: str, device: str, serial: str) -> Path:
        bindir = self.td / f"bin_{name}"
        bindir.mkdir(parents=True, exist_ok=True)
        script = bindir / "getprop"
        script.write_text(
            "#!/bin/sh\n"
            'case "$1" in\n'
            f'  ro.product.device) echo "{device}" ;;\n'
            f'  ro.serialno) echo "{serial}" ;;\n'
            'esac\n',
            encoding="utf-8",
            newline="\n",
        )
        os.chmod(script, 0o755)
        return bindir

    def _run_sh(self, args: list[str], extra_env: dict[str, str], mock_bin: Path | None = None) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        # Keep Git usr/bin on PATH so curl/sha256sum/sed/tr are consistent on Windows
        sh_dir = str(Path(self.SH).parent)
        path_parts = []
        if mock_bin is not None:
            path_parts.append(str(mock_bin))
        path_parts.append(sh_dir)
        path_parts.append(env.get("PATH", ""))
        env["PATH"] = os.pathsep.join(p for p in path_parts if p)
        env.update(extra_env)
        return subprocess.run(
            [self.SH, *args],
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    def test_multi_push_isolation_and_pull_propfind_picks_latest(self) -> None:
        srv = _MockWebDavServer("jianguoyun")
        self.addCleanup(srv.close)

        push_sh = _to_posix_path(pt.MODULES_SRC_DIR / "keybox-webdav-push" / "push.sh")
        pull_sh = _to_posix_path(pt.MODULES_SRC_DIR / "keybox-webdav-pull" / "pull.sh")
        tmp_dir = self.td / "tmp"
        tmp_dir.mkdir()

        # Legacy keybox.xml exists from older v1.0.0 setup
        kb_legacy = _make_keybox_xml(b"280101000000Z")
        srv.dirs.add("/dav/keybox")
        srv.files["/dav/keybox/keybox.xml"] = {
            "body": kb_legacy,
            "mtime": "Fri, 18 Dec 2026 01:00:00 GMT",
            "etag": '"legacy001"',
        }

        def make_push_env(tag: str, kb_path: Path) -> tuple[dict[str, str], Path]:
            d = self.td / f"push_{tag}"
            d.mkdir()
            conf = d / "push.conf"
            conf.write_text(
                f"WEBDAV_BASE_URL={srv.base_url}\n"
                "WEBDAV_DIR=keybox\n"
                "WEBDAV_USER=u\n"
                "WEBDAV_PASS=p\n"
                "NETWORK_MODE=system\n"
                f"KEYBOX_PATH={_to_posix_path(kb_path)}\n",
                encoding="utf-8",
                newline="\n",
            )
            prop = d / "module.prop"
            prop.write_text("id=keybox_webdav_push\ndescription=init\n", encoding="utf-8", newline="\n")
            env = {
                "KB_CONF": _to_posix_path(conf),
                "KB_STATE_FILE": _to_posix_path(d / "state.sha256"),
                "KB_ID_FILE": _to_posix_path(d / "id"),
                "KB_LOG_FILE": _to_posix_path(d / "push.log"),
                "KB_LOCK_DIR": _to_posix_path(d / "lock"),
                "KB_PROP_FILE": _to_posix_path(prop),
                "KB_CONFLICT_DIR": _to_posix_path(self.td / "no_conflict"),
                "KB_TMP_DIR": _to_posix_path(tmp_dir),
            }
            return env, prop

        kb_a1 = _make_keybox_xml(b"300101000000Z")
        kb_b1 = _make_keybox_xml(b"310101000000Z")
        kb_a2 = _make_keybox_xml(b"320101000000Z")

        kb_a_path = self.td / "kb_a.xml"
        kb_b_path = self.td / "kb_b.xml"
        kb_a_path.write_bytes(kb_a1)
        kb_b_path.write_bytes(kb_b1)

        bin_a = self._make_mock_getprop("a", "houji", "SER-AAA-111")
        bin_b = self._make_mock_getprop("b", "garnet", "SER-BBB-222")
        env_a, _ = make_push_env("a", kb_a_path)
        env_b, _ = make_push_env("b", kb_b_path)

        # Verify --device-id matches <device>-<6hex>
        id_a = self._run_sh([push_sh, "--device-id"], env_a, bin_a)
        id_b = self._run_sh([push_sh, "--device-id"], env_b, bin_b)
        self.assertEqual(id_a.returncode, 0, id_a.stderr)
        self.assertEqual(id_b.returncode, 0, id_b.stderr)
        dev_a = id_a.stdout.strip()
        dev_b = id_b.stdout.strip()
        self.assertRegex(dev_a, r"^houji-[0-9a-f]{6}$")
        self.assertRegex(dev_b, r"^garnet-[0-9a-f]{6}$")

        # Device A pushes -> keybox-houji-xxxxxx.xml
        srv.next_mtime = "Sat, 19 Dec 2026 10:00:00 GMT"
        r = self._run_sh([push_sh], env_a, bin_a)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"/dav/keybox/keybox-{dev_a}.xml", srv.files)

        # Second push on Device A with unchanged file -> 0 HTTP requests
        req_before = len(srv.requests)
        r = self._run_sh([push_sh], env_a, bin_a)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(srv.requests), req_before)

        # Device B pushes newer file -> separate filename, does NOT overwrite Device A
        srv.next_mtime = "Sun, 20 Dec 2026 08:15:30 GMT"
        r = self._run_sh([push_sh], env_b, bin_b)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"/dav/keybox/keybox-{dev_b}.xml", srv.files)
        self.assertEqual(srv.files[f"/dav/keybox/keybox-{dev_a}.xml"]["body"], kb_a1)
        self.assertEqual(srv.files[f"/dav/keybox/keybox-{dev_b}.xml"]["body"], kb_b1)

        # Pull device polls -> should pick newest (Device B)
        pull_dir = self.td / "pull"
        pull_dir.mkdir()
        pull_target = pull_dir / "local_keybox.xml"
        pull_state = pull_dir / "pull.state"
        pull_conf = pull_dir / "pull.conf"
        pull_conf.write_text(
            f"WEBDAV_BASE_URL={srv.base_url}\n"
            "WEBDAV_DIR=keybox\n"
            "WEBDAV_USER=u\n"
            "WEBDAV_PASS=p\n"
            "NETWORK_MODE=system\n"
            f"KEYBOX_PATH={_to_posix_path(pull_target)}\n",
            encoding="utf-8",
            newline="\n",
        )
        pull_prop = pull_dir / "module.prop"
        pull_prop.write_text("id=keybox_webdav_pull\ndescription=init\n", encoding="utf-8", newline="\n")
        pull_env = {
            "KB_CONF": _to_posix_path(pull_conf),
            "KB_STATE_FILE": _to_posix_path(pull_state),
            "KB_LEGACY_ETAG_FILE": _to_posix_path(pull_dir / "legacy.etag"),
            "KB_LOG_FILE": _to_posix_path(pull_dir / "pull.log"),
            "KB_LOCK_DIR": _to_posix_path(pull_dir / "lock"),
            "KB_PROP_FILE": _to_posix_path(pull_prop),
            "KB_CONFLICT_DIR": _to_posix_path(self.td / "no_conflict"),
            "KB_TMP_DIR": _to_posix_path(tmp_dir),
        }

        r = self._run_sh([pull_sh], pull_env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(pull_target.read_bytes(), kb_b1)
        state_text = pull_state.read_text(encoding="utf-8")
        self.assertIn(f"SOURCE_FILE=keybox-{dev_b}.xml", state_text)
        self.assertIn(f"SOURCE_ID={dev_b}", state_text)
        self.assertIn("REMOTE_COUNT=3", state_text)

        # Second pull when nothing changed -> PROPFIND only, zero GET requests
        srv.requests.clear()
        r = self._run_sh([pull_sh], pull_env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([m for m, _ in srv.requests], ["PROPFIND"])

        # Device A rotates keybox (newer than Device B) -> pull switches to Device A
        kb_a_path.write_bytes(kb_a2)
        srv.next_mtime = "Mon, 21 Dec 2026 09:05:00 GMT"
        r = self._run_sh([push_sh], env_a, bin_a)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        r = self._run_sh([pull_sh], pull_env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(pull_target.read_bytes(), kb_a2)
        state_text = pull_state.read_text(encoding="utf-8")
        self.assertIn(f"SOURCE_FILE=keybox-{dev_a}.xml", state_text)
        self.assertIn(f"SOURCE_ID={dev_a}", state_text)

    def test_pull_propfind_inline_xml_and_405_fallback(self) -> None:
        pull_sh = _to_posix_path(pt.MODULES_SRC_DIR / "keybox-webdav-pull" / "pull.sh")
        tmp_dir = self.td / "tmp_edge"
        tmp_dir.mkdir()

        # 1) Single-line Nextcloud-style XML with &quot; ETag, 404 propstat, ISO 8601 date
        srv1 = _MockWebDavServer("nextcloud_inline")
        self.addCleanup(srv1.close)
        srv1.dirs.add("/dav/keybox")
        kb_old = _make_keybox_xml(b"290101000000Z")
        kb_new = _make_keybox_xml(b"330101000000Z")
        srv1.files["/dav/keybox/keybox-old-111111.xml"] = {
            "body": kb_old,
            "mtime": "2026-12-28T10:00:00Z",
            "etag": '"oldetag"',
        }
        srv1.files["/dav/keybox/keybox-new-222222.xml"] = {
            "body": kb_new,
            "mtime": "2026-12-29T08:09:08Z",
            "etag": '"newetag"',
        }
        d1 = self.td / "pull_nc"
        d1.mkdir()
        t1 = d1 / "keybox.xml"
        c1 = d1 / "pull.conf"
        c1.write_text(
            f"WEBDAV_BASE_URL={srv1.base_url}\nWEBDAV_DIR=keybox\n"
            f"WEBDAV_USER=u\nWEBDAV_PASS=p\nNETWORK_MODE=system\nKEYBOX_PATH={_to_posix_path(t1)}\n",
            encoding="utf-8",
            newline="\n",
        )
        env1 = {
            "KB_CONF": _to_posix_path(c1),
            "KB_STATE_FILE": _to_posix_path(d1 / "state"),
            "KB_LOG_FILE": _to_posix_path(d1 / "log"),
            "KB_LOCK_DIR": _to_posix_path(d1 / "lock"),
            "KB_PROP_FILE": _to_posix_path(d1 / "module.prop"),
            "KB_CONFLICT_DIR": _to_posix_path(self.td / "no_conflict"),
            "KB_TMP_DIR": _to_posix_path(tmp_dir),
        }
        r1 = self._run_sh([pull_sh], env1)
        self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)
        self.assertEqual(t1.read_bytes(), kb_new)
        self.assertIn('SOURCE_ETAG="newetag"', (d1 / "state").read_text(encoding="utf-8"))

        # Second call hits cache even with &quot;-unescaped ETag -> PROPFIND only
        srv1.requests.clear()
        r1b = self._run_sh([pull_sh], env1)
        self.assertEqual(r1b.returncode, 0, r1b.stdout + r1b.stderr)
        self.assertEqual([m for m, _ in srv1.requests], ["PROPFIND"])

        # 2) Server returns 405 to PROPFIND -> falls back to legacy GET keybox.xml + ETag 304
        srv2 = _MockWebDavServer("unsupported_405")
        self.addCleanup(srv2.close)
        srv2.dirs.add("/dav/keybox")
        srv2.files["/dav/keybox/keybox.xml"] = {
            "body": kb_old,
            "mtime": "Sat, 19 Dec 2026 05:30:00 GMT",
            "etag": '"fb001"',
        }
        d2 = self.td / "pull_405"
        d2.mkdir()
        t2 = d2 / "keybox.xml"
        c2 = d2 / "pull.conf"
        c2.write_text(
            f"WEBDAV_BASE_URL={srv2.base_url}\nWEBDAV_DIR=keybox\n"
            f"WEBDAV_USER=u\nWEBDAV_PASS=p\nNETWORK_MODE=system\nKEYBOX_PATH={_to_posix_path(t2)}\n",
            encoding="utf-8",
            newline="\n",
        )
        env2 = {
            "KB_CONF": _to_posix_path(c2),
            "KB_STATE_FILE": _to_posix_path(d2 / "state"),
            "KB_LOG_FILE": _to_posix_path(d2 / "log"),
            "KB_LOCK_DIR": _to_posix_path(d2 / "lock"),
            "KB_PROP_FILE": _to_posix_path(d2 / "module.prop"),
            "KB_CONFLICT_DIR": _to_posix_path(self.td / "no_conflict"),
            "KB_TMP_DIR": _to_posix_path(tmp_dir),
        }
        r2 = self._run_sh([pull_sh], env2)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertEqual(t2.read_bytes(), kb_old)

        # Second call gets HTTP 304 via If-None-Match
        r2b = self._run_sh([pull_sh], env2)
        self.assertEqual(r2b.returncode, 0, r2b.stdout + r2b.stderr)
        self.assertIn("HTTP 304", r2b.stdout)

    def test_customize_and_runtime_mutual_exclusion(self) -> None:
        mods = self.td / "modules"
        mods_upd = self.td / "modules_update"
        mods.mkdir()
        mods_upd.mkdir()
        dummy_modpath = self.td / "modpath"
        dummy_modpath.mkdir()

        for kind, conflict_id in (
            ("push", "keybox_webdav_pull"),
            ("pull", "keybox_webdav_push"),
        ):
            cust = _to_posix_path(pt.MODULES_SRC_DIR / pt.MODULE_SPECS[kind]["dir"] / "customize.sh")
            cdir = mods / conflict_id
            cdir.mkdir(exist_ok=True)
            cmd = (
                f'ui_print() {{ echo "$1"; }}; MODPATH="{_to_posix_path(dummy_modpath)}"; '
                f'KB_MODULES_ROOT="{_to_posix_path(mods)}" '
                f'KB_MODULES_UPDATE_ROOT="{_to_posix_path(mods_upd)}" '
                f'. "{cust}"'
            )
            # Active conflict -> aborts
            r_block = self._run_sh(["-c", cmd], {})
            self.assertNotEqual(r_block.returncode, 0)
            self.assertIn("Conflict", r_block.stdout + r_block.stderr)

            # Marked for removal -> allowed
            (cdir / "remove").write_text("", encoding="utf-8")
            r_ok = self._run_sh(["-c", cmd], {})
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            shutil.rmtree(cdir)

            # Pending install in modules_update -> aborts
            (mods_upd / conflict_id).mkdir()
            r_upd = self._run_sh(["-c", cmd], {})
            self.assertNotEqual(r_upd.returncode, 0)
            shutil.rmtree(mods_upd / conflict_id)

        # Runtime guard in push.sh and pull.sh
        active_conflict = self.td / "active_conflict"
        active_conflict.mkdir()
        for kind, script_name in (("push", "push.sh"), ("pull", "pull.sh")):
            d = self.td / f"rt_{kind}"
            d.mkdir()
            prop = d / "module.prop"
            prop.write_text("description=init\n", encoding="utf-8", newline="\n")
            script = _to_posix_path(pt.MODULES_SRC_DIR / pt.MODULE_SPECS[kind]["dir"] / script_name)
            r = self._run_sh(
                [script],
                {
                    "KB_CONF": _to_posix_path(d / "missing.conf"),
                    "KB_LOG_FILE": _to_posix_path(d / "run.log"),
                    "KB_LOCK_DIR": _to_posix_path(d / "lock"),
                    "KB_PROP_FILE": _to_posix_path(prop),
                    "KB_CONFLICT_DIR": _to_posix_path(active_conflict),
                    "KB_TMP_DIR": _to_posix_path(d),
                },
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("Conflict", r.stdout)
            self.assertIn("Conflict", prop.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
