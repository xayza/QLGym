"""Vòng rà soát 230 — hội viên/khách tiềm năng sâu lần mười sáu
(97/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Trạng thái chăm sóc/loại hồ sơ tiếng Việt (đã liên hệ/không quan
  tâm/chưa liên hệ, khách hàng tiềm năng/tiềm năng) bị từ chối khi
  nhập và đọc thành chưa liên hệ/hội viên thường ở dữ liệu đời cũ.
- B Khách vé ngày đời cũ đã có gói đang tập/sắp bắt đầu hoặc đã
  chuyển đổi (converted_at) biến mất khỏi danh sách hội viên mà cũng
  không còn trong danh sách chăm sóc vé ngày.
- C Xóa hồ sơ còn vé ngày chưa trả tiền hôm qua/tương lai được, khoản
  chờ thu biến mất khỏi quầy vé; vé đã hủy hiện trong hồ sơ thành
  "chưa thanh toán".
- D Chỉ số cơ thể kèm đơn vị (70kg/170cm/1m70/15%) bị từ chối khi
  nhập và hiện trống ở dữ liệu đời cũ.
- E SĐT ngăn bằng : ; | [ ] bị từ chối, email dán mailto:/khoảng
  trắng/filler bị từ chối; form sửa gửi lại nguyên văn SĐT/email đời
  cũ không hợp lệ thì không sửa được trường khác.
- F Tên chỉ ký hiệu (⭐) bị từ chối/hiện thành Hội viên HVxxxx, ghi
  chú chỉ filler vô hình vẫn lưu và hiện dòng trống.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
TOMORROW = TODAY + timedelta(days=1)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit230.db"
        self.conn = init_db(self.db_path)
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Member230 {self.seq}",
                   "phone": f"091523{self.seq:04d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def lead(self, phone="0902300001", paid=True):
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        return services.sell_day_ticket(self.conn, {
            "full_name": "Khách 230", "phone": phone,
            "method": "cash" if paid else "transfer", "paid": paid})

    def plan(self):
        self.conn.execute(
            "INSERT INTO plans(id,name,price_vnd,duration_months)"
            " VALUES(1,'P230',100000,1)")
        self.conn.commit()


class TestLeadLabels(_Base):
    def test_lead_status_vietnamese_payload_and_legacy(self):
        ticket = self.lead()
        mid = ticket["member_id"]
        for text, expected in (
                ("đã liên hệ", "contacted"), ("da lien he", "contacted"),
                ("liên hệ rồi", "contacted"),
                ("không quan tâm", "not_interested"),
                ("khong quan tam", "not_interested"),
                ("chưa liên hệ", ""), ("chua lien he", "")):
            result = services.update_lead_status(
                self.conn, mid, {"lead_status": text})
            self.assertEqual(result["lead_status"], expected, text)
        with self.assertRaises(services.GymError):
            services.update_lead_status(
                self.conn, mid, {"lead_status": "đang suy nghĩ"})
        for text, expected in (("đã liên hệ", "contacted"),
                               ("không quan tâm", "not_interested")):
            self.conn.execute(
                "UPDATE members SET lead_status = ? WHERE id = ?",
                (text, mid))
            self.conn.commit()
            self.assertEqual(
                services.get_member(self.conn, mid)["lead_status"],
                expected)
            leads = services.list_day_tickets(self.conn)["leads"]
            self.assertEqual(leads[0]["lead_status"], expected)

    def test_member_kind_vietnamese_variants(self):
        ticket = self.lead()
        mid = ticket["member_id"]
        for kind in ("khách hàng tiềm năng", "tiềm năng",
                     "khách chưa đăng ký gói", "potential customer"):
            self.conn.execute(
                "UPDATE members SET member_kind = ? WHERE id = ?",
                (kind, mid))
            self.conn.commit()
            member = services.get_member(self.conn, mid)
            self.assertEqual(member["member_kind"], "lead", kind)
            self.assertEqual(member["status"], "lead", kind)
            self.assertNotIn(
                mid, [m["id"] for m in services.list_members(self.conn)])


class TestLeadWithPackageVisible(_Base):
    def test_lead_active_or_upcoming_or_converted_in_member_list(self):
        self.plan()
        active = self.member()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id,plan_id,start_date,"
            "end_date,status) VALUES(?,1,?,?,'active')",
            (active["id"], YESTERDAY.isoformat(),
             (TODAY + timedelta(days=30)).isoformat()))
        self.conn.execute(
            "UPDATE members SET member_kind='lead' WHERE id=?",
            (active["id"],))
        upcoming = self.member()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id,plan_id,start_date,"
            "end_date,status) VALUES(?,1,?,?,'active')",
            (upcoming["id"], TOMORROW.isoformat(),
             (TODAY + timedelta(days=60)).isoformat()))
        self.conn.execute(
            "UPDATE members SET member_kind='lead' WHERE id=?",
            (upcoming["id"],))
        converted = self.member()
        self.conn.execute(
            "UPDATE members SET member_kind='lead',"
            " converted_at=CURRENT_TIMESTAMP WHERE id=?",
            (converted["id"],))
        plain_lead = self.lead(phone="0902300002")
        self.conn.commit()
        listed = {m["id"]: m for m in services.list_members(self.conn)}
        self.assertEqual(listed[active["id"]]["status"], "active")
        self.assertEqual(listed[upcoming["id"]]["status"], "pending")
        self.assertIn(converted["id"], listed)
        self.assertEqual(
            services.get_member(self.conn, upcoming["id"])["status"],
            "pending")
        self.assertEqual(
            services.get_member(self.conn, converted["id"])["member_kind"],
            "member")
        self.assertNotIn(plain_lead["member_id"], listed)


class TestDeleteDayTicketDebt(_Base):
    def test_delete_blocked_unpaid_past_and_future_ticket(self):
        for delta in (-1, 1):
            ticket = self.lead(phone=f"090230001{delta + 1}", paid=False)
            day = (TODAY + timedelta(days=delta)).isoformat()
            self.conn.execute(
                "UPDATE day_tickets SET valid_date = ? WHERE id = ?",
                (day, ticket["id"]))
            self.conn.commit()
            with self.assertRaises(services.GymError):
                services.delete_member(self.conn, ticket["member_id"])

    def test_delete_allowed_paid_past_ticket(self):
        ticket = self.lead(phone="0902300015", paid=True)
        self.conn.execute(
            "UPDATE day_tickets SET valid_date = ? WHERE id = ?",
            (YESTERDAY.isoformat(), ticket["id"]))
        self.conn.commit()
        self.assertEqual(
            services.delete_member(self.conn, ticket["member_id"]),
            {"ok": True})


class TestMeasurementUnits(_Base):
    def test_units_input_and_legacy(self):
        m = self.member()
        services.add_measurement(self.conn, m["id"], {
            "weight_kg": "70,5 kg", "height_cm": "1m70",
            "body_fat_percent": "15%"})
        services.add_measurement(self.conn, m["id"], {
            "measured_on": YESTERDAY.isoformat(),
            "weight_kg": "70000g", "height_cm": "1.65m",
            "body_fat_percent": "14 phần trăm"})
        items = services.list_measurements(self.conn, m["id"])
        self.assertEqual(items[0]["weight_kg"], 70.5)
        self.assertEqual(items[0]["height_cm"], 170.0)
        self.assertEqual(items[0]["body_fat_percent"], 15.0)
        self.assertIsNotNone(items[0]["bmi"])
        self.assertEqual(items[1]["weight_kg"], 70.0)
        self.assertEqual(items[1]["height_cm"], 165.0)
        self.assertEqual(items[1]["body_fat_percent"], 14.0)
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, m["id"], {"weight_kg": "70 cm"})
        self.conn.execute(
            "INSERT INTO member_measurements(member_id,measured_on,"
            "weight_kg,height_cm,body_fat_percent,note)"
            " VALUES(?,?,?,?,?,'')",
            (m["id"], YESTERDAY.isoformat(), "68kg", "170cm", "13%"))
        self.conn.commit()
        legacy = next(
            item for item in services.list_measurements(self.conn, m["id"])
            if item["weight_kg"] == 68.0)
        self.assertEqual(
            (legacy["weight_kg"], legacy["height_cm"],
             legacy["body_fat_percent"]), (68.0, 170.0, 13.0))


class TestContactPasteAndLegacyResend(_Base):
    def test_phone_separators_and_email_paste_forms(self):
        phones = ["0901:234:567", "0901;234;568", "[0901] 234 569",
                  "0901|234|570"]
        for phone in phones:
            made = services.create_member(self.conn, {
                "full_name": "Phone 230", "phone": phone})
            self.assertTrue(made["phone"].startswith("0901234"), phone)
        emails = ["mailto:an230@example.com", "binh @example.com",
                  "chi\u3164@example.com", "dung\u200b@example.com",
                  "<em@example.com>"]
        for index, email in enumerate(emails):
            made = services.create_member(self.conn, {
                "full_name": "Mail 230",
                "phone": f"09023002{index:02d}", "email": email})
            self.assertNotIn("mailto", made["email"])
            self.assertNotIn(" ", made["email"])
            self.assertTrue(made["email"].endswith("@example.com"), email)
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {
                "full_name": "Bad 230", "phone": "0902300299",
                "email": "khong-phai-email"})

    def test_unchanged_legacy_contact_resend_does_not_block_edit(self):
        m = self.member(email="ok230@example.com")
        self.conn.execute(
            "UPDATE members SET email='khong-phai-email', phone='12345'"
            " WHERE id=?", (m["id"],))
        self.conn.commit()
        profile = services.get_member(self.conn, m["id"])
        edited = services.update_member(self.conn, m["id"], {
            "full_name": "Đã Sửa 230", "phone": profile["phone"],
            "email": profile["email"],
            "expected_version": profile["version"]})
        self.assertEqual(edited["full_name"], "Đã Sửa 230")
        self.assertEqual(edited["phone"], "12345")
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, m["id"], {
                "email": "email-moi-sai"})


class TestSymbolNameFillerNote(_Base):
    def test_symbol_name_and_filler_note(self):
        made = services.create_member(self.conn, {
            "full_name": "⭐", "phone": "0902300030",
            "note": "\u3164\u2800"})
        self.assertEqual(made["full_name"], "⭐")
        self.assertEqual(made["note"], "")
        listed = [m for m in services.list_members(self.conn)
                  if m["id"] == made["id"]][0]
        self.assertEqual(listed["full_name"], "⭐")
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {
                "full_name": "---", "phone": "0902300031"})
        legacy = self.member()
        self.conn.execute(
            "UPDATE members SET full_name='⭐', note='\u3164' WHERE id=?",
            (legacy["id"],))
        self.conn.commit()
        profile = services.get_member(self.conn, legacy["id"])
        self.assertEqual(profile["full_name"], "⭐")
        self.assertEqual(profile["note"], "")
        # Mở lại DB: migration không đổi tên ký hiệu thành Hội viên HV.
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.assertEqual(
            services.get_member(self.conn, legacy["id"])["full_name"],
            "⭐")


if __name__ == "__main__":
    unittest.main()
