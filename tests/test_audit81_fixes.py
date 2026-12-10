"""Vòng rà soát 81 — gói tập/đăng ký vòng đời sâu lần ba.

CJ1 tên/mô tả gói vô hình; gói/khuyến mại legacy is_active='false'/2
    vẫn bán/tự áp dụng; sửa từng phần gói bị trường cũ rác chặn;
    đăng ký gói giá/thời hạn rác vỡ ValueError thô.
CJ2 buổi/hóa đơn/queue_shift rác đời cũ làm bảo lưu/chuyển/hủy/đổi
    vỡ ValueError thô; sessions_used âm cho thêm buổi.
CJ3 trial_until rác chặn tập thử vĩnh viễn; gói ngày rác chặn tập thử;
    chuyển nhượng gói xong người bán lại được tập thử + khuyến mại
    người mới như chưa từng đăng ký.
CJ5 xóa gói bị đăng ký ngày rác chặn vĩnh viễn; chuyển nhượng bị gói
    ngày rác của người nhận chặn oan.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit81.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member81 {self.seq}",
            "phone": f"09000081{self.seq:02d}",
        })

    def plan(self, months=1, price=300000, sessions=None, **kw):
        payload = {"price_vnd": price, "duration_months": months, **kw}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, start=None, promotion_id=None):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": promotion_id}
        if start:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class PlanTextLegacyTest(_Base):
    def test_invisible_plan_name_and_description_rejected(self):
        for payload in (
            {"name": "\u200b\u200d", "price_vnd": 1000, "duration_months": 1},
            {"name": "1\u202e tháng", "price_vnd": 1000, "duration_months": 2},
            {"name": "\u0301", "price_vnd": 1000, "duration_months": 3},
            {"price_vnd": 1000, "duration_months": 4,
             "description": "\u200b"},
            {"price_vnd": 1000, "duration_months": 5,
             "description": "mô tả\u202e"},
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.create_plan(self.conn, payload)

    def test_legacy_plan_and_promotion_active_flags_normalized(self):
        member = self.member()
        plan = self.plan()
        promo = services.create_promotion(self.conn, {
            "name": "Old81", "start_date": TODAY.isoformat(),
            "end_date": TODAY.isoformat(),
            "benefit_type": "discount_percent", "discount_value": 50,
            "applies_to": "all",
        })
        self.conn.execute(
            "UPDATE plans SET is_active = 'false' WHERE id = ?", (plan["id"],))
        self.conn.execute(
            "UPDATE promotions SET is_active = 'false' WHERE id = ?",
            (promo["id"],))
        self.conn.commit()
        # Chưa mở lại DB: API cũng không được bán/tự áp dụng.
        self.assertEqual(services.list_plans(self.conn)[0]["is_active"], 0)
        self.assertEqual(
            services.list_promotions(self.conn)[0]["status"], "inactive")
        with self.assertRaises(services.GymError):
            self.subscribe(member, plan)
        self.reopen()
        row = self.conn.execute(
            "SELECT is_active FROM plans WHERE id = ?", (plan["id"],)).fetchone()
        self.assertEqual(row[0], 0)
        row = self.conn.execute(
            "SELECT is_active FROM promotions WHERE id = ?",
            (promo["id"],)).fetchone()
        self.assertEqual(row[0], 0)

    def test_legacy_active_two_update_partial_ok(self):
        plan = self.plan()
        self.conn.execute(
            "UPDATE plans SET is_active = 2 WHERE id = ?", (plan["id"],))
        self.conn.commit()
        updated = services.update_plan(
            self.conn, plan["id"], {"name": "1 tháng"})
        self.assertEqual(updated["is_active"], 1)

    def test_update_plan_partial_ignores_legacy_garbage_fields(self):
        plan = self.plan()
        self.conn.execute(
            "UPDATE plans SET price_vnd = 'abc', duration_months = 'x',"
            " session_limit = 'abc', description = ? WHERE id = ?",
            ("\u200b", plan["id"]))
        self.conn.commit()
        updated = services.update_plan(
            self.conn, plan["id"], {"name": "Gói cũ"})
        self.assertEqual(updated["name"], "Gói cũ")
        # Vòng 111: API gói chuẩn hóa số rác về 0 như danh sách gói,
        # sửa từng phần vẫn không bị trường rác chặn.
        self.assertEqual(updated["price_vnd"], 0)

    def test_subscribe_legacy_plan_numeric_garbage_is_gym_error(self):
        member = self.member()
        plan = self.plan()
        for column, value, restore in (("price_vnd", "abc", 300000),
                                       ("duration_months", "x", 1),
                                       ("session_limit", "abc", None)):
            with self.subTest(column=column):
                self.conn.execute(
                    f"UPDATE plans SET {column} = ? WHERE id = ?",
                    (value, plan["id"]))
                self.conn.commit()
                with self.assertRaises(services.GymError):
                    self.subscribe(member, plan)
                self.conn.execute(
                    f"UPDATE plans SET {column} = ? WHERE id = ?",
                    (restore, plan["id"]))
                self.conn.commit()


class LegacySubscriptionValuesTest(_Base):
    def test_sessions_garbage_operations_do_not_crash_raw(self):
        for index, op in enumerate(("freeze", "transfer", "cancel", "change")):
            with self.subTest(op=op):
                member = self.member()
                target = self.member()
                plan = self.plan(months=1 + index, sessions=10)
                other = self.plan(months=10 + index, price=800000)
                sub = self.subscribe(member, plan)
                self.conn.execute(
                    "UPDATE subscriptions SET sessions_total = 'abc',"
                    " sessions_used = 'x' WHERE id = ?", (sub["id"],))
                self.conn.commit()
                if op == "freeze":
                    result = services.freeze_subscription(
                        self.conn, sub["id"], {"days": 3})
                elif op == "transfer":
                    result = services.transfer_subscription(
                        self.conn, sub["id"], {"to_member_id": target["id"]})
                elif op == "cancel":
                    result = services.cancel_subscription(
                        self.conn, sub["id"], {})
                else:
                    result = services.change_subscription(
                        self.conn, sub["id"],
                        {"plan_id": other["id"], "promotion_id": None})
                self.assertTrue(result)

    def test_negative_sessions_used_does_not_grant_extra_sessions(self):
        member = self.member()
        plan = self.plan(sessions=2)
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = -5 WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        for _ in range(2):
            services.check_in(self.conn, {"member_id": member["id"]})
            row = services.list_checkins(self.conn)[0]
            services.check_out(self.conn, row["id"])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        used = self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()[0]
        self.assertEqual(used, 2)

    def test_invoice_garbage_cancel_change_do_not_crash_raw(self):
        for index, op in enumerate(("cancel", "change")):
            with self.subTest(op=op):
                member = self.member()
                plan = self.plan(months=20 + index)
                other = self.plan(months=30 + index, price=800000)
                sub = self.subscribe(member, plan)
                self.conn.execute(
                    "UPDATE invoices SET total_vnd = 'abc', discount_vnd = 0,"
                    " paid_vnd = 'x', credit_vnd = 'y'"
                    " WHERE subscription_id = ?", (sub["id"],))
                self.conn.commit()
                if op == "cancel":
                    result = services.cancel_subscription(
                        self.conn, sub["id"], {})
                    self.assertEqual(result["refund_vnd"], 0)
                else:
                    result = services.change_subscription(
                        self.conn, sub["id"],
                        {"plan_id": other["id"], "promotion_id": None})
                    self.assertEqual(result["status"], "active")

    def test_queue_shift_garbage_transfer_ok(self):
        member = self.member()
        target = self.member()
        plan = self.plan()
        sub = self.subscribe(
            member, plan, start=TODAY + timedelta(days=40))
        self.conn.execute(
            "UPDATE subscriptions SET queue_shift_days = 'x' WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]})
        self.assertEqual(moved["member_id"], target["id"])


class TrialHistoryTest(_Base):
    def test_garbage_trial_until_does_not_block_trial_forever(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET trial_until = 'x' WHERE id = ?",
            (member["id"],))
        self.conn.commit()
        result = services.start_trial(self.conn, member["id"], 1)
        self.assertEqual(result["trial_until"], TODAY.isoformat())

    def test_garbage_future_subscription_does_not_block_trial(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(
            member, plan, start=TODAY + timedelta(days=30))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = '9999-99-99',"
            " end_date = '9999-99-99' WHERE id = ?", (sub["id"],))
        self.conn.commit()
        result = services.start_trial(self.conn, member["id"], 1)
        self.assertEqual(result["status"], "trial")

    def test_seller_after_transfer_not_new_again(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.subscribe(seller, plan)
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 1)
        services.create_promotion(self.conn, {
            "name": "New81", "start_date": TODAY.isoformat(),
            "end_date": TODAY.isoformat(),
            "benefit_type": "discount_percent", "discount_value": 50,
            "applies_to": "new_member",
        })
        renewed = services.create_subscription(self.conn, {
            "member_id": seller["id"], "plan_id": plan["id"],
            "start_date": (TODAY + timedelta(days=40)).isoformat(),
        })
        self.assertFalse(renewed["promotion_name"])


class GarbageDateBlockersTest(_Base):
    def test_delete_plan_not_blocked_by_garbage_date_subscription(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET end_date = '9999-99-99' WHERE id = ?",
            (sub["id"],))
        self.conn.commit()
        self.assertTrue(services.delete_plan(self.conn, plan["id"])["ok"])

    def test_transfer_not_blocked_by_target_garbage_date_subscription(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.subscribe(seller, plan)
        other = self.subscribe(
            buyer, plan, start=TODAY + timedelta(days=60))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = '0001-99-99',"
            " end_date = '9999-99-99' WHERE id = ?", (other["id"],))
        self.conn.commit()
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        self.assertEqual(moved["member_id"], buyer["id"])


if __name__ == "__main__":
    unittest.main()
