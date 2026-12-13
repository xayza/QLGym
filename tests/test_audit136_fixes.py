"""Vòng 136: tìm kiếm/CSV/cài đặt sâu lần tám.

Lỗi tái hiện trước khi sửa:
- SĐT chữ số Ả Rập lưu/gõ không khớp dạng thường, SĐT gõ gạch dưới
  không ra người; mã HV_001/hv001 không khớp mã HV-001, tên Jean-Luc
  gõ jeanluc không ra.
- Key cài đặt gạch dưới đôi/dấu gạch chéo/hai chấm và camelCase
  DAHahiDomain bị bỏ qua.
- Mã SePay toàn giác/chèn ký tự vô hình nhập mới bị từ chối dù mã
  lưu cũ dạng đó vẫn được chuẩn hóa khi đọc.
- Trạng thái DAHAHI chứa địa chỉ trần user:pass@host/...?token=
  hoặc host/...?token= lọt nguyên cho nhân viên/PT.
- CSV ô công thức tiền tố filler Hangul/object-replacement không
  trung hòa, ký tự điều khiển/bidi giữa ô xuất nguyên văn, dict/list
  xuất repr Python.
- Loại xuất CSV gửi thẳng API dạng MEMBERS/toàn giác/thừa khoảng
  trắng bị từ chối dù giao diện đã chuẩn hóa.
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


class Audit136Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class SearchDigitsSeparatorsTest(Audit136Base):
    def test_arabic_digits_and_separator_variants(self):
        arabic = "".join(chr(0x660 + int(ch)) for ch in "0901234567")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executemany(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES (?, ?, ?, ?)",
            [
                ("HV-001", "Jean-Luc Nguyen", arabic, "jean@x.vn"),
                ("HV2", "Tran An", "0902222222", ""),
            ],
        )
        self.conn.commit()
        for query in (
            "0901234567", arabic, "0901_234_567", "HV_001", "hv001",
            "jeanluc",
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    [m["code"] for m in services.list_members(
                        self.conn, query)],
                    ["HV-001"])
        member = services.list_members(self.conn, "0901234567")[0]
        self.assertEqual(member["phone"], "0901234567")


class SettingsVariantTest(Audit136Base):
    def test_separator_keys_and_fullwidth_sepay_token(self):
        self.conn.executemany(
            "INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)",
            [
                ("vietqr__bank", "MB"),
                ("vietqr/account", "123456"),
                ("vietqr:account_name", "NGUYEN VAN A"),
                ("DAHahiDomain", "https://scanner.local"),
                ("dahahi__poll__minutes", "15"),
            ],
        )
        self.conn.commit()
        vietqr = services.get_vietqr_settings(self.conn)
        self.assertEqual(vietqr["bank"], "MB")
        self.assertEqual(vietqr["account"], "123456")
        self.assertEqual(vietqr["account_name"], "NGUYEN VAN A")
        self.assertTrue(vietqr["configured"])
        dahahi = services.get_dahahi_settings(self.conn)
        self.assertEqual(dahahi["domain"], "https://scanner.local")
        self.assertEqual(dahahi["poll_minutes"], 15)

        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456",
            "account_name": "NGUYEN VAN A",
            "sepay_token": "ｔｏｋｅｎ\u200b１２３",
        })
        self.assertEqual(services._sepay_stored_token(self.conn), "token123")

    def test_dahahi_status_bare_credential_redacted(self):
        for status in (
            "Loi user:pass@scanner.local/api?token=secret123",
            "Loi scanner.local/api?token=secret123",
        ):
            with self.subTest(status=status):
                self.conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key, value)"
                    " VALUES ('dahahi_last_status', ?)", (status,))
                self.conn.commit()
                staff = services.get_dahahi_settings(
                    self.conn, for_role="staff")
                self.assertNotIn("secret123", staff["last_status"])
                self.assertNotIn("pass@", staff["last_status"])
                self.assertIn("scanner.local", staff["last_status"])


class CsvVariantTest(unittest.TestCase):
    def test_filler_formula_controls_and_containers(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = (
            lambda key, value: handler.headers.__setitem__(key, value))
        handler.end_headers = lambda: None
        values = [
            "\u1160=cmd", "\u11a7=cmd", "\ufffc=cmd",
            "a\u202eb\x01c\x7fd", {"a": 1}, [1, 2],
        ]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        self.assertEqual(lines, [
            "a", "'\u1160=cmd", "'\u11a7=cmd", "'\ufffc=cmd",
            "abcd", '"{""a"": 1}"', '"[1, 2]"',
        ])


class ExportKindVariantHttpTest(Audit136Base):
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

    def test_export_kind_variants(self):
        status, _disp, raw = self.request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, raw)
        token = json.loads(raw)["token"]
        for kind in ("MEMBERS", " members ", "ｍｅｍｂｅｒｓ", "mem\u200bbers"):
            with self.subTest(kind=kind):
                path = "/api/reports/export?kind=" + urllib.parse.quote(kind)
                status, disp, raw = self.request(
                    path, token=token, method="GET")
                self.assertEqual(status, 200, raw)
                self.assertIn("qlgym-members-", disp or "")


if __name__ == "__main__":
    unittest.main()
