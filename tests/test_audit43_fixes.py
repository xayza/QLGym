"""Vòng 43: DB/migration/sao lưu/hiệu năng.

Lỗi tái hiện trước khi sửa:
- Backfill bonus_days_applied + snapshot tên khuyến mại/sản phẩm chạy lại
  MỖI lần mở app: sửa khuyến mại giảm % thành tặng ngày rồi khởi động lại
  thì gói cũ tự hiện "+30 ngày" dù ngày hết hạn không đổi; snapshot trống
  bị điền tên MỚI sau khi đổi tên chương trình/sản phẩm.
- raw_payload dạng list (hoặc khóa ảnh viết hoa) chứa Base64 không được
  tách ra file khi migrate, chuỗi hàng MB nằm mãi trong DB.
- File faces/<hash>.jpg rỗng/hỏng sẵn có (ghi dở lần trước) được tin luôn:
  persist trả đường dẫn nhưng ảnh vỡ vĩnh viễn.
- database_health đếm cả file không phải ảnh trong faces/; optimize xóa
  ảnh còn tham chiếu khi đường dẫn có dấu chấm cuối câu.
"""
from __future__ import annotations

import base64
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from app import services
from app.db import database_health, init_db, optimize_database, persist_face_image

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100
PNG_URI = "data:image/png;base64," + base64.b64encode(PNG).decode()
JPG = b"\xff\xd8\xff\xe0" + b"y" * 50
JPG_URI = "data:image/jpeg;base64," + base64.b64encode(JPG).decode()


class Audit43Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class BackfillOnceTest(Audit43Base):
    def test_bonus_backfill_not_rerun_after_promotion_edit(self):
        member = services.create_member(self.conn, {"full_name": "A", "phone": "0901000001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {
            "name": "Giảm 10", "start_date": "2020-01-01", "end_date": "2099-01-01",
            "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all",
        })
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"], "promotion_id": promo["id"],
        })
        self.assertEqual(sub["bonus_days_applied"], 0)
        services.update_promotion(self.conn, promo["id"], {
            "name": "Tặng 30", "start_date": "2020-01-01", "end_date": "2099-01-01",
            "benefit_type": "bonus_days", "bonus_days": 30, "applies_to": "all",
        })
        self.conn.commit()
        self.reopen()
        after = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(after["bonus_days_applied"], 0)
        self.assertEqual(after["promotion_name"], "Giảm 10")
        self.assertEqual(after["end_date"], sub["end_date"])

    def test_legacy_bonus_column_backfills_once(self):
        member = services.create_member(self.conn, {"full_name": "A", "phone": "0901000001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {
            "name": "Tặng 7", "start_date": "2020-01-01", "end_date": "2099-01-01",
            "benefit_type": "bonus_days", "bonus_days": 7, "applies_to": "all",
        })
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"], "promotion_id": promo["id"],
        })
        self.conn.execute("ALTER TABLE subscriptions DROP COLUMN bonus_days_applied")
        self.conn.commit()
        self.reopen()
        after = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(after["bonus_days_applied"], 7)

    def test_snapshot_not_refilled_with_new_name_on_reopen(self):
        member = services.create_member(self.conn, {"full_name": "A", "phone": "0901000001"})
        plan = services.create_plan(self.conn, {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {
            "name": "Tên cũ", "start_date": "2020-01-01", "end_date": "2099-01-01",
            "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all",
        })
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"], "promotion_id": promo["id"],
        })
        product = services.create_product(self.conn, {"name": "Nước cũ", "price_vnd": 10000, "stock": 5})
        services.create_sale(self.conn, {"product_id": product["id"], "quantity": 1})
        # Snapshot trống (dữ liệu nhập tay/đời cũ đã qua một lần migrate):
        # mở lại app không được điền tên hiện tại vào lịch sử.
        self.conn.execute("UPDATE subscriptions SET promotion_name_snapshot = ''")
        self.conn.execute("UPDATE invoices SET promotion_name_snapshot = ''")
        self.conn.execute("UPDATE sales SET product_name_snapshot = ''")
        self.conn.commit()
        services.update_promotion(self.conn, promo["id"], {
            "name": "Tên mới", "start_date": "2020-01-01", "end_date": "2099-01-01",
            "benefit_type": "discount_percent", "discount_value": 10, "applies_to": "all",
        })
        services.update_product(self.conn, product["id"], {"name": "Nước mới"})
        self.conn.commit()
        self.reopen()
        row = self.conn.execute(
            "SELECT promotion_name_snapshot FROM subscriptions WHERE id = ?", (sub["id"],)
        ).fetchone()
        self.assertEqual(row[0], "")
        sale_row = self.conn.execute("SELECT product_name_snapshot FROM sales").fetchone()
        self.assertEqual(sale_row[0], "")


class InlineImageMigrationTest(Audit43Base):
    def test_list_payload_and_case_variant_keys_externalized(self):
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result, raw_payload) VALUES ('X', 'rejected', ?)",
            (json.dumps([{"avatar": PNG_URI}]),),
        )
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result, raw_payload) VALUES ('Y', 'rejected', ?)",
            (json.dumps({"data": {"Avatar": PNG_URI, "IMAGE": PNG_URI}}),),
        )
        self.conn.commit()
        self.reopen()
        payloads = [r[0] for r in self.conn.execute("SELECT raw_payload FROM face_events ORDER BY id")]
        for payload in payloads:
            self.assertNotIn("data:image/", payload)
            self.assertIn("/faces/", payload)


class PersistFaceImageTest(Audit43Base):
    def test_empty_or_corrupt_existing_file_rewritten(self):
        db_dir = Path(self.tmp.name)
        digest = hashlib.sha256(JPG).hexdigest()[:20]
        faces = db_dir / "faces"
        faces.mkdir(exist_ok=True)
        target = faces / f"{digest}.jpg"
        target.write_bytes(b"")
        url = persist_face_image(JPG_URI, db_dir)
        self.assertEqual(url, f"/faces/{digest}.jpg")
        self.assertEqual(target.read_bytes(), JPG)
        # Hỏng cùng kích thước cũng phải ghi lại đúng nội dung theo hash.
        target.write_bytes(b"z" * len(JPG))
        persist_face_image(JPG_URI, db_dir)
        self.assertEqual(target.read_bytes(), JPG)


class HealthOptimizeTest(Audit43Base):
    def test_health_counts_only_images_and_optimize_keeps_referenced(self):
        db_dir = Path(self.tmp.name)
        faces = db_dir / "faces"
        faces.mkdir(exist_ok=True)
        (faces / "readme.txt").write_text("x")
        (faces / "keep.jpg").write_bytes(JPG)
        (faces / "orphan.jpg").write_bytes(JPG)
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path) VALUES ('HV1', 'A', '0901000001', '/faces/keep.jpg.')"
        )
        self.conn.commit()
        health = database_health(self.conn)
        self.assertEqual(health["faces_count"], 2)
        result = optimize_database(self.conn)
        self.assertTrue((faces / "keep.jpg").is_file())
        self.assertFalse((faces / "orphan.jpg").exists())
        self.assertGreaterEqual(result["removed_orphan_files"], 1)


if __name__ == "__main__":
    unittest.main()
