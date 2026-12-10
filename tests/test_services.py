from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import init_db


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_member_plan_subscription_payment_checkin_flow(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0900000001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng 12 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 12})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(subscription["sessions_total"], 12)

        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["debt_vnd"], 500000)
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 200000, "method": "cash"}, received_by=1)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["debt_vnd"], 300000)
        self.assertEqual(invoice["status"], "partial")

        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        self.assertEqual(checkin["result"], "accepted")
        updated = services.active_subscription(self.conn, member["id"])
        self.assertEqual(updated["sessions_used"], 1)
        services.check_out(self.conn, checkin["id"])

        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["active_members"], 1)
        self.assertEqual(dashboard["revenue_today_vnd"], 200000)

    def test_face_scan_auto_checkin_checkout(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Đỗ Văn E", "phone": "0900000005", "face_external_id": "FACE-001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        first = services.face_scan(self.conn, {"external_member_id": "FACE-001", "match_score": 0.98})
        self.assertTrue(first["accepted"])
        self.assertEqual(first["action"], "checkin")
        self.assertEqual(first["member"]["id"], member["id"])
        self.conn.execute("UPDATE checkins SET checkin_at = datetime('now', '-2 minutes') WHERE id = ?", (first["checkin"]["id"],))
        self.conn.commit()
        second = services.face_scan(self.conn, {"identifier": member["code"]})
        self.assertTrue(second["accepted"])
        self.assertEqual(second["action"], "checkout")
        rejected = services.face_scan(self.conn, {"identifier": "UNKNOWN"})
        self.assertFalse(rejected["accepted"])
        nested = services.face_scan(self.conn, {"data": {"person_id": "FACE-001"}})
        self.assertTrue(nested["accepted"])
        self.assertEqual(nested["action"], "checkin")

    def test_promotion_discount_and_bonus_days(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Lê Văn C", "phone": "0900000003"})
        main_plan = services.create_plan(self.conn, {"name": "6 tháng", "price_vnd": 1200000, "duration_months": 6})
        discount = services.create_promotion(
            self.conn,
            {
                "name": "Giảm 10%",
                "start_date": "2020-01-01",
                "end_date": "2999-12-31",
                "benefit_type": "discount_percent",
                "discount_value": 10,
            },
        )
        subscription = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": main_plan["id"], "promotion_id": discount["id"]},
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["discount_vnd"], 120000)
        self.assertEqual(invoice["debt_vnd"], 1080000)

        new_member = services.create_member(self.conn, {"full_name": "Phạm Văn D", "phone": "0900000004"})
        bonus = services.create_promotion(
            self.conn,
            {
                "name": "Đăng ký 6 tháng tặng 5 ngày",
                "start_date": "2020-01-01",
                "end_date": "2999-12-31",
                "plan_id": main_plan["id"],
                "benefit_type": "bonus_days",
                "bonus_days": 5,
            },
        )
        bonus_subscription = services.create_subscription(
            self.conn,
            {"member_id": new_member["id"], "plan_id": main_plan["id"], "start_date": "2026-12-06", "promotion_id": bonus["id"]},
        )
        expected_end = services.subscription_end(services.parse_date("2026-12-06"), 6) + services.timedelta(days=5)
        self.assertEqual(bonus_subscription["end_date"], expected_end.isoformat())
        self.assertEqual(subscription["promotion_id"], discount["id"])
        with self.assertRaises(services.GymError):
            services.create_subscription(
                self.conn,
                {"member_id": new_member["id"], "plan_id": main_plan["id"], "promotion_id": bonus["id"]},
            )

    def test_dahahi_import_settings_and_member_face(self) -> None:
        member = services.create_member(
            self.conn,
            {"full_name": "Hội Viên DAHAHI", "phone": "0900000006", "face_external_id": "DAH-001"},
        )
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "start_date": "2026-12-01"})
        settings = services.update_dahahi_settings(
            self.conn,
            {
                "enabled": True,
                "domain": "https://dahahi.example",
                "app_key": "app",
                "secret_key": "secret",
                "device_code": "DEV1",
                "poll_minutes": 5,
            },
        )
        self.assertTrue(settings["secret_set"])
        self.assertEqual(settings["secret_key"], "")
        result = services.import_dahahi_records(
            self.conn,
            [
                {"attenId": "A1", "personcode": "DAH-001", "attenTime": "2026-12-06 08:00:00", "attenImage": "https://example.com/face.jpg"},
                {"attenId": "A2", "personcode": "DAH-001", "attenTime": "2026-12-06 09:00:00"},
                {"attenId": "A1", "personcode": "DAH-001", "attenTime": "2026-12-06 08:00:00"},
            ],
            "DEV1",
        )
        self.assertEqual(result["checkin"], 1)
        self.assertEqual(result["checkout"], 1)
        self.assertEqual(result["skipped"], 1)
        updated = services.get_member(self.conn, member["id"])
        self.assertEqual(updated["avatar_path"], "https://example.com/face.jpg")
        self.assertIn("days_remaining", updated["active_subscription"])
        checkins = services.list_checkins(self.conn)
        self.assertEqual(checkins[0]["member_avatar"], "https://example.com/face.jpg")
        self.assertEqual(checkins[0]["checkout_at"], "2026-12-06 09:00:00")

    def test_new_member_face_code_and_assign_unknown_face(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Hội Viên Mới", "phone": "0900000007"})
        self.assertEqual(member["face_code"], member["code"])
        self.assertEqual(member["face_status"], "Chờ quét mặt")
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        unknown = services.face_scan(self.conn, {"external_member_id": "DAH-NEW-1"})
        self.assertFalse(unknown["accepted"])
        services.set_member_face_code(self.conn, member["id"], {"external_member_id": "DAH-NEW-1"})
        accepted = services.face_scan(self.conn, {"external_member_id": "DAH-NEW-1"})
        self.assertTrue(accepted["accepted"])
        self.assertEqual(accepted["member"]["face_status"], "Đã nhận mặt")

    def test_member_detail_links_subscription_payment_and_checkin(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Hội Viên Liên Kết", "phone": "0900000008"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"}, received_by=1)
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["id"], member["id"])
        self.assertEqual(detail["subscriptions"][0]["id"], subscription["id"])
        self.assertEqual(detail["invoices"][0]["debt_vnd"], 400000)
        self.assertEqual(detail["payments"][0]["amount_vnd"], 100000)
        self.assertEqual(detail["open_checkin"]["id"], checkin["id"])

    def test_promotion_audience_and_registration_date(self) -> None:
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        renewal_promo = services.create_promotion(
            self.conn,
            {
                "name": "Gia hạn giảm 20%",
                "start_date": "2020-01-01",
                "end_date": "2999-12-31",
                "benefit_type": "discount_percent",
                "discount_value": 20,
                "applies_to": "renewal",
            },
        )
        new_member = services.create_member(self.conn, {"full_name": "Thành Viên Mới", "phone": "0900000010"})
        with self.assertRaises(services.GymError):
            services.create_subscription(
                self.conn,
                {"member_id": new_member["id"], "plan_id": plan["id"], "promotion_id": renewal_promo["id"]},
            )
        services.create_subscription(self.conn, {"member_id": new_member["id"], "plan_id": plan["id"]})
        renewed = services.renew_subscription(self.conn, services.list_subscriptions(self.conn, new_member["id"])[0]["id"], {"promotion_id": renewal_promo["id"]})
        self.assertEqual(renewed["promotion_id"], renewal_promo["id"])

        # Đăng ký trong đợt khuyến mại nhưng bắt đầu tập sau đợt vẫn được hưởng;
        # đăng ký sau khi đợt kết thúc thì không, kể cả lùi ngày bắt đầu vào đợt.
        short_promo = services.create_promotion(
            self.conn,
            {
                "name": "Đợt ngắn",
                "start_date": "2026-12-01",
                "end_date": "2026-12-10",
                "benefit_type": "discount_fixed",
                "discount_value": 50000,
                "applies_to": "all",
            },
        )
        late_member = services.create_member(self.conn, {"full_name": "Đăng Ký Muộn", "phone": "0900000011"})
        future_start = services.create_subscription(
            self.conn,
            {
                "member_id": late_member["id"],
                "plan_id": plan["id"],
                "start_date": "2027-01-01",
                "registration_date": "2026-12-05",
                "promotion_id": short_promo["id"],
            },
        )
        self.assertEqual(future_start["promotion_id"], short_promo["id"])
        self.assertEqual(services.get_member(self.conn, late_member["id"])["status"], "pending")
        with self.assertRaises(services.GymError):
            services.create_subscription(
                self.conn,
                {
                    "member_id": late_member["id"],
                    "plan_id": plan["id"],
                    "start_date": "2026-12-05",
                    "registration_date": "2026-12-20",
                    "promotion_id": short_promo["id"],
                },
            )

    def test_change_subscription_credits_unused_value(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Đổi Gói", "phone": "0900000012"})
        old_plan = services.create_plan(self.conn, {"name": "1 tháng 10 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 10})
        new_plan = services.create_plan(self.conn, {"name": "3 tháng", "price_vnd": 1200000, "duration_months": 3})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": old_plan["id"]})
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, checkin["id"])
        changed = services.change_subscription(self.conn, subscription["id"], {"plan_id": new_plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(changed["plan_id"], new_plan["id"])
        self.assertEqual(invoice["discount_vnd"], 450000)
        self.assertEqual(invoice["debt_vnd"], 750000)

    def test_freeze_cancel_refund_and_transfer(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Bảo Lưu", "phone": "0900000020"})
        plan = services.create_plan(self.conn, {"name": "1 tháng 10 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 10})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 500000, "method": "cash"}, received_by=1)
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, checkin["id"])

        frozen = services.freeze_subscription(self.conn, subscription["id"], {"days": 7, "reason": "Đi công tác"})
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "frozen")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        resumed = services.resume_subscription(self.conn, subscription["id"])
        self.assertEqual(resumed["end_date"], subscription["end_date"])
        self.assertEqual(frozen["frozen_until"], (services.today() + services.timedelta(days=6)).isoformat())

        target = services.create_member(self.conn, {"full_name": "Người Nhận", "phone": "0900000021"})
        transferred = services.transfer_subscription(self.conn, subscription["id"], {"to_member_id": target["id"]})
        self.assertEqual(transferred["member_id"], target["id"])
        cancelled = services.cancel_subscription(self.conn, subscription["id"], {"reason": "Không tập nữa"})
        self.assertEqual(cancelled["refund_vnd"], 450000)
        self.assertEqual(services.list_invoices(self.conn, target["id"])[0]["status"], "cancelled")

    def test_report_pt_and_users(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Hội Viên PT", "phone": "0900000022"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 500000, "method": "transfer"}, received_by=1)
        services.create_expense(self.conn, {"spent_on": services.today().isoformat(), "category": "Điện", "amount_vnd": 100000})
        report = services.report_summary(self.conn)
        self.assertEqual(report["revenue_vnd"], 500000)
        self.assertEqual(report["profit_vnd"], 400000)
        self.assertEqual(report["by_plan"][0]["revenue_vnd"], 500000)

        trainer = services.create_trainer(self.conn, {"full_name": "PT Một", "specialty": "Tăng cơ", "commission_percent": 30})
        session = services.create_pt_session(
            self.conn,
            {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": f"{(services.today() + services.timedelta(days=1)).isoformat()} 18:00", "price_vnd": 300000},
        )
        completed = services.update_pt_session_status(self.conn, session["id"], {"status": "completed"})
        self.assertEqual(completed["commission_vnd"], 90000)
        self.assertEqual(services.list_trainers(self.conn)[0]["commission_total_vnd"], 90000)

        user = services.create_user(self.conn, {"username": "staff1", "password": "staff123", "full_name": "Nhân Viên", "role": "staff"})
        self.assertEqual(user["role"], "staff")
        self.assertEqual(services.authenticate(self.conn, "staff1", "staff123")["username"], "staff1")

    def test_business_scenarios(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Kịch Bản", "phone": "0900000030"})
        plan = services.create_plan(self.conn, {"name": "1 tháng 2 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 2})
        first = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        # Mua thêm khi gói cũ còn hạn: gói mới xếp hàng sau gói cũ, không chồng chéo.
        second = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        self.assertEqual(second["start_date"], (services.parse_date(first["end_date"]) + services.timedelta(days=1)).isoformat())
        # Xóa hội viên còn gói/công nợ bị chặn.
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])
        # Quên check-out hôm trước: quét hôm nay tự đóng lượt cũ và check-in mới.
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertIn("warning", checkin)
        self.conn.execute("UPDATE checkins SET checkin_at = datetime('now', '-1 day') WHERE id = ?", (checkin["id"],))
        self.conn.commit()
        scan = services.face_scan(self.conn, {"identifier": member["code"]})
        self.assertTrue(scan["accepted"])
        self.assertEqual(scan["action"], "checkin")
        old = services.get_checkin(self.conn, checkin["id"])
        self.assertTrue(old["checkout_at"].endswith("23:59:59"))
        services.check_out(self.conn, scan["checkin"]["id"])
        # Hết buổi: lý do từ chối rõ ràng.
        rejected = services.face_scan(self.conn, {"identifier": member["code"]})
        self.assertFalse(rejected["accepted"])
        self.assertIn("hết buổi", rejected["message"])
        # Đổi sang cùng gói và gia hạn gói đã hủy bị chặn.
        with self.assertRaises(services.GymError):
            services.change_subscription(self.conn, first["id"], {"plan_id": plan["id"]})
        services.cancel_subscription(self.conn, second["id"], {"reason": "test"})
        with self.assertRaises(services.GymError):
            services.renew_subscription(self.conn, second["id"], {})
        # Thu tiền vào hóa đơn đã hủy bị chặn.
        cancelled_invoice = services.list_invoices(self.conn, member["id"])[0]
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": cancelled_invoice["id"], "amount_vnd": 1000, "method": "cash"}, received_by=1)
        # Mã mặt trùng hội viên khác bị chặn.
        other = services.create_member(self.conn, {"full_name": "Người Khác", "phone": "0900000031"})
        with self.assertRaises(services.GymError):
            services.set_member_face_code(self.conn, other["id"], {"external_member_id": member["code"]})
        # PT trùng lịch và hạ quyền admin cuối cùng bị chặn.
        trainer = services.create_trainer(self.conn, {"full_name": "PT Trùng", "commission_percent": 10})
        tomorrow = (services.today() + services.timedelta(days=1)).isoformat()
        services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": f"{tomorrow} 18:00", "price_vnd": 100000})
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": other["id"], "scheduled_at": f"{tomorrow} 18:30", "price_vnd": 100000})
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, 1, {"role": "staff"}, user_id=1)

    def test_attendance_days_bonus_expiry_and_overdue(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Đi Tập", "phone": "0900000040"})
        plan = services.create_plan(self.conn, {"name": "1 tháng 10 buổi", "price_vnd": 500000, "duration_months": 1, "session_limit": 10})
        promo = services.create_promotion(
            self.conn,
            {"name": "Tặng 5 ngày", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "bonus_days", "bonus_days": 5, "applies_to": "new_member"},
        )
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": promo["id"]})
        self.assertEqual(subscription["bonus_days_applied"], 5)
        # Hai lượt vào cùng một ngày: tính 1 ngày đi tập nhưng trừ 2 buổi.
        first = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, first["id"])
        second = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, second["id"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["total_visits"], 2)
        self.assertEqual(detail["member"]["workout_days_total"], 1)
        # Nhắc hết hạn tính theo ngày hết hạn đã gồm ngày tặng: đặt hết hạn sau 5 ngày (ngày gốc là hôm nay).
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?", ((services.today() + services.timedelta(days=5)).isoformat(), subscription["id"])
        )
        yesterday = (services.today() - services.timedelta(days=1)).isoformat()
        self.conn.execute("UPDATE invoices SET due_date = ? WHERE member_id = ?", (yesterday, member["id"]))
        self.conn.commit()
        dashboard = services.dashboard(self.conn)
        expiring = [item for item in dashboard["expiring_soon"] if item["member_id"] == member["id"]]
        self.assertEqual(len(expiring), 1)
        self.assertEqual(expiring[0]["bonus_days_applied"], 5)
        self.assertEqual(expiring[0]["reminder_tier"], "Nhắc trong tuần")
        self.assertTrue(services.list_invoices(self.conn, member["id"])[0]["overdue"])
        # Đã gia hạn xếp hàng gói sau thì không nhắc hết hạn gói hiện tại nữa.
        services.renew_subscription(self.conn, subscription["id"], {})
        dashboard = services.dashboard(self.conn)
        self.assertFalse(any(item["member_id"] == member["id"] for item in dashboard["expiring_soon"]))

    def test_trial_classes_pos_and_measurements(self) -> None:
        trial_member = services.create_member(self.conn, {"full_name": "Khách Thử", "phone": "0900000050", "trial_days": 3})
        self.assertEqual(trial_member["status"], "trial")
        checkin = services.check_in(self.conn, {"member_id": trial_member["id"]})
        self.assertEqual(checkin["note"], "Tập thử")
        services.check_out(self.conn, checkin["id"])
        # Hết tập thử thì bị chặn với lý do rõ ràng.
        yesterday = (services.today() - services.timedelta(days=1)).isoformat()
        self.conn.execute("UPDATE members SET trial_until = ? WHERE id = ?", (yesterday, trial_member["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": trial_member["id"]})
        # Lớp đầy thì vào danh sách chờ; hủy chỗ thì người chờ tự lên.
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        first = services.create_member(self.conn, {"full_name": "Lớp Một", "phone": "0900000051"})
        second = services.create_member(self.conn, {"full_name": "Lớp Hai", "phone": "0900000052"})
        for member in (first, second):
            services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        session = services.create_class_session(self.conn, {"title": "Yoga", "starts_at": f"{(services.today() + services.timedelta(days=1)).isoformat()} 18:00", "capacity": 1})
        booking1 = services.book_class(self.conn, session["id"], first["id"])
        booking2 = services.book_class(self.conn, session["id"], second["id"])
        self.assertEqual(booking1["status"], "booked")
        self.assertEqual(booking2["status"], "waitlist")
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, session["id"], second["id"])
        cancelled = services.cancel_class_booking(self.conn, booking1["id"])
        self.assertEqual(cancelled["promoted_member_id"], second["id"])
        # Bán hàng trừ tồn kho, hết kho thì chặn, doanh thu POS vào báo cáo.
        product = services.create_product(self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 2})
        sale = services.create_sale(self.conn, {"product_id": product["id"], "quantity": 2, "member_id": first["id"]})
        self.assertEqual(sale["total_vnd"], 20000)
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 0)
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        report = services.report_summary(self.conn)
        self.assertEqual(report["pos_revenue_vnd"], 20000)
        # Chỉ số cơ thể tính BMI.
        services.add_measurement(self.conn, first["id"], {"weight_kg": 70, "height_cm": 175})
        detail = services.member_detail(self.conn, first["id"])
        self.assertEqual(detail["measurements"][0]["bmi"], 22.9)

    def test_audit_fixes(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 6})
        self.assertEqual(plan["name"], "6 tháng")
        with self.assertRaises(services.GymError):
            services.create_plan(self.conn, {"price_vnd": 350000, "duration_months": 6})
        member = services.create_member(self.conn, {"full_name": "Kiểm Tra", "phone": "0900000060"})
        trainer = services.create_trainer(self.conn, {"full_name": "PT Kiểm Tra"})
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": member["id"], "scheduled_at": "2999-01-01 10:00"})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        product = services.create_product(self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 3})
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        dashboard = services.dashboard(self.conn)
        self.assertGreaterEqual(dashboard["revenue_today_vnd"], 10000)
        self.conn.execute("UPDATE products SET is_active = 0 WHERE id = ?", (product["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        with self.assertRaises(services.GymError):
            services.add_measurement(self.conn, member["id"], {"weight_kg": -5})
        locked = services.create_member(self.conn, {"full_name": "Khóa Thử", "phone": "0900000061", "is_locked": True})
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, locked["id"], 1)
        session = services.create_class_session(self.conn, {"title": "Lớp qua rồi", "starts_at": "2020-01-01 08:00", "capacity": 5})
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, session["id"], member["id"])

    def test_close_all_open_checkins(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Ở Lại", "phone": "0900000801"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        visit = services.check_in(self.conn, {"member_id": member["id"]})
        other = services.create_member(self.conn, {"full_name": "Đã Về", "phone": "0900000802"})
        services.create_subscription(self.conn, {"member_id": other["id"], "plan_id": plan["id"], "promotion_id": None})
        gone = services.check_in(self.conn, {"member_id": other["id"]})
        services.check_out(self.conn, gone["id"])
        checkout_at = (services._now_local() + timedelta(minutes=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        result = services.close_all_open_checkins(self.conn, checkout_at)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(services.get_checkin(self.conn, visit["id"])["checkout_at"], checkout_at)
        self.assertEqual(services.close_all_open_checkins(self.conn)["closed"], 0)


    def test_more_scenarios(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Kịch Bản", "phone": "0900000070"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Trùng SĐT", "phone": "0900000070"})
        other = services.create_member(self.conn, {"full_name": "Người Khác", "phone": "0900000071"})
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, other["id"], {"phone": "0900000070"})
        plan = services.create_plan(self.conn, {"price_vnd": 200000, "duration_months": 2, "session_limit": 1})
        promo = services.create_promotion(self.conn, {"name": "Giảm quá giá", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "discount_fixed", "discount_value": 999999, "applies_to": "all"})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": promo["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(invoice["debt_vnd"], 0)
        with self.assertRaises(services.GymError):
            services.delete_plan(self.conn, plan["id"])
        first = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, first["id"])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        # Gói bắt đầu tương lai: trạng thái sắp bắt đầu, chưa check-in được.
        future_member = services.create_member(self.conn, {"full_name": "Tương Lai", "phone": "0900000072"})
        services.create_subscription(self.conn, {"member_id": future_member["id"], "plan_id": plan["id"], "start_date": "2999-01-01"})
        self.assertEqual(services.get_member(self.conn, future_member["id"])["status"], "pending")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": future_member["id"]})
        # Thu tiền một phần rồi thu vượt nợ bị chặn; trả đủ thì hết quá hạn.
        payer = services.create_member(self.conn, {"full_name": "Trả Góp", "phone": "0900000073"})
        services.create_subscription(self.conn, {"member_id": payer["id"], "plan_id": plan["id"], "promotion_id": None})
        payer_invoice = services.list_invoices(self.conn, payer["id"])[0]
        services.record_payment(self.conn, {"invoice_id": payer_invoice["id"], "amount_vnd": 50000})
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": payer_invoice["id"], "amount_vnd": 999999})
        services.record_payment(self.conn, {"invoice_id": payer_invoice["id"], "amount_vnd": 150000})
        self.assertFalse(services.list_invoices(self.conn, payer["id"])[0]["overdue"])
        # PT: lịch quá khứ bị chặn, cách đúng 60 phút thì được.
        trainer = services.create_trainer(self.conn, {"full_name": "PT Kịch Bản"})
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": payer["id"], "scheduled_at": "2020-01-01 10:00"})
        tomorrow = (services.today() + services.timedelta(days=1)).isoformat()
        services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": payer["id"], "scheduled_at": f"{tomorrow} 10:00"})
        services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": payer["id"], "scheduled_at": f"{tomorrow} 11:00"})
        # Lớp: khách tập thử đặt được; hủy chỗ chờ không tự lên chỗ.
        trial = services.create_member(self.conn, {"full_name": "Thử Lớp", "phone": "0900000074", "trial_days": 2})
        session = services.create_class_session(self.conn, {"title": "Zumba", "starts_at": f"{(services.today() + services.timedelta(days=1)).isoformat()} 18:00", "capacity": 1})
        booking = services.book_class(self.conn, session["id"], trial["id"])
        self.assertEqual(booking["status"], "booked")
        waiting = services.book_class(self.conn, session["id"], payer["id"])
        self.assertEqual(waiting["status"], "waitlist")
        result = services.cancel_class_booking(self.conn, waiting["id"])
        self.assertIsNone(result["promoted_member_id"])
        with self.assertRaises(services.GymError):
            services.add_measurement(self.conn, member["id"], {"measured_on": "2999-01-01", "weight_kg": 70})
        with self.assertRaises(services.GymError):
            services.create_user(self.conn, {"username": "admin", "password": "secret123", "role": "staff"})
        with self.assertRaises(services.GymError):
            services.create_expense(self.conn, {"category": "Điện", "amount_vnd": -1000, "spent_on": "2026-12-06"})

    def test_scenario_batch_two(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 3})
        member = services.create_member(self.conn, {"full_name": "Bảo Lưu", "phone": "0900000080"})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        services.freeze_subscription(self.conn, sub["id"], {"days": 5})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        with self.assertRaises(services.GymError):
            services.freeze_subscription(self.conn, sub["id"], {"days": 5})
        services.resume_subscription(self.conn, sub["id"])
        visit = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, visit["id"])
        # Chuyển nhượng: người nhận có gói thì bị chặn, người chưa có gói thì nhận được.
        busy = services.create_member(self.conn, {"full_name": "Đang Có Gói", "phone": "0900000081"})
        services.create_subscription(self.conn, {"member_id": busy["id"], "plan_id": plan["id"]})
        with self.assertRaises(services.GymError):
            services.transfer_subscription(self.conn, sub["id"], {"to_member_id": busy["id"]})
        receiver = services.create_member(self.conn, {"full_name": "Nhận Gói", "phone": "0900000082"})
        moved = services.transfer_subscription(self.conn, sub["id"], {"to_member_id": receiver["id"]})
        self.assertEqual(moved["member_id"], receiver["id"])
        # Hủy gói: không check-in được nữa.
        services.cancel_subscription(self.conn, sub["id"], {})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": receiver["id"]})
        # Khuyến mại chỉ gia hạn không áp cho người mới; khuyến mại hết hạn bị chặn.
        renewal_promo = services.create_promotion(self.conn, {"name": "Chỉ gia hạn", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "discount_percent", "discount_value": 50, "applies_to": "renewal"})
        fresh = services.create_member(self.conn, {"full_name": "Người Mới", "phone": "0900000083"})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": fresh["id"], "plan_id": plan["id"], "promotion_id": renewal_promo["id"]})
        expired_promo = services.create_promotion(self.conn, {"name": "Đã hết", "start_date": "2020-01-01", "end_date": "2020-12-31", "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all"})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": fresh["id"], "plan_id": plan["id"], "promotion_id": expired_promo["id"]})
        # Lớp đã qua giờ bị chặn; hủy chỗ chính thì người chờ tự lên.
        past_class = services.create_class_session(self.conn, {"title": "Lớp qua", "starts_at": "2020-01-01 18:00", "capacity": 5})
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, past_class["id"], busy["id"])
        session = services.create_class_session(self.conn, {"title": "Yoga", "starts_at": f"{(services.today() + services.timedelta(days=1)).isoformat()} 18:00", "capacity": 1})
        first_booking = services.book_class(self.conn, session["id"], busy["id"])
        waiter = services.create_member(self.conn, {"full_name": "Chờ Lớp", "phone": "0900000084"})
        services.create_subscription(self.conn, {"member_id": waiter["id"], "plan_id": plan["id"]})
        waiting_booking = services.book_class(self.conn, session["id"], waiter["id"])
        self.assertEqual(waiting_booking["status"], "waitlist")
        promoted = services.cancel_class_booking(self.conn, first_booking["id"])
        self.assertEqual(promoted["promoted_member_id"], waiter["id"])
        # POS: bán vượt tồn kho bị chặn.
        product = services.create_product(self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 1})
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 5})
        # Xóa hội viên còn nợ bị chặn.
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, busy["id"])
        # Hội viên tạm khóa không check-in được.
        services.update_member(self.conn, busy["id"], {"is_locked": 1})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": busy["id"]})

    def test_scenario_batch_three(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 100000, "duration_months": 1, "session_limit": 10})
        member = services.create_member(self.conn, {"full_name": "Đi Tập", "phone": "0900000090"})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        # Hai lượt vào cùng ngày: tính 1 ngày đi tập nhưng trừ 2 buổi.
        first = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, first["id"])
        second = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, second["id"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["total_visits"], 2)
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 2)
        # Còn nợ vẫn check-in được.
        self.assertGreater(services.get_member(self.conn, member["id"])["debt_vnd"], 0)
        third = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, third["id"])
        # Quét mặt trùng trong 30 giây không toggle thành check-out.
        scan1 = services.face_scan(self.conn, {"external_member_id": member["code"]})
        self.assertEqual(scan1["action"], "checkin")
        scan2 = services.face_scan(self.conn, {"external_member_id": member["code"]})
        self.assertEqual(scan2["action"], "duplicate")
        # Ảnh mặt lấy từ lượt quét, không cần chọn tệp.
        services.face_scan(self.conn, {"external_member_id": member["code"], "attenImage": "https://example.test/face.jpg"})
        self.assertEqual(services.get_member(self.conn, member["id"])["avatar_path"], "https://example.test/face.jpg")
        # Gia hạn xếp hàng sau gói cũ.
        renewed = services.renew_subscription(self.conn, sub["id"], {})
        self.assertGreater(renewed["start_date"], sub["end_date"])
        # Đổi gói trừ giá trị phần chưa dùng.
        bigger = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 3})
        changer = services.create_member(self.conn, {"full_name": "Đổi Gói", "phone": "0900000091"})
        old_sub = services.create_subscription(self.conn, {"member_id": changer["id"], "plan_id": plan["id"]})
        new_sub = services.change_subscription(self.conn, old_sub["id"], {"plan_id": bigger["id"]})
        new_invoice = services.list_invoices(self.conn, changer["id"])[0]
        self.assertLess(new_invoice["debt_vnd"], 300000)
        self.assertEqual(services.get_subscription(self.conn, old_sub["id"])["status"], "changed")
        # Import DAHAHI hai lần không tạo trùng.
        records = [{"personcode": member["code"], "attenTime": "2026-12-01 08:00:00", "attenId": "evt-1"}]
        first_import = services.import_dahahi_records(self.conn, records)
        second_import = services.import_dahahi_records(self.conn, records)
        self.assertEqual(second_import["skipped"], 1)
        # Đặt lớp trùng bị chặn.
        session = services.create_class_session(self.conn, {"title": "Spin", "starts_at": f"{(services.today() + services.timedelta(days=1)).isoformat()} 18:00", "capacity": 5})
        services.book_class(self.conn, session["id"], member["id"])
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, session["id"], member["id"])
        # Doanh thu POS vào báo cáo.
        product = services.create_product(self.conn, {"name": "Nước", "price_vnd": 15000, "stock": 3})
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 2})
        report = services.report_summary(self.conn)
        self.assertEqual(report["pos_revenue_vnd"], 30000)

    def test_scenario_batch_four_linkage(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 100000, "duration_months": 1})
        member = services.create_member(self.conn, {"full_name": "Hết Hạn Lớp", "phone": "0900000100"})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        # Gói hết hạn trước ngày lớp thì không đặt được lớp tương lai xa.
        far_class = services.create_class_session(self.conn, {"title": "Lớp xa", "starts_at": "2999-01-01 18:00", "capacity": 5})
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, far_class["id"], member["id"])
        # Xóa hội viên còn đặt lớp sắp tới bị chặn.
        near_day = (services.today() + services.timedelta(days=2)).isoformat()
        near_class = services.create_class_session(self.conn, {"title": "Lớp gần", "starts_at": f"{near_day} 18:00", "capacity": 1})
        booking = services.book_class(self.conn, near_class["id"], member["id"])
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000})
        sub = services.list_subscriptions(self.conn, member["id"])[0]
        services.cancel_subscription(self.conn, sub["id"], {})
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])
        services.cancel_class_booking(self.conn, booking["id"])
        # Danh sách chờ: người chờ bị khóa thì không được lên chỗ.
        holder = services.create_member(self.conn, {"full_name": "Giữ Chỗ", "phone": "0900000101"})
        services.create_subscription(self.conn, {"member_id": holder["id"], "plan_id": plan["id"]})
        waiter = services.create_member(self.conn, {"full_name": "Chờ Bị Khóa", "phone": "0900000102"})
        services.create_subscription(self.conn, {"member_id": waiter["id"], "plan_id": plan["id"]})
        first = services.book_class(self.conn, near_class["id"], holder["id"])
        services.book_class(self.conn, near_class["id"], waiter["id"])
        services.update_member(self.conn, waiter["id"], {"is_locked": 1})
        result = services.cancel_class_booking(self.conn, first["id"])
        self.assertIsNone(result["promoted_member_id"])

    def test_supplementary_tc076_125(self) -> None:
        # TC076-078: dữ liệu không hợp lệ / thiếu trường bắt buộc.
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "SĐT Sai", "phone": "09abc123"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Email Sai", "phone": "0900000200", "email": "khong-phai-email"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "", "phone": ""})
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn Test", "phone": "0900000201"})
        # TC080: tìm kiếm một phần tên/SĐT.
        self.assertTrue(any(m["id"] == member["id"] for m in services.list_members(self.conn, "Văn Test")))
        self.assertTrue(any(m["id"] == member["id"] for m in services.list_members(self.conn, "000201")))
        # TC082: lịch sử chỉnh sửa qua nhật ký.
        services.update_member(self.conn, member["id"], {"note": "đã sửa"})
        logs = services.list_audit_logs(self.conn)
        self.assertTrue(any(log["action"] == "update_member" for log in logs))
        # TC089: tháng 28/29/30/31 ngày.
        self.assertEqual(services.add_months(services.date(2026, 1, 31), 1), services.date(2026, 2, 28))
        self.assertEqual(services.add_months(services.date(2028, 1, 31), 1), services.date(2028, 2, 29))
        self.assertEqual(services.add_months(services.date(2026, 3, 31), 1), services.date(2026, 4, 30))
        self.assertEqual(services.add_months(services.date(2026, 5, 31), 1), services.date(2026, 6, 30))
        plan = services.create_plan(self.conn, {"price_vnd": 100000, "duration_months": 1, "session_limit": 10})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # TC096/100/101: hai phương thức, trả đúng nợ, đối chiếu tổng.
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 40000, "method": "cash"})
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 60000, "method": "transfer"})
        self.assertEqual(services.list_invoices(self.conn, member["id"])[0]["debt_vnd"], 0)
        # TC097: bấm thu thêm khi đã trả đủ bị chặn.
        with self.assertRaises(services.GymError):
            services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 10000})
        # TC098: xóa giao dịch thanh toán thì nợ quay lại.
        payment = services.list_payments(self.conn)[0]
        services.delete_payment(self.conn, payment["id"])
        self.assertGreater(services.list_invoices(self.conn, member["id"])[0]["debt_vnd"], 0)
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": services.list_invoices(self.conn, member["id"])[0]["debt_vnd"]})
        # TC090: hủy khi đã dùng một phần buổi có hoàn tiền.
        visit = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, visit["id"])
        cancelled = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertGreater(cancelled.get("refund_vnd", 0), 0)
        # TC081: khôi phục hội viên đã xóa.
        services.delete_member(self.conn, member["id"])
        restored = services.restore_member(self.conn, member["id"])
        self.assertEqual(restored["id"], member["id"])
        # TC091/094: khuyến mại đạt giới hạn sử dụng.
        promo = services.create_promotion(self.conn, {"name": "Giới hạn 1", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all", "usage_limit": 1})
        first = services.create_member(self.conn, {"full_name": "Dùng KM", "phone": "0900000202"})
        services.create_subscription(self.conn, {"member_id": first["id"], "plan_id": plan["id"], "promotion_id": promo["id"]})
        second = services.create_member(self.conn, {"full_name": "Hết KM", "phone": "0900000203"})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": second["id"], "plan_id": plan["id"], "promotion_id": promo["id"]})
        # TC102/103: hai hội viên vào gần nhau; check-out hai lần bị chặn.
        a = services.create_member(self.conn, {"full_name": "Vào A", "phone": "0900000204"})
        b = services.create_member(self.conn, {"full_name": "Vào B", "phone": "0900000205"})
        services.create_subscription(self.conn, {"member_id": a["id"], "plan_id": plan["id"]})
        services.create_subscription(self.conn, {"member_id": b["id"], "plan_id": plan["id"]})
        va = services.check_in(self.conn, {"member_id": a["id"]})
        services.check_in(self.conn, {"member_id": b["id"]})
        services.check_out(self.conn, va["id"])
        with self.assertRaises(services.GymError):
            services.check_out(self.conn, va["id"])
        # TC105: một mã mặt cho hai tài khoản bị chặn.
        services.set_member_face_code(self.conn, a["id"], {"external_member_id": "FACE-DUP"})
        with self.assertRaises(services.GymError):
            services.set_member_face_code(self.conn, b["id"], {"external_member_id": "FACE-DUP"})
        # TC108: bảo lưu nhiều lần liên tiếp (bảo lưu, mở, bảo lưu lại).
        sub_a = services.list_subscriptions(self.conn, a["id"])[0]
        services.freeze_subscription(self.conn, sub_a["id"], {"days": 2})
        services.resume_subscription(self.conn, sub_a["id"])
        services.freeze_subscription(self.conn, sub_a["id"], {"days": 2})
        services.resume_subscription(self.conn, sub_a["id"])
        # TC111: chuyển nhượng khi còn lịch PT bị chặn.
        trainer = services.create_trainer(self.conn, {"full_name": "PT Chuyển"})
        tomorrow = (services.today() + services.timedelta(days=1)).isoformat()
        services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": a["id"], "scheduled_at": f"{tomorrow} 09:00"})
        receiver = services.create_member(self.conn, {"full_name": "Nhận Chuyển", "phone": "0900000206"})
        with self.assertRaises(services.GymError):
            services.transfer_subscription(self.conn, sub_a["id"], {"to_member_id": receiver["id"]})
        # TC112: hai hội viên cùng khung giờ PT bị chặn.
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {"trainer_id": trainer["id"], "member_id": b["id"], "scheduled_at": f"{tomorrow} 09:30"})
        # TC116/117: bán sản phẩm cuối cùng hai lần; hủy bán hoàn kho.
        product = services.create_product(self.conn, {"name": "Nước cuối", "price_vnd": 10000, "stock": 1})
        sale = services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(services.list_products(self.conn)[0]["stock"], 1)
        # TC119: đăng nhập sai nhiều lần bị khóa tạm.
        for _ in range(5):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "admin", "sai-mat-khau")
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "admin123")

    def test_expiry_reminders_and_promotions_tc221_235(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {"name": "Tặng 7 ngày tháng 12", "start_date": "2026-12-01", "end_date": "2026-12-10", "benefit_type": "bonus_days", "bonus_days": 7, "applies_to": "all"})
        # TC221/224: đăng ký đúng ngày đầu khuyến mại, hạn gốc 31/12 + 7 ngày = 07/01.
        m1 = services.create_member(self.conn, {"full_name": "Ngày Đầu", "phone": "0900000301"})
        sub1 = services.create_subscription(self.conn, {"member_id": m1["id"], "plan_id": plan["id"], "promotion_id": promo["id"], "start_date": "2026-12-01", "registration_date": "2026-12-01"})
        self.assertEqual(sub1["end_date"], "2027-01-07")
        self.assertEqual(sub1["bonus_days_applied"], 7)
        # TC222: đăng ký đúng ngày cuối vẫn được áp dụng.
        m2 = services.create_member(self.conn, {"full_name": "Ngày Cuối", "phone": "0900000302"})
        sub2 = services.create_subscription(self.conn, {"member_id": m2["id"], "plan_id": plan["id"], "promotion_id": promo["id"], "start_date": "2026-12-10", "registration_date": "2026-12-10"})
        self.assertEqual(sub2["bonus_days_applied"], 7)
        # TC223: sau ngày kết thúc bị chặn.
        m3 = services.create_member(self.conn, {"full_name": "Sau Hạn", "phone": "0900000303"})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": m3["id"], "plan_id": plan["id"], "promotion_id": promo["id"], "start_date": "2026-12-11", "registration_date": "2026-12-11"})
        # TC225/226/227: nhắc hạn theo ngày hết hạn cuối, đúng các mốc 30/14/7/3/1.
        today = services.today()
        tiers = {}
        for days_left in (30, 14, 7, 3, 1):
            member = services.create_member(self.conn, {"full_name": f"Mốc {days_left}", "phone": f"09000004{days_left:02d}"})
            end = today + services.timedelta(days=days_left)
            start = services.add_months(end + services.timedelta(days=1), -1)
            services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "start_date": start.isoformat(), "promotion_id": None})
            tiers[days_left] = member["id"]
        expiring = {item["member_id"]: item for item in services.dashboard(self.conn)["expiring_soon"]}
        for days_left, member_id in tiers.items():
            self.assertIn(member_id, expiring)
            self.assertEqual(expiring[member_id]["days_remaining"], days_left)
        # TC228: đã gia hạn xếp hàng thì không nhắc gói cũ.
        renewed_member = services.create_member(self.conn, {"full_name": "Đã Gia Hạn", "phone": "0900000310"})
        old_start = services.add_months(today + services.timedelta(days=6), -1)
        old_sub = services.create_subscription(self.conn, {"member_id": renewed_member["id"], "plan_id": plan["id"], "start_date": old_start.isoformat(), "promotion_id": None})
        services.create_subscription(self.conn, {"member_id": renewed_member["id"], "plan_id": plan["id"], "start_date": today.isoformat()})
        expiring_ids = [item["member_id"] for item in services.dashboard(self.conn)["expiring_soon"]]
        self.assertNotIn(renewed_member["id"], expiring_ids)
        # TC230: khuyến mại chỉ thành viên mới không áp cho hội viên cũ.
        new_only = services.create_promotion(self.conn, {"name": "Chỉ người mới", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "discount_percent", "discount_value": 20, "applies_to": "new_member"})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {"member_id": renewed_member["id"], "plan_id": plan["id"], "promotion_id": new_only["id"]})
        # TC231: tặng ngày cộng vào gói mới xếp hàng, không cộng gói cũ.
        bonus5 = services.create_promotion(self.conn, {"name": "Tặng 5 gia hạn", "start_date": "2020-01-01", "end_date": "2999-12-31", "benefit_type": "bonus_days", "bonus_days": 5, "applies_to": "renewal"})
        queued = services.create_subscription(self.conn, {"member_id": m1["id"], "plan_id": plan["id"], "promotion_id": bonus5["id"], "start_date": "2026-12-20", "registration_date": "2026-12-05"})
        self.assertEqual(queued["start_date"], "2027-01-08")
        self.assertEqual(queued["bonus_days_applied"], 5)
        self.assertEqual(services.get_subscription(self.conn, sub1["id"])["end_date"], "2027-01-07")
        # TC233: sửa khuyến mại sau đăng ký không đổi gói đã đăng ký.
        services.update_promotion(self.conn, promo["id"], {"bonus_days": 10})
        self.assertEqual(services.get_subscription(self.conn, sub1["id"])["bonus_days_applied"], 7)
        # TC234: hủy gói tặng ngày, hoàn tiền không tính ngày tặng thành tiền.
        invoice1 = services.list_invoices(self.conn, m1["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice1["id"], "amount_vnd": 300000})
        cancelled = services.cancel_subscription(self.conn, sub1["id"], {})
        self.assertLessEqual(cancelled.get("refund_vnd", 0), 300000)
        # TC235: hết hạn chuyển trạng thái và chặn điểm danh.
        expired_member = services.create_member(self.conn, {"full_name": "Đã Hết Hạn", "phone": "0900000320"})
        services.create_subscription(self.conn, {"member_id": expired_member["id"], "plan_id": plan["id"], "start_date": "2020-01-01"})
        self.assertEqual(services.get_member(self.conn, expired_member["id"])["status"], "expired")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": expired_member["id"]})

    def test_face_reuse_tc416_435(self) -> None:
        # TC430: hai lần quét cùng mặt lạ trong 30 giây chỉ tạo một bản ghi mặt lạ.
        services.face_scan(self.conn, {"external_member_id": "FACE-TC430"})
        services.face_scan(self.conn, {"external_member_id": "FACE-TC430"})
        unknown = [e for e in services.list_face_events(self.conn) if e.get("external_member_id") == "FACE-TC430" and not e.get("member_id")]
        self.assertEqual(len(unknown), 1)
        # TC427/433: dùng mặt tạo hội viên thì mặt rời danh sách chờ liên kết.
        member = services.create_member(self.conn, {"full_name": "Mặt TC433", "phone": "0900000501"})
        services.set_member_face_code(self.conn, member["id"], {"external_member_id": "FACE-TC430"})
        remaining = [e for e in services.list_face_events(self.conn) if e.get("external_member_id") == "FACE-TC430" and not e.get("member_id")]
        self.assertEqual(remaining, [])
        # TC429: quét lại mặt đã liên kết nhận đúng hội viên cũ.
        plan = services.create_plan(self.conn, {"price_vnd": 100000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        result = services.face_scan(self.conn, {"external_member_id": "FACE-TC430"})
        self.assertEqual(result["action"], "checkin")
        self.assertEqual(result["member"]["id"], member["id"])

    def test_change_subscription_failure_keeps_old_package(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Đổi Gói Hỏng", "phone": "0900000601"})
        plan = services.create_plan(self.conn, {"price_vnd": 500000, "duration_months": 1})
        inactive = services.create_plan(self.conn, {"price_vnd": 900000, "duration_months": 3})
        services.update_plan(self.conn, inactive["id"], {"is_active": False})
        target = services.create_plan(self.conn, {"price_vnd": 1200000, "duration_months": 6})
        subscription = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        before = services.get_subscription(self.conn, subscription["id"])
        with self.assertRaises(services.GymError):
            services.change_subscription(self.conn, subscription["id"], {"plan_id": inactive["id"]})
        after = services.get_subscription(self.conn, subscription["id"])
        self.assertEqual(after["status"], "active")
        self.assertEqual(after["end_date"], before["end_date"])
        self.assertIsNotNone(services.active_subscription(self.conn, member["id"]))
        self.assertEqual(len(services.list_subscriptions(self.conn, member["id"])), 1)
        self.assertEqual(len(services.list_invoices(self.conn, member["id"])), 1)
        expired = services.create_promotion(
            self.conn,
            {"name": "Đã hết hạn đổi gói", "start_date": "2020-01-01", "end_date": "2020-12-31", "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all"},
        )
        with self.assertRaises(services.GymError):
            services.change_subscription(self.conn, subscription["id"], {"plan_id": target["id"], "promotion_id": expired["id"]})
        after = services.get_subscription(self.conn, subscription["id"])
        self.assertEqual(after["status"], "active")
        self.assertEqual(after["end_date"], before["end_date"])
        self.assertEqual(len(services.list_subscriptions(self.conn, member["id"])), 1)

    def test_create_subscription_queue_skips_later_package(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Xếp Hàng Gói", "phone": "0900000602"})
        one_month = services.create_plan(self.conn, {"price_vnd": 500000, "duration_months": 1})
        two_months = services.create_plan(self.conn, {"price_vnd": 900000, "duration_months": 2})
        first = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": one_month["id"], "start_date": "2027-01-01"})
        later = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": one_month["id"], "start_date": "2027-03-15"})
        queued = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": two_months["id"], "start_date": "2027-01-15"})
        self.assertEqual(first["end_date"], "2027-01-31")
        self.assertEqual(later["end_date"], "2027-04-14")
        self.assertEqual(queued["start_date"], "2027-04-15")
        intervals = sorted((item["start_date"], item["end_date"]) for item in services.list_subscriptions(self.conn, member["id"]))
        for (_, prev_end), (next_start, _) in zip(intervals, intervals[1:]):
            self.assertLess(prev_end, next_start)

    def test_create_subscription_rejects_bad_input_types(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Sai Kiểu Đăng Ký", "phone": "0900000603"})
        plan = services.create_plan(self.conn, {"price_vnd": 500000, "duration_months": 1})
        bad_payloads = [
            {"member_id": None, "plan_id": plan["id"]},
            {"member_id": [member["id"]], "plan_id": plan["id"]},
            {"member_id": member["id"], "plan_id": plan["id"], "start_date": "2027-02-30"},
            {"member_id": member["id"], "plan_id": plan["id"], "start_date": 20270101},
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": "abc"},
            {"member_id": member["id"], "plan_id": plan["id"], "extra_discount_vnd": -1000},
        ]
        for payload in bad_payloads:
            with self.assertRaises(services.GymError):
                services.create_subscription(self.conn, payload)
        self.assertEqual(services.list_subscriptions(self.conn, member["id"]), [])
        self.assertEqual(services.list_invoices(self.conn, member["id"]), [])

    def test_member_birth_date_and_atomic_create(self) -> None:
        # Ngày sinh tương lai / sai định dạng / quá cũ bị từ chối, không tạo hội viên.
        for bad_birth in ["2999-01-01", "khong-phai-ngay", "2027-02-30", "1899-12-31"]:
            with self.assertRaises(services.GymError):
                services.create_member(self.conn, {"full_name": "Ngày Sinh Sai", "phone": "0900000701", "birth_date": bad_birth})
        self.assertEqual(services.list_members(self.conn), [])
        # Ngày sinh hợp lệ vẫn lưu được, kể cả 29/02.
        leap = services.create_member(self.conn, {"full_name": "Sinh 29/02", "phone": "0900000702", "birth_date": "2000-02-29"})
        self.assertEqual(leap["birth_date"], "2000-02-29")
        # Tổng quan không sập với sinh nhật 29/02 ở năm không nhuận.
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["total_members"], 1)
        # Dữ liệu cũ sai định dạng cũng không làm sập tổng quan.
        self.conn.execute("UPDATE members SET birth_date = 'rac-xyz' WHERE id = ?", (leap["id"],))
        self.conn.commit()
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["total_members"], 1)
        self.assertEqual(dashboard["birthdays"], [])
        # Sửa hội viên sang ngày sinh tương lai / sai định dạng bị từ chối, dữ liệu cũ giữ nguyên.
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, leap["id"], {"birth_date": "2030-01-01"})
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, leap["id"], {"birth_date": "ngay-sai"})
        self.assertEqual(services.get_member(self.conn, leap["id"])["birth_date"], "rac-xyz")
        # Tạo hội viên lỗi giữa chừng thì không để lại hội viên.
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Thử Quá", "phone": "0900000703", "trial_days": 99})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Thử Sai Kiểu", "phone": "0900000704", "trial_days": "abc"})
        services.create_member(self.conn, {"full_name": "Mặt Trước", "phone": "0900000705", "face_external_id": "FACE-ATOMIC"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Mặt Trùng", "phone": "0900000706", "face_external_id": "FACE-ATOMIC"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Thử Khi Khóa", "phone": "0900000707", "trial_days": 7, "is_locked": True})
        phones = {item["phone"] for item in services.list_members(self.conn)}
        self.assertEqual(phones, {"0900000702", "0900000705"})
        # Tạo hội viên kèm tập thử hợp lệ vẫn chạy và lưu trial_until; sửa ngày sinh hợp lệ vẫn được.
        trial = services.create_member(self.conn, {"full_name": "Thử Hợp Lệ", "phone": "0900000708", "trial_days": 7})
        self.assertIsNotNone(trial["trial_until"])
        updated = services.update_member(self.conn, trial["id"], {"birth_date": "1995-05-05"})
        self.assertEqual(updated["birth_date"], "1995-05-05")

    def test_member_birthdate_and_sale_fixes(self) -> None:
        # Ngày sinh sai/tương lai/quá khứ xa bị chặn; sinh nhật 29/02 không làm sập tổng quan.
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Ngày Sinh Tương Lai", "phone": "0900000601", "birth_date": "2999-01-01"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Ngày Sinh Sai", "phone": "0900000602", "birth_date": "31/02/2000"})
        member = services.create_member(self.conn, {"full_name": "Sinh 29/02", "phone": "0900000603", "birth_date": "2000-02-29"})
        services.dashboard(self.conn)  # tổng quan không sập với sinh nhật 29/02
        # Bán hàng số lượng 0 bị chặn, không tự thành 1; sửa giá sản phẩm về 0 bị chặn.
        product = services.create_product(self.conn, {"name": "Nước Test", "price_vnd": 10000, "stock": 5})
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 0})
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {"price_vnd": 0})
        self.assertEqual(services.list_products(self.conn)[0]["stock"], 5)

    def test_vietqr_url_and_sepay_check(self) -> None:
        from unittest.mock import patch
        import io
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 500000, "duration_months": 1})
        member = services.create_member(self.conn, {"full_name": "VietQR", "phone": "0900000701"})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.assertTrue(invoice["code"].startswith("HD"))
        services.update_vietqr_settings(self.conn, {"bank": "MB", "account": "123456789", "account_name": "CLUB GYM BAC CUONG", "sepay_token": "test-token"})
        url = services.vietqr_url(self.conn, invoice, 500000)
        self.assertIn("img.vietqr.io/image/MB-123456789", url)
        self.assertIn(invoice["code"], url)
        # SePay trả về giao dịch đúng mã và đủ tiền thì ghi nhận thanh toán.
        fake = {"data": [{"amount_in": 500000, "transaction_content": f"Thanh toan {invoice['code']}", "reference_number": "REF1"}]}
        class FakeResp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return json.dumps(fake).encode()
        with patch("app.services.urllib.request.urlopen", return_value=FakeResp()):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertTrue(result["paid"])
        self.assertEqual(services.list_invoices(self.conn, member["id"])[0]["status"], "paid")

    def test_notifications_cover_expiring_and_debt(self) -> None:
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        member = services.create_member(self.conn, {"full_name": "Chuông Test", "phone": "0900000801"})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        notes = services.get_notifications(self.conn)
        kinds = {n["kind"] for n in notes}
        self.assertIn("expiring", kinds)
        self.assertIn("debt", kinds)

    def test_notifications_mention_promotion_bonus_days(self) -> None:
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {"name": "Tặng 7 ngày", "start_date": "2020-01-01",
                                                      "end_date": "2999-01-01", "benefit_type": "bonus_days",
                                                      "bonus_days": 7, "applies_to": "new_member"})
        member = services.create_member(self.conn, {"full_name": "KM Test", "phone": "0900000802"})
        start = (services.today() - services.timedelta(days=25)).isoformat()
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                                                 "promotion_id": promo["id"], "start_date": start})
        notes = services.get_notifications(self.conn)
        expiring = [n for n in notes if n["kind"] == "expiring"]
        self.assertTrue(any("khuyến mại" in n["detail"] for n in expiring))
        detail = services.member_detail(self.conn, member["id"])
        sub = detail["subscriptions"][0]
        self.assertEqual(sub["promotion_name"], "Tặng 7 ngày")
        self.assertEqual(sub["bonus_days_applied"], 7)

    def test_checkin_rejects_member_without_valid_plan(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Trần Thị B", "phone": "0900000002"})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})


if __name__ == "__main__":
    unittest.main()
