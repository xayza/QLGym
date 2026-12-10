"""Vòng 39: bán hàng POS/sản phẩm/chi phí sâu.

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


class Audit39Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name="Nước suối", price=10000, stock=10):
        return services.create_product(
            self.conn, {"name": name, "price_vnd": price, "stock": stock}
        )


class ProductPayloadTest(Audit39Base):
    def test_product_name_must_be_text_and_capped(self):
        for name in (["X"], {"x": 1}, True, "x" * 101):
            with self.subTest(name=type(name).__name__):
                with self.assertRaises(GymError):
                    services.create_product(
                        self.conn, {"name": name, "price_vnd": 1000, "stock": 1}
                    )
        self.assertEqual(services.list_products(self.conn), [])

    def test_product_id_bool_and_huge_do_not_touch_first_product(self):
        product = self.product()
        for bad_id in (True, 10**30, 1.5, "abc"):
            with self.subTest(bad_id=repr(bad_id)):
                with self.assertRaises(GymError):
                    services.update_product(
                        self.conn, bad_id, {"name": "Hacked", "price_vnd": 1, "stock": 0}
                    )
                with self.assertRaises(GymError):
                    services.delete_product(self.conn, bad_id)
                with self.assertRaises(GymError):
                    services.get_product(self.conn, bad_id)
        kept = services.get_product(self.conn, product["id"])
        self.assertEqual((kept["name"], kept["price_vnd"], kept["stock"]),
                         ("Nước suối", 10000, 10))

    def test_product_price_and_stock_capped(self):
        for payload in (
            {"name": "A", "price_vnd": 10**12 + 1, "stock": 1},
            {"name": "B", "price_vnd": 1000, "stock": 10**6 + 1},
        ):
            with self.subTest(payload=payload["name"]):
                with self.assertRaises(GymError):
                    services.create_product(self.conn, payload)
        product = self.product()
        with self.assertRaises(GymError):
            services.update_product(self.conn, product["id"], {"price_vnd": 10**15})
        with self.assertRaises(GymError):
            services.update_product(self.conn, product["id"], {"stock": 10**15})
        with self.assertRaises(GymError):
            services.update_product(self.conn, product["id"], {"name": ["x"]})


class SaleOverflowTest(Audit39Base):
    def test_sale_total_overflow_rejected_before_stock_deduction(self):
        # Giá/tồn ở trần cho phép nhưng thành tiền vượt trần tiền: phải báo
        # lỗi thân thiện và tồn kho nguyên vẹn, không trừ kho rồi vỡ
        # OverflowError để lần commit sau ghi mất hàng.
        product = self.product(price=10**12, stock=10**6)
        with self.assertRaises(GymError):
            services.create_sale(
                self.conn, {"product_id": product["id"], "quantity": 10**6}
            )
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 10**6)
        self.assertEqual(services.list_sales(self.conn), [])
        # Commit sau đó không được làm tồn kho đã trừ lén thành thật.
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 1000,
             "spent_on": (TODAY - timedelta(days=1)).isoformat()},
        )
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 10**6)

    def test_sale_quantity_capped(self):
        product = self.product(stock=10**6)
        with self.assertRaises(GymError):
            services.create_sale(
                self.conn, {"product_id": product["id"], "quantity": 10**6 + 1}
            )


class SaleHistorySnapshotTest(Audit39Base):
    def test_rename_product_does_not_rewrite_sale_history(self):
        product = self.product()
        member = services.create_member(
            self.conn, {"full_name": "Hội Viên", "phone": "0900003901"}
        )
        services.create_sale(
            self.conn,
            {"product_id": product["id"], "quantity": 2, "member_id": member["id"]},
        )
        services.update_product(
            self.conn, product["id"], {"name": "Nước ngọt", "price_vnd": 99999}
        )
        sale = services.list_sales(self.conn)[0]
        self.assertEqual(sale["product_name"], "Nước suối")
        self.assertEqual(sale["total_vnd"], 20000)
        detail_sale = services.member_detail(self.conn, member["id"])["sales"][0]
        self.assertEqual(detail_sale["product_name"], "Nước suối")

    def test_old_db_sale_snapshot_backfilled(self):
        # DB đời cũ chưa có cột snapshot: mở lại phải điền từ tên hiện tại
        # một lần, sau đó đổi tên không viết lại lịch sử nữa.
        product = self.product()
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        self.conn.execute(
            "ALTER TABLE sales DROP COLUMN product_name_snapshot"
        )
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(Path(self.tmp.name) / "test.db")
        services.update_product(self.conn, product["id"], {"name": "Tên mới"})
        self.assertEqual(services.list_sales(self.conn)[0]["product_name"], "Nước suối")


class LowStockBellTest(Audit39Base):
    def test_bell_lists_all_low_stock_products(self):
        for i in range(15):
            self.product(name=f"Sản phẩm {i:02d}", price=1000, stock=1)
        stock_items = [
            item for item in services.get_notifications(self.conn)
            if item["kind"] == "stock"
        ]
        self.assertEqual(len(stock_items), 15)


class ProductAuditTest(Audit39Base):
    def test_product_changes_are_audited_with_actor(self):
        user = services.create_user(
            self.conn,
            {"username": "nv39", "password": "matkhau39", "role": "staff"},
        )
        product = services.create_product(
            self.conn,
            {"name": "Khăn", "price_vnd": 50000, "stock": 7},
            user_id=user["id"],
        )
        services.update_product(
            self.conn, product["id"], {"stock": 3}, user_id=user["id"]
        )
        services.delete_product(self.conn, product["id"], user_id=user["id"])
        rows = self.conn.execute(
            "SELECT action, user_id FROM audit_logs WHERE action LIKE '%_product' ORDER BY id"
        ).fetchall()
        self.assertEqual(
            [(r["action"], r["user_id"]) for r in rows],
            [("create_product", user["id"]),
             ("update_product", user["id"]),
             ("delete_product", user["id"])],
        )


class ExpenseCapTest(Audit39Base):
    def test_expense_amount_capped(self):
        with self.assertRaises(GymError):
            services.create_expense(
                self.conn,
                {"category": "Điện", "amount_vnd": 10**12 + 1,
                 "spent_on": TODAY.isoformat()},
            )
        self.assertEqual(services.list_expenses(self.conn), [])


class PosReconcileTest(Audit39Base):
    def test_pos_expense_profit_reconcile(self):
        product = self.product()
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 3})
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 2}
        )
        services.cancel_sale(self.conn, sale["id"])
        services.create_expense(
            self.conn,
            {"category": "Điện", "amount_vnd": 12000,
             "spent_on": TODAY.isoformat()},
        )
        report = services.report_summary(self.conn, TODAY.isoformat(), TODAY.isoformat())
        self.assertEqual(report["pos_revenue_vnd"], 30000)
        self.assertEqual(report["expenses_vnd"], 12000)
        self.assertEqual(report["profit_vnd"], 18000)
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 7)
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["revenue_today_vnd"], 30000)


if __name__ == "__main__":
    unittest.main()
