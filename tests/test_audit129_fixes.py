"""Vòng rà soát 129 — POS/chi phí sâu lần bảy.

EE1 Sửa sản phẩm giá/tồn cũ vượt trần nhập: form gửi lại nguyên
    giá/tồn đang thấy vẫn bị chặn, không đổi tên/tắt bán được.
EE2 Version sản phẩm âm/rác reset về 1 sau bán/sửa/mở lại DB, form
    cũ expected_version=1 ghi đè tồn kho vừa bán.
EE3 Tên sản phẩm chỉ ký tự vô hình khớp nhãn dự phòng
    "Sản phẩm không tên": tạo trùng bị chặn oan, hủy đơn gộp tồn
    vào sản phẩm khác mang đúng nhãn đó.
EE4 Số lượng đơn bán rác/âm/0 chèn lúc app đang chạy hiện x0 và
    hủy đơn không hoàn kho (mở lại DB thì quantity về 1).
EE5 Danh mục/ghi chú chi phí đo độ dài trước chuẩn hóa NFKC/gộp
    khoảng trắng: ligature nở quá trần vẫn lưu, khoảng trắng thừa
    gộp lại ngắn vẫn bị báo quá dài.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit129.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def product(self, name="Nước suối", price=10000, stock=10, **extra):
        return services.create_product(self.conn, {
            "name": name, "price_vnd": price, "stock": stock, **extra})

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


class OverCapProductUpdateTest(_Base):
    def test_unchanged_over_cap_price_stock_still_editable(self):
        product = self.product(stock=5)
        self.raw_update(
            "products", product["id"],
            price_vnd=2_000_000_000_000, stock=2_000_000)
        # Form sửa gửi lại nguyên giá/tồn đang thấy kèm tên mới.
        updated = services.update_product(self.conn, product["id"], {
            "name": "Nước khoáng", "price_vnd": 2_000_000_000_000,
            "stock": 2_000_000, "is_active": False,
            "expected_version": product["version"]})
        self.assertEqual(updated["name"], "Nước khoáng")
        self.assertEqual(updated["price_vnd"], 2_000_000_000_000)
        self.assertEqual(updated["stock"], 2_000_000)
        self.assertEqual(updated["is_active"], 0)
        # Đặt giá trị MỚI vượt trần khác giá trị cũ vẫn bị chặn.
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "price_vnd": 3_000_000_000_000})
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "stock": 3_000_000})
        # Hạ về trong trần thì được.
        updated = services.update_product(self.conn, product["id"], {
            "price_vnd": 10000, "stock": 5})
        self.assertEqual(
            (updated["price_vnd"], updated["stock"]), (10000, 5))


class GarbageProductVersionTest(_Base):
    def test_sale_after_garbage_version_blocks_stale_form(self):
        product = self.product(stock=5)
        product = services.update_product(
            self.conn, product["id"], {"stock": 5})
        self.assertEqual(product["version"], 1)
        # Form cũ mở ở version 1; version lưu bị hỏng thành -5 rồi
        # quầy khác bán 1: version không được quay về đúng 1.
        self.raw_update("products", product["id"], version=-5)
        services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1})
        got = services.get_product(self.conn, product["id"])
        self.assertEqual(got["stock"], 4)
        self.assertNotEqual(got["version"], 1)
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "stock": 5, "expected_version": 1})
        self.assertEqual(
            services.get_product(self.conn, product["id"])["stock"], 4)

    def test_garbage_version_reopen_and_direct_update(self):
        product = self.product(stock=5)
        self.raw_update("products", product["id"], version="abc")
        self.conn.close()
        self.conn = init_db(self.db_path)
        got = services.get_product(self.conn, product["id"])
        self.assertNotIn(got["version"], (0, 1))
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "stock": 9, "expected_version": 1})
        # Sửa trực tiếp khi version rác lúc app đang chạy cũng không
        # ghi lại 1 cho form cũ lọt qua sau đó.
        other = self.product(name="Trà", stock=5)
        other = services.update_product(
            self.conn, other["id"], {"stock": 5})
        self.assertEqual(other["version"], 1)
        self.raw_update("products", other["id"], version=-5)
        updated = services.update_product(self.conn, other["id"], {
            "stock": 6, "expected_version": 0})
        self.assertNotEqual(updated["version"], 1)
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, other["id"], {
                "stock": 5, "expected_version": 1})


class InvisibleProductNameTest(_Base):
    def test_invisible_name_does_not_block_fallback_name(self):
        product = self.product(name="Water", stock=5)
        self.raw_update(
            "products", product["id"], name="\u200b\u202e")
        created = self.product(name="Sản phẩm không tên", stock=1)
        self.assertEqual(created["name"], "Sản phẩm không tên")

    def test_cancel_does_not_merge_into_fallback_name_product(self):
        old = self.product(name="Water", stock=5)
        sale = services.create_sale(
            self.conn, {"product_id": old["id"], "quantity": 2})
        services.delete_product(self.conn, old["id"])
        candidate = self.product(name="Sản phẩm không tên", stock=7)
        self.raw_update(
            "products", old["id"], name="\u200b\u202e")
        services.cancel_sale(self.conn, sale["id"])
        # Tồn hoàn về dòng cũ được khôi phục, không gộp sang sản
        # phẩm khác chỉ vì nhãn dự phòng hiển thị giống nhau.
        self.assertEqual(
            services.get_product(self.conn, candidate["id"])["stock"], 7)
        listed = {item["id"]: item
                  for item in services.list_products(self.conn)}
        self.assertEqual(listed[old["id"]]["stock"], 5)


class GarbageSaleQuantityTest(_Base):
    def test_garbage_quantity_lists_and_cancels_as_one(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": "Member129", "phone": "0900012901"})
        for raw_quantity in ("abc", -2, 0, "2.5"):
            with self.subTest(quantity=raw_quantity):
                product = self.product(
                    name=f"Nước {raw_quantity}", stock=5)
                sale = services.create_sale(self.conn, {
                    "product_id": product["id"], "quantity": 1,
                    "member_id": member["id"]})
                self.assertEqual(
                    services.get_product(
                        self.conn, product["id"])["stock"], 4)
                self.raw_update(
                    "sales", sale["id"], quantity=raw_quantity)
                listed = next(
                    item for item in services.list_sales(self.conn)
                    if item["id"] == sale["id"])
                self.assertEqual(listed["quantity"], 1)
                detail = services.member_detail(self.conn, member["id"])
                shown = next(
                    item for item in detail["sales"]
                    if item["id"] == sale["id"])
                self.assertEqual(shown["quantity"], 1)
                services.cancel_sale(self.conn, sale["id"])
                self.assertEqual(
                    services.get_product(
                        self.conn, product["id"])["stock"], 5)


class ExpenseTextLengthTest(_Base):
    def test_category_length_measured_after_normalize(self):
        # Ligature ﬁ nở thành "fi" khi chuẩn hóa: 60 ký tự gốc
        # thành danh mục 120 ký tự, vượt trần 100 phải báo lỗi.
        with self.assertRaises(services.GymError):
            services.create_expense(self.conn, {
                "category": "ﬁ" * 60, "amount_vnd": 1000,
                "spent_on": TODAY.isoformat()})
        # Khoảng trắng thừa gộp lại chỉ còn "Điện nước": không báo
        # quá dài oan vì độ dài gốc kèm khoảng trắng.
        expense = services.create_expense(self.conn, {
            "category": "Điện" + " " * 120 + "nước",
            "amount_vnd": 1000, "spent_on": TODAY.isoformat()})
        self.assertEqual(expense["category"], "Điện nước")

    def test_note_length_measured_after_normalize(self):
        with self.assertRaises(services.GymError):
            services.create_expense(self.conn, {
                "category": "Điện", "amount_vnd": 1000,
                "spent_on": TODAY.isoformat(), "note": "ﬁ" * 600})


if __name__ == "__main__":
    unittest.main()
