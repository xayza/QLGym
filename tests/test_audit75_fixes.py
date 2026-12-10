"""Vòng 75: báo cáo/dashboard/chuông sâu lần ba.

Lỗi tái hiện trước khi sửa:
- Doanh thu tháng/năm tổng quan tính cả khoản ghi ngày tương lai
  trong tháng/năm, lệch báo cáo mặc định (tới hôm nay).
- Gói sắp hết hạn mất khỏi tổng quan/chuông khi gói tập bị xóa cứng
  đời cũ (JOIN plans), dù snapshot tên gói còn nguyên.
- Số "đang trong phòng" đếm cả lượt mở của hội viên không còn tồn
  tại, danh sách trong phòng không có người đó: số đếm lệch danh sách.
- Doanh thu theo gói bỏ khoản thu/hoàn mà hóa đơn đã mất (dữ liệu
  cũ), theo gói + bán hàng lệch tổng; snapshot tên gói toàn khoảng
  trắng hiện dòng trống.
- Chuông báo mặt lạ nhưng danh sách chờ gắn chỉ thấy 50 sự kiện mới
  nhất: mặt lạ cũ bị lượt quét mới đẩy ra, không gắn/xóa được; mã
  toàn khoảng trắng đời cũ cũng bị đếm là mặt lạ.
- trial_until đời cũ sai định dạng làm sập dashboard; end_date sai
  định dạng làm sập danh sách hội viên/dashboard/chuông.
- At-risk hiện end_date của gói xếp hàng tương lai thay vì gói đang
  tập hôm nay.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit75Base(unittest.TestCase):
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

    def plan(self, months=1, price=300000):
        return services.create_plan(self.conn, {
            "name": f"{months} tháng {self._phone}",
            "price_vnd": price,
            "duration_months": months,
        })

    def subscribe(self, member, plan, **extra):
        payload = {"member_id": member["id"], "plan_id": plan["id"],
                   "promotion_id": None}
        payload.update(extra)
        return services.create_subscription(self.conn, payload)


class FutureRevenueTest(Audit75Base):
    def test_dashboard_month_year_exclude_future_dated(self):
        today = date.today()
        member = self.member()
        plan = self.plan()
        self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        future = today + timedelta(days=2)
        if future.month != today.month:
            future = today
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 300000, 'cash', ?)",
            (invoice["id"], future.isoformat() + " 03:00:00"),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        report = services.report_summary(self.conn)
        if future > today:
            self.assertEqual(dash["revenue_month_vnd"], report["revenue_vnd"])
            self.assertEqual(dash["revenue_month_vnd"], 0)
        # Khoản tương lai ở tháng sau cùng năm cũng không vào doanh thu năm.
        next_month = (today.replace(day=28) + timedelta(days=4)).replace(day=1)
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 100000, 'cash', ?)",
            (invoice["id"], next_month.isoformat() + " 03:00:00"),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        expected_year = 300000 if future == today else 0
        if next_month.year == today.year:
            self.assertEqual(dash["revenue_year_vnd"], expected_year)


class ExpiringOrphanPlanTest(Audit75Base):
    def test_expiring_survives_hard_deleted_plan(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute("DELETE FROM plans WHERE id = ?", (plan["id"],))
        self.conn.commit()
        dash = services.dashboard(self.conn)
        entries = [x for x in dash["expiring_soon"]
                   if x["member_id"] == member["id"]]
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["plan_name"], sub["plan_name_snapshot"])
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "expiring" and x["member_id"] == member["id"]]
        self.assertEqual(len(bell), 1)


class InsideNowOrphanTest(Audit75Base):
    def test_inside_count_matches_list(self):
        member = self.member()
        plan = self.plan(months=6)
        sub = self.subscribe(member, plan)
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result) VALUES (99999, NULL, datetime('now'), 'accepted')"
        )
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result) VALUES (?, ?, datetime('now'), 'accepted')",
            (member["id"], sub["id"]),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], len(dash["inside_list"]))
        self.assertEqual(dash["inside_now"], 1)
        self.assertEqual(services.report_summary(self.conn)["inside_now"], 1)


class ByPlanOrphanMoneyTest(Audit75Base):
    def test_orphan_payment_refund_reconcile(self):
        member = self.member()
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (99998, 100000, 'cash')"
        )
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd)"
            " VALUES (99997, ?, 30000)",
            (member["id"],),
        )
        self.conn.commit()
        report = services.report_summary(self.conn)
        self.assertEqual(report["revenue_vnd"], 70000)
        self.assertEqual(
            sum(x["revenue_vnd"] for x in report["by_plan"])
            + report["pos_revenue_vnd"],
            report["revenue_vnd"],
        )

    def test_whitespace_snapshot_falls_back(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot = '   ' WHERE id = ?",
            (sub["id"],),
        )
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 300000, 'cash')",
            (invoice["id"],),
        )
        self.conn.commit()
        rows = services.report_summary(self.conn)["by_plan"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["plan_name"], plan["name"])


class UnknownFaceBellListTest(Audit75Base):
    def test_unknown_not_pushed_out_of_face_event_list(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result, reason)"
            " VALUES ('FACEOLD', 'rejected', 'Không nhận diện được hội viên')"
        )
        for _ in range(60):
            self.conn.execute(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result) VALUES (?, ?, 'accepted')",
                (member["id"], member["code"]),
            )
        self.conn.commit()
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "face"]
        self.assertEqual(len(bell), 1)
        codes = [e["external_member_id"]
                 for e in services.list_face_events(self.conn)
                 if e["result"] == "rejected" and not e["member_id"]]
        self.assertIn("FACEOLD", codes)

    def test_whitespace_code_not_unknown_face(self):
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result, reason)"
            " VALUES ('   ', 'rejected', 'x')"
        )
        self.conn.commit()
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "face"]
        self.assertEqual(bell, [])


class LegacyGarbageDateTest(Audit75Base):
    def test_trial_until_garbage_does_not_crash_dashboard(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET trial_until = '9999-99-99' WHERE id = ?",
            (member["id"],),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["trials"], [])

    def test_end_date_garbage_does_not_crash_dashboard(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        bad = date.today().isoformat()[:8] + "99"
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ? WHERE id = ?",
            (bad, sub["id"]),
        )
        self.conn.commit()
        members = services.list_members(self.conn)
        self.assertEqual(len(members), 1)
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["total_members"], 1)
        services.get_notifications(self.conn)


class AtRiskEndDateTest(Audit75Base):
    def test_at_risk_end_date_is_current_sub(self):
        today = date.today()
        member = self.member()
        plan = self.plan(months=6)
        sub = self.subscribe(member, plan)
        current_end = today + timedelta(days=10)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?",
            ((today - timedelta(days=60)).isoformat(),
             current_end.isoformat(), sub["id"]),
        )
        self.conn.commit()
        self.subscribe(member, plan)  # gói xếp hàng tương lai
        rows = [x for x in services.report_summary(self.conn)["at_risk"]
                if x["id"] == member["id"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["end_date"], current_end.isoformat())


if __name__ == "__main__":
    unittest.main()
