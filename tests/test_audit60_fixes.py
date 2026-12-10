"""Vòng 60: báo cáo/tổng quan/chuông sâu lần hai.

Lỗi tái hiện trước khi sửa:
- At-risk liệt kê hội viên đã hết buổi (trạng thái hết hạn, không tập
  được nữa) và cả khi gói còn lại chỉ là gói xếp hàng tương lai, dù
  danh sách ghi "hội viên đang tập nghỉ quá 14 ngày".
- Tổng quan/chuông sắp hết hạn nhân đôi cùng một hội viên khi hai gói
  cách quãng (không nối tiếp) cùng hết hạn trong 30 ngày: một người
  chiếm hai dòng, số đếm thẻ tổng quan và chuông phình.
- Doanh thu theo gói bỏ hóa đơn cũ không có subscription_id (DB đời
  cũ migration thêm cột để NULL) nên theo gói + bán hàng lệch tổng
  doanh thu; hai gói khác nhau cùng tên snapshot hiện hai dòng trùng
  tên không phân biệt được.
- Gói phổ biến đếm cả đăng ký đã hủy/đã đổi gói, huy hiệu hiện số
  lượt đăng ký thành số hội viên.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit60Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        self._phone = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self._phone += 1
        return services.create_member(self.conn, {
            "full_name": f"Hội viên {self._phone}",
            "phone": f"090500{self._phone:04d}",
        })

    def plan(self, months=1, sessions=None, price=300000, name=None):
        payload = {
            "name": name or f"{months} tháng {self._phone}",
            "price_vnd": price,
            "duration_months": months,
        }
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan, **extra):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)

    def pay_invoice(self, member, amount):
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": amount, "method": "cash",
        })
        return invoice


class AtRiskTrainableTest(Audit60Base):
    def test_exhausted_sessions_not_at_risk(self):
        today = date.today()
        member = self.member()
        plan = self.plan(months=6, sessions=2)
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, sessions_used = 2 WHERE id = ?",
            ((today - timedelta(days=60)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        self.assertEqual(services.list_members(self.conn)[0]["status"], "expired")
        ids = [r["id"] for r in services.report_summary(self.conn)["at_risk"]]
        self.assertNotIn(member["id"], ids)

    def test_exhausted_plus_queued_future_not_at_risk(self):
        today = date.today()
        member = self.member()
        plan = self.plan(months=6, sessions=2)
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, sessions_used = 2 WHERE id = ?",
            ((today - timedelta(days=60)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        self.subscribe(member, plan,
                       start_date=(today + timedelta(days=10)).isoformat())
        ids = [r["id"] for r in services.report_summary(self.conn)["at_risk"]]
        self.assertNotIn(member["id"], ids)

    def test_trainable_absent_still_at_risk(self):
        today = date.today()
        member = self.member()
        plan = self.plan(months=6, sessions=20)
        sub = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, sessions_used = 2 WHERE id = ?",
            ((today - timedelta(days=60)).isoformat(), sub["id"]),
        )
        self.conn.commit()
        ids = [r["id"] for r in services.report_summary(self.conn)["at_risk"]]
        self.assertIn(member["id"], ids)


class ExpiringDedupeTest(Audit60Base):
    def test_gap_chain_one_expiring_entry_per_member(self):
        today = date.today()
        member = self.member()
        plan = self.plan(months=1)
        first = self.subscribe(member, plan)
        second = self.subscribe(member, plan)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            ((today - timedelta(days=20)).isoformat(),
             (today + timedelta(days=5)).isoformat(), first["id"]),
        )
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            ((today + timedelta(days=10)).isoformat(),
             (today + timedelta(days=15)).isoformat(), second["id"]),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        entries = [x for x in dash["expiring_soon"]
                   if x["member_id"] == member["id"]]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["id"], first["id"])
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "expiring" and x["member_id"] == member["id"]]
        self.assertEqual(len(bell), 1)


class ByPlanReconcileTest(Audit60Base):
    def test_orphan_invoice_counts_in_by_plan(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO invoices(member_id, subscription_id, total_vnd,"
            " paid_vnd, status, code) VALUES (?, NULL, 300000, 300000,"
            " 'paid', 'HD999999')",
            (member["id"],),
        )
        invoice_id = self.conn.execute("SELECT id FROM invoices").fetchone()[0]
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 300000, 'cash')",
            (invoice_id,),
        )
        self.conn.commit()
        report = services.report_summary(self.conn)
        self.assertEqual(report["revenue_vnd"], 300000)
        self.assertEqual(
            sum(x["revenue_vnd"] for x in report["by_plan"])
            + report["pos_revenue_vnd"],
            report["revenue_vnd"],
        )

    def test_same_snapshot_name_merges_one_row(self):
        member1 = self.member()
        plan1 = self.plan(months=1, price=300000, name="1 tháng")
        self.subscribe(member1, plan1)
        self.pay_invoice(member1, 300000)
        member2 = self.member()
        plan2 = self.plan(months=1, sessions=10, price=400000, name="1 tháng")
        self.subscribe(member2, plan2)
        self.pay_invoice(member2, 400000)
        rows = [x for x in services.report_summary(self.conn)["by_plan"]
                if x["plan_name"] == "1 tháng"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["revenue_vnd"], 700000)
        self.assertEqual(rows[0]["invoices"], 2)


class PopularPlansTest(Audit60Base):
    def test_cancelled_and_changed_not_counted(self):
        member = self.member()
        plan = self.plan(months=1)
        sub = self.subscribe(member, plan)
        services.cancel_subscription(self.conn, sub["id"], {})
        popular = {p["id"]: p["total"]
                   for p in services.dashboard(self.conn)["popular_plans"]}
        self.assertEqual(popular.get(plan["id"], 0), 0)

        member2 = self.member()
        plan2 = self.plan(months=3, price=800000)
        sub2 = self.subscribe(member2, plan)
        services.change_subscription(self.conn, sub2["id"],
                                     {"plan_id": plan2["id"]})
        popular = {p["id"]: p["total"]
                   for p in services.dashboard(self.conn)["popular_plans"]}
        self.assertEqual(popular.get(plan["id"], 0), 0)
        self.assertEqual(popular.get(plan2["id"], 0), 1)


if __name__ == "__main__":
    unittest.main()
