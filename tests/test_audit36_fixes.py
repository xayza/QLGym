"""Vòng 36: thao tác gói sâu.

Mọi mốc ngày tương đối với hôm nay/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import server, services
from app.db import init_db

TODAY = date.today()


class Audit36Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(
            self.conn,
            {"full_name": f"Hội Viên {self.seq}", "phone": f"09000036{self.seq:02d}"},
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, start=None, pay=None):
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


class ChangeQueuedAndFrozenTest(Audit36Base):
    def test_change_queued_package_credits_net_once_not_double(self):
        member = self.member()
        plan1 = self.plan(300000, 1)
        plan3 = self.plan(800000, 3)
        self.subscribe(member, plan1)
        queued = self.subscribe(member, plan1, pay=300000)
        self.assertGreater(queued["start_date"], TODAY.isoformat())

        new = services.change_subscription(
            self.conn, queued["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        # Gói xếp hàng chưa dùng ngày nào: credit đúng giá trị ròng một lần,
        # không phải remaining_days/total_days > 1 nhân đôi.
        self.assertEqual(self.invoice_of(new["id"])["discount_vnd"], 300000)
        self.assertEqual(new["start_date"], queued["start_date"])
        changed = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(changed["status"], "changed")
        self.assertGreaterEqual(changed["end_date"], changed["start_date"])

    def test_change_package_starting_today_keeps_valid_interval(self):
        member = self.member()
        plan1 = self.plan(300000, 1)
        plan3 = self.plan(800000, 3)
        sub = self.subscribe(member, plan1)
        services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        changed = services.get_subscription(self.conn, sub["id"])
        self.assertGreaterEqual(changed["end_date"], changed["start_date"])

    def _frozen_elapsed(self):
        """Gói 1 tháng giá 300k: dùng 10 ngày, bảo lưu 20 ngày và đã trôi
        11 ngày bảo lưu (cửa sổ lùi về quá khứ như dữ liệu thật)."""
        member = self.member()
        plan = self.plan(300000, 1)
        sub = self.subscribe(
            member, plan, start=TODAY - timedelta(days=20), pay=300000
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 20})
        frozen_from = (TODAY - timedelta(days=10)).isoformat()
        frozen_until = (TODAY + timedelta(days=9)).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE id = ?",
            (frozen_from, frozen_until, sub["id"]),
        )
        self.conn.execute(
            "UPDATE subscription_freezes SET frozen_from = ?, frozen_until = ?"
            " WHERE subscription_id = ?",
            (frozen_from, frozen_until, sub["id"]),
        )
        self.conn.commit()
        return member, sub

    def test_cancel_during_freeze_refund_excludes_frozen_days(self):
        _member, sub = self._frozen_elapsed()
        result = services.cancel_subscription(self.conn, sub["id"], {})
        # Đã dùng hiệu dụng 10 ngày, còn 2/3 giá trị hiệu dụng.
        self.assertEqual(result["refund_vnd"], 200000)

    def test_change_during_freeze_credit_excludes_frozen_days(self):
        _member, sub = self._frozen_elapsed()
        plan3 = self.plan(800000, 3)
        new = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        self.assertEqual(self.invoice_of(new["id"])["discount_vnd"], 200000)


class ExpiredSessionsValueTest(Audit36Base):
    def _expired_sessions(self):
        member = self.member()
        plan = self.plan(500000, 1, sessions=5)
        sub = self.subscribe(
            member, plan, start=TODAY - timedelta(days=60), pay=500000
        )
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 1 WHERE id = ?", (sub["id"],)
        )
        self.conn.commit()
        self.assertLess(sub["end_date"], TODAY.isoformat())
        return member, sub

    def test_cancel_expired_sessions_package_refunds_nothing(self):
        _member, sub = self._expired_sessions()
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], 0)

    def test_change_expired_sessions_package_credits_nothing(self):
        _member, sub = self._expired_sessions()
        plan3 = self.plan(800000, 3)
        new = services.change_subscription(
            self.conn, sub["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        self.assertEqual(self.invoice_of(new["id"])["discount_vnd"], 0)


class TransferFrozenQueueTest(Audit36Base):
    def test_transfer_frozen_package_does_not_delay_sellers_queued(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan(300000, 1)
        current = self.subscribe(seller, plan)
        queued = self.subscribe(seller, plan)
        original_queued_start = queued["start_date"]
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, queued["id"])
        self.assertGreater(shifted["start_date"], original_queued_start)

        services.transfer_subscription(
            self.conn, current["id"], {"to_member_id": buyer["id"]}
        )
        # Gói xếp hàng của người bán quay về ngày gốc; người mua mở bảo lưu
        # sớm cũng không làm nó lệch thêm.
        back = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(back["start_date"], original_queued_start)
        services.resume_subscription(self.conn, current["id"])
        back = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(back["start_date"], original_queued_start)

    def test_transfer_shifted_queued_package_restores_original_start(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan(300000, 1)
        current = self.subscribe(seller, plan)
        queued = self.subscribe(seller, plan)
        original_start = queued["start_date"]
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": buyer["id"]}
        )
        moved = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(moved["member_id"], buyer["id"])
        self.assertEqual(moved["start_date"], original_start)
        self.assertEqual(moved["queue_shift_days"], 0)


class SubscriptionInputGuardTest(Audit36Base):
    def test_subscription_id_bool_and_huge_rejected(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        for bad in (True, 10**30, "abc", 1.9):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(services.GymError):
                    services.get_subscription(self.conn, bad)
                with self.assertRaises(services.GymError):
                    services.freeze_subscription(self.conn, bad, {"days": 1})
        # Gói thật không bị đóng băng oan bởi id True (= 1).
        self.assertFalse(
            services.get_subscription(self.conn, sub["id"])["frozen_until"]
        )

    def test_freeze_cancel_reason_type_and_length(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        for bad in (["x"], {"x": 1}, "x" * 1001):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(services.GymError):
                    services.freeze_subscription(
                        self.conn, sub["id"], {"days": 5, "reason": bad}
                    )
                with self.assertRaises(services.GymError):
                    services.cancel_subscription(
                        self.conn, sub["id"], {"reason": bad}
                    )
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"], "active"
        )


class ApiSubscriptionGuardTest(Audit36Base):
    def test_api_create_subscription_ignores_internal_credit_and_backdate(self):
        member = self.member()
        plan = self.plan(300000, 1)
        handler = server.QLGymHandler.__new__(server.QLGymHandler)
        sub = handler.route_write(
            self.conn,
            "POST",
            "/api/subscriptions",
            {
                "member_id": member["id"],
                "plan_id": plan["id"],
                "promotion_id": None,
                "start_date": TODAY.isoformat(),
                # Trường nội bộ của đổi gói + lùi ngày đăng ký: giao diện
                # không gửi, API không được nhận để tự cho gói miễn phí.
                "extra_discount_vnd": 300000,
                "registration_date": (TODAY - timedelta(days=365)).isoformat(),
            },
            {"id": 1, "role": "staff", "username": "nv"},
        )
        invoice = self.invoice_of(sub["id"])
        self.assertEqual(invoice["discount_vnd"], 0)
        self.assertEqual(invoice["status"], "unpaid")


class LongChainInvariantTest(Audit36Base):
    def test_long_chain_no_overlap_and_money_reconciles(self):
        member = self.member()
        other = self.member()
        plan1 = self.plan(300000, 1)
        plan3 = self.plan(800000, 3)
        plan_sessions = self.plan(500000, 1, sessions=5)

        current = self.subscribe(member, plan1, pay=300000)
        queued = self.subscribe(member, plan3, pay=800000)
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        services.resume_subscription(self.conn, current["id"])
        changed = services.change_subscription(
            self.conn, current["id"], {"plan_id": plan_sessions["id"], "promotion_id": None}
        )
        services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": other["id"]}
        )
        cancelled = services.cancel_subscription(self.conn, changed["id"], {})

        for owner in (member, other):
            active = [
                s
                for s in services.list_subscriptions(self.conn, owner["id"])
                if s["status"] == "active"
            ]
            for i, left in enumerate(active):
                self.assertGreaterEqual(left["end_date"], left["start_date"])
                for right in active[i + 1:]:
                    self.assertTrue(
                        left["end_date"] < right["start_date"]
                        or right["end_date"] < left["start_date"],
                        f"chồng chéo {left} {right}",
                    )
        self.assertGreaterEqual(cancelled["refund_vnd"], 0)
        for invoice in self.conn.execute("SELECT * FROM invoices"):
            self.assertLessEqual(invoice["discount_vnd"], invoice["total_vnd"])
            self.assertGreaterEqual(invoice["paid_vnd"], 0)


if __name__ == "__main__":
    unittest.main()
