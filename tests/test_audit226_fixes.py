"""Vong 226 — tim kiem/CSV/cai dat sau lan muoi lam (93/100 chuoi 134-233).

Loi tai hien truoc khi sua (probe226.py/js do tren code cu):
- Ma go ngan dau cau con lai (hv=2, hv~2, hv*2, hv&2, hv!2, hv?2,
  hv\\2, hv-2 gach dai Word, hv.2 cham giua, hv$2, hv'2) tach thanh
  hai tu roi nen HV0001 co so 2 trong SDT khop oan nhu hv:2 vong 211;
  hv+2 khong ra ai.
- Trang thai DAHAHI ro credential nhan con lai (webhook_secret,
  signing_key, session, cookie, credential, jwt, signature, auth,
  key, access_key_id, token_value, shared/master/encryption key,
  sid/session_id), Authorization Digest response=, gia tri co dau
  nhay chua khoang trang chi che tu dau, IP nguyen 2130706433:8080
  kem duong dan chua secret.
- CSV: cong thuc sau \\r/\\n/|/cham phay toan giac/phan doan Unicode
  khong trung hoa; hai cot trung ten sau trung hoa ("=a" va "'=a")
  lam mat du lieu cot dau.
- Khoa cai dat dong nghia con lai (bank_id/bin/stk/chu_tai_khoan,
  url DAHAHI, settings_version) bi bo qua lang le: luu mot phan bao
  thanh cong, form cu lot khoa lac quan; payload boc {"settings":..}
  bi bo qua lang le tang version; gia ve ngay price/amount/gia_ve
  bi tu choi.
- Tim khach ve ngay: ten hien tren bang la snapshot luc ban nhung
  tim kiem server theo ten hien tai nen doi ten xong tim ten cu
  khong ra; JS tim nguyen chuoi nen dao thu tu tu / go ma HV khong ra.
"""
from __future__ import annotations

import csv
import io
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
        self.conn = init_db(Path(self.tmp.name) / "audit226.db")
        services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 12})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()


class SearchCodeSeparatorTest(_Base):
    def setUp(self):
        super().setUp()
        services.create_member(
            self.conn, {"full_name": "Nguyễn Văn An", "phone": "0901234562"})
        services.create_member(
            self.conn, {"full_name": "Trần Đức Hai", "phone": "0912345678"})

    def _names(self, query):
        return [m["full_name"] for m in services.list_members(self.conn, query)]

    def test_code_punctuation_separators_match_only_code_owner(self):
        for query in ("hv=2", "hv~2", "hv*2", "hv&2", "hv!2", "hv?2",
                      "hv\\2", "hv–2", "hv—2", "hv·2", "hv•2", "hv+2",
                      "hv$2", "hv^2", "hv`2", "hv'2", 'hv"2'):
            with self.subTest(query=query):
                self.assertEqual(self._names(query), ["Trần Đức Hai"])

    def test_name_punctuation_still_two_words(self):
        self.assertEqual(self._names("nguyen=van"), ["Nguyễn Văn An"])
        self.assertEqual(self._names("duc~hai"), ["Trần Đức Hai"])
        self.assertEqual(self._names("hai duc"), ["Trần Đức Hai"])


