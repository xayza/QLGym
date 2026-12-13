"""Vong 196 — tim kiem/CSV/cai dat sau lan muoi ba (63/100 chuoi 134-233).

Loi tai hien truoc khi sua (probe ~/workspace/qlgym-audit196/probe196.py
do 40 check tren code cu, xanh 110/110 sau sua):
- Tim ma ngan gach ngang/gach cheo (hv-2, hv/2) tach thanh hai tu roi
  nen hoi vien HV0001 co so 2 trong SDT khop oan; ten O'Brien go
  obrien khong ra; ten Latinh moc/gach (Gan/Duc/Bao/Yen/Za dang
  Ǥ/Ɗ/Ɓ/Ƴ/ƶ) go khong dau khong ra; ma mat gan member_id chu so
  A Rap khong tim duoc nguoi.
- Khoa payload dau ngan cheo/hai cham (bank/code, api:url) bi bo qua
  lang le o ca VietQR lan DAHAHI; tai khoan VietQR nhom bang dau
  ngan nghin/thap phan A Rap khong canonical khi doc.
- Version chu so A Rap doc ve -1 (hien 0, expected dang do bi chan,
  lan ghi sau nhay so ngau nhien lon) du giao dien legacyNumber va
  tien/SDT doi cu deu doc dung.
- Trang thai DAHAHI ro token o host gach duoi, cham cuoi kem cong,
  fragment/semicolon tran, IPv6 zone, host khong ASCII, credential
  tren ten may gach duoi; urlparse giu ;token trong hostname.
- URL DAHAHI scheme-relative bi tu choi, userinfo rong/backslash/
  host ma hoa phan tram/semicolon duoc nhan, IP chu so A Rap bi chan.
- CSV container long nhau: memoryview thanh "<memory at ...>",
  Decimal thanh chuoi "300000.00", container tu tham chieu vo
  RecursionError ca file xuat; cong thuc sau ky tu private-use
  khong duoc trung hoa.
"""
from __future__ import annotations

import csv
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_module
from app import services
from app.db import init_db
from app.server import QLGymHandler


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit196.db")
        services.create_plan(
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

    def _member(self, name, phone, code=None, email=""):
        member = services.create_member(
            self.conn, {"full_name": name, "phone": phone, "email": email})
        if code:
            self.conn.execute(
                "UPDATE members SET code = ? WHERE id = ?",
                (code, member["id"]))
            self.conn.commit()
        return member["id"]

    def _ids(self, query):
        return [row["id"] for row in services.list_members(self.conn, query)]


class SearchCodeSeparatorTest(_Base):
    def setUp(self):
        super().setUp()
        self.a = self._member(
            "Nguyen Van Duc", "0902222222", "HV0001", "duc%_x@gmail.com")
        self.b = self._member("Tran Thi Hong", "0903333333", "HV0002")

    def test_code_separator_only_exact_member(self):
        for query in ("hv-2", "hv/2", "hv.2", "hv_2", "hv-002", "HV/2"):
            with self.subTest(query=query):
                self.assertEqual(self._ids(query), [self.b])
        self.assertEqual(self._ids("hv-1"), [self.a])

    def test_name_hyphen_still_matches(self):
        c = self._member("Jean-Luc Picard", "0904444444")
        self.assertIn(c, self._ids("jean-luc"))
        self.assertIn(c, self._ids("jeanluc"))

    def test_phone_variants(self):
        for query in ("+84 902 222 222", "0084902222222", "0084 902222222",
                      "902222222", "٠٩٠٢٢٢٢٢٢٢", "０９０２２２２２２２",
                      "0902.222.222", "0902-222-222", "(0902) 222 222",
                      "+840902222222", "0902/222/222", "0902_222_222"):
            with self.subTest(query=query):
                self.assertIn(self.a, self._ids(query))

    def test_punctuation_literal(self):
        self.assertEqual(self._ids("%"), [self.a])
        self.assertEqual(self._ids("_"), [self.a])
        self.assertEqual(self._ids("\\"), [])


class SearchNameFaceTest(_Base):
    def test_apostrophe_name_glued(self):
        c = self._member("Sean O'Brien", "0904444444")
        self.assertIn(c, self._ids("obrien"))
        self.assertIn(c, self._ids("o'brien"))

    def test_special_latin_folded(self):
        d = self._member("Ǥan Ɗuc Ɓao Ƴen Ƶa", "0905555555")
        for query in ("gan", "bao", "za"):
            with self.subTest(query=query):
                self.assertIn(d, self._ids(query))
        self.assertIn(d, self._ids("duc"))
        self.assertIn(d, self._ids("yen"))

    def test_face_code_arabic_member_id(self):
        b = self._member("Tran Thi Hong", "0903333333")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, ?)",
            (str(b).translate(str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")),
             "ＦＡＣＥ\u200b99", "enrolled"))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.assertIn(b, self._ids("face99"))
        self.assertIn(b, self._ids("ｆａｃｅ９９"))


