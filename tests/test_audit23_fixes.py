"""Vòng 23: tác dụng phụ S1–S4 (chuỗi bảo lưu dời gói, lượt quên
check-out ở các đường còn lại, biên xóa hội viên, đếm tập thử)
+ tổ hợp mới (đổi gói khi có chuỗi xếp hàng, chuyển nhượng gói đã dời)."""
from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit23Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test23.db")
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội Viên"):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": f"09010023{self._phone:02d}"}
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def chain(self, member_id, plan_id, renewals=3):
        sub = services.create_subscription(
            self.conn,
            {"member_id": member_id, "plan_id": plan_id, "promotion_id": None},
        )
        subs = [sub]
        for _ in range(renewals):
            subs.append(services.renew_subscription(self.conn, subs[-1]["id"], {}))
        return subs

    def windows(self, member_id):
        return [
            (r["id"], r["start_date"], r["end_date"], r["status"])
            for r in self.conn.execute(
                "SELECT id, start_date, end_date, status FROM subscriptions"
                " WHERE member_id = ? ORDER BY id",
                (member_id,),
            )
        ]

    def dues(self, member_id):
        return [
            (r["subscription_id"], r["due_date"])
            for r in self.conn.execute(
                "SELECT subscription_id, due_date FROM invoices"
                " WHERE member_id = ? ORDER BY id",
                (member_id,),
            )
        ]

    def make_open_yesterday(self, member_id):
        checkin = services.check_in(self.conn, {"member_id": member_id})
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE checkins SET checkin_at = ? WHERE id = ?",
            (services._to_utc_text(yesterday + " 10:00:00"), checkin["id"]),
        )
        self.conn.commit()
        return checkin


class FreezeChainIdentityTest(Audit23Base):
    """Bảo lưu rồi mở ngay phải trả chuỗi xếp hàng + hạn thu về nguyên
    trạng, kể cả chuỗi 3 gói, bảo lưu lần hai, và chuỗi có gói đã hủy
    ở giữa (gói sau chỉ bị dời một phần, mở bảo lưu không được kéo nó
    sớm hơn ngày gốc lấp vào quãng gói đã hủy)."""

    def test_chain_three_freeze_resume_identity_including_due_dates(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=3)
        before_windows = self.windows(member["id"])
        before_dues = self.dues(member["id"])
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)
        self.assertEqual(self.dues(member["id"]), before_dues)
        # Bảo lưu lần hai sau khi đã dời: vẫn nguyên trạng sau khi mở.
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 5})
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)
        self.assertEqual(self.dues(member["id"]), before_dues)

    def test_cancelled_middle_long_freeze_resume_identity(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=3)
        services.cancel_subscription(self.conn, subs[2]["id"], {})
        before_windows = self.windows(member["id"])
        before_dues = self.dues(member["id"])
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 40})
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)
        self.assertEqual(self.dues(member["id"]), before_dues)

    def test_freeze_does_not_forgive_overdue_queued_invoice(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=1)
        overdue_due = (services.today() - timedelta(days=3)).isoformat()
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE subscription_id = ?",
            (overdue_due, subs[1]["id"]),
        )
        self.conn.commit()
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        invoice = [
            i for i in services.list_invoices(self.conn, member["id"])
            if i["subscription_id"] == subs[1]["id"]
        ][0]
        self.assertEqual(invoice["due_date"], overdue_due)
        self.assertTrue(invoice["overdue"])

    def test_bonus_days_queued_survives_shift(self):
        member = self.member()
        plan = self.plan()
        promo = services.create_promotion(
            self.conn,
            {"name": "Tặng 7 ngày", "start_date": "2020-01-01",
             "end_date": "2999-12-31", "benefit_type": "bonus_days",
             "bonus_days": 7, "applies_to": "all"},
        )
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        renewal = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": promo["id"]}
        )
        before = self.windows(member["id"])
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, renewal["id"])
        self.assertEqual(shifted["bonus_days_applied"], 7)
        services.resume_subscription(self.conn, sub["id"])
        self.assertEqual(self.windows(member["id"]), before)

    def test_session_limited_freeze_queued_sessions_untouched(self):
        member = self.member()
        plan = self.plan(sessions=10)
        subs = self.chain(member["id"], plan["id"], renewals=1)
        services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, 1)
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        queued = services.get_subscription(self.conn, subs[1]["id"])
        self.assertEqual(queued["sessions_used"], 0)
        self.assertEqual(queued["sessions_total"], 10)


class ChangeWithQueuedChainTest(Audit23Base):
    """Đổi gói khi còn chuỗi gia hạn xếp hàng: gói mới phải chạy từ hôm
    nay (không bị xếp sau cả chuỗi khiến hội viên không có gói nào chạy),
    chuỗi xếp hàng dời ra sau gói mới."""

    def test_change_plan_with_queued_renewal_starts_today(self):
        member = self.member()
        plan = self.plan(sessions=10)
        bigger = self.plan(price=600000, months=3, sessions=20)
        subs = self.chain(member["id"], plan["id"], renewals=1)
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        services.resume_subscription(self.conn, subs[0]["id"])
        new = services.change_subscription(
            self.conn, subs[0]["id"], {"plan_id": bigger["id"]}
        )
        self.assertEqual(new["start_date"], services.today().isoformat())
        queued = services.get_subscription(self.conn, subs[1]["id"])
        self.assertGreater(queued["start_date"], new["end_date"])
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "active")
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertEqual(checkin["subscription_id"], new["id"])


