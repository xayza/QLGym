"""Vòng rà soát 5: hành trình lễ tân, hiệu năng, seed, nhật ký, biên nhận."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


def load_seed_module(db_path: Path):
    os.environ["QLGYM_DB"] = str(db_path)
    spec = importlib.util.spec_from_file_location("seed_test_members", APP_DIR / "seed_test_members.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def make_member_with_plan(self, phone="0901000001", price=300000, months=1):
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn An", "phone": phone})
        plan = services.create_plan(self.conn, {"duration_months": months, "price_vnd": price})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        return member, plan, sub

    def audit_rows(self, action: str):
        return self.conn.execute(
            "SELECT * FROM audit_logs WHERE action = ? ORDER BY id", (action,)
        ).fetchall()


@unittest.skipUnless((Path(__file__).resolve().parent.parent / 'seed_test_members.py').exists(), 'seed mẫu đã gỡ khỏi bản giao khách 2026-12-13')
class SeedIdempotencyTest(unittest.TestCase):
    """Chạy seed 2 lần liên tiếp không được trùng khuyến mại/sản phẩm."""

    def test_seed_twice_no_duplicates(self):
        old_db = os.environ.get("QLGYM_DB")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "seed.db"
                module = load_seed_module(db_path)
                module.main()
                module.main()
                conn = init_db(db_path)
                try:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM promotions").fetchone()[0], 3)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0], 1)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM sales").fetchone()[0], 1)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 8)
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0], 4)
                finally:
                    conn.close()
        finally:
            if old_db is None:
                os.environ.pop("QLGYM_DB", None)
            else:
                os.environ["QLGYM_DB"] = old_db


class AuditActorTest(ServiceTest):
    """Nhật ký phải ghi đúng người làm: sửa/xóa/khôi phục hội viên, đổi gói."""

    def test_update_member_audit_records_actor(self):
        member, _, _ = self.make_member_with_plan()
        services.update_member(self.conn, member["id"], {"full_name": "Nguyễn Văn An", "phone": "0901000001"}, user_id=1)
        rows = self.audit_rows("update_member")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], 1)

    def test_delete_member_audit_records_actor(self):
        member = services.create_member(self.conn, {"full_name": "Xóa Test", "phone": "0901000002"})
        services.delete_member(self.conn, member["id"], user_id=1)
        rows = self.audit_rows("delete_member")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], 1)

    def test_restore_member_audit_records_actor(self):
        member = services.create_member(self.conn, {"full_name": "Khôi Phục Test", "phone": "0901000003"})
        services.delete_member(self.conn, member["id"], user_id=1)
        services.restore_member(self.conn, member["id"], user_id=1)
        rows = self.audit_rows("restore_member")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], 1)

    def test_change_subscription_audited(self):
        member, plan, sub = self.make_member_with_plan()
        plan2 = services.create_plan(self.conn, {"duration_months": 3, "price_vnd": 800000})
        services.change_subscription(self.conn, sub["id"], {"plan_id": plan2["id"]}, user_id=1)
        rows = self.audit_rows("change_subscription")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_id"], 1)


if __name__ == "__main__":
    unittest.main()