class DahahiStatusCredentialTest(unittest.TestCase):
    def test_remaining_credential_labels_redacted(self):
        for text in (
                "webhook_secret=SECRET123", "signing_key: SECRET123",
                "session=SECRET123", "cookie: SECRET123",
                "credential=SECRET123", "jwt=SECRET123",
                "signature=SECRET123", "auth=SECRET123",
                "key=SECRET123", "access_key_id=SECRET123",
                "token_value=SECRET123", "secret_key_id=SECRET123",
                "shared_secret=SECRET123", "master_key=SECRET123",
                "encryption_key=SECRET123", "sid=SECRET123",
                "session_id=SECRET123", "refresh_token_value=SECRET123",
                'Authorization: Digest username="admin", '
                'response="SECRET123"',
                'token="my SECRET123 value"',
                "password='my SECRET123 pass'",
                "token -> SECRET123", "token|SECRET123",
                "loi 2130706433:8080/api/SECRET123"):
            with self.subTest(text=text):
                self.assertNotIn(
                    "SECRET123", services._dahahi_public_status(text))

    def test_plain_text_unchanged(self):
        for text in ("lien he duc@gmail.com de hoi",
                     "luc 10:30 ngay 12/2026",
                     "phien ban 1.2.3 loi",
                     "loi o v2/transactions",
                     "Authorization: failed",
                     "token da het han, dang nhap lai",
                     "session het han luc 10:30"):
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

    def test_formula_after_line_or_pipe_segment_neutralized(self):
        for value in ("x\r=1+1", "x\n=1+1", "x|=1+1", "x；=1+1",
                      "x\u2028=1+1", "x\u2029=1+1", "x\r\n+1+1"):
            with self.subTest(value=value):
                self.assertTrue(self._cell(value).startswith("'"))

    def test_plain_multiline_note_kept(self):
        self.assertEqual(self._cell("tap sang\ntap chieu"),
                         "tap sang\ntap chieu")
        self.assertEqual(self._cell("a|b"), "a|b")

    def test_duplicate_safe_columns_keep_both_values(self):
        rows = self._rows([{"=a": "first", "'=a": "second"}], ["=a", "'=a"])
        self.assertEqual(rows[0], ["'=a", "'=a"])
        self.assertEqual(rows[1], ["first", "second"])


class SettingsAliasTest(_Base):
    def test_vietqr_remaining_synonyms(self):
        result = services.update_vietqr_settings(self.conn, {
            "bank_id": "MB", "stk": "123456",
            "chu_tai_khoan": "NGUYEN VAN AN"})
        self.assertEqual(result["bank"], "MB")
        self.assertEqual(result["account"], "123456")
        self.assertEqual(result["account_name"], "NGUYEN VAN AN")
        result = services.update_vietqr_settings(self.conn, {
            "bin": "VCB", "so_tai_khoan": "999888",
            "ten_tai_khoan": "TRAN DUC"})
        self.assertEqual(result["bank"], "VCB")
        self.assertEqual(result["account"], "999888")
        self.assertEqual(result["account_name"], "TRAN DUC")

    def test_nested_settings_wrapper_unwrapped(self):
        result = services.update_vietqr_settings(self.conn, {
            "settings": {"bank": "TCB", "account": "111222",
                         "account_name": "LE VAN"}})
        self.assertEqual(result["bank"], "TCB")
        self.assertEqual(result["account"], "111222")
        result = services.update_dahahi_settings(self.conn, {
            "settings": {"domain": "https://scanner.local",
                         "device_code": "DEV1"}})
        self.assertEqual(result["domain"], "https://scanner.local")
        self.assertEqual(result["device_code"], "DEV1")

    def test_stale_settings_version_rejected(self):
        services.update_vietqr_settings(self.conn, {"bank": "MB"})
        current = services.get_vietqr_settings(self.conn)
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {
                "bank": "ACB",
                "settings_version": current["version"] - 1})
        services.update_dahahi_settings(
            self.conn, {"domain": "https://scanner.local"})
        current = services.get_dahahi_settings(self.conn)
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(self.conn, {
                "domain": "https://evil.local",
                "settings_version": current["version"] - 1})

    def test_dahahi_url_alias(self):
        result = services.update_dahahi_settings(
            self.conn, {"url": "https://scanner2.local"})
        self.assertEqual(result["domain"], "https://scanner2.local")

    def test_day_ticket_price_aliases(self):
        for payload in ({"price": 50000}, {"amount": 60000},
                        {"gia_ve": 70000}, {"ticket_price": 80000}):
            with self.subTest(payload=payload):
                result = services.update_day_ticket_price(self.conn, payload)
                self.assertEqual(
                    result["price_vnd"], next(iter(payload.values())))


class DayTicketSnapshotSearchTest(_Base):
    def test_search_by_snapshot_name_after_rename(self):
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        services.sell_day_ticket(self.conn, {
            "full_name": "Phạm Khách Vé", "phone": "0933334444",
            "method": "cash"})
        self.conn.execute(
            "UPDATE members SET full_name = 'Tên Mới Hoàn Toàn'"
            " WHERE phone = '0933334444'")
        self.conn.commit()
        for query in ("pham khach", "khach pham", "ten moi"):
            with self.subTest(query=query):
                result = services.list_day_tickets(self.conn, query)
                self.assertEqual(len(result["today_tickets"]), 1)
                self.assertEqual(len(result["leads"]), 1)


if __name__ == "__main__":
    unittest.main()