class StaleOpenOtherPathsTest(Audit23Base):
    """Lượt quên check-out hôm trước ở các đường còn lại: hủy gói phải
    đóng lượt cũ cuối ngày hôm qua (không phải giờ hiện tại), đổi gói và
    gia hạn cũng tự đóng lượt cũ như các đường vòng 22."""

    def _setup_stale(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        checkin = self.make_open_yesterday(member["id"])
        return member, plan, sub, checkin

    def test_cancel_with_stale_open_closes_at_yesterday_end(self):
        member, plan, sub, checkin = self._setup_stale()
        services.cancel_subscription(self.conn, sub["id"], {})
        done = services.get_checkin(self.conn, checkin["id"])
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.assertEqual(done["checkout_at"], yesterday + " 23:59:59")

    def test_change_with_stale_open_closes_it(self):
        member, plan, sub, checkin = self._setup_stale()
        bigger = self.plan(price=600000, months=3)
        services.change_subscription(self.conn, sub["id"], {"plan_id": bigger["id"]})
        done = services.get_checkin(self.conn, checkin["id"])
        self.assertIsNotNone(done["checkout_at"])
        self.assertEqual(services.dashboard(self.conn)["inside_now"], 0)

    def test_renew_with_stale_open_closes_it(self):
        member, plan, sub, checkin = self._setup_stale()
        services.renew_subscription(self.conn, sub["id"], {})
        done = services.get_checkin(self.conn, checkin["id"])
        self.assertIsNotNone(done["checkout_at"])
        self.assertEqual(services.dashboard(self.conn)["inside_now"], 0)


class DeleteBoundaryTest(Audit23Base):
    def test_delete_blocked_plan_ends_today(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            (services.today().isoformat(), sub["id"]),
        )
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])

    def test_delete_expired_yesterday_with_debt_blocked_by_debt(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((services.today() - timedelta(days=1)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])

    def test_delete_with_cancelled_queued_then_restore_keeps_it(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=1)
        services.cancel_subscription(self.conn, subs[1]["id"], {})
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            ((services.today() - timedelta(days=1)).isoformat(), subs[0]["id"]),
        )
        self.conn.commit()
        for invoice in services.list_invoices(self.conn, member["id"]):
            if invoice["debt_vnd"] and invoice["status"] != "cancelled":
                services.record_payment(
                    self.conn,
                    {"invoice_id": invoice["id"], "amount_vnd": invoice["debt_vnd"]},
                )
        self.assertTrue(services.delete_member(self.conn, member["id"])["ok"])
        services.restore_member(self.conn, member["id"])
        queued = services.get_subscription(self.conn, subs[1]["id"])
        self.assertEqual(queued["status"], "cancelled")
        self.assertEqual(queued["start_date"], subs[1]["start_date"])


class TrialCountConsistencyTest(Audit23Base):
    def test_dashboard_trial_count_matches_status_filter(self):
        for _ in range(3):
            member = self.member()
            services.start_trial(self.conn, member["id"], 5)
        expired = self.member()
        services.start_trial(self.conn, expired["id"], 5)
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((services.today() - timedelta(days=2)).isoformat(), expired["id"]),
        )
        self.conn.commit()
        dash_trials = services.dashboard(self.conn)["trials"]
        status_trials = [
            m for m in services.list_members(self.conn) if m["status"] == "trial"
        ]
        self.assertEqual(len(dash_trials), len(status_trials))
        bell_trials = [
            i for i in services.get_notifications(self.conn) if i["kind"] == "trial"
        ]
        self.assertEqual(len(bell_trials), len(status_trials))


class TransferShiftedQueuedTest(Audit23Base):
    def test_transfer_shifted_queued_keeps_window_and_due(self):
        member = self.member()
        target = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=1)
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, subs[1]["id"])
        moved = services.transfer_subscription(
            self.conn, subs[1]["id"], {"to_member_id": target["id"]}
        )
        # Vòng 36: người mua không gánh độ trễ bảo lưu của người bán, gói
        # xếp hàng quay về cửa sổ gốc và hạn thu dời ngược theo.
        from datetime import date

        expected_start = (
            date.fromisoformat(shifted["start_date"]) - timedelta(days=10)
        ).isoformat()
        expected_end = (
            date.fromisoformat(shifted["end_date"]) - timedelta(days=10)
        ).isoformat()
        self.assertEqual(moved["start_date"], expected_start)
        self.assertEqual(moved["end_date"], expected_end)
        invoice = services.list_invoices(self.conn, target["id"])[0]
        self.assertEqual(invoice["due_date"], expected_start)


if __name__ == "__main__":
    unittest.main()
