"""Vé ngày (2026-12-13): bán vé, snapshot giá, ra vào nhiều lần, hết ngày
bị chặn, trùng SĐT gắn hồ sơ cũ, chuyển thành hội viên giữ lịch sử,
không đốt tập thử/khuyến mại, doanh thu tách mục, phân quyền PT."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import _backup_file_ok, init_db


class DayTicketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def sell(self, name="Khách Vé", phone="0902000001", **kw):
        payload = {"full_name": name, "phone": phone, "method": "cash"}
        payload.update(kw)
        return services.sell_day_ticket(self.conn, payload)

    def backdate_ticket(self, ticket_id, days=1):
        day = (services.today() - timedelta(days=days)).isoformat()
        self.conn.execute(
            "UPDATE day_tickets SET valid_date = ? WHERE id = ?",
            (day, ticket_id))
        self.conn.commit()
        return day

    def test_price_snapshot_and_new_price_for_next_sale(self):
        first = self.sell()
        self.assertEqual(first["price_vnd"], 50000)
        services.update_day_ticket_price(self.conn, {"price_vnd": 70000})
        self.assertEqual(services.get_day_ticket_price(self.conn), 70000)
        old = services.list_day_tickets(self.conn)["today_tickets"][0]
        self.assertEqual(old["price_vnd"], 50000)
        invoice = services.get_invoice(self.conn, first["invoice_id"])
        self.assertEqual(invoice["total_vnd"], 50000)
        second = self.sell("Khách Hai", "0902000002")
        self.assertEqual(second["price_vnd"], 70000)

    def test_sell_creates_lead_without_face_or_trial(self):
        ticket = self.sell()
        member = services.get_member(self.conn, ticket["member_id"])
        self.assertEqual(member["member_kind"], "lead")
        self.assertEqual(member["status"], "lead")
        self.assertIsNone(member["trial_until"])
        self.assertEqual(member["face_external_id"], "")
        self.assertNotIn(ticket["member_id"],
                         [m["id"] for m in services.list_members(self.conn)])
        self.assertTrue(member["has_day_ticket_today"])
        invoice = services.get_invoice(self.conn, ticket["invoice_id"])
        self.assertEqual(invoice["invoice_kind"], "day_ticket")
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["discount_vnd"], 0)

    def test_duplicate_ticket_same_day_blocked(self):
        self.sell()
        with self.assertRaises(services.GymError):
            self.sell()

    def test_same_phone_next_day_attaches_old_profile(self):
        first = self.sell()
        self.backdate_ticket(first["id"])
        second = self.sell("Tên Khác Hẳn")
        self.assertEqual(second["member_id"], first["member_id"])
        self.assertTrue(second["existing_member"])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM members WHERE phone = '0902000001'"
        ).fetchone()[0]
        self.assertEqual(count, 1)
        leads = services.list_day_tickets(self.conn)["leads"]
        self.assertEqual(leads[0]["ticket_count"], 2)

    def test_expired_member_buys_ticket_on_old_profile(self):
        member = services.create_member(
            self.conn, {"full_name": "Cũ Hết Hạn", "phone": "0902000003"})
        plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 300000,
                        "duration_months": 1})
        start = services.today() - timedelta(days=60)
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": start.isoformat(), "promotion_id": None})
        ticket = self.sell("Cũ Hết Hạn", "0902000003")
        self.assertEqual(ticket["member_id"], member["id"])
        self.assertEqual(
            services.get_member(self.conn, member["id"])["member_kind"],
            "member")

    def test_checkin_out_many_times_no_session_burn(self):
        ticket = self.sell()
        for _ in range(3):
            row = services.check_in(
                self.conn, {"member_id": ticket["member_id"]})
            self.assertEqual(row["plan_name"], "Vé ngày")
            services.check_out(self.conn, row["id"])
        # Hội viên có gói buổi + vé ngày: vào bằng vé, không trừ buổi.
        member = services.create_member(
            self.conn, {"full_name": "Có Gói Buổi", "phone": "0902000004"})
        plan = services.create_plan(
            self.conn, {"name": "12 buổi", "price_vnd": 500000,
                        "duration_months": 1, "session_limit": 12})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        self.sell("Có Gói Buổi", "0902000004")
        row = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, row["id"])
        used = self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()[0]
        self.assertEqual(used, 0)

    def test_expired_ticket_blocked_next_day(self):
        ticket = self.sell()
        self.backdate_ticket(ticket["id"])
        with self.assertRaises(services.GymError) as ctx:
            services.check_in(self.conn, {"member_id": ticket["member_id"]})
        self.assertIn("hết hạn", str(ctx.exception))

    def test_unpaid_qr_ticket_blocked_until_paid(self):
        ticket = self.sell(method="transfer", paid=False)
        self.assertFalse(ticket["is_paid"])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": ticket["member_id"]})
        services.record_payment(self.conn, {
            "invoice_id": ticket["invoice_id"], "amount_vnd": 50000,
            "method": "transfer"})
        row = services.check_in(self.conn, {"member_id": ticket["member_id"]})
        self.assertEqual(row["result"], "accepted")

    def test_vietqr_url_for_day_ticket_invoice(self):
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "0123456789",
            "account_name": "PHONG TAP"})
        ticket = self.sell(method="transfer", paid=False)
        invoice = services.get_invoice(self.conn, ticket["invoice_id"])
        url = services.vietqr_url(self.conn, invoice, 50000)
        self.assertIn(invoice["code"], url)

    def test_ticket_does_not_burn_trial_or_promotion(self):
        plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 300000,
                        "duration_months": 1})
        services.create_promotion(self.conn, {
            "name": "Giảm 50% mọi đăng ký",
            "start_date": (services.today() - timedelta(days=1)).isoformat(),
            "end_date": (services.today() + timedelta(days=10)).isoformat(),
            "plan_id": None, "benefit_type": "discount_percent",
            "discount_value": 50, "applies_to": "all"})
        ticket = self.sell()
        invoice = services.get_invoice(self.conn, ticket["invoice_id"])
        self.assertEqual(invoice["total_vnd"], 50000)
        self.assertEqual(invoice["discount_vnd"], 0)
        # Lượt tập thử còn nguyên sau khi mua vé.
        member = services.start_trial(self.conn, ticket["member_id"], 1)
        self.assertIsNotNone(member["trial_until"])
        # Đăng ký gói sau đó vẫn tự áp khuyến mại tốt nhất.
        sub = services.create_subscription(self.conn, {
            "member_id": ticket["member_id"], "plan_id": plan["id"]})
        sub_invoice = [i for i in services.list_invoices(
            self.conn, ticket["member_id"])
            if i["subscription_id"] == sub["id"]][0]
        self.assertEqual(sub_invoice["discount_vnd"], 150000)

    def test_convert_lead_keeps_history_and_enrolls_face(self):
        ticket = self.sell()
        self.backdate_ticket(ticket["id"], days=3)
        again = self.sell()
        self.assertEqual(again["member_id"], ticket["member_id"])
        with self.assertRaises(services.GymError) as ctx:
            services.create_member(self.conn, {
                "full_name": "Trùng", "phone": "0902000001"})
        self.assertIn("vé ngày", str(ctx.exception))
        plan = services.create_plan(
            self.conn, {"name": "3 tháng", "price_vnd": 800000,
                        "duration_months": 3})
        services.create_subscription(self.conn, {
            "member_id": ticket["member_id"], "plan_id": plan["id"],
            "promotion_id": None, "face_external_id": "FACE-LEAD-1"})
        member = services.get_member(self.conn, ticket["member_id"])
        self.assertEqual(member["member_kind"], "member")
        self.assertIsNotNone(member["converted_at"])
        self.assertEqual(member["face_external_id"], "FACE-LEAD-1")
        self.assertIn(ticket["member_id"],
                      [m["id"] for m in services.list_members(self.conn)])
        detail = services.member_detail(self.conn, ticket["member_id"])
        self.assertEqual(len(detail["day_tickets"]), 2)
        leads = services.list_day_tickets(self.conn)["leads"]
        self.assertNotIn(ticket["member_id"],
                         [lead["member_id"] for lead in leads])

    def test_leads_list_and_contact_status(self):
        first = self.sell()
        second = self.sell("Khách Hai", "0902000002")
        services.update_lead_status(
            self.conn, first["member_id"], {"lead_status": "contacted"})
        services.update_lead_status(
            self.conn, second["member_id"],
            {"lead_status": "not_interested"})
        leads = services.list_day_tickets(self.conn)["leads"]
        self.assertEqual([lead["member_id"] for lead in leads],
                         [first["member_id"], second["member_id"]])
        self.assertEqual(leads[0]["lead_status"], "contacted")
        self.assertEqual(leads[1]["lead_status"], "not_interested")
        self.assertEqual(leads[0]["total_spent_vnd"], 50000)
        with self.assertRaises(services.GymError):
            services.update_lead_status(
                self.conn, first["member_id"], {"lead_status": "lạ"})

    def test_revenue_split_report_and_dashboard(self):
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0902000005"})
        plan = services.create_plan(
            self.conn, {"name": "1 tháng", "price_vnd": 300000,
                        "duration_months": 1})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"})
        self.sell()
        self.sell("Khách Hai", "0902000002")
        today = services.today().isoformat()
        report = services.report_summary(self.conn, today, today)
        self.assertEqual(report["day_ticket_revenue_vnd"], 100000)
        self.assertEqual(report["day_ticket_count"], 2)
        self.assertEqual(report["membership_revenue_vnd"], 300000)
        self.assertEqual(report["revenue_vnd"], 400000)
        by_plan = {row["plan_name"]: row["revenue_vnd"]
                   for row in report["by_plan"]}
        self.assertEqual(by_plan.get("Vé ngày"), 100000)
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["revenue_day_ticket_today_vnd"], 100000)
        self.assertEqual(dash["revenue_today_vnd"], 400000)
        self.assertEqual(dash["total_members"], 1)
        self.assertEqual(dash["expired_members"], 0)
        self.assertEqual(dash["day_tickets_today"], 2)

    def test_no_debt_or_expiry_bell_for_ticket_guest(self):
        self.sell(method="transfer", paid=False)
        items = services.get_notifications(self.conn)
        self.assertEqual(
            [i for i in items if i["kind"] in {"debt", "expiring"}], [])

    def test_trainer_cannot_see_day_ticket_money(self):
        self.sell()
        dash = services.strip_dashboard_financials(
            services.dashboard(self.conn), "trainer")
        self.assertEqual(dash["revenue_day_ticket_today_vnd"], 0)
        self.assertEqual(dash["revenue_day_ticket_month_vnd"], 0)
        detail = services.member_detail(
            self.conn,
            services.list_day_tickets(self.conn)["leads"][0]["member_id"])
        stripped = services.strip_member_detail_financials(detail, "trainer")
        self.assertEqual(stripped["day_tickets"], [])
        from app.server import _sensitive_denied
        self.assertTrue(_sensitive_denied(
            {"role": "trainer"}, "/api/day-tickets"))
        self.assertFalse(_sensitive_denied(
            {"role": "staff"}, "/api/day-tickets"))

    def test_close_all_checks_out_ticket_guest(self):
        ticket = self.sell()
        services.check_in(self.conn, {"member_id": ticket["member_id"]})
        result = services.close_all_open_checkins(self.conn)
        self.assertEqual(result["closed"], 1)
        open_rows = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]
        self.assertEqual(open_rows, 0)

    def test_face_checkin_blocked_for_lead_manual_ok(self):
        ticket = self.sell()
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {
                "member_id": ticket["member_id"], "source": "face"})
        with self.assertRaises(services.GymError):
            services.set_member_face_code(
                self.conn, ticket["member_id"],
                {"external_member_id": "FACE-X"})
        row = services.check_in(self.conn, {"member_id": ticket["member_id"]})
        self.assertEqual(row["result"], "accepted")

    def test_sell_validation_and_price_unset(self):
        with self.assertRaises(services.GymError):
            self.sell(phone="abc")
        with self.assertRaises(services.GymError):
            self.sell(name="")
        with self.assertRaises(services.GymError):
            services.update_day_ticket_price(self.conn, {"price_vnd": 0})
        services.set_setting(self.conn, "day_ticket_price_vnd", "")
        self.conn.commit()
        with self.assertRaises(services.GymError):
            self.sell()

    def test_cancel_unpaid_ticket_then_resell(self):
        ticket = self.sell(method="transfer", paid=False)
        services.cancel_day_ticket(self.conn, ticket["id"])
        invoice = services.get_invoice(self.conn, ticket["invoice_id"])
        self.assertEqual(invoice["status"], "cancelled")
        self.assertEqual(
            services.list_day_tickets(self.conn)["today_tickets"], [])
        again = self.sell()
        self.assertEqual(again["member_id"], ticket["member_id"])
        with self.assertRaises(services.GymError):
            services.cancel_day_ticket(self.conn, again["id"])

    def test_delete_lead_with_ticket_today_blocked(self):
        ticket = self.sell()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, ticket["member_id"])

    def test_old_db_without_day_ticket_schema_reopens(self):
        member = services.create_member(
            self.conn, {"full_name": "Dữ Liệu Cũ", "phone": "0902000006"})
        self.conn.execute("DROP TABLE day_tickets")
        self.conn.execute("ALTER TABLE members DROP COLUMN member_kind")
        self.conn.execute("ALTER TABLE members DROP COLUMN lead_status")
        self.conn.execute("ALTER TABLE members DROP COLUMN converted_at")
        self.conn.execute("ALTER TABLE invoices DROP COLUMN invoice_kind")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        self.assertEqual(
            services.get_member(self.conn, member["id"])["full_name"],
            "Dữ Liệu Cũ")
        services.update_day_ticket_price(self.conn, {"price_vnd": 50000})
        ticket = self.sell()
        self.assertEqual(ticket["price_vnd"], 50000)

    def test_backup_requires_day_tickets_core_columns(self):
        self.sell()
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.commit()
        copy_path = Path(self.tmp.name) / "backup.db"
        raw = sqlite3.connect(self.db_path)
        dest = sqlite3.connect(copy_path)
        raw.backup(dest)
        dest.close()
        raw.close()
        self.assertTrue(_backup_file_ok(copy_path))
        shallow = sqlite3.connect(copy_path)
        shallow.execute("DROP TABLE day_tickets")
        shallow.execute("CREATE TABLE day_tickets (id INTEGER PRIMARY KEY)")
        shallow.commit()
        shallow.close()
        self.assertFalse(_backup_file_ok(copy_path))


if __name__ == "__main__":
    unittest.main()
