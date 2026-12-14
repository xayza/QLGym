"""Vòng 246 — báo cáo/chi phí: sửa chi phí gõ sai tại chỗ (admin),
không phải xóa rồi tạo lại mất dấu vết."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class Audit246ExpenseTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "t.db")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_update_expense(self):
        expense = services.create_expense(self.conn, {
            "spent_on": date.today().isoformat(), "category": "Điện",
            "amount_vnd": 100000, "note": ""})
        updated = services.update_expense(self.conn, expense["id"], {
            "spent_on": date.today().isoformat(), "category": "Điện nước",
            "amount_vnd": 120000, "note": "sửa số tiền"})
        self.assertEqual(updated["amount_vnd"], 120000)
        self.assertEqual(updated["category"], "Điện nước")
        rows = services.list_expenses(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["amount_vnd"], 120000)

    def test_update_expense_validation(self):
        expense = services.create_expense(self.conn, {
            "spent_on": date.today().isoformat(), "category": "Điện",
            "amount_vnd": 100000})
        with self.assertRaises(services.GymError):
            services.update_expense(self.conn, expense["id"], {
                "spent_on": (date.today() + timedelta(days=1)).isoformat(),
                "category": "Điện", "amount_vnd": 100000})
        with self.assertRaises(services.GymError):
            services.update_expense(self.conn, 999999, {
                "spent_on": date.today().isoformat(),
                "category": "Điện", "amount_vnd": 100000})
        # Lỗi không ghi đè dữ liệu cũ.
        self.assertEqual(services.list_expenses(self.conn)[0]["amount_vnd"],
                         100000)


if __name__ == "__main__":
    unittest.main()
