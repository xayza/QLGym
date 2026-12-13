"""Vong 181 — tim kiem/CSV/cai dat sau lan muoi hai (48/100 chuoi 134-233).

Loi tai hien truoc khi sua (probe ~/workspace/qlgym-audit181/probe181.py,
probe181b.py deu do):
- VietQR doc tai khoan luu cu dang so thuc "123456.00"/"123456.000" thanh
  "12345600"/"123456000" (QR sai tai khoan), nhom nghin bang dau phay
  "123,456" khong canonical, thap phan le that "123456.50"/"123.45" bi
  doan thanh mot tai khoan khac hop le ("12345650"/"12345") roi sinh QR.
- normalize_phone("0901234567.00"/",00"/".000") them so 0 cuoi.
- Trang thai DAHAHI lo token/credential khi query di sau host khong co
  slash (scanner.local?token=, 192.168.1.10:8080?token=, scanner:8080?
  token=), userinfo tren ten may mot nhan khong cong/duong dan
  (user:pass@scanner, user:pass@localhost), IPv6 tran khong ngoac
  (::1:8080/api?token=, 2001:db8::1/api?token=).
- Loai xuat CSV chua dau to hop ("che\u0301ckins") thanh "chckins" roi bao
  loai khong hop le.
- Container CSV chua NaN long nhau xuat token JSON khong hop le "NaN",
  bytes xuat "b'...'".
"""
from __future__ import annotations

import csv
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

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import init_db, normalize_phone
from app.server import QLGymHandler


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit181.db")
        self.plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _set_raw(self, key, value):
        self.conn.execute(
            "INSERT INTO app_settings(key, value) VALUES (?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value))
        self.conn.commit()


class VietqrAccountReadTest(_Base):
    def _account(self, raw):
        self._set_raw("vietqr_bank", "MB")
        self._set_raw("vietqr_account_name", "Test Name")
        self._set_raw("vietqr_account", raw)
        return services.get_vietqr_settings(self.conn)

    def test_decimal_zero_variants(self):
        for raw in ("123456.0", "123456.00", "123456.000", "123456,00"):
            with self.subTest(raw=raw):
                got = self._account(raw)
                self.assertEqual(got["account"], "123456")
                self.assertTrue(got["configured"])

    def test_comma_grouping(self):
        got = self._account("123,456")
        self.assertEqual(got["account"], "123456")
        self.assertTrue(got["configured"])
        got = self._account("1.234.567,00")
        self.assertEqual(got["account"], "1234567")
        self.assertTrue(got["configured"])

    def test_fractional_account_is_rejected_not_guessed(self):
        for raw in ("123456.50", "123.45", "1234567.8"):
            with self.subTest(raw=raw):
                got = self._account(raw)
                self.assertFalse(got["configured"])
                self.assertNotEqual(got["account"], "12345650")
                self.assertNotEqual(got["account"], "12345")

    def test_three_digit_groups_are_grouping(self):
        # "1234.5678" da khoa vong 92 la nhom nghin, khong phai thap phan.
        for raw, want in (("1234.5678", "12345678"),
                          ("1234.567", "1234567")):
            with self.subTest(raw=raw):
                got = self._account(raw)
                self.assertEqual(got["account"], want)
                self.assertTrue(got["configured"])

    def test_grouping_with_decimal_zero(self):
        got = self._account("123 456.00")
        self.assertEqual(got["account"], "123456")
        got = self._account("123-456.00")
        self.assertEqual(got["account"], "123456")


class NormalizePhoneFloatTest(unittest.TestCase):
    def test_float_style_phones(self):
        for raw in ("0901234567.00", "0901234567.000", "0901234567,00",
                    "+84901234567.00"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), "0901234567")
        self.assertEqual(normalize_phone("0901.234.567"), "0901234567")


