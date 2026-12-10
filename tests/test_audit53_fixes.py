"""Vòng 53: tiền/hóa đơn sâu lần hai — chuỗi credit đổi gói, hủy sau đổi,
làm tròn giá trị đã dùng/còn lại.

Mọi mốc ngày tương đối với hôm nay/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class Audit53Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(
            self.conn,
            {"full_name": f"Hội Viên {self.seq}", "phone": f"09000053{self.seq:02d}"},
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, pay=0, start=None):
        sub = services.create_subscription(
            self.conn,
            {
                "member_id": member["id"],
                "plan_id": plan["id"],
                "promotion_id": None,
                "start_date": (start or TODAY).isoformat(),
            },
        )
        if pay:
            invoice = self.invoice_of(sub["id"])
            services.record_payment(
                self.conn, {"invoice_id": invoice["id"], "amount_vnd": pay}
            )
        return sub

    def invoice_of(self, subscription_id):
        return dict(
            self.conn.execute(
                "SELECT * FROM invoices WHERE subscription_id = ? ORDER BY id DESC",
                (subscription_id,),
            ).fetchone()
        )

    def paid_plus_debt(self, member_id):
        invoices = services.list_invoices(self.conn, member_id)
        return (
            sum(i["paid_vnd"] for i in invoices),
            sum(i["debt_vnd"] for i in invoices),
        )


class CreditChainTest(Audit53Base):
    def test_change_twice_does_not_double_count_credit(self):
        member = self.member()
        p1, p2, p3 = self.plan(300000, 1), self.plan(800000, 3), self.plan(1500000, 6)
        sub = self.subscribe(member, p1, pay=300000)
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None}
        )
        self.assertEqual(self.paid_plus_debt(member["id"]), (300000, 500000))
        third = services.change_subscription(
            self.conn, second["id"], {"plan_id": p3["id"], "promotion_id": None}
        )
        # Credit lần hai phải là giá trị còn lại của gói 800k (gồm credit
        # 300k đã trừ ở hóa đơn trước), không phải giá ròng 500k: nếu không
        # tổng đã trả + công nợ = 1,8tr cho gói 1,5tr.
        self.assertEqual(self.invoice_of(third["id"])["discount_vnd"], 800000)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual(paid + debt, 1500000)

    def test_change_cheaper_then_up_keeps_capped_credit_once(self):
        member = self.member()
        big, small, bigger = (
            self.plan(800000, 3),
            self.plan(300000, 1),
            self.plan(1500000, 6),
        )
        sub = self.subscribe(member, big, pay=800000)
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": small["id"], "promotion_id": None}
        )
        # Credit kẹp theo giá gói rẻ hơn (thiết kế cũ): mất 500k phần vượt.
        self.assertEqual(self.paid_plus_debt(member["id"]), (800000, 0))
        third = services.change_subscription(
            self.conn, second["id"], {"plan_id": bigger["id"], "promotion_id": None}
        )
        # Gói rẻ còn nguyên giá trị 300k phải được trừ tiếp, không mất lần hai.
        self.assertEqual(self.invoice_of(third["id"])["discount_vnd"], 300000)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual(paid + debt, 2000000)  # 1,5tr gói mới + 500k đã kẹp mất

    def test_promo_plus_credit_change_again(self):
        member = self.member()
        p1, p2, p3 = self.plan(300000, 1), self.plan(800000, 3), self.plan(1500000, 6)
        promo = services.create_promotion(
            self.conn,
            {
                "name": "Giam10",
                "start_date": (TODAY - timedelta(days=1)).isoformat(),
                "end_date": (TODAY + timedelta(days=30)).isoformat(),
                "benefit_type": "discount_percent",
                "discount_value": 10,
                "applies_to": "all",
            },
        )
        sub = self.subscribe(member, p1, pay=300000)
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": promo["id"]}
        )
        invoice = self.invoice_of(second["id"])
        self.assertEqual(invoice["discount_vnd"], 380000)  # 80k KM + 300k credit
        self.assertEqual(invoice.get("credit_vnd"), 300000)
        third = services.change_subscription(
            self.conn, second["id"], {"plan_id": p3["id"], "promotion_id": None}
        )
        # Giá trị còn lại tính trên giá sau KM (720k), không phải ròng 420k.
        self.assertEqual(self.invoice_of(third["id"])["discount_vnd"], 720000)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual(paid + debt, 1500000)

    def test_legacy_invoice_credit_backfilled_from_note(self):
        member = self.member()
        p1, p2, p3 = self.plan(300000, 1), self.plan(800000, 3), self.plan(1500000, 6)
        sub = self.subscribe(member, p1, pay=300000)
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None}
        )
        # Giả lập DB đời cũ chưa có cột credit_vnd: chỉ còn ghi chú hóa đơn.
        self.conn.execute("ALTER TABLE invoices DROP COLUMN credit_vnd")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        invoice = self.invoice_of(second["id"])
        self.assertEqual(invoice.get("credit_vnd"), 300000)
        third = services.change_subscription(
            self.conn, second["id"], {"plan_id": p3["id"], "promotion_id": None}
        )
        self.assertEqual(self.invoice_of(third["id"])["discount_vnd"], 800000)


class CancelAfterChangeTest(Audit53Base):
    def test_cancel_changed_package_refunds_credit_value(self):
        member = self.member()
        p1, p2 = self.plan(300000, 1), self.plan(800000, 3)
        sub = self.subscribe(member, p1, pay=300000)
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None}
        )
        invoice = self.invoice_of(second["id"])
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 500000}
        )
        result = services.cancel_subscription(self.conn, second["id"], {})
        # Đã trả tiền mặt 800k, dùng 1 ngày gói 3 tháng: hoàn gần đủ 800k,
        # không mất 300k credit gói cũ.
        total_days = (
            services.parse_date(second["end_date"])
            - services.parse_date(second["start_date"])
        ).days + 1
        used = (800000 * 2 + total_days) // (2 * total_days)  # làm tròn nửa lên
        self.assertEqual(result["refund_vnd"], 800000 - used)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual((paid, debt), (used, 0))
        report = services.report_summary(self.conn)
        dashboard = services.dashboard(self.conn)
        self.assertEqual(report["revenue_vnd"], used)
        self.assertEqual(dashboard["revenue_month_vnd"], used)
        self.assertEqual(
            sum(item["revenue_vnd"] for item in report["by_plan"]), used
        )

    def test_cancel_queued_changed_package_refunds_unused_credit(self):
        member = self.member()
        p1, p2 = self.plan(300000, 1), self.plan(800000, 3)
        self.subscribe(member, p1, pay=300000)
        queued = self.subscribe(member, p1, pay=300000)
        changed = services.change_subscription(
            self.conn, queued["id"], {"plan_id": p2["id"], "promotion_id": None}
        )
        result = services.cancel_subscription(self.conn, changed["id"], {})
        # Gói xếp hàng chưa dùng ngày nào: 300k đã trả phải hoàn đủ.
        self.assertEqual(result["refund_vnd"], 300000)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual((paid, debt), (300000, 0))  # còn gói hiện tại đã trả

    def test_cancel_changed_unpaid_old_invoice_no_cash_out(self):
        member = self.member()
        p1, p2 = self.plan(300000, 1), self.plan(800000, 3)
        sub = self.subscribe(member, p1)  # chưa trả đồng nào
        second = services.change_subscription(
            self.conn, sub["id"], {"plan_id": p2["id"], "promotion_id": None}
        )
        result = services.cancel_subscription(self.conn, second["id"], {})
        # Credit chưa có tiền mặt chống lưng: không hoàn tiền mặt, công nợ
        # còn lại đúng giá trị 1 ngày đã dùng.
        self.assertEqual(result["refund_vnd"], 0)
        total_days = (
            services.parse_date(second["end_date"])
            - services.parse_date(second["start_date"])
        ).days + 1
        used = (800000 * 2 + total_days) // (2 * total_days)
        paid, debt = self.paid_plus_debt(member["id"])
        self.assertEqual((paid, debt), (0, used))
        notifications = services.get_notifications(self.conn)
        debt_items = [i for i in notifications if i["kind"] == "debt"]
        self.assertEqual(len(debt_items), 1)
        self.assertIn(f"{used:,}".replace(",", "."), debt_items[0]["title"])


class RoundingValueTest(Audit53Base):
    def test_sessions_used_value_rounds_half_up(self):
        member = self.member()
        plan = self.plan(5, 1, sessions=2)
        sub = self.subscribe(member, plan, pay=5)
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 1 WHERE id = ?", (sub["id"],)
        )
        self.conn.commit()
        result = services.cancel_subscription(self.conn, sub["id"], {})
        # Dùng 1/2 buổi của 5đ: phần đã dùng làm tròn nửa lên = 3đ, hoàn 2đ
        # (round() banker's của Python cho đã dùng 2đ, hoàn 3đ).
        self.assertEqual(result["refund_vnd"], 2)

    def test_days_used_and_remaining_coherent(self):
        member = self.member()
        plan = self.plan(5, 1)
        # Gói 4 ngày hiệu dụng, hôm nay là ngày thứ 2: đã dùng 2/4 của 5đ.
        sub = self.subscribe(member, plan, pay=5, start=TODAY - timedelta(days=1))
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((TODAY + timedelta(days=2)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        sub = services.get_subscription(self.conn, sub["id"])
        used = services.subscription_used_value(self.conn, sub)
        self.assertEqual(used, 3)  # 5 * 2/4 = 2,5 làm tròn nửa lên
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 2)
        self.assertEqual(used + result["refund_vnd"], 5)


class DueDateChainTest(Audit53Base):
    def test_queued_due_date_shifts_with_freeze_and_resume(self):
        member = self.member()
        plan = self.plan(300000, 1)
        current = self.subscribe(member, plan, pay=300000)
        queued = self.subscribe(member, plan)
        due_before = self.invoice_of(queued["id"])["due_date"]
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, queued["id"])
        due_shifted = self.invoice_of(queued["id"])["due_date"]
        self.assertEqual(
            (services.parse_date(due_shifted) - services.parse_date(due_before)).days,
            10,
        )
        self.assertEqual(due_shifted, shifted["start_date"])
        services.resume_subscription(self.conn, current["id"])
        back = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(back["start_date"], queued["start_date"])
        self.assertEqual(self.invoice_of(queued["id"])["due_date"], due_before)


if __name__ == "__main__":
    unittest.main()