class CsvContainerTest(unittest.TestCase):
    def _cell(self, value):
        handler = object.__new__(QLGymHandler)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda *a, **k: None
        handler.send_header = lambda *a, **k: None
        handler.end_headers = lambda: None
        handler.send_csv("x.csv", [{"a": value}], ["a"])
        rows = list(csv.reader(
            io.StringIO(handler.wfile.getvalue().decode("utf-8-sig"))))
        return rows[1][0]

    def test_formula_after_invisible_prefixes(self):
        for prefix in ("\u0085", "\u180e", "\U000e0001", "\ufeff",
                       "\u00a0", "\t", "\u2065", "\u3164", "\ufffc",
                       "\u0378", "\ufe0f", "\u061c", "\ufff9", "\u034f",
                       "\u17b4", "\ue000", "\u2061"):
            with self.subTest(prefix=repr(prefix)):
                self.assertTrue(self._cell(prefix + "=1+1").startswith("'"))

    def test_nested_types(self):
        cases = [
            ({"x": memoryview(b"abc")}, "abc"),
            ({"x": Decimal("300000.00")}, 300000),
            ({"x": Decimal("300000.50")}, 300000.5),
            ({"x": datetime(2026, 12, 11, 10, 30)}, "2026-12-11 10:30:00"),
            ({"x": date(2026, 12, 11)}, "2026-12-11"),
            ({"x": 300000.0}, 300000),
            ({"x": float("nan")}, ""),
            ({"x": b"abc"}, "abc"),
        ]
        for value, want in cases:
            with self.subTest(value=repr(value)):
                self.assertEqual(json.loads(self._cell(value))["x"], want)

    def test_self_reference_and_surrogate(self):
        loop = []
        loop.append(loop)
        self.assertEqual(json.loads(self._cell(loop)), [""])
        self.assertEqual(self._cell("abc\ud800def"), "abcdef")
        self.assertEqual(
            json.loads(self._cell({"x": "a\ud800b"})), {"x": "ab"})

    def test_mixed_keys(self):
        parsed = json.loads(self._cell({1: "a", (1, 2): "b"}))
        self.assertEqual(parsed, {"1": "a", "(1, 2)": "b"})


