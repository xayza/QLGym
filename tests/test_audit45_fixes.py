"""Vòng 45: báo cáo/tổng quan/chuông sâu.

Lỗi tái hiện trước khi sửa:
- Sửa thời hạn gói (1 tháng -> 12 tháng) viết lại tên gói của đăng ký cũ
  ở doanh thu theo gói, tổng quan sắp hết hạn, chuông và hồ sơ, dù ngày
  hết hạn của gói cũ không đổi (chưa có snapshot tên gói như khuyến mại/
  sản phẩm ở vòng 37/39).
- Cùng một mặt lạ quét nhiều lần cách nhau theo giờ bị chuông đếm thành
  nhiều "mặt mới" thay vì một mã mặt chưa gắn.
- Hội viên bị tạm khóa (không tập/gia hạn được, at-risk đã loại) vẫn lên
  tổng quan/chuông sắp hết hạn và sắp hết buổi, bấm Gia hạn là bị chặn.
- Tổng quan "Đang trong phòng" đếm từ server nhưng danh sách người trong
  phòng lấy từ state.checkins đã lọc theo ô tìm kiếm + giới hạn 300 dòng
  nên số và danh sách lệch nhau; dashboard phải kèm danh sách của chính nó.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit45Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self._phone = 0
        self._months = 0

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)

    def member(self, locked=False):
        self._phone += 1
        member = services.create_member(self.conn, {
            "full_name": f"Hội viên {self._phone}",
            "phone": f"090200{self._phone:04d}",
        })
        if locked:
            self.conn.execute("UPDATE members SET is_locked = 1 WHERE id = ?", (member["id"],))
            self.conn.commit()
        return member

    def plan(self, months=None, sessions=None, price=300000):
        if months is None:
            self._months += 1
            months = self._months
        payload = {"name": f"{months} tháng", "price_vnd": price, "duration_months": months}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan):
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"], "promotion_id": None,
        })


class PlanNameSnapshotTest(Audit45Base):
    def test_plan_edit_does_not_rewrite_old_subscription_name(self):
        member = self.member()
        plan = self.plan(months=1)
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 300000, "method": "cash",
        })
        # Đưa gói cũ vào diện sắp hết hạn để tổng quan/chuông cùng hiện tên gói.
        end = (date.today() + timedelta(days=5)).isoformat()
        self.conn.execute("UPDATE subscriptions SET end_date = ? WHERE id = ?", (end, sub["id"]))
        self.conn.commit()

        services.update_plan(self.conn, plan["id"], {
            "name": "12 tháng", "price_vnd": 2700000, "duration_months": 12,
        })

        report = services.report_summary(self.conn)
        by_plan = {row["plan_name"]: row["revenue_vnd"] for row in report["by_plan"]}
        self.assertEqual(by_plan, {"1 tháng": 300000})
        dash = services.dashboard(self.conn)
        self.assertEqual([x["plan_name"] for x in dash["expiring_soon"]], ["1 tháng"])
        bell = [x for x in services.get_notifications(self.conn) if x["kind"] == "expiring"]
        self.assertEqual(len(bell), 1)
        self.assertIn("1 tháng", bell[0]["detail"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["active_subscription"]["plan_name"], "1 tháng")
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["plan_name"], "1 tháng")

        # Đăng ký mới sau khi sửa gói dùng tên mới và tách dòng doanh thu.
        member2 = self.member()
        self.subscribe(member2, plan)
        invoice2 = services.list_invoices(self.conn, member2["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice2["id"], "amount_vnd": 2700000, "method": "cash",
        })
        by_plan = {row["plan_name"]: row["revenue_vnd"]
                   for row in services.report_summary(self.conn)["by_plan"]}
        self.assertEqual(by_plan, {"1 tháng": 300000, "12 tháng": 2700000})

    def test_legacy_plan_snapshot_backfills_once(self):
        member = self.member()
        plan = self.plan(months=3)
        sub = self.subscribe(member, plan)
        # Mô phỏng DB đời cũ chưa có cột snapshot.
        self.conn.execute("ALTER TABLE subscriptions DROP COLUMN plan_name_snapshot")
        self.conn.commit()
        self.reopen()
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["plan_name"], "3 tháng")
        services.update_plan(self.conn, plan["id"], {
            "name": "6 tháng", "price_vnd": 1500000, "duration_months": 6,
        })
        self.reopen()
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["plan_name"], "3 tháng")


class UnknownFaceBellTest(Audit45Base):
    def test_same_unknown_face_counted_once(self):
        now = datetime.now()
        for i, minutes in enumerate((180, 120, 60)):
            occurred = (now - timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M:%S")
            services.face_scan(self.conn, {
                "external_member_id": "FACE-LA-1",
                "external_event_id": f"la-{i}",
                "occurred_at": occurred,
            })
        # Biến thể hoa/thường của cùng mã mặt vẫn là một mặt.
        occurred = (now - timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        services.face_scan(self.conn, {
            "external_member_id": "face-la-1",
            "external_event_id": "la-3",
            "occurred_at": occurred,
        })
        services.face_scan(self.conn, {
            "external_member_id": "FACE-LA-2",
            "external_event_id": "la-4",
            "occurred_at": occurred,
        })
        bell = [x for x in services.get_notifications(self.conn) if x["kind"] == "face"]
        self.assertEqual(len(bell), 1)
        self.assertTrue(bell[0]["title"].startswith("2 mặt mới"), bell[0]["title"])


class LockedMemberBellTest(Audit45Base):
    def test_locked_member_not_in_expiring_or_sessions_alerts(self):
        normal = self.member()
        locked = self.member()
        plan = self.plan(months=6, sessions=10)
        sub_normal = self.subscribe(normal, plan)
        sub_locked = self.subscribe(locked, plan)
        end = (date.today() + timedelta(days=5)).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ?, sessions_used = 9 WHERE id IN (?, ?)",
            (end, sub_normal["id"], sub_locked["id"]),
        )
        self.conn.execute("UPDATE members SET is_locked = 1 WHERE id = ?", (locked["id"],))
        self.conn.commit()

        dash = services.dashboard(self.conn)
        self.assertEqual([x["member_id"] for x in dash["expiring_soon"]], [normal["id"]])
        bell = services.get_notifications(self.conn)
        self.assertEqual(
            [x["member_id"] for x in bell if x["kind"] == "expiring"], [normal["id"]])
        self.assertEqual(
            [x["member_id"] for x in bell if x["kind"] == "sessions"], [normal["id"]])


class DashboardInsideListTest(Audit45Base):
    def test_dashboard_carries_inside_and_recent_lists(self):
        inside = self.member()
        plan = self.plan(months=6)
        sub = self.subscribe(inside, plan)
        services.check_in(self.conn, {"member_id": inside["id"], "source": "manual"})
        gone = self.member()
        sub2 = self.subscribe(gone, plan)
        row = services.check_in(self.conn, {"member_id": gone["id"], "source": "manual"})
        services.check_out(self.conn, row["id"])

        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], 1)
        self.assertEqual([x["member_id"] for x in dash["inside_list"]], [inside["id"]])
        self.assertEqual(dash["inside_list"][0]["plan_name"], "6 tháng")
        recent_ids = [x["member_id"] for x in dash["recent_checkins_today"]]
        self.assertIn(gone["id"], recent_ids)
        self.assertIn(inside["id"], recent_ids)


class ReconciliationTest(Audit45Base):
    """Đã kiểm tra đúng, khóa lại: doanh thu tháng dashboard = báo cáo
    mặc định (thu gói một phần + bán hàng - hoàn tiền), lợi nhuận trừ
    chi phí, nợ chuông = nợ hồ sơ."""

    def test_dashboard_report_bell_profile_match(self):
        member = self.member()
        plan = self.plan(months=6, price=600000)
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 200000, "method": "cash",
        })
        product = services.create_product(self.conn, {
            "name": "Nước suối", "price_vnd": 10000, "stock": 10,
        })
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 2})
        services.create_expense(self.conn, {
            "spent_on": date.today().isoformat(), "category": "Điện", "amount_vnd": 50000,
        })

        dash = services.dashboard(self.conn)
        report = services.report_summary(self.conn)
        self.assertEqual(dash["revenue_month_vnd"], 220000)
        self.assertEqual(report["revenue_vnd"], dash["revenue_month_vnd"])
        self.assertEqual(report["profit_vnd"], 220000 - 50000)
        self.assertEqual(
            sum(row["revenue_vnd"] for row in report["by_plan"]) + report["pos_revenue_vnd"],
            report["revenue_vnd"],
        )
        bell_debt = [x for x in services.get_notifications(self.conn) if x["kind"] == "debt"]
        self.assertEqual(len(bell_debt), 1)
        self.assertIn("400.000đ", bell_debt[0]["title"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["debt_vnd"], 400000)


if __name__ == "__main__":
    unittest.main()
