"""Vòng 54: bán hàng/chi phí sâu lần hai.

Mọi mốc ngày tương đối với hôm nay/quá khứ, không ghi cứng giờ tương lai.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db
from app.services import GymError

TODAY = date.today()


class Audit54Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(
            self.conn,
            {"name": name, "price_vnd": price, "stock": stock, **extra},
        )


class ProductActiveTest(Audit54Base):
    def test_product_is_active_can_be_set_and_toggled(self):
        # is_active có trong DB, create_sale/chuông/dashboard đều xét, nhưng
        # create/update bỏ qua trường này: sản phẩm ngưng bán (dữ liệu cũ)
        # không mở bán lại được, tạo mới gửi false vẫn đang bán.
        product = self.product(is_active=False)
        self.assertEqual(product["is_active"], 0)
        with self.assertRaises(GymError):
            services.create_sale(self.conn, {"product_id": product["id"]})
        self.assertEqual(services.dashboard(self.conn)["low_stock_products"], [])
        reopened = services.update_product(
            self.conn, product["id"], {"is_active": True}
        )
        self.assertEqual(reopened["is_active"], 1)
        sale = services.create_sale(self.conn, {"product_id": product["id"]})
        self.assertEqual(sale["total_vnd"], 10000)
        stopped = services.update_product(
            self.conn, product["id"], {"is_active": "false"}
        )
        self.assertEqual(stopped["is_active"], 0)
        with self.assertRaises(GymError):
            services.update_product(
                self.conn, product["id"], {"is_active": ["yes"]}
            )
        self.assertEqual(
            services.get_product(self.conn, product["id"])["is_active"], 0
        )


class ProductDuplicateNameTest(Audit54Base):
    def test_active_product_name_cannot_duplicate_case_or_spacing(self):
        # Tên là thứ duy nhất phân biệt sản phẩm ở dropdown bán hàng/chuông:
        # hai dòng "Nước"/"nước" khác giá/tồn làm lễ tân bán nhầm dòng.
        product = self.product(name="Nước  suối")
        self.assertEqual(product["name"], "Nước suối")
        for name in ("nước suối", " NƯỚC   SUỐI "):
            with self.subTest(name=name):
                with self.assertRaises(GymError):
                    self.product(name=name, price=12000, stock=3)
        other = self.product(name="Khăn")
        with self.assertRaises(GymError):
            services.update_product(
                self.conn, other["id"], {"name": "NƯỚC SUỐI"}
            )
        # Sửa chính nó giữ nguyên tên vẫn được; xóa rồi tạo lại cùng tên được.
        services.update_product(self.conn, product["id"], {"stock": 8})
        services.delete_product(self.conn, product["id"])
        recreated = self.product(name="nước suối", price=11000, stock=2)
        self.assertEqual(recreated["price_vnd"], 11000)


class CancelSaleChainTest(Audit54Base):
    def test_cancel_sale_restores_deleted_product_and_stock(self):
        # Bán -> xóa sản phẩm -> hủy đơn: tồn hoàn vào dòng đã xóa mềm nên
        # hàng biến mất khỏi mọi danh sách dù vừa được hoàn về kho.
        product = self.product(stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 2}
        )
        services.delete_product(self.conn, product["id"])
        services.cancel_sale(self.conn, sale["id"])
        restored = services.get_product(self.conn, product["id"])
        self.assertEqual(restored["stock"], 5)
        self.assertEqual(
            [p["id"] for p in services.list_products(self.conn)], [product["id"]]
        )
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'cancel_sale'"
        ).fetchone()["detail"]
        self.assertIn("Nước suối", detail)
        self.assertIn("20.000", detail)

    def test_stock_above_cap_from_cancel_still_editable(self):
        # Nhập kho tới trần 1.000.000 rồi hủy đơn cũ hoàn thêm 1: tồn
        # 1.000.001 thật, nhưng sửa tên/giá bị chặn vì tồn vượt trần nhập.
        product = self.product(stock=10**6)
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1}
        )
        services.update_product(self.conn, product["id"], {"stock": 10**6})
        services.cancel_sale(self.conn, sale["id"])
        self.assertEqual(
            services.get_product(self.conn, product["id"])["stock"], 10**6 + 1
        )
        renamed = services.update_product(
            self.conn, product["id"], {"name": "Nước khoáng", "price_vnd": 12000}
        )
        self.assertEqual((renamed["name"], renamed["stock"]),
                         ("Nước khoáng", 10**6 + 1))
        # Tăng tồn thêm nữa qua form vẫn bị chặn trần.
        with self.assertRaises(GymError):
            services.update_product(
                self.conn, product["id"], {"stock": 10**6 + 2}
            )


class ExpensePeriodTest(Audit54Base):
    def test_list_expenses_reversed_range_is_an_error(self):
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 1000,
             "spent_on": TODAY.isoformat()},
        )
        with self.assertRaises(GymError):
            services.list_expenses(
                self.conn,
                (TODAY + timedelta(days=1)).isoformat(),
                TODAY.isoformat(),
            )

    def test_legacy_expense_datetime_normalized_on_reopen(self):
        # Dữ liệu cũ spent_on kèm giờ: so chuỗi BETWEEN ngày thuần làm chi
        # phí biến mất khỏi đúng ngày của nó trong báo cáo/lợi nhuận.
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd) VALUES (?, ?, ?)",
            (f"{TODAY.isoformat()}T10:00:00", "Điện", 5000),
        )
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat()
        )
        self.assertEqual(report["expenses_vnd"], 5000)
        self.assertEqual(report["profit_vnd"], -5000)
        self.assertEqual(
            [e["spent_on"] for e in report["expenses"]], [TODAY.isoformat()]
        )

    def test_delete_expense_audit_keeps_snapshot(self):
        expense = services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 123000,
             "spent_on": TODAY.isoformat(), "note": "Tháng này"},
        )
        services.delete_expense(self.conn, expense["id"])
        detail = self.conn.execute(
            "SELECT detail FROM audit_logs WHERE action = 'delete_expense'"
        ).fetchone()["detail"]
        self.assertIn("Điện", detail)
        self.assertIn("123.000", detail)
        self.assertIn(TODAY.isoformat(), detail)


class PosExpenseReconcileTest(Audit54Base):
    def test_cancel_and_expense_period_reconcile_profit(self):
        product = self.product(stock=10)
        services.create_sale(
            self.conn,
            {"product_id": product["id"], "quantity": 3, "method": "transfer"},
        )
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 2}
        )
        services.cancel_sale(self.conn, sale["id"])
        services.create_expense(
            self.conn,
            {"category": "Nước", "amount_vnd": 7000,
             "spent_on": TODAY.isoformat()},
        )
        report = services.report_summary(
            self.conn, TODAY.isoformat(), TODAY.isoformat()
        )
        self.assertEqual(report["pos_revenue_vnd"], 30000)
        self.assertEqual(report["expenses_vnd"], 7000)
        self.assertEqual(report["profit_vnd"], 23000)
        self.assertEqual(
            services.dashboard(self.conn)["revenue_today_vnd"], 30000
        )
        self.assertEqual(
            services.get_product(self.conn, product["id"])["stock"], 7
        )


if __name__ == "__main__":
    unittest.main()
