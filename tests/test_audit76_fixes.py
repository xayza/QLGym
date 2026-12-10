"""Vòng 76: tìm kiếm/xuất CSV/cài đặt sâu lần ba.

Lỗi tái hiện trước khi sửa:
- Tìm kiếm không chuẩn hóa tương thích Unicode: tên toàn giác tìm bằng
  chữ thường (và ngược lại) không ra người.
- Đăng ký/thanh toán/ra vào/hóa đơn mồ côi đời cũ (hội viên/gói/hóa đơn
  đã xóa cứng) mất khỏi danh sách và CSV dù báo cáo vẫn tính tiền;
  lọc đăng ký member_id=0 trả toàn bộ đăng ký mọi hội viên.
- CSV formula bắt đầu bằng ký tự định dạng vô hình khác zero-width
  (soft hyphen, word joiner, bidi...) không được trung hòa.
- Cài đặt DAHAHI cũ chứa credential/query trong domain/api_url và
  last_status vẫn trả nguyên cho nhân viên/PT.
- Sửa từng phần cài đặt bị chặn bởi trường cũ rác không liên quan
  (tắt DAHAHI khi domain cũ hỏng), domain IPv6 hỏng vỡ ValueError thô,
  tên tài khoản VietQR nhận ký tự vô hình/bidi.
"""
from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db
from app.server import QLGymHandler


class Audit76Base(unittest.TestCase):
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
            "phone": f"090600{self._phone:04d}",
        })


class SearchCompatibilityTest(Audit76Base):
    def test_fullwidth_name_and_query_match_ascii(self):
        wide = self.member("Ａｎｎａ Ｌｅ")
        plain = self.member("Nguyen Van Duc")
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "anna le")],
            [wide["id"]])
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "ｎｇｕｙｅｎ")],
            [plain["id"]])


class OrphanHistoryTest(Audit76Base):
    def test_orphan_rows_stay_in_lists_and_filter_validated(self):
        member = self.member()
        plan = services.create_plan(self.conn, {
            "name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, plan_name_snapshot) VALUES"
            " (?, 99999, date('now'), date('now','+30 day'), 'active',"
            " '  Gói mồ côi  ')", (member["id"],))
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, plan_name_snapshot) VALUES"
            " (99998, ?, date('now'), date('now','+30 day'), 'active', '')",
            (plan["id"],))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, note)"
            " VALUES (99997, 123000, 'cash', 'orphan payment')")
        cur = self.conn.execute(
            "INSERT INTO invoices(member_id, code, total_vnd, paid_vnd,"
            " status) VALUES (99996, 'HD999996', 200000, 50000, 'partial')")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, note)"
            " VALUES (?, 50000, 'cash', 'orphan member')", (cur.lastrowid,))
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, source, result)"
            " VALUES (99995, CURRENT_TIMESTAMP, 'manual', 'accepted')")
        self.conn.commit()

        subs = services.list_subscriptions(self.conn)
        self.assertEqual(len(subs), 3)
        self.assertIn("Gói mồ côi", [s["plan_name"] for s in subs])
        self.assertIn("", [s["member_name"] for s in subs])
        payments = services.list_payments(self.conn)
        self.assertEqual(
            sorted(p["amount_vnd"] for p in payments), [50000, 123000])
        self.assertEqual(len(services.list_checkins(self.conn, limit=None)), 1)
        self.assertEqual(len(services.list_invoices(self.conn)), 2)
        for bad in (0, -1, "0", "-2"):
            with self.subTest(member_id=bad):
                with self.assertRaises(services.GymError):
                    services.list_subscriptions(self.conn, bad)


class CsvFormulaInvisibleTest(unittest.TestCase):
    def test_format_char_prefixes_neutralized(self):
        handler = object.__new__(QLGymHandler)
        handler.headers = {}
        handler.wfile = io.BytesIO()
        handler.send_response = lambda status: None
        handler.send_header = lambda key, value: handler.headers.__setitem__(key, value)
        handler.end_headers = lambda: None
        values = ["\u00ad=cmd", "\u061c=cmd", "\u2060=cmd", "\ufe0f=cmd",
                  "\u034f=cmd", "\u202e=cmd", "\u180e=cmd"]
        handler.send_csv("x.csv", [{"a": v} for v in values], ["a"])
        text = handler.wfile.getvalue().decode("utf-8-sig")
        for value in values:
            with self.subTest(value=repr(value)):
                self.assertIn("'" + value, text)


class LegacySettingsTest(Audit76Base):
    def _legacy_dahahi(self):
        services.set_setting(
            self.conn, "dahahi_domain",
            "https://user:pass@host.example/path?token=abc")
        services.set_setting(
            self.conn, "dahahi_api_url", "https://host.example/api?key=xyz")
        services.set_setting(
            self.conn, "dahahi_last_status",
            "Lỗi https://user:pass@host.example/?token=abc")
        services.set_setting(self.conn, "dahahi_app_key", "appkey")
        self.conn.commit()

    def test_legacy_dahahi_credentials_hidden_from_non_admin(self):
        self._legacy_dahahi()
        for role in ("staff", "trainer"):
            with self.subTest(role=role):
                settings = services.get_dahahi_settings(
                    self.conn, for_role=role)
                blob = repr(settings)
                self.assertNotIn("pass", blob)
                self.assertNotIn("token=abc", blob)
                self.assertNotIn("key=xyz", blob)
                self.assertIn("host.example", settings["domain"])
        admin = services.get_dahahi_settings(self.conn, for_role="admin")
        self.assertIn("host.example", admin["domain"])

    def test_partial_settings_update_ignores_legacy_garbage(self):
        self._legacy_dahahi()
        result = services.update_dahahi_settings(
            self.conn, {"enabled": False})
        self.assertFalse(result["enabled"])
        result = services.update_dahahi_settings(
            self.conn, {"poll_minutes": 15})
        self.assertEqual(result["poll_minutes"], 15)

        services.set_setting(self.conn, "vietqr_bank", "../evil")
        services.set_setting(self.conn, "vietqr_account", "12?x")
        self.conn.commit()
        result = services.update_vietqr_settings(
            self.conn, {"account_name": "NGUYEN VAN A"})
        self.assertEqual(result["account_name"], "NGUYEN VAN A")
        # Trường gửi tường minh vẫn bị kiểm tra chặt.
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {"bank": "../evil"})

    def test_bad_ipv6_domain_is_friendly_error(self):
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(
                self.conn, {"domain": "http://[::1"})

    def test_vietqr_account_name_invisible_rejected(self):
        for name in ("NGUYEN\u200bVAN A", "NGUYEN\u202eVAN A"):
            with self.subTest(name=repr(name)):
                with self.assertRaises(services.GymError):
                    services.update_vietqr_settings(self.conn, {
                        "bank": "MB", "account": "123456",
                        "account_name": name})


if __name__ == "__main__":
    unittest.main()
