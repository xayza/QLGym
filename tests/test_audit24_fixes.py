"""Vòng 24: tác dụng phụ T1–T4 vòng 23 (đổi gói chuỗi xếp hàng,
queue_shift_days dữ liệu cũ, hạn thu hóa đơn, close_stale đóng cửa)
+ tổ hợp mới."""
from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit24Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test24.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self._phone += 1
        return services.create_member(
            self.conn,
            {"full_name": "Hội Viên", "phone": f"09010024{self._phone:02d}"},
        )

    def plan(self, price=300000, months=1):
        return services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": months}
        )

    def chain(self, member_id, plan_id, renewals=1):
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


class LegacyQueueShiftTest(Audit24Base):
    """DB cũ (vòng 22) gói xếp hàng đã bị bảo lưu dời nhưng
    queue_shift_days = 0 (cột mới thêm vòng 23): mở bảo lưu không được
    dời ngược quá tay kéo gói sớm hơn ngày gốc."""

    def test_legacy_partial_shift_resume_identity_after_reopen(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=3)
        services.cancel_subscription(self.conn, subs[2]["id"], {})
        before_windows = self.windows(member["id"])
        before_dues = self.dues(member["id"])
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 40})
        # Giả lập dữ liệu vòng 22: đã dời nhưng chưa có queue_shift_days.
        self.conn.execute("UPDATE subscriptions SET queue_shift_days = 0")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)
        self.assertEqual(self.dues(member["id"]), before_dues)

    def test_legacy_db_without_column_migrates_and_resume_identity(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=3)
        services.cancel_subscription(self.conn, subs[2]["id"], {})
        before_windows = self.windows(member["id"])
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 40})
        self.conn.execute("ALTER TABLE subscriptions DROP COLUMN queue_shift_days")
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)


class DueDateGraceShiftTest(Audit24Base):
    """Hạn thu hóa đơn gói xếp hàng sau ngày bắt đầu (ân hạn thêm):
    bảo lưu dời hạn thu theo cùng số ngày, mở bảo lưu trả về nguyên
    trạng; đổi gói dời chuỗi cũng giữ nguyên khoảng ân hạn."""

    def _queued_with_grace_due(self):
        member = self.member()
        plan = self.plan()
        subs = self.chain(member["id"], plan["id"], renewals=1)
        due = (
            services.parse_date(subs[1]["start_date"]) + timedelta(days=12)
        ).isoformat()
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE subscription_id = ?",
            (due, subs[1]["id"]),
        )
        self.conn.commit()
        return member, plan, subs, due

    def test_freeze_resume_preserves_due_grace(self):
        member, plan, subs, due = self._queued_with_grace_due()
        services.freeze_subscription(self.conn, subs[0]["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, subs[1]["id"])
        shifted_due = dict(self.dues(member["id"]))[subs[1]["id"]]
        self.assertEqual(
            (services.parse_date(shifted_due) - services.parse_date(shifted["start_date"])).days,
            12,
        )
        services.resume_subscription(self.conn, subs[0]["id"])
        self.assertEqual(dict(self.dues(member["id"]))[subs[1]["id"]], due)

    def test_change_plan_preserves_queued_due_grace(self):
        member, plan, subs, due = self._queued_with_grace_due()
        bigger = self.plan(price=600000, months=3)
        services.change_subscription(self.conn, subs[0]["id"], {"plan_id": bigger["id"]})
        shifted = services.get_subscription(self.conn, subs[1]["id"])
        shifted_due = dict(self.dues(member["id"]))[subs[1]["id"]]
        self.assertEqual(
            (services.parse_date(shifted_due) - services.parse_date(shifted["start_date"])).days,
            12,
        )


class CloseAllStaleTest(Audit24Base):
    """Đóng cửa cuối ngày: lượt quên check-out hôm trước đóng cuối ngày
    hôm qua như các đường khác, không ghi giờ ra là lúc đóng cửa hôm nay."""

    def test_close_all_closes_stale_at_yesterday_end(self):
        member = self.member()
        plan = self.plan()
        self.chain(member["id"], plan["id"], renewals=0)
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE checkins SET checkin_at = ? WHERE id = ?",
            (services._to_utc_text(yesterday + " 10:00:00"), checkin["id"]),
        )
        self.conn.commit()
        result = services.close_all_open_checkins(self.conn)
        self.assertEqual(result["closed"], 1)
        done = services.get_checkin(self.conn, checkin["id"])
        self.assertEqual(done["checkout_at"], yesterday + " 23:59:59")
        self.assertEqual(services.dashboard(self.conn)["inside_now"], 0)


class ChangeChainCombinationsTest(Audit24Base):
    """Tổ hợp đúng sẵn, khóa lại: đổi gói hai lần với chuỗi xếp hàng,
    đổi rồi bảo lưu/mở gói mới, đổi khi gói cũ đang bảo lưu."""

    def test_change_twice_with_queue_stays_active(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(price=600000, months=3)
        biggest = self.plan(price=900000, months=6)
        subs = self.chain(member["id"], plan["id"], renewals=1)
        new1 = services.change_subscription(
            self.conn, subs[0]["id"], {"plan_id": bigger["id"]}
        )
        new2 = services.change_subscription(
            self.conn, new1["id"], {"plan_id": biggest["id"]}
        )
        self.assertEqual(new2["start_date"], services.today().isoformat())
        queued = services.get_subscription(self.conn, subs[1]["id"])
        self.assertGreater(queued["start_date"], new2["end_date"])
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertEqual(checkin["subscription_id"], new2["id"])

    def test_change_then_freeze_resume_identity(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(price=600000, months=3)
        subs = self.chain(member["id"], plan["id"], renewals=1)
        new = services.change_subscription(
            self.conn, subs[0]["id"], {"plan_id": bigger["id"]}
        )
        before_windows = self.windows(member["id"])
        before_dues = self.dues(member["id"])
        services.freeze_subscription(self.conn, new["id"], {"days": 10})
        services.resume_subscription(self.conn, new["id"])
        self.assertEqual(self.windows(member["id"]), before_windows)
        self.assertEqual(self.dues(member["id"]), before_dues)

    def test_manual_checkin_after_stale_open(self):
        member = self.member()
        plan = self.plan()
        self.chain(member["id"], plan["id"], renewals=0)
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE checkins SET checkin_at = ? WHERE id = ?",
            (services._to_utc_text(yesterday + " 10:00:00"), checkin["id"]),
        )
        self.conn.commit()
        again = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertNotEqual(again["id"], checkin["id"])
        done = services.get_checkin(self.conn, checkin["id"])
        self.assertEqual(done["checkout_at"], yesterday + " 23:59:59")


if __name__ == "__main__":
    unittest.main()
