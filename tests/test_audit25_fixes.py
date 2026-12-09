"""Vòng 25: tiền/báo cáo/POS/chi phí đối chiếu sâu.

- Hóa đơn đã hủy không còn công nợ (trước đây list_invoices/invoice_debt
  vẫn tính nợ nên giao diện hiện nút Thu tiền + QR cho hóa đơn hủy,
  trong khi nợ hội viên/chuông = 0).
- Xóa phiếu thu của hóa đơn đã hủy bị chặn (hoàn tiền đã tính trên phiếu
  đó, xóa phiếu làm doanh thu/lợi nhuận âm oan).
- Doanh thu báo cáo trừ hoàn tiền, khớp dashboard và khớp
  doanh thu theo gói + bán hàng.
- Hủy đơn bán hàng song song chỉ hoàn kho 1 lần.
- Chi phí ngày tương lai/số lẻ bị chặn, xóa chi phí không tồn tại báo
  lỗi, lọc chi phí một phía hoạt động; số lẻ ở sản phẩm/bán hàng bị chặn
  thay vì cắt cụt lặng lẽ.
- Hội viên mới tháng này ở dashboard tính theo ngày địa phương.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from app import services
from app.db import init_db


class Audit25Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test25.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self._phone += 1
        return services.create_member(
            self.conn,
            {"full_name": "Hội Viên", "phone": f"09010025{self._phone:02d}"},
        )

    def plan(self, price=300000, months=1):
        return services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": months}
        )

    def subscribe_paid(self, member_id, plan_id, amount):
        sub = services.create_subscription(
            self.conn,
            {"member_id": member_id, "plan_id": plan_id, "promotion_id": None},
        )
        invoice = services.list_invoices(self.conn, member_id)[0]
        payment = None
        if amount:
            payment = services.record_payment(
                self.conn,
                {"invoice_id": invoice["id"], "amount_vnd": amount, "method": "cash"},
            )
        return sub, invoice, payment


class CancelledInvoiceDebtTest(Audit25Base):
    def test_cancelled_invoice_has_no_debt_anywhere(self):
        member = self.member()
        plan = self.plan()
        sub, invoice, _ = self.subscribe_paid(member["id"], plan["id"], 100000)
        services.cancel_subscription(self.conn, sub["id"], {})
        row = services.list_invoices(self.conn, member["id"])[0]
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["debt_vnd"], 0, "hóa đơn hủy không còn công nợ")
        self.assertFalse(row["overdue"])
        self.assertEqual(services.invoice_debt(row), 0)
        self.assertEqual(services.get_member(self.conn, member["id"])["debt_vnd"], 0)
        bell = [i for i in services.get_notifications(self.conn) if i["kind"] == "debt"]
        self.assertEqual(bell, [])

    def test_sepay_poll_cancelled_invoice_still_reports_cancelled(self):
        member = self.member()
        plan = self.plan()
        sub, invoice, _ = self.subscribe_paid(member["id"], plan["id"], 300000)
        services.cancel_subscription(self.conn, sub["id"], {})
        services.set_setting(self.conn, "vietqr_sepay_token", "tok")

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"data": [{"id": 99, "amount_in": 50000,
                               "transaction_content": invoice["code"],
                               "transaction_date": "2026-12-08 10:00:00"}]}
                ).encode()

        with patch("app.services.urllib.request.urlopen", return_value=Resp()):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertEqual(result["paid"], False)
        self.assertTrue(result["cancelled"])
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_delete_payment_of_cancelled_invoice_blocked(self):
        member = self.member()
        plan = self.plan()
        sub, invoice, payment = self.subscribe_paid(member["id"], plan["id"], 100000)
        services.cancel_subscription(self.conn, sub["id"], {})
        before = services.report_summary(self.conn)
        with self.assertRaises(services.GymError):
            services.delete_payment(self.conn, payment["id"])
        after = services.report_summary(self.conn)
        self.assertEqual(after["profit_vnd"], before["profit_vnd"])
        self.assertGreaterEqual(after["profit_vnd"], 0)


class RevenueReconcileTest(Audit25Base):
    def test_report_dashboard_by_plan_pos_all_match(self):
        member = self.member()
        plan = self.plan()
        sub, invoice, _ = self.subscribe_paid(member["id"], plan["id"], 100000)
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 5}
        )
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 2})
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 5000,
             "spent_on": services.today().isoformat()},
        )
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertGreater(result["refund_vnd"], 0)
        report = services.report_summary(self.conn)
        dash = services.dashboard(self.conn)
        net = 100000 - result["refund_vnd"] + 20000
        self.assertEqual(report["revenue_vnd"], net,
                         "doanh thu báo cáo phải trừ hoàn tiền như dashboard")
        self.assertEqual(dash["revenue_today_vnd"], net)
        self.assertEqual(dash["revenue_month_vnd"], net)
        self.assertEqual(
            sum(x["revenue_vnd"] for x in report["by_plan"]) + report["pos_revenue_vnd"],
            report["revenue_vnd"],
            "doanh thu theo gói + bán hàng phải khớp tổng doanh thu",
        )
        self.assertEqual(report["profit_vnd"], report["revenue_vnd"] - 5000)


class PosTest(Audit25Base):
    def test_concurrent_cancel_sale_restores_stock_once(self):
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 10}
        )
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 3}
        )
        results, errors = [], []
        barrier = threading.Barrier(8)

        def cancel():
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(services.cancel_sale(conn, sale["id"]))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=cancel) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 1, f"chỉ 1 lượt hủy được, lỗi: {errors}")
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 10)

    def test_fractional_product_and_sale_numbers_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_product(
                self.conn, {"name": "Lẻ", "price_vnd": 9999.9, "stock": 2}
            )
        product = services.create_product(
            self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5}
        )
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {"stock": 3.9})
        with self.assertRaises(services.GymError):
            services.create_sale(
                self.conn, {"product_id": product["id"], "quantity": 1.9}
            )
        with self.assertRaises(services.GymError):
            services.create_sale(
                self.conn, {"product_id": product["id"], "quantity": True}
            )
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 5)

    def test_sale_to_deleted_member_blocked_and_deleted_product_history_kept(self):
        member = self.member()
        product = services.create_product(
            self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5}
        )
        sale = services.create_sale(
            self.conn,
            {"product_id": product["id"], "quantity": 1, "member_id": member["id"]},
        )
        services.delete_product(self.conn, product["id"])
        sales = services.list_sales(self.conn)
        self.assertEqual(sales[0]["id"], sale["id"])
        self.assertEqual(sales[0]["product_name"], "Nước")
        with self.assertRaises(services.GymError):
            services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        services.delete_member(self.conn, member["id"])
        product2 = services.create_product(
            self.conn, {"name": "Khăn", "price_vnd": 20000, "stock": 5}
        )
        with self.assertRaises(services.GymError):
            services.create_sale(
                self.conn,
                {"product_id": product2["id"], "quantity": 1, "member_id": member["id"]},
            )


class ExpenseTest(Audit25Base):
    def test_future_and_fractional_expense_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_expense(
                self.conn,
                {"category": "Tương lai", "amount_vnd": 50000,
                 "spent_on": (services.today() + timedelta(days=1)).isoformat()},
            )
        with self.assertRaises(services.GymError):
            services.create_expense(
                self.conn,
                {"category": "Lẻ", "amount_vnd": 1000.9,
                 "spent_on": services.today().isoformat()},
            )
        with self.assertRaises(services.GymError):
            services.create_expense(
                self.conn,
                {"category": "Chữ", "amount_vnd": "abc",
                 "spent_on": services.today().isoformat()},
            )
        self.assertEqual(services.list_expenses(self.conn), [])

    def test_delete_missing_expense_errors_and_one_sided_filter(self):
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 5000,
             "spent_on": services.today().isoformat()},
        )
        with self.assertRaises(services.GymError):
            services.delete_expense(self.conn, 99999)
        self.assertEqual(
            services.list_expenses(self.conn, date_from="2999-01-01"), []
        )
        self.assertEqual(
            services.list_expenses(self.conn, date_to="2000-01-01"), []
        )
        self.assertEqual(
            len(services.list_expenses(
                self.conn, date_from=services.today().isoformat())), 1
        )


class DashboardNewMembersTest(Audit25Base):
    def test_new_members_month_uses_local_date(self):
        member = self.member()
        first = services.today().replace(day=1)
        # 00:30 giờ địa phương ngày 1 -> UTC còn tháng trước ở múi giờ dương.
        utc_dt = datetime(first.year, first.month, 1, 0, 30) - services._local_utc_offset()
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (utc_dt.strftime("%Y-%m-%d %H:%M:%S"), member["id"]),
        )
        self.conn.commit()
        self.assertEqual(services.dashboard(self.conn)["new_members_month"], 1)
        self.assertEqual(services.report_summary(self.conn)["new_members"], 1)


if __name__ == "__main__":
    unittest.main()
