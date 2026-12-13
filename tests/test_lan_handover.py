"""LAN tự động zero-config + bàn giao khách + đóng gói (2026-12-13).

Chưa test máy DAH-1017 thật: mock device/connector local kiểm chứng
khung tự dò -> kết nối -> quét -> mặt lạ, chẩn đoán, first-run admin,
đường dẫn dữ liệu đóng gói và logic cập nhật.
"""
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import lan_device, services, updater  # noqa: E402
from app.db import app_data_dir, default_db_path, init_db  # noqa: E402


class LanHandoverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "test.db")
        self.conn = init_db(self.db)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_private_only_and_probe_signature(self):
        self.assertTrue(lan_device.is_private_ip("192.168.1.50"))
        self.assertFalse(lan_device.is_private_ip("8.8.8.8"))
        with self.assertRaises(ValueError):
            lan_device.probe_ip("8.8.8.8")
        def connector(ip, port, timeout):
            return "<title>DAHAHI DAH-1017</title>" if port == 80 else None
        item = lan_device.probe_ip("192.168.1.50", connector=connector)
        self.assertEqual(item["open_ports"], [80])
        self.assertTrue(item["signature"])

    def test_discover_found_not_found_and_ip_change(self):
        def connector(ip, port, timeout):
            if ip == "192.168.1.50" and port == 8080:
                return "HTTP/1.1 200 OK\r\n\r\nDAH-1017"
            return None
        found = lan_device.discover("192.168.1", connector=connector)
        self.assertEqual([c["ip"] for c in found], ["192.168.1.50"])
        none = lan_device.discover(
            "192.168.1", connector=lambda *a: None)
        self.assertEqual(none, [])
        # IP đổi: IP đã lưu không đáp ứng -> dò lại ra IP mới.
        lan_device._set_setting(self.conn, "lan_device_ip", "192.168.1.9")
        self.conn.commit()
        result = lan_device.scan_and_save(
            self.conn, connector=lambda *a: None,
            discover_fn=lambda: found)
        self.assertEqual(result["device_ip"], "192.168.1.50")
        self.assertEqual(result["status"], "found")
        self.assertIn("/api/face-events", result["receive_url"])

    def test_raw_log_masked_truncated_and_diagnostics(self):
        lan_device.log_raw_event(self.conn, "192.168.1.50", {
            "external_member_id": "FACE1", "token": "secret123",
            "image": "x" * 500})
        self.conn.commit()
        events = lan_device.recent_raw_events(self.conn)
        text = json.dumps(events)
        self.assertNotIn("secret123", text)
        self.assertLess(len(text), 1200)
        diag = lan_device.diagnostics_text(self.conn, include_raw=True)
        self.assertIn("Chẩn đoán kết nối", diag)
        self.assertIn("chưa test với máy DAH-1017 thật", diag)
        self.assertNotIn("secret123", diag)

    def test_poll_mock_records_and_strange_payload(self):
        lan_device._set_setting(self.conn, "lan_device_ip", "192.168.1.50")
        lan_device._set_setting(self.conn, "lan_device_ports", "80")
        self.conn.commit()
        imported = []
        def fetcher(ip, port, path):
            if path == "/api/attendance":
                return 200, json.dumps([{"personcode": "HV1"}])
            return 404, "no"
        result = lan_device.poll_device(
            self.conn, lambda records: imported.extend(records) or len(records),
            fetcher=fetcher)
        self.assertEqual(result["records"], 1)
        self.assertEqual(imported[0]["personcode"], "HV1")
        # Payload lạ không sập, ghi rejected.
        scan = services.face_scan(self.conn, {"weird": [1, 2, 3]})
        self.assertFalse(scan["accepted"])
        rows = self.conn.execute(
            "SELECT result FROM face_events").fetchall()
        self.assertTrue(any(r[0] == "rejected" for r in rows))

    def test_first_run_no_default_admin(self):
        fresh = str(Path(self.tmp.name) / "fresh.db")
        conn = init_db(fresh, create_default_admin=False)
        conn.execute(
            "INSERT INTO app_settings(key, value)"
            " VALUES('first_run_pending', '1')")
        conn.commit()
        conn.close()
        # Mở lại (db_session/init mặc định) không seed admin123 thừa.
        conn = init_db(fresh)
        users = conn.execute("SELECT username FROM users").fetchall()
        self.assertEqual(users, [])
        conn.close()

    def test_packaged_data_dir_and_legacy_migration(self):
        appdata = Path(self.tmp.name) / "appdata"
        exe_dir = Path(self.tmp.name) / "install"
        (exe_dir / "data").mkdir(parents=True)
        (exe_dir / "data" / "qlgym.db").write_bytes(b"legacy-db")
        with mock.patch.dict(os.environ, {"APPDATA": str(appdata)}), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable", str(exe_dir / "QLGym.exe")):
            os.environ.pop("QLGYM_DATA_DIR", None)
            self.assertEqual(app_data_dir(), appdata / "QLGym")
            target = default_db_path()
            self.assertEqual(target, appdata / "QLGym" / "qlgym.db")
            self.assertEqual(target.read_bytes(), b"legacy-db")
        with mock.patch.dict(os.environ, {"QLGYM_DB": "/tmp/x.db"}):
            from app.db import _resolve_db_path
            self.assertEqual(str(_resolve_db_path()), "/tmp/x.db")

    def test_updater_version_and_download_hash(self):
        self.assertTrue(updater.is_newer("v1.1.0", "1.0.0"))
        self.assertFalse(updater.is_newer("v1.0.0", "1.0.0"))
        payload = b"installer-bytes"
        info = updater.check_update(fetch=lambda url: {
            "tag_name": "v9.9.9", "html_url": "https://example.invalid",
            "assets": [{"name": "QLGym-Setup.exe",
                        "browser_download_url": "https://example.invalid/x",
                        "size": len(payload),
                        "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}]})
        self.assertTrue(info["update_available"])
        dest = updater.download_installer(
            info, opener=lambda req, timeout: io.BytesIO(payload),
            dest_dir=self.tmp.name)
        self.assertEqual(dest.read_bytes(), payload)
        with self.assertRaises(ValueError):
            updater.launch_installer(dest, platform="linux")


if __name__ == "__main__":
    unittest.main()
