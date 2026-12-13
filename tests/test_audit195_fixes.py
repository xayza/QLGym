"""Vòng rà soát 195 — báo cáo/dashboard/chuông sâu lần mười hai.

Lỗi tái hiện trước khi sửa:
- R1 Dòng "Không rõ gói" tách hai khi snapshot tên gói chỉ khác
  hoa/thường với nhãn mồ côi ("KHÔNG RÕ GÓI" + tiền mồ côi).
- R2 Phương thức rác đời cũ chỉ khác hoa/thường (Momo/MOMO, rỗng/
  "Không rõ") tách nhiều dòng by_method.
- B1 Gói đang bảo lưu vẫn lên sắp hết hạn/chuông; gói chồng dài hơn
  phủ qua hạn không che nhắc; gói xếp hàng bảo lưu đúng ngày bắt
  đầu lại che mất nhắc.
- A1 Bảo lưu của gói phụ/đã hủy lúc gói khác vẫn tập được trừ ngày
  vắng at-risk và giữ streak oan.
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


def day(offset: int):
    return TODAY + timedelta(days=offset)


def iso(offset: int) -> str:
    return day(offset).isoformat()


def utc(offset: int, hm: str = "10:00:00") -> str:
    return services._to_utc_text(f"{iso(offset)} {hm}")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit195.db")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.n = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="HV"):
        self.n += 1
        return services.create_member(self.conn, {
            "full_name": f"{name} {self.n}",
            "phone": f"0907{self.n:06d}"})

    def plan(self, name=None, price=300000, sessions=None):
        self.n += 1
        payload = {"name": name or f"Goi {self.n}", "price_vnd": price,
                   "duration_months": self.n}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def sub(self, member, plan, start=0, end=30, **kw):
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

    def raw(self, sql, vals=()):
        cur = self.conn.execute(sql, vals)
        self.conn.commit()
        return cur

    def checkin(self, member, offset, hm="10:00:00", out="11:00:00"):
        row = services.check_in(self.conn, {
            "member_id": member["id"],
            "checkin_at": f"{iso(offset)} {hm}"})
        cid = row["checkin"]["id"] if isinstance(
            row.get("checkin"), dict) else row["id"]
        if out:
            self.raw("UPDATE checkins SET checkout_at=? WHERE id=?",
                     (utc(offset, out), cid))
        return cid

    def report(self, start=-40, end=0):
        return services.report_summary(self.conn, iso(start), iso(end))

    def expiring_ids(self):
        return {row["member_id"]
                for row in services.dashboard(self.conn)["expiring_soon"]}


class ByPlanMethod195Test(_Base):
    def test_unknown_plan_case_variant_one_row(self):
        member = self.member()
        plan = self.plan("KHÔNG RÕ GÓI")
        self.sub(member, plan, -1, 30)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"})
        self.raw(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (99999, 200000, 'cash', ?)", (utc(-1),))
        rows = self.report()["by_plan"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["revenue_vnd"], 500000)

    def test_by_plan_plus_pos_equals_total_with_orphan_refund(self):
        member = self.member()
        plan = self.plan("Goi A")
        self.sub(member, plan, -1, 30)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000,
            "method": "cash"})
        self.raw(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd,"
            " reason, created_at) VALUES (99998, ?, 50000, 'x', ?)",
            (member["id"], utc(-1)))
        product = services.create_product(self.conn, {
            "name": "Nuoc", "price_vnd": 20000, "stock": 5})
        self.raw(
            "INSERT INTO sales(product_id, member_id, quantity,"
            " product_name_snapshot, total_vnd, method, created_at)"
            " VALUES (?,?,1,'Nuoc',20000,'cash',?)",
            (product["id"], member["id"], utc(-1)))
        rep = self.report()
        self.assertEqual(
            sum(r["revenue_vnd"] for r in rep["by_plan"])
            + rep["pos_revenue_vnd"], rep["revenue_vnd"])

    def test_by_method_junk_case_variants_merge(self):
        member = self.member()
        product = services.create_product(self.conn, {
            "name": "Keo", "price_vnd": 10000, "stock": 9})
        for method, amount in [("Momo", 10000), ("MOMO", 20000),
                               (" momo ", 30000), ("", 40000),
                               ("Không rõ", 50000), ("KHÔNG RÕ", 60000)]:
            self.raw(
                "INSERT INTO sales(product_id, member_id, quantity,"
                " product_name_snapshot, total_vnd, method, created_at)"
                " VALUES (?,?,1,'Keo',?,?,?)",
                (product["id"], member["id"], amount, method, utc(-1)))
        rep = self.report(-2, 0)
        rows = sorted((r["total_count"], r["total_vnd"])
                      for r in rep["by_method"])
        self.assertEqual(rows, [(3, 60000), (3, 150000)])
        self.assertEqual(
            sum(r["total_vnd"] for r in rep["by_method"]),
            rep["revenue_vnd"] + rep["refunds_vnd"])


class Expiring195Test(_Base):
    def test_frozen_not_expiring(self):
        member = self.member("Frozen")
        plan = self.plan()
        sub = self.sub(member, plan, -20, 5)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(-1), iso(10), sub["id"]))
        self.assertNotIn(member["id"], self.expiring_ids())
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "expiring"]
        self.assertNotIn(member["id"], [x["member_id"] for x in bell])

    def test_frozen_history_only_not_expiring(self):
        member = self.member("FrozenHist")
        plan = self.plan()
        sub = self.sub(member, plan, -20, 5)
        self.raw(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?,?,?,?)",
            (sub["id"], member["id"], iso(-1), iso(10)))
        self.assertNotIn(member["id"], self.expiring_ids())

    def test_overlapping_longer_plan_suppresses(self):
        member = self.member("Overlap")
        self.sub(member, self.plan(), -20, 5)
        self.sub(member, self.plan(), -10, 90)
        self.assertNotIn(member["id"], self.expiring_ids())

    def test_queued_frozen_at_start_does_not_suppress(self):
        member = self.member("QF")
        self.sub(member, self.plan(), -20, 5)
        queued = self.sub(member, self.plan(), 6, 90)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(6), iso(20), queued["id"]))
        self.assertIn(member["id"], self.expiring_ids())

    def test_longer_exhausted_or_frozen_through_does_not_suppress(self):
        plan = self.plan(sessions=10)
        exhausted = self.member("Exh")
        self.sub(exhausted, plan, -20, 5)
        other = self.sub(exhausted, self.plan(sessions=10), -10, 90)
        self.raw("UPDATE subscriptions SET sessions_used=10 WHERE id=?",
                 (other["id"],))
        frozen = self.member("Frz")
        self.sub(frozen, plan, -20, 5)
        other2 = self.sub(frozen, self.plan(), -10, 90)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(-1), iso(20), other2["id"]))
        ids = self.expiring_ids()
        self.assertIn(exhausted["id"], ids)
        self.assertIn(frozen["id"], ids)

    def test_longer_frozen_short_suppresses(self):
        member = self.member("Short")
        self.sub(member, self.plan(), -20, 5)
        other = self.sub(member, self.plan(), -10, 90)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(-1), iso(3), other["id"]))
        self.assertNotIn(member["id"], self.expiring_ids())

    def test_tiers_exact(self):
        plan = self.plan()
        ids = {}
        for days in (0, 1, 3, 7, 14, 30, 31):
            member = self.member(f"T{days}")
            self.sub(member, plan, -40, days)
            ids[days] = member["id"]
        tiers = {row["member_id"]: row["reminder_tier"]
                 for row in services.dashboard(self.conn)["expiring_soon"]}
        self.assertEqual(tiers[ids[0]], "Hết hạn hôm nay")
        self.assertEqual(tiers[ids[1]], "Còn 1 ngày")
        self.assertEqual(tiers[ids[3]], "Nhắc gấp")
        self.assertEqual(tiers[ids[7]], "Nhắc trong tuần")
        self.assertEqual(tiers[ids[14]], "Nhắc trước 2 tuần")
        self.assertEqual(tiers[ids[30]], "Nhắc trước 1 tháng")
        self.assertNotIn(ids[31], tiers)


class AtRiskStreak195Test(_Base):
    def test_other_sub_freeze_not_excused_at_risk(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 60)
        other = self.sub(member, self.plan(), -60, 60)
        self.checkin(member, -20)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(-19), iso(-10), other["id"]))
        ids = {r["id"] for r in self.report(-30, 0)["at_risk"]}
        self.assertIn(member["id"], ids)

    def test_cancelled_sub_freeze_not_excused_at_risk(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 60)
        cancelled = self.sub(member, self.plan(), -60, -30,
                             status="cancelled")
        self.checkin(member, -20)
        self.raw(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?,?,?,?)",
            (cancelled["id"], member["id"], iso(-19), iso(-10)))
        ids = {r["id"] for r in self.report(-30, 0)["at_risk"]}
        self.assertIn(member["id"], ids)

    def test_own_freeze_still_excused_at_risk(self):
        member = self.member()
        sub = self.sub(member, self.plan(), -60, 60)
        self.checkin(member, -20)
        fmt = lambda o: day(o).strftime("%d %b %Y")
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (fmt(-19), fmt(-10), sub["id"]))
        ids = {r["id"] for r in self.report(-30, 0)["at_risk"]}
        self.assertNotIn(member["id"], ids)

    def test_other_sub_freeze_breaks_streak(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 60)
        other = self.sub(member, self.plan(), -60, 60)
        self.checkin(member, -4)
        self.checkin(member, -3)
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (iso(-2), iso(-1), other["id"]))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(
            detail["attendance"]["current_streak_days"], 0)

    def test_own_freeze_keeps_streak(self):
        member = self.member()
        sub = self.sub(member, self.plan(), -60, 60)
        self.checkin(member, -4)
        self.checkin(member, -3)
        fmt = lambda o: day(o).strftime("%d %b %Y")
        self.raw(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (fmt(-2), fmt(-1), sub["id"]))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(
            detail["attendance"]["current_streak_days"], 2)

    def test_cross_midnight_counts_one_day(self):
        member = self.member()
        self.sub(member, self.plan(), -60, 60)
        self.checkin(member, -2)
        cid = self.checkin(member, -1, hm="23:58:00", out=None)
        self.raw("UPDATE checkins SET checkout_at=? WHERE id=?",
                 (utc(0, "00:01:00"), cid))
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(
            detail["attendance"]["current_streak_days"], 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
