"""Vòng rà soát 210 — báo cáo/dashboard/chuông sâu.

Lỗi tái hiện trước khi sửa (probe210.py/probe210.js):
- A Hai lượt mở đời cũ của cùng một hội viên đếm inside_now=2 và hiện
  hai dòng trong phòng ở cả báo cáo lẫn dashboard.
- B Gói phụ đang bảo lưu che trạng thái active của gói khác tập được:
  list/member_status báo frozen, dashboard active=0/frozen=1.
- C Lịch sử bảo lưu member_id rác/0 mất ngày nghỉ có phép khỏi
  at-risk/streak dù gói vẫn bị coi đang bảo lưu theo subscription_id;
  member_id hợp lệ của người bán sau chuyển nhượng giữ nguyên.
- E Phiếu thu/đơn bán 0đ đời cũ tạo dòng by_method đếm 1 giao dịch.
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


def iso(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def utc(offset: int, hm: str = "10:00:00") -> str:
    return services._to_utc_text(f"{iso(offset)} {hm}")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit210.db")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.n = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.n += 1
        return services.create_member(self.conn, {
            "full_name": f"HV210 {self.n}",
            "phone": f"0908{self.n:06d}"})

    def plan(self, sessions=None):
        self.n += 1
        payload = {"name": f"Goi210 {self.n}", "price_vnd": 300000,
                   "duration_months": self.n}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def sub(self, member, plan, start=-60, end=30, **kw):
        created = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        sets = ["start_date=?", "end_date=?"]
        vals = [iso(start), iso(end)]
        for key, value in kw.items():
            sets.append(f"{key}=?")
            vals.append(value)
        vals.append(created["id"])
        self.conn.execute(
            f"UPDATE subscriptions SET {','.join(sets)} WHERE id=?", vals)
        self.conn.commit()
        return created

    def checkin(self, member, sub, when, out=None):
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, ?, 'accepted')",
            (member["id"], sub["id"], when, out))
        self.conn.commit()

    def freeze_history(self, sub, member_id, start, end):
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], member_id, iso(start), iso(end)))
        self.conn.commit()


class TestInsideDuplicate(_Base):
    def test_two_open_same_member_count_one_person(self):
        member = self.member()
        sub = self.sub(member, self.plan())
        # Hai lượt neo giờ cố định cùng ngày hôm qua.
        self.checkin(member, sub, utc(-1, "09:00:00"))
        self.checkin(member, sub, utc(-1, "10:00:00"))
        other = self.member()
        other_sub = self.sub(other, self.plan())
        self.checkin(other, other_sub, utc(-1, "09:30:00"))
        report = services.report_summary(self.conn, iso(-7), iso(0))
        dashboard = services.dashboard(self.conn)
        self.assertEqual(report["inside_now"], 2)
        self.assertEqual(dashboard["inside_now"], 2)
        self.assertEqual(len(dashboard["inside_list"]), 2)
        self.assertEqual(
            [row["member_id"] for row in dashboard["inside_list"]],
            [member["id"], other["id"]])
        # Lượt vào vẫn đếm đủ 3 lượt/giờ cao điểm không gộp người.
        self.assertEqual(report["checkins"], 3)


class TestFrozenStatus(_Base):
    def test_frozen_auxiliary_does_not_hide_usable_plan(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 30,
                 frozen_from=iso(-1), frozen_until=iso(5))
        usable = self.sub(member, self.plan(), -60, 40)
        listed = services.list_members(self.conn)[0]
        self.assertEqual(listed["status"], "active")
        self.assertEqual(listed["active_subscription"]["id"], usable["id"])
        row = self.conn.execute(
            "SELECT * FROM members WHERE id = ?",
            (member["id"],)).fetchone()
        self.assertEqual(services.member_status(self.conn, row), "active")
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["active_members"], 1)
        self.assertEqual(dashboard["frozen_members"], 0)

    def test_frozen_only_still_frozen_guard(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 30,
                 frozen_from=iso(-1), frozen_until=iso(5))
        self.assertEqual(services.list_members(self.conn)[0]["status"],
                         "frozen")
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["active_members"], 0)
        self.assertEqual(dashboard["frozen_members"], 1)


class TestFreezeHistoryOwner(_Base):
    def test_garbage_member_id_at_risk_excused(self):
        for raw in (0, "x"):
            with self.subTest(raw=raw):
                member = self.member()
                sub = self.sub(member, self.plan())
                self.checkin(member, sub, utc(-20), utc(-20, "11:00:00"))
                self.freeze_history(sub, raw, -19, -10)
                report = services.report_summary(
                    self.conn, iso(-30), iso(0))
                self.assertNotIn(
                    member["id"], [row["id"] for row in report["at_risk"]])

    def test_seller_member_id_kept_guard(self):
        # Cửa sổ quá khứ thuộc người bán (member_id hợp lệ khác chủ gói
        # hiện tại) không được chuyển cho người mua.
        buyer = self.member()
        seller = self.member()
        sub = self.sub(buyer, self.plan())
        self.checkin(buyer, sub, utc(-20), utc(-20, "11:00:00"))
        self.freeze_history(sub, seller["id"], -19, -10)
        report = services.report_summary(self.conn, iso(-30), iso(0))
        self.assertIn(buyer["id"], [row["id"] for row in report["at_risk"]])

    def test_garbage_member_id_streak_excused(self):
        member = self.member()
        sub = self.sub(member, self.plan())
        self.checkin(member, sub, utc(-12), utc(-12, "11:00:00"))
        self.checkin(member, sub, utc(-1), utc(-1, "11:00:00"))
        self.freeze_history(sub, 0, -11, -2)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(
            detail["attendance"]["current_streak_days"], 2)


class TestByMethodZero(_Base):
    def test_zero_payment_and_sale_no_method_row(self):
        member = self.member()
        sub = self.sub(member, self.plan())
        invoice_id = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()["id"]
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 0, 'momo', ?)", (invoice_id, utc(-1)))
        product = services.create_product(self.conn, {
            "name": "Nuoc210", "price_vnd": 10000, "stock": 5})
        self.conn.execute(
            "INSERT INTO sales(product_id, quantity, total_vnd, method,"
            " created_at) VALUES (?, 1, 0, 'cash', ?)",
            (product["id"], utc(-1)))
        self.conn.commit()
        report = services.report_summary(self.conn, iso(-7), iso(0))
        self.assertEqual(report["by_method"], [])
        self.assertEqual(report["revenue_vnd"], 0)

    def test_real_payment_still_counts_guard(self):
        member = self.member()
        sub = self.sub(member, self.plan())
        invoice_id = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()["id"]
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'momo', ?)", (invoice_id, utc(-1)))
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 0, 'momo', ?)", (invoice_id, utc(-1)))
        self.conn.commit()
        report = services.report_summary(self.conn, iso(-7), iso(0))
        self.assertEqual(report["by_method"], [{
            "method": "momo", "total_count": 1, "total_vnd": 100000}])


if __name__ == "__main__":
    unittest.main()
