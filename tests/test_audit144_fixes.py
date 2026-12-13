"""Vòng rà soát 144 — POS/chi phí sâu lần tám.

ET1 Khóa payload sản phẩm/bán hàng/chi phí biến thể (priceVnd,
    productId, paymentMethod, amountVnd, spentOn) bị bỏ qua lặng lẽ:
    sửa giá báo thành công mà không đổi, bán ghi tiền mặt thay
    chuyển khoản, chi phí ghi ngày hôm nay thay ngày đã gửi như
    gói/thu tiền vòng 141/143.
ET2 Ngày chi dạng Việt/tên tháng/kèm giờ thật bị từ chối khi nhập
    và lọc kỳ, trong khi dữ liệu cũ cùng dạng đã được runtime/
    migration chuẩn hóa như khuyến mại vòng 142.
ET3 Tên sản phẩm cũ ligature nở qua trần gửi lại nguyên văn bị
    chặn, không sửa được tồn/trạng thái như tên gói vòng 141.
ET4 Đơn bán trường tùy chọn rỗng (member_id khoảng trắng,
    method rỗng, expected_price_vnd rỗng) bị từ chối thay vì
    khách lẻ/tiền mặt/không kiểm giá như gửi thiếu trường.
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


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def vn_day(offset: int) -> str:
    d = TODAY + timedelta(days=offset)
    return f"{d.day:02d}/{d.month:02d}/{d.year}"


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit144.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, price=10000, stock=10):
        self.seq += 1
        return services.create_product(self.conn, {
            "name": f"Sản phẩm144 {self.seq}",
            "price_vnd": price, "stock": stock})

    def raw_update(self, table, row_id, **fields):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        assignments = ", ".join(f"{name} = ?" for name in fields)
        self.conn.execute(
            f"UPDATE {table} SET {assignments} WHERE id = ?",
            (*fields.values(), row_id))
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")


class PayloadKeyTest(_Base):
    def test_create_product_camel_keys(self):
        product = services.create_product(self.conn, {
            "name": "Nước144", "priceVnd": 15000, "stock": 3,
            "isActive": False})
        self.assertEqual(product["price_vnd"], 15000)
        self.assertEqual(product["is_active"], 0)

    def test_update_product_camel_keys_and_version(self):
        product = self.product()
        updated = services.update_product(self.conn, product["id"], {
            "priceVnd": 20000, "isActive": False,
            "expectedVersion": product["version"]})
        self.assertEqual(updated["price_vnd"], 20000)
        self.assertEqual(updated["is_active"], 0)
        # expectedVersion cũ phải chặn như expected_version.
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "priceVnd": 30000,
                "expectedVersion": product["version"]})

    def test_canonical_key_wins_over_alias(self):
        product = services.create_product(self.conn, {
            "name": "Trà144", "price_vnd": 12000, "priceVnd": 99999,
            "stock": 1})
        self.assertEqual(product["price_vnd"], 12000)

    def test_create_sale_camel_keys(self):
        product = self.product()
        member = services.create_member(self.conn, {
            "full_name": "Member144", "phone": "0900014401"})
        sale = services.create_sale(self.conn, {
            "productId": product["id"], "memberId": member["id"],
            "quantity": 2, "paymentMethod": "transfer",
            "expectedPriceVnd": product["price_vnd"]})
        self.assertEqual(sale["method"], "transfer")
        self.assertEqual(sale["member_id"], member["id"])
        self.assertEqual(sale["total_vnd"], 20000)

    def test_create_expense_camel_keys(self):
        expense = services.create_expense(self.conn, {
            "category": "Điện144", "amountVnd": 500000,
            "spentOn": day(-1)})
        self.assertEqual(expense["amount_vnd"], 500000)
        self.assertEqual(expense["spent_on"], day(-1))


class ExpenseDateTest(_Base):
    def test_expense_vn_and_month_name_dates(self):
        first = services.create_expense(self.conn, {
            "category": "Nước144", "amount_vnd": 100000,
            "spent_on": vn_day(-2)})
        self.assertEqual(first["spent_on"], day(-2))
        d = TODAY - timedelta(days=1)
        month = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][d.month - 1]
        second = services.create_expense(self.conn, {
            "category": "Mạng144", "amount_vnd": 200000,
            "spent_on": f"{d.day} {month} {d.year} 10:30"})
        self.assertEqual(second["spent_on"], day(-1))
        rows = services.list_expenses(
            self.conn, vn_day(-2), vn_day(-1))
        self.assertEqual(len(rows), 2)

    def test_expense_bad_time_tail_rejected(self):
        with self.assertRaises(services.GymError):
            services.create_expense(self.conn, {
                "category": "Rác144", "amount_vnd": 1000,
                "spent_on": f"{day(-1)} 25:99:99"})


class ProductNameCapTest(_Base):
    def test_old_over_cap_name_resend_kept(self):
        product = self.product()
        old_name = "ﬁ" * 60  # NFKC nở thành 120 ký tự > trần 100
        self.raw_update("products", product["id"], name=old_name)
        current = services.get_product(self.conn, product["id"])
        updated = services.update_product(self.conn, product["id"], {
            "name": current["name"], "stock": 7,
            "expected_version": current["version"]})
        self.assertEqual(updated["stock"], 7)
        self.assertEqual(updated["name"], current["name"])
        # Đặt tên mới vượt trần vẫn bị chặn.
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "name": "ﬁ" * 61,
                "expected_version": updated["version"]})


class SaleOptionalEmptyTest(_Base):
    def test_empty_optional_fields_are_defaults(self):
        product = self.product()
        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "member_id": "  ",
            "quantity": 1, "method": "",
            "expected_price_vnd": ""})
        self.assertIsNone(sale["member_id"])
        self.assertEqual(sale["method"], "cash")


if __name__ == "__main__":
    unittest.main()
