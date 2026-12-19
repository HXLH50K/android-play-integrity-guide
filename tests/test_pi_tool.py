import base64
import datetime
import os
import sys
import tempfile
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

    def test_webdav_config_rejects_placeholders(self) -> None:
        example = pt.REPO_ROOT / "scripts" / "keybox_sync.conf.example"
        with self.assertRaises(pt.ToolError) as ctx:
            pt.load_webdav_config(str(example))
        self.assertIn("占位符", str(ctx.exception))

    def test_webdav_config_parses_valid_file(self) -> None:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, suffix=".conf") as fh:
            fh.write(
                'WEBDAV_URL="https://nas.myhome.test/keybox.xml"\n'
                'WEBDAV_USER="alice"\n'
                "WEBDAV_PASS='s3cr3t'\n"
                "RENEW_INTERVAL_DAYS=12\n"
            )
            tmp_path = fh.name
        try:
            cfg = pt.load_webdav_config(tmp_path)
            self.assertEqual(cfg.url, "https://nas.myhome.test/keybox.xml")
            self.assertEqual(cfg.user, "alice")
            self.assertEqual(cfg.password, "s3cr3t")
            self.assertEqual(cfg.renew_interval_days, 12)
        finally:
            os.unlink(tmp_path)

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

    def test_build_module_zip_generic_and_embedded(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            generic_zip = Path(td) / "generic.zip"
            pt.build_module_zip(generic_zip, embed_config=None)
            with zipfile.ZipFile(generic_zip, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("META-INF/com/google/android/update-binary", names)
                self.assertIn("module.prop", names)
                self.assertIn("service.sh", names)
                self.assertIn("action.sh", names)
                self.assertIn("sync.sh", names)
                self.assertIn("webroot/index.html", names)
                self.assertNotIn("keybox_sync.conf", names)
                for n in names:
                    self.assertNotIn(b"\r", zf.read(n), f"CR found in zip entry {n}")
                sync_mode = (zf.getinfo("sync.sh").external_attr >> 16) & 0o777
                self.assertEqual(sync_mode, 0o755)

            cfg = pt.WebDavConfig(url="https://dav.test/kb.xml", user="u", password="p$1")
            priv_zip = Path(td) / "private.zip"
            pt.build_module_zip(priv_zip, embed_config=pt.render_device_conf(cfg, role="issuer"))
            with zipfile.ZipFile(priv_zip, "r") as zf:
                self.assertIn("keybox_sync.conf", zf.namelist())
                conf_text = zf.read("keybox_sync.conf").decode("utf-8")
                self.assertIn("ROLE=issuer", conf_text)
                self.assertIn("WEBDAV_PASS=p$1", conf_text)

    def test_hot_deploy_module_pushes_files_and_starts_daemon(self) -> None:
        pushed = []
        cmds = []

        dev = pt.Device(pt.AdbClient("adb"), pt.AdbDeviceEntry("SER1", "device"))
        cfg = pt.WebDavConfig(url="https://dav.test/kb.xml", user="u", password="p")
        with (
            mock.patch.object(dev, "push_root_file", side_effect=lambda data, path, mode="644", **kw: pushed.append((path, mode))),
            mock.patch.object(dev, "root_shell", side_effect=lambda cmd, timeout=30: (cmds.append(cmd), pt.RunResult(0, "ok", ""))[1]),
        ):
            pt.hot_deploy_module(dev, cfg, role="consumer", run_now=True)

        paths = dict(pushed)
        self.assertEqual(paths["/data/adb/keybox_sync.conf"], "600")
        self.assertEqual(paths[f"{pt.MODULE_REMOTE_DIR}/service.sh"], "755")
        self.assertEqual(paths[f"{pt.MODULE_REMOTE_DIR}/action.sh"], "755")
        self.assertEqual(paths[f"{pt.MODULE_REMOTE_DIR}/webroot/index.html"], "644")
        self.assertTrue(any(f"{pt.MODULE_REMOTE_DIR}/service.sh" in c for c in cmds))
        self.assertTrue(any(f"{pt.MODULE_REMOTE_DIR}/sync.sh" in c for c in cmds))


if __name__ == "__main__":
    unittest.main()
