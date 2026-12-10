"""Vòng 106: tìm kiếm/CSV/cài đặt sâu lần sáu.

Lỗi tái hiện trước khi sửa:
- Gõ SĐT dạng chấm nhóm số (0901.234.567 / +84.901...) tìm không ra
  người; trạng thái enrolled toàn giác làm mã mặt không tìm được.
- Key cài đặt toàn giác/chứa ký tự vô hình bị bỏ qua; enabled DAHAHI
  lưu "ｙｅｓ" thành tắt lặng lẽ.
- last_status DAHAHI chứa URL viết hoa scheme / scheme-relative / ftp
  kèm credential bị trả nguyên cho nhân viên/PT.
- Nhập VietQR ngân hàng/tài khoản toàn giác bị từ chối dù đường đọc
  cài đặt cũ đã chuẩn hóa dạng này.
- CSV chứa surrogate vỡ UnicodeEncodeError khi xuất; NaN/Infinity,
  số thực nguyên, NUL và dấu kết hợp bao (Me) trước dấu công thức
  xuất nguyên văn làm Excel đọc sai.
"""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db
from app.server import QLGymHandler


class Audit106Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self._phone = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name=None, phone=None):
        self._phone += 1
        return services.create_member(self.conn, {
            "full_name": name or f"Hội viên {self._phone}",
            "phone": phone or f"090800{self._phone:04d}",
        })


class SearchDottedPhoneTest(Audit106Base):
    def test_dotted_phone_and_fullwidth_face_status(self):
        member = self.member("Nguyễn Văn Đức", "0901234567")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, ?)",
            (member["id"], "FACE888", "ｅｎｒｏｌｌｅｄ"))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.commit()
        for query in ("0901.234.567", "+84.901.234.567", "face888"):
            with self.subTest(query=query):
                self.assertEqual(
                    [m["id"] for m in services.list_members(self.conn, query)],
                    [member["id"]])


class SettingsKeyVariantTest(Audit106Base):
    def test_fullwidth_invisible_key_and_enabled(self):
        self.conn.execute("DROP TABLE app_settings")
        self.conn.execute(
            "CREATE TABLE app_settings"
            "(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        rows = [
            ("ｖｉｅｔｑｒ＿ｂａｎｋ", "MB"),
            ("vietqr\u200b_account", "123456"),
            ("vietqr_account_name", "NGUYEN VAN A"),
            ("dahahi_enabled", "ｙｅｓ"),
            ("dahahi_domain", "https://scanner.local"),
        ]
        self.conn.executemany(
            "INSERT INTO app_settings(key, value) VALUES (?, ?)", rows)
        self.conn.commit()

        vietqr = services.get_vietqr_settings(self.conn)
        self.assertEqual(vietqr["bank"], "MB")
        self.assertEqual(vietqr["account"], "123456")
        self.assertTrue(vietqr["configured"])
        dahahi = services.get_dahahi_settings(self.conn)
        self.assertTrue(dahahi["enabled"])


class DahahiPublicStatusTest(Audit106Base):
    def test_uppercase_schemeless_ftp_urls_hide_credentials(self):
        services.set_setting(
            self.conn, "dahahi_last_status",
            "Lỗi HTTPS://user:pass@scanner.local/api?token=abc,"
            " //user2:pass2@other.local/x?k=1,"
            " ftp://u:p@ftp.local/f")
        self.conn.commit()

        settings = services.get_dahahi_settings(
            self.conn, for_role="staff")
        status = settings["last_status"]
        for leaked in ("pass", "pass2", "token=abc", "k=1", "u:p@"):
            self.assertNotIn(leaked, status)
        self.assertIn("scanner.local", status)


class VietqrFullwidthInputTest(Audit106Base):
    def test_fullwidth_bank_account_accepted_normalized(self):
        saved = services.update_vietqr_settings(self.conn, {
            "bank": "ｍｂ",
            "account": "１２３４５６",
            "account_name": "NGUYEN VAN A",
        })
        self.assertEqual(saved["bank"], "MB")
        self.assertEqual(saved["account"], "123456")
        self.assertTrue(saved["configured"])


class CsvLegacyValueTest(unittest.TestCase):
    def test_surrogate_nan_nul_and_enclosing_formula(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = (
            lambda key, value: handler.headers.__setitem__(key, value))
        handler.end_headers = lambda: None
        values = [
            float("nan"), float("inf"), -float("inf"), 300000.0,
            "a\x00b", "x\ud800y", "\u20e3=cmd",
        ]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        self.assertEqual(lines, [
            "a", '""', '""', '""', "300000",
            "ab", "xy", "'\u20e3=cmd",
        ])


if __name__ == "__main__":
    unittest.main()
