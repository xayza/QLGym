"""Vòng 51: gói tập/đăng ký vòng đời sâu.

Mọi mốc ngày tương đối với hôm nay, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class Audit51Base(unittest.TestCase):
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
            {"full_name": f"Hội Viên {self.seq}", "phone": f"090051{self.seq:04d}"},
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, start=None):
        return services.create_subscription(
            self.conn,
            {
                "member_id": member["id"],
                "plan_id": plan["id"],
                "promotion_id": None,
                "start_date": (start or TODAY).isoformat(),
            },
        )

    def chain(self, member, plan, count=3):
        return [self.subscribe(member, plan) for _ in range(count)]


class PlanGuardAndAuditTest(Audit51Base):
    def test_plan_id_bool_and_huge_rejected(self):
        plan = self.plan()
        for bad in (True, 10**30, "abc", 1.9):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(services.GymError):
                    services.get_plan(self.conn, bad)
                with self.assertRaises(services.GymError):
                    services.update_plan(self.conn, bad, {"price_vnd": 1})
                with self.assertRaises(services.GymError):
                    services.delete_plan(self.conn, bad)
        current = services.get_plan(self.conn, plan["id"])
        self.assertEqual(current["price_vnd"], 300000)
        self.assertIsNone(current["deleted_at"])

    def test_plan_crud_audited_with_actor(self):
        user = services.create_user(
            self.conn,
            {"username": "staff51", "password": "secret1", "role": "staff"},
        )
        plan = services.create_plan(
            self.conn,
            {"price_vnd": 300000, "duration_months": 1},
            user_id=user["id"],
        )
        services.update_plan(
            self.conn, plan["id"], {"price_vnd": 350000}, user_id=user["id"]
        )
        services.delete_plan(self.conn, plan["id"], user_id=user["id"])
        rows = [
            (row["action"], row["user_id"])
            for row in services.list_audit_logs(self.conn, 20)
            if row["action"].endswith("_plan")
        ]
        self.assertEqual(
            rows,
            [
                ("delete_plan", user["id"]),
                ("update_plan", user["id"]),
                ("create_plan", user["id"]),
            ],
        )


class ChangeQueuedChainTest(Audit51Base):
    def test_change_queued_longer_keeps_slot_and_shifts_chain(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current, queued, behind = self.chain(member, plan1)
        new = services.change_subscription(
            self.conn, queued["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        self.assertEqual(new["start_date"], queued["start_date"])
        moved = services.get_subscription(self.conn, behind["id"])
        expected = (
            services.parse_date(new["end_date"]) + timedelta(days=1)
        ).isoformat()
        self.assertEqual(moved["start_date"], expected)
        self.assertEqual(
            services.get_subscription(self.conn, current["id"])["end_date"],
            current["end_date"],
        )

    def test_change_queued_shorter_keeps_slot_and_pulls_chain(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current = self.subscribe(member, plan1)
        queued = self.subscribe(member, plan3)
        behind = self.subscribe(member, plan1)
        new = services.change_subscription(
            self.conn, queued["id"], {"plan_id": plan1["id"], "promotion_id": None}
        )
        self.assertEqual(new["start_date"], queued["start_date"])
        moved = services.get_subscription(self.conn, behind["id"])
        expected = (
            services.parse_date(new["end_date"]) + timedelta(days=1)
        ).isoformat()
        self.assertEqual(moved["start_date"], expected)

    def test_change_current_longer_then_shorter_restores_queue(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current, queued = self.chain(member, plan1, count=2)
        original_start = queued["start_date"]
        longer = services.change_subscription(
            self.conn, current["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        self.assertGreater(
            services.get_subscription(self.conn, queued["id"])["start_date"],
            original_start,
        )
        services.change_subscription(
            self.conn, longer["id"], {"plan_id": plan1["id"], "promotion_id": None}
        )
        self.assertEqual(
            services.get_subscription(self.conn, queued["id"])["start_date"],
            original_start,
        )

    def test_change_queued_shorter_while_current_frozen_then_resume(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current = self.subscribe(member, plan1)
        queued = self.subscribe(member, plan3)
        behind = self.subscribe(member, plan1)
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        new = services.change_subscription(
            self.conn, queued["id"], {"plan_id": plan1["id"], "promotion_id": None}
        )
        moved = services.get_subscription(self.conn, behind["id"])
        expected = (
            services.parse_date(new["end_date"]) + timedelta(days=1)
        ).isoformat()
        self.assertEqual(moved["start_date"], expected)
        resumed = services.resume_subscription(self.conn, current["id"])
        new = services.get_subscription(self.conn, new["id"])
        moved = services.get_subscription(self.conn, behind["id"])
        self.assertEqual(
            new["start_date"],
            (services.parse_date(resumed["end_date"]) + timedelta(days=1)).isoformat(),
        )
        self.assertEqual(
            moved["start_date"],
            (services.parse_date(new["end_date"]) + timedelta(days=1)).isoformat(),
        )

    def test_change_current_shorter_pulls_contiguous_queue(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current = self.subscribe(member, plan3)
        queued = self.subscribe(member, plan1)
        new = services.change_subscription(
            self.conn, current["id"], {"plan_id": plan1["id"], "promotion_id": None}
        )
        moved = services.get_subscription(self.conn, queued["id"])
        expected = (
            services.parse_date(new["end_date"]) + timedelta(days=1)
        ).isoformat()
        self.assertEqual(moved["start_date"], expected)


class ResumeChainTest(Audit51Base):
    def test_resume_after_cancelled_shifted_middle_restores_behind(self):
        member = self.member()
        plan = self.plan()
        current, queued, behind = self.chain(member, plan)
        original_behind = behind["start_date"]
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        services.cancel_subscription(self.conn, queued["id"], {})
        services.resume_subscription(self.conn, current["id"])
        self.assertEqual(
            services.get_subscription(self.conn, behind["id"])["start_date"],
            original_behind,
        )

    def test_resume_after_transferred_shifted_middle_restores_behind(self):
        member = self.member()
        buyer = self.member()
        plan = self.plan()
        current, queued, behind = self.chain(member, plan)
        original_behind = behind["start_date"]
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": buyer["id"]}
        )
        services.resume_subscription(self.conn, current["id"])
        self.assertEqual(
            services.get_subscription(self.conn, behind["id"])["start_date"],
            original_behind,
        )

    def test_resume_after_cancelled_bought_while_frozen_middle(self):
        member = self.member()
        plan = self.plan()
        current = self.subscribe(member, plan)
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        queued = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None}
        )
        behind = services.renew_subscription(
            self.conn, queued["id"], {"promotion_id": None}
        )
        services.cancel_subscription(self.conn, queued["id"], {})
        resumed = services.resume_subscription(self.conn, current["id"])
        moved = services.get_subscription(self.conn, behind["id"])
        # Gói sau giữ khoảng trống đúng bằng gói giữa đã hủy, không gánh
        # thêm 10 ngày bảo lưu đã mở sớm.
        expected = (
            services.parse_date(resumed["end_date"])
            + timedelta(days=1)
            + (
                services.parse_date(queued["end_date"])
                - services.parse_date(queued["start_date"])
                + timedelta(days=1)
            )
        ).isoformat()
        self.assertEqual(moved["start_date"], expected)

    def test_resume_changed_frozen_package_rejected(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current, queued = self.chain(member, plan1, count=2)
        services.freeze_subscription(self.conn, current["id"], {"days": 10})
        new = services.change_subscription(
            self.conn, current["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        before = services.get_subscription(self.conn, queued["id"])
        with self.assertRaises(services.GymError):
            services.resume_subscription(self.conn, current["id"])
        self.assertEqual(
            services.get_subscription(self.conn, queued["id"])["start_date"],
            before["start_date"],
        )
        self.assertEqual(
            services.get_subscription(self.conn, new["id"])["status"], "active"
        )


class RenewGuardTest(Audit51Base):
    def test_renew_after_queued_transferred_away_allowed(self):
        member = self.member()
        buyer = self.member()
        plan = self.plan()
        current = self.subscribe(member, plan)
        queued = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None}
        )
        services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": buyer["id"]}
        )
        renewed = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None}
        )
        self.assertEqual(renewed["member_id"], member["id"])
        expected = (
            services.parse_date(current["end_date"]) + timedelta(days=1)
        ).isoformat()
        self.assertEqual(renewed["start_date"], expected)

    def test_renew_after_queued_changed_blocked_by_replacement(self):
        member = self.member()
        plan1 = self.plan()
        plan3 = self.plan(800000, 3)
        current = self.subscribe(member, plan1)
        queued = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None}
        )
        services.change_subscription(
            self.conn, queued["id"], {"plan_id": plan3["id"], "promotion_id": None}
        )
        with self.assertRaises(services.GymError):
            services.renew_subscription(
                self.conn, current["id"], {"promotion_id": None}
            )

    def test_renew_plan_id_false_or_zero_rejected(self):
        for bad in (False, 0):
            with self.subTest(bad=repr(bad)):
                member = self.member()
                plan = self.plan(months=1 if bad is False else 3)
                current = self.subscribe(member, plan)
                with self.assertRaises(services.GymError):
                    services.renew_subscription(
                        self.conn,
                        current["id"],
                        {"plan_id": bad, "promotion_id": None},
                    )


if __name__ == "__main__":
    unittest.main()