class VietqrSettingsTest(_Base):
    def test_slash_colon_payload_keys(self):
        result = services.update_vietqr_settings(self.conn, {
            "bank/code": "VCB", "account:number": "123456789",
            "account/name": "Test Name"})
        self.assertEqual(result["bank"], "VCB")
        self.assertEqual(result["account"], "123456789")
        result = services.update_vietqr_settings(
            self.conn, {"bank:code": "MB", "sepay:token": "tok123"})
        self.assertEqual(result["bank"], "MB")
        self.assertTrue(result["sepay_set"])

    def test_arabic_grouping_account_read(self):
        self._set_raw("vietqr_bank", "MB")
        self._set_raw("vietqr_account_name", "Test")
        for raw, want in (("١٢٣٬٤٥٦٬٧٨٩", "123456789"),
                          ("١٢٣٤٥٦٫٠٠", "123456"),
                          ("123456.50", "123456.50")):
            with self.subTest(raw=raw):
                self._set_raw("vietqr_account", raw)
                got = services.get_vietqr_settings(self.conn)
                self.assertEqual(got["account"], want)
                self.assertEqual(got["configured"], want.isdigit())

    def test_sepay_canonical_null_empty(self):
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "Test",
            "sepay_token": "  ｔｏｋ\u200b123  "})
        self.assertEqual(services._sepay_stored_token(self.conn), "tok123")
        services.update_vietqr_settings(self.conn, {"sepay_token": ""})
        self.assertEqual(services._sepay_stored_token(self.conn), "tok123")
        services.update_vietqr_settings(self.conn, {"sepay_token": None})
        self.assertEqual(services._sepay_stored_token(self.conn), "")

    def test_long_account_name_no_qr(self):
        self._set_raw("vietqr_bank", "MB")
        self._set_raw("vietqr_account", "123456789")
        self._set_raw("vietqr_account_name", "A" * 101)
        self.assertFalse(services.get_vietqr_settings(self.conn)["configured"])
        self.assertIsNone(services.vietqr_url(
            self.conn, {"code": "HD1", "id": 1, "status": "unpaid"}, 1000))


class DahahiSettingsTest(_Base):
    def test_slash_payload_keys_and_enabled_variants(self):
        result = services.update_dahahi_settings(self.conn, {
            "api/url": "https://scanner.local:9000",
            "device/code": "DEV9", "poll/minutes": 15})
        self.assertTrue(result["api_url"].endswith(":9000"))
        self.assertEqual(result["device_code"], "DEV9")
        self.assertEqual(result["poll_minutes"], 15)
        for value, want in (("١", True), ("ｔｒｕｅ", True),
                            ("yes", True), ("off", False)):
            with self.subTest(value=value):
                result = services.update_dahahi_settings(
                    self.conn, {"enabled": value})
                self.assertEqual(result["enabled"], want)

    def test_url_variants(self):
        result = services.update_dahahi_settings(
            self.conn, {"domain": "//scanner.local:8080"})
        self.assertEqual(result["domain"], "https://scanner.local:8080")
        result = services.update_dahahi_settings(
            self.conn, {"domain": "https://١٩٢.١٦٨.١.١٠:8080"})
        self.assertEqual(result["domain"], "https://192.168.1.10:8080")
        for url in ("https://@scanner.local", "https://scanner.local:0",
                    "https://scanner.local:65536",
                    "https://scanner.local:abc",
                    "https://scanner.local\\api",
                    "https://%73canner.local",
                    "https://scanner.local;token=x",
                    "ftp://scanner.local",
                    "https://scanner.local?token=x",
                    "https://scanner.local#token=x",
                    "https://user:pass@scanner.local",
                    "https://máy-chủ.local"):
            with self.subTest(url=url):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(
                        self.conn, {"domain": url})

    def test_key_variants(self):
        result = services.update_dahahi_settings(
            self.conn, {"app_key": "ａｂｃ"})
        self.assertEqual(result["app_key"], "abc")
        for key in ("abc\u200bdef", "abc\u202edef", "abcé", "abc١٢٣"):
            with self.subTest(key=repr(key)):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(
                        self.conn, {"app_key": key})

    def test_status_redaction_no_leak(self):
        for text in (
                "loi scanner_01.local/api?token=secret123",
                "loi scanner_01:8080/api?token=secret123",
                "loi scanner.local.:8080/api?token=secret123",
                "loi scanner.local#token=secret123",
                "loi scanner.local;token=secret123",
                "loi scanner.local:8080;token=secret123",
                "loi [fe80::1%25eth0]:8080/api?token=secret123",
                "loi máy-chủ.local/api?token=secret123",
                "loi user:pass@scanner_01 ket noi",
                "loi scanner.local:8080#token=secret123"):
            with self.subTest(text=text):
                out = services._dahahi_public_status(text)
                self.assertNotIn("secret123", out)
                self.assertNotIn("pass@", out)

    def test_status_plain_unchanged(self):
        for text in ("lien he duc@gmail.com de hoi",
                     "lien he duc@gmail.com; cam on",
                     "luc 10:30 ngay 12/2026",
                     "phien ban 1.2.3 loi",
                     "loi o v2/transactions"):
            with self.subTest(text=text):
                self.assertEqual(services._dahahi_public_status(text), text)


