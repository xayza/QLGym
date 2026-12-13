"""Vong 211 — tim kiem/CSV/cai dat sau lan muoi bon (78/100 chuoi 134-233).

Loi tai hien truoc khi sua (probe211*.py/js do tren code cu):
- Ma go ngan hai cham/thang/dau cham phay/phay/ngoac (hv:2, hv#2,
  hv;2, hv,2, hv(2)) tach thanh hai tu roi nen HV0001 co so 2 trong
  SDT khop oan nhu hv-2 vong 196.
- Trang thai DAHAHI ro credential dang JSON/co dau nhay
  ({"token": "SECRET"}, token="SECRET"), nhan ghep camelCase
  (authToken/clientSecret/privateKey), Authorization tran va
  Bearer co dau nhay, token%3DSECRET, scanner/localhost duong dan
  chua secret.
- CSV: cong thuc sau dau cham phay/tab trong o (x;=cmd) tach cot o
  Excel locale cham phay; frozenset long/tren cung xuat repr Python;
  tieu de cot cong thuc khong trung hoa.
- Khoa cai dat dong nghia (account_holder/sepay_key/version cho
  VietQR, server/device/poll/interval/app_secret/version cho DAHAHI)
  bi bo qua lang le, version gui lai tu GET lot khoa lac quan;
  enabled bat/mo va poll "15 phut" bi tu choi/doc sai; domain luu cu
  scheme-relative dong bo thanh https:////...
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db
from app.server import QLGymHandler


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit211.db")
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


class SearchCodePunctuationTest(_Base):
    def setUp(self):
        super().setUp()
        self.a = self._member(
            "Nguyen Van Duc", "0902222222", "HV0001", "duc@gmail.com")
        self.b = self._member("Tran Thi Hong", "0903333333", "HV0002")

    def test_code_punctuation_only_exact_member(self):
        for query in ("hv:2", "hv#2", "hv;2", "hv,2", "hv(2)", "hv[2]",
                      "hv|2", "hv:002"):
            with self.subTest(query=query):
                self.assertEqual(self._ids(query), [self.b])
        for query in ("hv:1", "hv#1"):
            with self.subTest(query=query):
                self.assertEqual(self._ids(query), [self.a])

    def test_name_punctuation_still_matches(self):
        self.assertIn(self.a, self._ids("nguyen:duc"))
        self.assertIn(self.a, self._ids("nguyen,duc"))
        self.assertIn(self.a, self._ids("nguyen duc"))


class DahahiStatusCredentialTest(unittest.TestCase):
    def test_quoted_and_compound_credentials_redacted(self):
        for text in (
                '{"token": "SECRET123"}',
                "{'api_key': 'SECRET123'}",
                'token="SECRET123"',
                "token='SECRET123'",
                '"secret_key":"SECRET123"',
                'password = "SECRET123"',
                "authToken: SECRET123",
                "refreshToken=SECRET123",
                "clientSecret: SECRET123",
                "privateKey: SECRET123",
                "apiSecret: SECRET123",
                "sessionToken: SECRET123",
                "Authorization: SECRET123",
                'Bearer "SECRET123"',
                "token%3DSECRET123",
                "token%3ASECRET123",
                "loi scanner/api/SECRET123",
                "loi localhost/api/SECRET123",
                "loi scanner_01/api/SECRET123"):
            with self.subTest(text=text):
                out = services._dahahi_public_status(text)
                self.assertNotIn("SECRET123", out)

    def test_plain_text_unchanged(self):
        for text in ("lien he duc@gmail.com de hoi",
                     "luc 10:30 ngay 12/2026",
                     "phien ban 1.2.3 loi",
                     "loi o v2/transactions",
                     "Authorization: failed"):
            with self.subTest(text=text):
                self.assertEqual(services._dahahi_public_status(text), text)


class CsvSegmentFormulaTest(unittest.TestCase):
    def _rows(self, rows, columns):
        handler = object.__new__(QLGymHandler)
        handler.wfile = io.BytesIO()
        handler.send_response = lambda *a, **k: None
        handler.send_header = lambda *a, **k: None
        handler.end_headers = lambda: None
        handler.send_csv("x.csv", rows, columns)
        return list(csv.reader(io.StringIO(
            handler.wfile.getvalue().decode("utf-8-sig"))))

    def _cell(self, value):
        return self._rows([{"a": value}], ["a"])[1][0]

    def test_formula_after_semicolon_or_tab_neutralized(self):
        for value in ("x;=1+1", "x\t=1+1", ";=1+1", "x; =1+1",
                      "x;+1+1", "x;@SUM(A1)", "ghi chu; =cmd"):
            with self.subTest(value=value):
                self.assertTrue(self._cell(value).startswith("'"))

    def test_plain_semicolon_note_kept(self):
        self.assertEqual(self._cell("ghi chu; tap sang"), "ghi chu; tap sang")
        self.assertEqual(self._cell("a;b"), "a;b")

    def test_frozenset_exported_as_json_array(self):
        self.assertEqual(sorted(json.loads(self._cell(frozenset({1, 2})))), [1, 2])
        nested = json.loads(self._cell({"a": frozenset({1, 2})}))
        self.assertEqual(sorted(nested["a"]), [1, 2])

    def test_formula_header_neutralized_and_data_kept(self):
        rows = self._rows([{"=cmd": "An"}], ["=cmd"])
        self.assertEqual(rows[0][0], "'=cmd")
        self.assertEqual(rows[1][0], "An")


class SettingsAliasTest(_Base):
    def test_vietqr_synonyms(self):
        result = services.update_vietqr_settings(self.conn, {
            "bank_code": "MB", "account_number": "123456",
            "account_holder": "NGUYEN VAN A", "sepay_key": "SECRET"})
        self.assertEqual(result["bank"], "MB")
        self.assertEqual(result["account"], "123456")
        self.assertEqual(result["account_name"], "NGUYEN VAN A")
        self.assertTrue(result["sepay_set"])

    def test_vietqr_holder_and_secret_synonyms(self):
        result = services.update_vietqr_settings(self.conn, {
            "holder_name": "TRAN THI B", "api_key": "SECRET2"})
        self.assertEqual(result["account_name"], "TRAN THI B")
        self.assertTrue(result["sepay_set"])

    def test_vietqr_version_alias_locks(self):
        services.update_vietqr_settings(self.conn, {"bank": "MB"})
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(
                self.conn, {"bank": "VCB", "version": 999})
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["bank"], "MB")

    def test_dahahi_synonyms(self):
        result = services.update_dahahi_settings(self.conn, {
            "server": "https://scanner.local", "device": "DEV1",
            "poll": 15, "app_secret": "SECRET"})
        self.assertEqual(result["domain"], "https://scanner.local")
        self.assertEqual(result["device_code"], "DEV1")
        self.assertEqual(result["poll_minutes"], 15)
        self.assertTrue(result["secret_set"])

    def test_dahahi_interval_alias_and_version_lock(self):
        result = services.update_dahahi_settings(
            self.conn, {"interval": 20})
        self.assertEqual(result["poll_minutes"], 20)
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(
                self.conn, {"poll_minutes": 5, "version": 999})
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["poll_minutes"], 20)

    def test_canonical_key_wins_over_synonym(self):
        result = services.update_vietqr_settings(self.conn, {
            "account_name": "TEN CHUAN", "account_holder": "TEN KHAC"})
        self.assertEqual(result["account_name"], "TEN CHUAN")


class DahahiEnabledPollVariantTest(_Base):
    def test_enabled_vietnamese_variants_update(self):
        for value, expected in (("bat", True), ("mở", True),
                                ("mo", True), ("tat", False),
                                ("đóng", False)):
            with self.subTest(value=value):
                result = services.update_dahahi_settings(
                    self.conn, {"enabled": value})
                self.assertEqual(result["enabled"], expected)

    def test_enabled_poll_legacy_read(self):
        for value in ("bat", "mở", "mo", "đang bật"):
            with self.subTest(value=value):
                self._set_raw("dahahi_enabled", value)
                self.assertTrue(
                    services.get_dahahi_settings(self.conn)["enabled"])
        for value in ("15 phút", "15min", "15 phút/lần"):
            with self.subTest(value=value):
                self._set_raw("dahahi_poll_minutes", value)
                self.assertEqual(
                    services.get_dahahi_settings(self.conn)["poll_minutes"], 15)

    def test_poll_unit_update(self):
        result = services.update_dahahi_settings(
            self.conn, {"poll_minutes": "15 phút"})
        self.assertEqual(result["poll_minutes"], 15)

    def test_scheme_relative_legacy_domain_sync_url(self):
        self.assertEqual(
            services._dahahi_with_scheme("//scanner.local:8080/api"),
            "https://scanner.local:8080/api")
        self.assertEqual(
            services._dahahi_with_scheme("HTTPS://scanner.local/api"),
            "https://scanner.local/api")


if __name__ == "__main__":
    unittest.main()
