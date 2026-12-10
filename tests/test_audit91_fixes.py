"""Vòng 91: tìm kiếm/CSV/cài đặt sâu lần năm.

Lỗi tái hiện trước khi sửa:
- Tên/mã mặt đời cũ chứa ký tự vô hình, SĐT lưu dạng +84 có dấu cách
  (trùng số nên migration giữ nguyên), tên chữ Latinh mở rộng và trạng
  thái enrolled viết hoa/thừa khoảng trắng làm tìm kiếm không ra người.
- Cài đặt đời cũ value NULL thành chữ "None", key khác hoa/thừa khoảng
  trắng bị bỏ qua, token/secret chỉ khoảng trắng vẫn báo đã cấu hình.
- CSV xuất bytes thành "b'...'", bool thành True/False, dấu công thức
  toàn giác/Unicode không được trung hòa.
- URL DAHAHI IPv6 cho nhân viên/PT mất ngoặc vuông nên địa chỉ sai.
- Gửi token/secret toàn khoảng trắng, 0/False bị bỏ qua hoặc lưu thành
  "0"; tên tài khoản chỉ dấu tổ hợp vẫn được nhận/báo đã cấu hình.
"""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db
from app.server import QLGymHandler


class Audit91Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self._phone = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name=None):
        self._phone += 1
        return services.create_member(self.conn, {
            "full_name": name or f"Hội viên {self._phone}",
            "phone": f"090700{self._phone:04d}",
        })


class SearchLegacyTest(Audit91Base):
    def test_invisible_phone_foreign_and_face_status_search(self):
        legacy = self.member("Nguyen Van Duc")
        self.conn.execute(
            "UPDATE members SET full_name = ?, phone = ?, email = ?"
            " WHERE id = ?",
            ("Ngu\u200byen Van Duc", "+84 901 234 567",
             "duc\u202e@example.com", legacy["id"]))
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, ?)",
            (legacy["id"], "FACE\u200b777", " Enrolled "))
        self.conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, source, result)"
            " VALUES (?, CURRENT_TIMESTAMP, 'face', 'accepted')",
            (legacy["id"],))
        foreign = self.member("Søren Łukasz Straße")
        self.conn.commit()

        self.assertEqual(
            [m["id"] for m in services.list_members(
                self.conn, "nguyen 0901234567")],
            [legacy["id"]])
        self.assertEqual(
            [m["id"] for m in services.list_members(
                self.conn, "face777")],
            [legacy["id"]])
        self.assertEqual(
            [c["member_id"] for c in services.list_checkins(
                self.conn, "duc@example.com")],
            [legacy["id"]])
        self.assertEqual(
            [m["id"] for m in services.list_members(
                self.conn, "soren lukasz strasse")],
            [foreign["id"]])


class LegacySettingsValueTest(Audit91Base):
    def test_null_blob_key_variant_and_whitespace_secret(self):
        self.conn.execute("DROP TABLE app_settings")
        self.conn.execute(
            "CREATE TABLE app_settings"
            "(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        rows = [
            ("vietqr_bank", None),
            ("vietqr_account", None),
            ("vietqr_account_name", None),
            ("vietqr_sepay_token", "   "),
            ("dahahi_domain", None),
            ("dahahi_secret_key", "   "),
            ("dahahi_enabled", None),
            ("dahahi_poll_minutes", None),
            (" VietQR_Bank ", b"MB"),
        ]
        self.conn.executemany(
            "INSERT INTO app_settings(key, value) VALUES (?, ?)", rows)
        self.conn.commit()

        self.assertEqual(
            services.get_setting(self.conn, "missing", "fallback"),
            "fallback")
        vietqr = services.get_vietqr_settings(self.conn)
        self.assertEqual(vietqr["bank"], "MB")
        self.assertEqual(vietqr["account"], "")
        self.assertEqual(vietqr["account_name"], "")
        self.assertFalse(vietqr["sepay_set"])
        dahahi = services.get_dahahi_settings(
            self.conn, include_secret=True)
        self.assertEqual(dahahi["domain"], "")
        self.assertEqual(dahahi["secret_key"], "")
        self.assertFalse(dahahi["secret_set"])


class CsvLegacyValueTest(unittest.TestCase):
    def test_bytes_none_bool_and_unicode_formula_neutralized(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = (
            lambda key, value: handler.headers.__setitem__(key, value))
        handler.end_headers = lambda: None
        values = [
            b"=cmd", b"Nguyen", None, True, False,
            "＝2+2", "＋2+2", "－2+2", "＠SUM(A1)", "−2+2",
        ]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        lines = handler.wfile.getvalue().decode("utf-8-sig").splitlines()
        self.assertEqual(lines, [
            "a", "'=cmd", "Nguyen", '""', "1", "0",
            "'＝2+2", "'＋2+2", "'－2+2", "'＠SUM(A1)", "'−2+2",
        ])


class DahahiPublicUrlTest(Audit91Base):
    def test_ipv6_public_url_keeps_brackets_and_hides_credentials(self):
        services.set_setting(
            self.conn, "dahahi_domain",
            "http://[::1]:8080/path?token=abc")
        services.set_setting(
            self.conn, "dahahi_api_url",
            "https://user:pass@[2001:db8::1]/api?key=xyz")
        services.set_setting(
            self.conn, "dahahi_last_status",
            "Lỗi http://user:pass@[::1]:8080/?token=abc")
        self.conn.commit()

        settings = services.get_dahahi_settings(
            self.conn, for_role="staff")
        self.assertEqual(settings["domain"], "http://[::1]:8080")
        self.assertEqual(settings["api_url"], "https://[2001:db8::1]")
        self.assertIn("http://[::1]:8080", settings["last_status"])
        self.assertNotIn("pass", repr(settings))
        self.assertNotIn("token=abc", repr(settings))


class SettingsPayloadTest(Audit91Base):
    def test_explicit_secret_junk_rejected_and_existing_kept(self):
        services.set_setting(self.conn, "vietqr_sepay_token", "old-token")
        services.set_setting(self.conn, "dahahi_secret_key", "old-secret")
        self.conn.commit()
        for value in ("   ", 0, False):
            with self.subTest(kind="sepay", value=repr(value)):
                with self.assertRaises(services.GymError):
                    services.update_vietqr_settings(
                        self.conn, {"sepay_token": value})
            with self.subTest(kind="dahahi", value=repr(value)):
                with self.assertRaises(services.GymError):
                    services.update_dahahi_settings(
                        self.conn, {"secret_key": value})
        self.assertEqual(
            services.get_setting(self.conn, "vietqr_sepay_token"),
            "old-token")
        self.assertEqual(
            services.get_setting(self.conn, "dahahi_secret_key"),
            "old-secret")

    def test_combining_only_account_name_rejected_not_configured(self):
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {
                "bank": "MB", "account": "123456",
                "account_name": "\u0301\u0300",
            })
        services.set_setting(self.conn, "vietqr_bank", "MB")
        services.set_setting(self.conn, "vietqr_account", "123456")
        services.set_setting(
            self.conn, "vietqr_account_name", "\u0301\u0300")
        self.conn.commit()
        settings = services.get_vietqr_settings(self.conn)
        self.assertFalse(settings["configured"])
        self.assertIsNone(services.vietqr_url(
            self.conn,
            {"id": 1, "code": "HD000001", "status": "unpaid",
             "total_vnd": 300000, "paid_vnd": 0, "discount_vnd": 0},
            300000))


if __name__ == "__main__":
    unittest.main()