class VersionTest(_Base):
    def test_safe_version_variants(self):
        self.assertEqual(services._safe_version("٢"), 2)
        self.assertEqual(services._safe_version("２"), 2)
        self.assertEqual(services._safe_version("1.000"), 1000)
        self.assertEqual(services._safe_version("1,000"), 1000)
        self.assertEqual(services._safe_version("2.0"), 2)
        self.assertEqual(services._safe_version(2.0), 2)
        self.assertEqual(services._safe_version("-1"), -1)
        self.assertEqual(services._safe_id_or_none("٢"), 2)

    def test_stored_arabic_version(self):
        self._set_raw("vietqr_version", "٣")
        self.assertEqual(services.get_vietqr_settings(self.conn)["version"], 3)
        services.update_vietqr_settings(
            self.conn, {"bank": "MB", "expected_version": "٣"})
        self.assertEqual(services.get_vietqr_settings(self.conn)["version"], 4)

    def test_garbage_version_random_large(self):
        self._set_raw("vietqr_version", "garbage")
        services.update_vietqr_settings(self.conn, {"bank": "MB"})
        self.assertGreater(
            services.get_vietqr_settings(self.conn)["version"], 10**12)
        self._set_raw("vietqr_version", "-5")
        services.update_vietqr_settings(self.conn, {"bank": "MB"})
        self.assertGreater(
            services.get_vietqr_settings(self.conn)["version"], 10**12)

    def test_no_version_starts_at_one(self):
        self.conn.execute(
            "DELETE FROM app_settings WHERE key = 'dahahi_version'")
        self.conn.commit()
        services.update_dahahi_settings(self.conn, {"enabled": True})
        self.assertEqual(services.get_dahahi_settings(self.conn)["version"], 1)


class ExportKindHttpTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        conn = init_db(self.db_path)
        plan = services.create_plan(conn, {"price_vnd": 300000,
                                           "duration_months": 12})
        member = services.create_member(
            conn, {"full_name": "Nguyen Van Duc", "phone": "0902222222"})
        services.create_subscription(
            conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(conn, member["id"])[0]
        services.record_payment(conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"}, received_by=1)
        # paid_at luu UTC 17:30 hom qua = 00:30 hom nay gio Bangkok;
        # dung ngay tuong doi de khong vo khi chay ngay khac.
        from datetime import timedelta, timezone
        paid_utc = (datetime.now(timezone.utc) - timedelta(days=1))
        paid_utc = paid_utc.replace(hour=17, minute=30, second=0,
                                    microsecond=0)
        conn.execute("UPDATE payments SET paid_at = ?",
                     (paid_utc.strftime("%Y-%m-%d %H:%M:%S"),))
        conn.commit()
        conn.close()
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

    def test_kind_variants_and_local_time(self):
        status, _disp, raw = self._request(
            "/api/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(status, 200, raw)
        token = json.loads(raw)["token"]
        for kind, fname in (("check/ins", "qlgym-checkins-"),
                            ("MEMBERS", "qlgym-members-"),
                            ("subscrip\u0301tions", "qlgym-subscriptions-"),
                            ("pay:ments", "qlgym-payments-")):
            with self.subTest(kind=kind):
                path = "/api/reports/export?kind=" + urllib.parse.quote(kind)
                status, disp, raw = self._request(
                    path, token=token, method="GET")
                self.assertEqual(status, 200, raw)
                self.assertIn(fname, disp or "")
                if kind == "pay:ments" and os.environ.get("TZ") == "Asia/Bangkok":
                    self.assertIn("00:30:00", raw.decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
