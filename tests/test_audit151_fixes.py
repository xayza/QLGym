"""Vòng 151: tìm kiếm/CSV/cài đặt sâu lần chín.

Lỗi tái hiện trước khi sửa:
- SĐT gõ 0084 có dấu cách/gạch không ra người; tên Latinh ı/ħ/ŧ
  gõ không dấu thường không ra.
- Khóa payload VietQR dạng dấu ngăn/toàn giác bị bỏ qua lặng lẽ,
  expectedVersion biến thể lọt khóa lạc quan.
- Số tài khoản VietQR lưu cũ chữ số Ả Rập/nhóm gạch dưới/gạch chéo
  badge chưa cấu hình (nhập mới vẫn chặt như thiết kế cũ).
- CSV container khóa hỗn hợp làm vỡ file xuất, ô công thức tiền tố
  ký tự chưa gán (Cn) không trung hòa.
- Loại xuất CSV dạng dấu ngăn (check-ins/check_ins) bị từ chối.
"""
from __future__ import annotations

import http.client
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from app import server as server_module
from app import services
from app.db import connect, init_db
from app.server import QLGymHandler


class Audit151Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class SearchVariantTest(Audit151Base):
    def test_0084_separated_and_latin_names(self):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executemany(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES (?, ?, ?, ?)",
            [
                ("HV151", "Nguyen Van Duc", "0901234567", ""),
                ("HV152", "Işık Yılmaz", "0902222222", ""),
                ("HV153", "Ħenrik Ŧom", "0903333333", ""),
            ],
        )
        self.conn.commit()
        cases = {
            "0084 901 234 567": ["HV151"],
            "0084-901-234-567": ["HV151"],
            "(0084) 901 234 567": ["HV151"],
            "isik": ["HV152"],
            "yilmaz": ["HV152"],
            "henrik": ["HV153"],
            "tom": ["HV153"],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(
                    [m["code"] for m in services.list_members(
                        self.conn, query)],
                    expected)


class VietqrSettingsVariantTest(Audit151Base):
    def test_payload_separator_keys_and_expected_version(self):
        result = services.update_vietqr_settings(self.conn, {
            "bank-code": "VCB",
            "account-number": "123456",
            "account-name": "NGUYEN VAN A",
            "sepay-token": "tok151",
        })
        self.assertEqual(result["bank"], "VCB")
        self.assertEqual(result["account"], "123456")
        self.assertEqual(result["account_name"], "NGUYEN VAN A")
        self.assertTrue(result["configured"])
        self.assertEqual(services._sepay_stored_token(self.conn), "tok151")

        # Khóa chuẩn thắng alias biến thể.
        result = services.update_vietqr_settings(self.conn, {
            "bank": "MB", "bank-code": "VCB",
            "account": "654321", "account-number": "123456",
            "account_name": "TRAN B", "account-name": "NGUYEN VAN A",
        })
        self.assertEqual((result["bank"], result["account"]),
                         ("MB", "654321"))

        # expectedVersion cũ phải chặn ghi đè như expected_version.
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {
                "bank": "VCB", "account": "999999",
                "account_name": "KE GIAN", "expectedVersion": 999,
            })
        current = services.get_vietqr_settings(self.conn)
        self.assertEqual(current["account"], "654321")

    def test_account_digit_variants_stored(self):
        arabic = "".join(chr(0x660 + int(ch)) for ch in "123456")
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456",
            "account_name": "NGUYEN VAN A",
        })
        for account in (arabic, "123_456", "123/456"):
            with self.subTest(account=account):
                self.conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key, value)"
                    " VALUES ('vietqr_account', ?)", (account,))
                self.conn.commit()
                stored = services.get_vietqr_settings(self.conn)
                self.assertEqual(stored["account"], "123456")
                self.assertTrue(stored["configured"])


class CsvVariantTest(unittest.TestCase):
    def test_mixed_key_container_and_unassigned_formula_prefix(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = (
            lambda key, value: handler.headers.__setitem__(key, value))
        handler.end_headers = lambda: None
        values = [{1: "a", "b": 2}, "\u2065=cmd", {("x", "y"): 3}]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        self.assertEqual(lines[0], "a")
        self.assertIn("a", lines[1])
        self.assertIn("b", lines[1])
        self.assertEqual(lines[2], "'\u2065=cmd")
        self.assertIn("x", lines[3])


class ExportKindSeparatorHttpTest(Audit151Base):
    def setUp(self):
        super().setUp()
        self.conn.close()
        self.conn = connect(self.db_path)
        self.env = mock.patch.dict(
            os.environ, {"QLGYM_DB": str(self.db_path)})
        self.env.start()
        self.httpd = server_module.ThreadingHTTPServer(
            ("127.0.0.1", 0), server_module.QLGymHandler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.env.stop()
        super().tearDown()

    def request(self, path, body=None, token=None, method="POST"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                method, path,
                body=json.dumps(body).encode() if body is not None else None,
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": f"Bearer {token}"} if token else {}),
                })
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Disposition"), resp.read()
        finally:
            conn.close()

    def test_export_kind_separator_variants(self):
        status, _disp, raw = self.request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, raw)
        token = json.loads(raw)["token"]
        for kind in ("check-ins", "check_ins", "CHECK.INS"):
            with self.subTest(kind=kind):
                path = "/api/reports/export?kind=" + urllib.parse.quote(kind)
                status, disp, raw = self.request(
                    path, token=token, method="GET")
                self.assertEqual(status, 200, raw)
                self.assertIn("qlgym-checkins-", disp or "")


if __name__ == "__main__":
    unittest.main()
