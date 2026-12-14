"""Vòng 225: báo cáo/dashboard/chuông sâu lần 14.

A. Mã hóa đơn biến thể (toàn giác/Ả Rập) trên phiếu thu/hoàn vé ngày
   không được làm mất tách doanh thu vé ngày ở báo cáo/dashboard.
B. Lượt ra ghi giờ tương lai đời cũ: hồ sơ coi còn trong phòng nên
   dashboard/báo cáo/danh sách điểm danh cũng phải đếm đang trong
   phòng (JS isInsideNow ở harness riêng).
C. Vé ngày trạng thái canceled/đã hủy là đã hủy ở mọi đường; đếm vé
   báo cáo/dashboard không tính vé hủy, ngày rác hoặc ngày tương lai.
D. Chuông mặt lạ không đếm mã placeholder và gộp mã biến thể dấu tổ
   hợp/chữ số Unicode như khóa nhận diện quét mặt.
E. At-risk không gồm khách vé ngày (lead), mã/SĐT/avatar thô đời cũ
   hiện như hồ sơ.
F. Sinh nhật hội viên đang khóa không lên nhắc dashboard.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit225Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        self.today = services.today()
        self.yesterday = self.today - timedelta(days=1)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def sell(self, name="Khách Vé", phone="0902000001", **kw):
        payload = {"full_name": name, "phone": phone, "method": "cash"}
        payload.update(kw)
        return services.sell_day_ticket(self.conn, payload)

    def member_with_plan(self, name="Hội Viên", phone="0902000010",
                         start_days_ago=0, months=3):
        member = services.create_member(
            self.conn, {"full_name": name, "phone": phone})
        try:
            plan = services.create_plan(
                self.conn, {"name": f"{months} tháng {phone}",
                            "price_vnd": 300000,
                            "duration_months": months})
        except services.GymError:
            plan = next(
                item for item in services.list_plans(self.conn)
                if item["duration_months"] == months)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
            "start_date": (self.today
                           - timedelta(days=start_days_ago)).isoformat()})
        return member, plan, sub


class MoneyEventVariantInvoiceTest(Audit225Base):
    def test_variant_invoice_id_keeps_day_ticket_split(self):
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên Vé",
                        "phone": "0902000001"})
        ticket = self.sell()
        self.assertEqual(ticket["member_id"], member["id"])
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        fullwidth = "".join(
            chr(0xFF10 + int(ch)) for ch in str(ticket["invoice_id"]))
        self.conn.execute(
            "UPDATE payments SET invoice_id = ? WHERE invoice_id = ?",
            (fullwidth, ticket["invoice_id"]))
        self.conn.execute(
            "UPDATE day_tickets SET invoice_id = ?, valid_date = ?"
            " WHERE id = ?",
            (fullwidth, self.today.strftime("%d-%m-%Y"), ticket["id"]))
        self.conn.commit()
        listed = services.list_members(self.conn)[0]
        self.assertTrue(listed["has_day_ticket_today"])
        arabic = "".join(
            chr(0x660 + int(ch)) for ch in str(ticket["invoice_id"]))
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " created_at) VALUES (?, ?, 10000, CURRENT_TIMESTAMP)",
            (arabic, ticket["member_id"]))
        self.conn.commit()
        report = services.report_summary(
            self.conn, self.today.isoformat(), self.today.isoformat())
        self.assertEqual(report["day_ticket_revenue_vnd"], 40000)
        self.assertEqual(report["membership_revenue_vnd"], 0)
        self.assertEqual(report["revenue_vnd"], 40000)
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["revenue_day_ticket_today_vnd"], 40000)
        self.assertEqual(dash["day_tickets_today"], 1)


class FutureCheckoutInsideTest(Audit225Base):
    def test_future_checkout_still_inside_everywhere(self):
        member, _plan, sub = self.member_with_plan(start_days_ago=2)
        other, _p2, sub2 = self.member_with_plan(
            "Người Khác", "0902000011", start_days_ago=2)
        # Giờ lưu là UTC: "ngày mai 03:00" theo ngày địa phương có
        # thể đã qua ở múi giờ âm buổi tối (New York), nên mốc tương
        # lai phải tính tương đối từ bây giờ UTC.
        now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
        checkin_at = (now_utc - timedelta(days=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        checkout_at = (now_utc + timedelta(days=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id,"
            " checkin_at, checkout_at, result, source)"
            " VALUES (?, ?, ?, ?, 'accepted', 'manual')",
            (member["id"], sub["id"], checkin_at, checkout_at))
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id,"
            " checkin_at, checkout_at, result, source)"
            " VALUES (?, ?, ?, ?, 'accepted', 'manual')",
            (other["id"], sub2["id"],
             self.yesterday.isoformat() + " 04:00:00",
             self.yesterday.isoformat() + " 05:00:00"))
        self.conn.commit()
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], 1)
        self.assertEqual(
            [row["member_id"] for row in dash["inside_list"]],
            [member["id"]])
        self.assertIsNone(dash["inside_list"][0]["checkout_at"])
        report = services.report_summary(self.conn)
        self.assertEqual(report["inside_now"], 1)
        detail = services.member_detail(self.conn, member["id"])
        self.assertIsNotNone(detail["open_checkin"])
        listed = services.list_checkins(self.conn, limit=1)
        self.assertIn(member["id"],
                      [row["member_id"] for row in listed])


class DayTicketCancelledCountTest(Audit225Base):
    def test_cancelled_variants_and_garbage_future_not_counted(self):
        keep = self.sell()
        gone1 = self.sell("Khách Hai", "0902000002")
        gone2 = self.sell("Khách Ba", "0902000003")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute(
            "UPDATE day_tickets SET status = 'canceled' WHERE id = ?",
            (gone1["id"],))
        self.conn.execute(
            "UPDATE day_tickets SET status = 'đã hủy' WHERE id = ?",
            (gone2["id"],))
        tomorrow = (self.today + timedelta(days=1)).isoformat()
        for valid_date in (tomorrow, self.today.isoformat() + "X",
                           "9999-1X-99"):
            self.conn.execute(
                "INSERT INTO day_tickets(member_id, invoice_id,"
                " valid_date, price_vnd, status)"
                " VALUES (?, ?, ?, 50000, 'valid')",
                (keep["member_id"], keep["invoice_id"], valid_date))
        self.conn.commit()
        report = services.report_summary(
            self.conn, self.today.isoformat(), tomorrow)
        self.assertEqual(report["day_ticket_count"], 1)
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["day_tickets_today"], 1)
        today_tickets = services.list_day_tickets(
            self.conn)["today_tickets"]
        self.assertEqual([t["id"] for t in today_tickets], [keep["id"]])


class BellUnknownFaceTest(Audit225Base):
    def test_placeholder_and_identity_variants_not_double_counted(self):
        member = services.create_member(
            self.conn, {"full_name": "Có Mã", "phone": "0902000020"})
        code = services.get_member(self.conn, member["id"])["code"]
        combining_code = code[:2] + "\u0301" + code[2:]
        occurred = self.yesterday.isoformat() + " 10:00:00"
        for external in ("unknown", "0", "N/A", combining_code,
                         "FACE\u0661", "FACE\u03011"):
            self.conn.execute(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result, occurred_at) VALUES (NULL, ?, 'rejected', ?)",
                (external, occurred))
        self.conn.commit()
        face = [item for item in services.get_notifications(self.conn)
                if item["kind"] == "face"]
        self.assertEqual(len(face), 1)
        self.assertTrue(face[0]["title"].startswith("1 mặt mới"),
                        face[0]["title"])
        listed = [event.get("external_member_id")
                  for event in services.list_face_events(self.conn)]
        for placeholder in ("unknown", "0", "N/A"):
            self.assertNotIn(placeholder, listed)


class AtRiskRawMemberTest(Audit225Base):
    def test_lead_excluded_and_raw_fields_cleaned(self):
        normal, _p, _s = self.member_with_plan(
            "Vắng Lâu", "0902000030", start_days_ago=30)
        lead, _p2, _s2 = self.member_with_plan(
            "Khách Lead", "0902000031", start_days_ago=30)
        self.conn.execute(
            "UPDATE members SET code = '', phone = ?,"
            " avatar_path = 'javascript:alert(1)' WHERE id = ?",
            ("０９０２００００３０", normal["id"]))
        self.conn.execute(
            "UPDATE members SET member_kind = 'lead' WHERE id = ?",
            (lead["id"],))
        self.conn.commit()
        rows = services.report_summary(self.conn)["at_risk"]
        self.assertEqual([row["id"] for row in rows], [normal["id"]])
        self.assertEqual(rows[0]["code"], f"HV{normal['id']:04d}")
        self.assertEqual(rows[0]["phone"], "0902000030")
        self.assertEqual(rows[0]["avatar_path"], "")


class BirthdayLockedTest(Audit225Base):
    def test_locked_member_birthday_not_on_dashboard(self):
        try:
            born = self.today.replace(year=self.today.year - 30)
        except ValueError:  # 29/2: năm sinh không nhuận thì lùi 28 năm
            born = self.today.replace(year=self.today.year - 28)
        locked = services.create_member(self.conn, {
            "full_name": "Đang Khóa", "phone": "0902000040",
            "birth_date": born.isoformat()})
        normal = services.create_member(self.conn, {
            "full_name": "Bình Thường", "phone": "0902000041",
            "birth_date": born.isoformat()})
        self.conn.execute(
            "UPDATE members SET is_locked = 1 WHERE id = ?",
            (locked["id"],))
        self.conn.commit()
        ids = [row["id"]
               for row in services.dashboard(self.conn)["birthdays"]]
        self.assertEqual(ids, [normal["id"]])


if __name__ == "__main__":
    unittest.main()
