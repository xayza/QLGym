"""Vòng 121: tìm kiếm/CSV/cài đặt sâu lần bảy.

Lỗi tái hiện trước khi sửa:
- SĐT lưu dạng số thực (901234567.0) tìm bằng 0901234567 không ra và
  hiện/xuất sai số; mã mặt liên kết member_id BLOB/toàn giác không
  tìm được người; từ không thuộc Latinh trong truy vấn bị bỏ qua nên
  "王伟 nguyen" khớp oan người tên Nguyen.
- CSV xuất Decimal/datetime/memoryview nguyên văn, ô công thức tiền
  tố ký tự filler/braille blank không trung hòa; giờ xuất dạng ngày
  thuần dd-mm-yyyy/toàn giác giữ nguyên văn.
- Key cài đặt dấu chấm/gạch/khoảng trắng bị bỏ qua; tài khoản VietQR
  lưu 123456.0 thành 1234560 (QR sai tài khoản); DAHAHI enabled=2
  thành tắt, poll 1.000 thành 1 phút.
"""
from __future__ import annotations

import io
import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from app import services
from app.db import init_db
from app.server import QLGymHandler


class Audit121Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class SearchRuntimeVariantTest(Audit121Base):
    def test_float_phone_blob_face_and_nonlatin_token(self):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES ('HV1', 'Nguyen Duc', 901234567.0, 'duc@x.vn')")
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES ('HV2', 'Wang Wei 王伟', '0902222222', '')")
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES ('HV3', 'Tran An', '0903333333', '')")
        ids = {
            row["code"]: row["id"]
            for row in self.conn.execute("SELECT id, code FROM members")}
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status)"
            " VALUES (CAST(? AS BLOB), 'FACE99', 'enrolled')",
            (str(ids["HV1"]),))
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status)"
            " VALUES (?, 'FACE77', 'enrolled')",
            ("".join(chr(0xFF10 + int(ch)) for ch in str(ids["HV3"])),))
        self.conn.commit()

        for query, expected in (
            ("0901234567", ["HV1"]),
            ("FACE99", ["HV1"]),
            ("FACE77", ["HV3"]),
            ("王伟 nguyen", []),
            ("王伟 wei", ["HV2"]),
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    [m["code"] for m in services.list_members(self.conn, query)],
                    expected)
        member = services.list_members(self.conn, "0901234567")[0]
        self.assertEqual(member["phone"], "0901234567")


class CsvRuntimeVariantTest(unittest.TestCase):
    def test_types_filler_formula_and_date_only_export_time(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = (
            lambda key, value: handler.headers.__setitem__(key, value))
        handler.end_headers = lambda: None
        values = [
            Decimal("300000.00"), date(2026, 12, 9),
            datetime(2026, 12, 9, 17, 30), memoryview(b"abc"),
            "\u3164=cmd", "\uffa0=cmd", "\u2800=cmd", "\u115f=cmd",
        ]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        self.assertEqual(lines, [
            "a", "300000", "2026-12-09", "2026-12-09 17:30:00", "abc",
            "'\u3164=cmd", "'\uffa0=cmd", "'\u2800=cmd", "'\u115f=cmd",
        ])
        for raw in ("09-12-2026", "09/12/2026", "２０２６-１２-０９"):
            with self.subTest(raw=raw):
                row = services._localize_times({"paid_at": raw}, ("paid_at",))
                self.assertEqual(row["paid_at"], "2026-12-09 00:00:00")


class SettingsRuntimeVariantTest(Audit121Base):
    def test_separator_keys_float_account_enabled_and_poll(self):
        rows = [
            ("vietqr.bank", "MB"),
            ("vietqr-account", 123456.0),
            ("vietqr account name", "NGUYEN VAN A"),
            ("dahahi.enabled", "2"),
            ("dahahi-poll-minutes", "１.０００"),
            ("dahahi domain", "https://scanner.local"),
        ]
        self.conn.executemany(
            "INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)",
            rows)
        self.conn.commit()

        vietqr = services.get_vietqr_settings(self.conn)
        self.assertEqual(vietqr["bank"], "MB")
        self.assertEqual(vietqr["account"], "123456")
        self.assertEqual(vietqr["account_name"], "NGUYEN VAN A")
        self.assertTrue(vietqr["configured"])
        dahahi = services.get_dahahi_settings(self.conn)
        self.assertTrue(dahahi["enabled"])
        self.assertEqual(dahahi["poll_minutes"], 1000)
        self.assertEqual(dahahi["domain"], "https://scanner.local")


if __name__ == "__main__":
    unittest.main()
