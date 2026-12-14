"""Chẩn đoán hình trực tiếp từ máy quét (2026-12-14).

Giao thức FaceId/ZKTeco TCP 4370 chỉ trả mã/log lượt quét, không cấp
hình soi gương màn hình máy. Chẩn đoán dò cổng RTSP 554/8554 và
endpoint ảnh chụp HTTP thường gặp, báo trung thực có hay không.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import lan_device  # noqa: E402
from app.db import init_db  # noqa: E402


class LiveImageProbeTest(unittest.TestCase):
    def test_no_live_image_ports_or_snapshot(self):
        result = lan_device.probe_live_image(
            "192.168.1.50", open_ports=[4370],
            connector=lambda ip, port, timeout: None,
            fetcher=lambda ip, port, path: (404, "text/html", b""))
        self.assertFalse(result["supported"])
        self.assertEqual(result["rtsp_ports_open"], [])
        self.assertIn("4370 chỉ trả", result["note"])

    def test_rtsp_port_open_not_claimed_viewable(self):
        result = lan_device.probe_live_image(
            "192.168.1.50", open_ports=[4370, 554],
            connector=lambda ip, port, timeout: None,
            fetcher=lambda ip, port, path: (404, "text/html", b""))
        self.assertEqual(result["rtsp_ports_open"], [554])
        self.assertFalse(result["supported"])
        self.assertIn("chưa khẳng định xem được", result["note"])

    def test_snapshot_endpoint_detected(self):
        def fetcher(ip, port, path):
            if path == "/snapshot.jpg":
                return 200, "image/jpeg", b"\xff\xd8\xff\xe0"
            return 404, "text/html", b""
        result = lan_device.probe_live_image(
            "192.168.1.50", open_ports=[80, 4370],
            connector=lambda ip, port, timeout: None,
            fetcher=fetcher)
        self.assertTrue(result["supported"])
        self.assertEqual(result["snapshot_url"],
                         "http://192.168.1.50:80/snapshot.jpg")

    def test_no_device_and_public_ip_not_probed(self):
        for ip in ("", "8.8.8.8"):
            result = lan_device.probe_live_image(ip)
            self.assertFalse(result["supported"])

    def test_diagnostics_reports_live_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            conn = init_db(str(Path(tmp) / "test.db"))
            try:
                text = lan_device.diagnostics_text(
                    conn,
                    live_image_probe=lambda ip, open_ports=(): {
                        "rtsp_ports_open": [],
                        "snapshot_url": "",
                        "supported": False,
                        "note": "Không thấy cổng hình trực tiếp.",
                    })
            finally:
                conn.close()
        self.assertIn("Hình trực tiếp từ máy: không có", text)
        self.assertIn("Cổng RTSP mở: (không)", text)


if __name__ == "__main__":
    unittest.main()


class FacesDirTest(unittest.TestCase):
    def test_faces_dir_follows_data_dir(self):
        import os
        from unittest import mock
        from app import server
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ,
                                 {"QLGYM_DATA_DIR": tmp}, clear=False):
                os.environ.pop("QLGYM_DB", None)
                self.assertEqual(server.faces_dir(),
                                 Path(tmp).resolve() / "faces")