class SearchLegacyPhoneCodeTest(_Base):
    def test_legacy_float_phone_still_found(self):
        member = services.create_member(
            self.conn, {"full_name": "Le Van Hung", "phone": "0901234567"})
        self.conn.execute(
            "UPDATE members SET phone = ? WHERE id = ?",
            ("0901234567.00", member["id"]))
        self.conn.commit()
        rows = services.list_members(self.conn, "0901234567")
        self.assertIn(member["id"], [row["id"] for row in rows])

    def test_code_slash_query(self):
        member = services.create_member(
            self.conn, {"full_name": "Pham Quoc Bao", "phone": "0901234570"})
        self.conn.execute(
            "UPDATE members SET code = ? WHERE id = ?",
            ("HV/004", member["id"]))
        self.conn.commit()
        rows = services.list_members(self.conn, "hv/004")
        self.assertIn(member["id"], [row["id"] for row in rows])


class DahahiStatusRedactionTest(_Base):
    LEAKING = [
        "loi user:pass@scanner ket noi",
        "loi user:pass@localhost",
        "loi scanner?token=secret123",
        "loi scanner.local?token=secret123",
        "loi scanner.local:8080?token=secret123",
        "loi 192.168.1.10?token=secret123",
        "loi 192.168.1.10:8080?token=secret123",
        "loi scanner:8080?token=secret123",
        "loi ::1:8080/api?token=secret123",
        "loi 2001:db8::1/api?token=secret123",
        "loi user:pass@::1:8080/api?token=secret123",
    ]

    def test_no_leak(self):
        for text in self.LEAKING:
            with self.subTest(text=text):
                out = services._dahahi_public_status(text)
                self.assertNotIn("secret123", out)
                self.assertNotIn("?token=", out)
                self.assertNotIn("pass@", out)
                self.assertNotIn("user:pass", out)

    def test_plain_text_unchanged(self):
        for text in (
            "Dong bo luc 10:30 ngay 12/2026",
            "luc 10:30:45 ngay 12/2026",
            "lien he duc@gmail.com de hoi",
            "loi o v2/transactions",
            "phien ban 999.999.999.999 loi",
            "xem muc [1234] trong log",
            "may scanner? co loi khong",
        ):
            with self.subTest(text=text):
                self.assertEqual(services._dahahi_public_status(text), text)


class CsvContainerTest(unittest.TestCase):
    def _cell(self, value):
        handler = object.__new__(QLGymHandler)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda *a, **k: None
        handler.send_header = lambda *a, **k: None
        handler.end_headers = lambda: None
        handler.send_csv("x.csv", [{"a": value}], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        rows = list(csv.reader(io.StringIO("\n".join(lines))))
        return rows[1][0]

    def test_nested_nan_is_valid_json(self):
        parsed = json.loads(self._cell({"x": float("nan")}))
        self.assertEqual(parsed, {"x": ""})
        parsed = json.loads(self._cell({"z": [float("inf")]}))
        self.assertEqual(parsed, {"z": [""]})

    def test_nested_bytes_decoded(self):
        parsed = json.loads(self._cell({"y": b"abc"}))
        self.assertEqual(parsed, {"y": "abc"})

    def test_mixed_keys_still_json(self):
        parsed = json.loads(self._cell({1: "a", (1, 2): "b"}))
        self.assertEqual(parsed, {"1": "a", "(1, 2)": "b"})


class ExportKindCombiningHttpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.conn.close()
        from app.db import connect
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
        self.conn.close()
        self.tmp.cleanup()

    def _request(self, path, body=None, token=None, method="POST"):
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

    def test_kind_combining_accent(self):
        status, _disp, raw = self._request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, raw)
        token = json.loads(raw)["token"]
        for kind, fname in (("che\u0301ckins", "qlgym-checkins-"),
                            ("me\u0301mbers", "qlgym-members-")):
            with self.subTest(kind=kind):
                path = "/api/reports/export?kind=" + urllib.parse.quote(kind)
                status, disp, raw = self._request(
                    path, token=token, method="GET")
                self.assertEqual(status, 200, raw)
                self.assertIn(fname, disp or "")


if __name__ == "__main__":
    unittest.main()
