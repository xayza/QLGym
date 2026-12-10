"""Vòng 90: báo cáo/dashboard/chuông sâu lần bốn.

Lỗi tái hiện trước khi sửa:
- Khoản thu/bán/hoàn, lượt vào, hội viên mới ghi giờ tương lai xa
  trong hôm nay vẫn vào doanh thu/lượt vào/hội viên mới ngay, lệch
  nguyên tắc khoản tương lai chưa tính của vòng 75.
- Doanh thu theo gói bỏ khoản thu/hoàn invoice_id NULL đời cũ nên
  theo gói + bán hàng lệch tổng doanh thu.
- Gói xếp hàng chưa bắt đầu đã lên nhắc sắp hết hạn/chuông.
- At-risk bị một gói khác đang bảo lưu che mất dù gói đang tập được
  không bảo lưu và hội viên vắng lâu.
- Mặt lạ mã vô hình vẫn lên chuông/danh sách chờ gắn; mặt lạ
  member_id mồ côi không lên chuông và không gắn được.
- Tên gói/sản phẩm vô hình đời cũ hiện dòng trống ở doanh thu theo
  gói, gói phổ biến, sắp hết hạn, tồn kho/chuông.
- Hội viên đã xóa mềm còn lượt mở đời cũ vẫn tính đang trong phòng.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class Audit90Base(unittest.TestCase):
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
            "phone": f"090600{self._phone:04d}",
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

    @staticmethod
    def future_moment(hours=2):
        moment = datetime.now(timezone.utc) + timedelta(hours=hours)
        return moment, moment.strftime("%Y-%m-%d %H:%M:%S")


class FutureTimestampTest(Audit90Base):
    def test_future_money_not_counted_yet(self):
        member = self.member()
        plan = self.plan()
        self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        moment, future_text = self.future_moment()
        future_day = moment.astimezone().date().isoformat()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 300000, 'cash', ?)",
            (invoice["id"], future_text),
        )
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, member_id, amount_vnd, created_at)"
            " VALUES (?, ?, 50000, ?)",
            (invoice["id"], member["id"], future_text),
        )
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO sales(product_id, member_id, quantity, total_vnd,"
            " method, created_at) VALUES (99999, ?, 1, 20000, 'cash', ?)",
            (member["id"], future_text),
        )
        self.conn.execute(
            "INSERT INTO expenses(category, amount_vnd, spent_on)"
            " VALUES ('Điện', 10000, ?)",
            ((date.today() + timedelta(days=1)).isoformat(),),
        )
        self.conn.commit()

        dash = services.dashboard(self.conn)
        self.assertEqual(dash["revenue_today_vnd"], 0)
        self.assertEqual(dash["revenue_month_vnd"], 0)
        self.assertEqual(dash["revenue_year_vnd"], 0)

        report = services.report_summary(self.conn, future_day, future_day)
        self.assertEqual(report["revenue_vnd"], 0)
        self.assertEqual(report["membership_revenue_vnd"], 0)
        self.assertEqual(report["pos_revenue_vnd"], 0)
        self.assertEqual(report["refunds_vnd"], 0)
        self.assertEqual(report["by_method"], [])
        self.assertEqual(
            sum(x["revenue_vnd"] for x in report["by_plan"])
            + report["pos_revenue_vnd"],
            report["revenue_vnd"],
        )
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        expense_report = services.report_summary(self.conn, tomorrow, tomorrow)
        self.assertEqual(expense_report["expenses_vnd"], 0)
        self.assertEqual(expense_report["expenses"], [])

    def test_future_checkin_and_member_not_counted_yet(self):
        member = self.member()
        moment, future_text = self.future_moment()
        future_day = moment.astimezone().date().isoformat()
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (future_text, member["id"]),
        )
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result) VALUES (?, NULL, ?, 'accepted')",
            (member["id"], future_text),
        )
        self.conn.commit()

        dash = services.dashboard(self.conn)
        self.assertEqual(dash["checkins_today"], 0)
        self.assertEqual(dash["recent_checkins_today"], [])
        self.assertEqual(dash["new_members_month"], 0)

        report = services.report_summary(self.conn, future_day, future_day)
        self.assertEqual(report["checkins"], 0)
        self.assertEqual(report["peak_hours"], [])
        self.assertEqual(report["new_members"], 0)


class OrphanNullInvoiceMoneyTest(Audit90Base):
    def test_null_invoice_money_reconciles_by_plan(self):
        member = self.member()
        plan = self.plan()
        self.subscribe(member, plan)
        # DB đời cũ có thể để invoice_id NULL (schema hiện tại NOT NULL):
        # dựng lại hai bảng tiền không ràng buộc đó để mô phỏng.
        self.conn.execute("PRAGMA foreign_keys=OFF")
        for table, amount_col, time_col in (
                ("payments", "amount_vnd", "paid_at"),
                ("refunds", "amount_vnd", "created_at")):
            self.conn.execute(f"ALTER TABLE {table} RENAME TO {table}_old90")
            extra = ", method TEXT" if table == "payments" else ", member_id INTEGER"
            self.conn.execute(
                f"CREATE TABLE {table} (id INTEGER PRIMARY KEY,"
                f" invoice_id INTEGER, {amount_col} INTEGER{extra},"
                f" {time_col} TEXT DEFAULT CURRENT_TIMESTAMP)"
            )
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (NULL, 100000, 'cash')"
        )
        self.conn.execute(
            "INSERT INTO refunds(invoice_id, amount_vnd, member_id)"
            " VALUES (NULL, 30000, NULL)"
        )
        self.conn.commit()
        report = services.report_summary(self.conn)
        self.assertEqual(report["revenue_vnd"], 70000)
        self.assertEqual(
            sum(x["revenue_vnd"] for x in report["by_plan"])
            + report["pos_revenue_vnd"],
            report["revenue_vnd"],
        )


class ExpiringQueuedTest(Audit90Base):
    def test_queued_package_not_expiring_yet(self):
        member = self.member()
        plan = self.plan()
        today = date.today()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, plan_name_snapshot,"
            " start_date, end_date, status) VALUES (?, ?, ?, ?, ?, 'active')",
            (member["id"], plan["id"], plan["name"],
             (today + timedelta(days=10)).isoformat(),
             (today + timedelta(days=25)).isoformat()),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        self.assertEqual(
            [x for x in dash["expiring_soon"]
             if x["member_id"] == member["id"]],
            [],
        )
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "expiring"
                and x["member_id"] == member["id"]]
        self.assertEqual(bell, [])


class AtRiskFrozenOtherPackageTest(Audit90Base):
    def test_other_frozen_package_does_not_hide_at_risk(self):
        member = self.member()
        plan = self.plan(months=6)
        today = date.today()
        start = (today - timedelta(days=30)).isoformat()
        end = (today + timedelta(days=30)).isoformat()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, plan_name_snapshot,"
            " start_date, end_date, status) VALUES (?, ?, ?, ?, ?, 'active')",
            (member["id"], plan["id"], plan["name"], start, end),
        )
        cursor = self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, plan_name_snapshot,"
            " start_date, end_date, status, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
            (member["id"], plan["id"], plan["name"], start, end,
             (today - timedelta(days=1)).isoformat(),
             (today + timedelta(days=10)).isoformat()),
        )
        self.conn.execute(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?, ?, ?, ?)",
            (cursor.lastrowid, member["id"],
             (today - timedelta(days=1)).isoformat(),
             (today + timedelta(days=10)).isoformat()),
        )
        last = datetime.now(timezone.utc) - timedelta(days=20)
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, NULL, ?, ?, 'accepted')",
            (member["id"], last.strftime("%Y-%m-%d %H:%M:%S"),
             (last + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")),
        )
        self.conn.commit()
        at_risk = services.report_summary(self.conn)["at_risk"]
        self.assertIn(member["id"], [x["id"] for x in at_risk])


class UnknownFaceTest(Audit90Base):
    def test_invisible_and_orphan_unknown_faces(self):
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.executemany(
            "INSERT INTO face_events(member_id, external_member_id, result)"
            " VALUES (?, ?, 'rejected')",
            [
                (None, "\u200b\u200b"),
                (99999, "FACE-ORPHAN"),
                (None, "FACE1"),
            ],
        )
        self.conn.commit()
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "face"]
        self.assertEqual(len(bell), 1)
        self.assertTrue(bell[0]["title"].startswith("2 mặt mới"))
        codes = {
            str(x["external_member_id"]).strip()
            for x in services.list_face_events(self.conn)
            if x["result"] == "rejected"
        }
        self.assertIn("FACE-ORPHAN", codes)
        self.assertIn("FACE1", codes)
        self.assertNotIn("\u200b\u200b", codes)
        member = self.member()
        services.set_member_face_code(
            self.conn, member["id"],
            {"external_member_id": "FACE-ORPHAN"},
        )
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "face"]
        self.assertEqual(len(bell), 1)
        self.assertTrue(bell[0]["title"].startswith("1 mặt mới"))


class InvisibleNamesTest(Audit90Base):
    def test_plan_and_product_names_have_fallback(self):
        member = self.member()
        plan = self.plan()
        sub = self.subscribe(member, plan)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        self.conn.execute(
            "UPDATE plans SET name = ? WHERE id = ?",
            ("\u200b\u200b", plan["id"]),
        )
        self.conn.execute(
            "UPDATE subscriptions SET plan_name_snapshot = ? WHERE id = ?",
            ("\u200b", sub["id"]),
        )
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (?, 300000, 'cash')",
            (invoice["id"],),
        )
        self.conn.execute(
            "INSERT INTO products(name, price_vnd, stock, is_active)"
            " VALUES (?, 10000, 2, 1)",
            ("\u200b\u200b",),
        )
        self.conn.commit()

        report = services.report_summary(self.conn)
        self.assertEqual(
            [x["plan_name"] for x in report["by_plan"]],
            ["Không rõ gói"],
        )
        dash = services.dashboard(self.conn)
        expiring = [x for x in dash["expiring_soon"]
                    if x["member_id"] == member["id"]]
        self.assertEqual(expiring[0]["plan_name"], "Không rõ gói")
        popular = [x for x in dash["popular_plans"] if x["id"] == plan["id"]]
        self.assertEqual(popular[0]["name"], "Không rõ gói")
        self.assertEqual(
            dash["low_stock_products"][0]["name"],
            "Sản phẩm không tên",
        )
        bell = [x for x in services.get_notifications(self.conn)
                if x["kind"] == "stock"]
        self.assertEqual(bell[0]["title"], "Sản phẩm không tên sắp hết hàng")


class InsideDeletedMemberTest(Audit90Base):
    def test_deleted_member_not_inside(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?",
            (member["id"],),
        )
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " result) VALUES (?, NULL, datetime('now'), 'accepted')",
            (member["id"],),
        )
        self.conn.commit()
        dash = services.dashboard(self.conn)
        self.assertEqual(dash["inside_now"], 0)
        self.assertEqual(dash["inside_list"], [])
        self.assertEqual(services.report_summary(self.conn)["inside_now"], 0)


if __name__ == "__main__":
    unittest.main()
