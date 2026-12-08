"""Vòng 17: Tối ưu máy yếu, tách ảnh mặt Base64 ra file nhẹ, truy vấn gộp N+1,
poll tăng dần since_id, sao lưu xoay vòng tự động và lọc đúng hội viên 14+ ngày chưa đến.
"""
from __future__ import annotations

import base64
import json
import tempfile
import time
import unittest
from datetime import timedelta
from pathlib import Path

from app import services
from app.db import auto_backup_db, database_health, init_db, optimize_database


TINY_JPEG_B64 = (
    "data:image/jpeg;base64,"
    + base64.b64encode(b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"X" * 4096 + b"\xff\xd9").decode("ascii")
)


class LowSpecAndDataOptimizationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test17.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_base64_face_images_externalized_to_files(self) -> None:
        member = services.create_member(
            self.conn,
            {"full_name": "Sơn Kiểm Thử", "phone": "0911222333", "avatar_path": TINY_JPEG_B64},
        )
        self.assertTrue(member["avatar_path"].startswith("/faces/"))
        self.assertLess(len(member["avatar_path"]), 50)
        saved_file = Path(self.tmp.name) / "faces" / Path(member["avatar_path"]).name
        self.assertTrue(saved_file.is_file())

        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        services.face_scan(self.conn, {"external_member_id": member["code"], "attenImage": TINY_JPEG_B64})
        raw = self.conn.execute("SELECT raw_payload FROM face_events ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertNotIn("data:image/", raw)
        parsed = json.loads(raw)
        self.assertTrue(parsed["attenImage"].startswith("/faces/"))

    def test_batch_list_members_matches_enrich_member_and_fast_for_400_members(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        for i in range(400):
            m = services.create_member(self.conn, {"full_name": f"Hội Viên {i:03d}", "phone": f"0987000{i:03d}"})
            if i % 3 == 0:
                services.create_subscription(self.conn, {"member_id": m["id"], "plan_id": plan["id"]})
        t0 = time.monotonic()
        listed = services.list_members(self.conn)
        elapsed = time.monotonic() - t0
        self.assertEqual(len(listed), 400)
        self.assertLess(elapsed, 0.8, f"400 hội viên trên máy yếu phải trả nhanh dưới 0.8s, thực tế {elapsed:.2f}s")
        for sample in (listed[0], listed[1], listed[2], listed[-1]):
            single = services.get_member(self.conn, sample["id"])
            self.assertEqual(sample["status"], single["status"])
            self.assertEqual(sample["debt_vnd"], single["debt_vnd"])
            self.assertEqual(sample["face_code"], single["face_code"])

    def test_incremental_face_events_since_id(self) -> None:
        m = services.create_member(self.conn, {"full_name": "Quét Nhanh", "phone": "0911000111"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": m["id"], "plan_id": plan["id"]})
        services.face_scan(self.conn, {"external_member_id": m["code"]})
        initial = services.list_face_events(self.conn)
        self.assertEqual(len(initial), 1)
        last_id = initial[0]["id"]
        self.assertEqual(services.list_face_events(self.conn, since_id=last_id), [])
        services.face_scan(self.conn, {"external_member_id": "FACE-STRANGER-1"})
        delta = services.list_face_events(self.conn, since_id=last_id)
        self.assertEqual(len(delta), 1)
        self.assertEqual(delta[0]["external_member_id"], "FACE-STRANGER-1")

    def test_at_risk_excludes_brand_new_member_without_checkin(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 3})
        new_m = services.create_member(self.conn, {"full_name": "Mới Đăng Ký Hôm Nay", "phone": "0911000222"})
        services.create_subscription(self.conn, {"member_id": new_m["id"], "plan_id": plan["id"]})

        old_m = services.create_member(self.conn, {"full_name": "Đăng Ký 20 Ngày Chưa Tập", "phone": "0911000333"})
        twenty_days_ago = (services.today() - timedelta(days=20)).isoformat()
        services.create_subscription(
            self.conn, {"member_id": old_m["id"], "plan_id": plan["id"], "start_date": twenty_days_ago}
        )

        report = services.report_summary(self.conn)
        at_risk_ids = {r["id"] for r in report["at_risk"]}
        self.assertNotIn(new_m["id"], at_risk_ids)
        self.assertIn(old_m["id"], at_risk_ids)

    def test_database_health_optimize_and_backup_rotation(self) -> None:
        backups_dir = Path(self.tmp.name) / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        for d in ("2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"):
            (backups_dir / f"qlgym-{d}.db").write_bytes(b"old")
        dest = auto_backup_db(self.db_path, keep_days=3, force=True)
        self.assertIsNotNone(dest)
        remaining = sorted(backups_dir.glob("qlgym-*.db"))
        self.assertEqual(len(remaining), 3)

        res = optimize_database(self.conn)
        self.assertEqual(res["health"]["integrity"], "ok")
        health = database_health(self.conn)
        self.assertGreater(health["db_size_kb"], 0)

    def test_face_scan_explicit_checkout_direction(self) -> None:
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        m = services.create_member(self.conn, {"full_name": "Test Checkout", "phone": "0988777666"})
        services.create_subscription(self.conn, {"member_id": m["id"], "plan_id": plan["id"]})

        in_res = services.face_scan(self.conn, {"external_member_id": m["code"]})
        self.assertEqual(in_res["action"], "checkin")

        # Without direction='checkout', immediate re-scan within 30s is debounced as duplicate
        dup_res = services.face_scan(self.conn, {"external_member_id": m["code"]})
        self.assertEqual(dup_res["action"], "duplicate")

        # With direction='checkout', immediate checkout succeeds and closes the session
        out_res = services.face_scan(self.conn, {"external_member_id": m["code"], "direction": "checkout"})
        self.assertEqual(out_res["action"], "checkout")
        self.assertIsNotNone(out_res["checkin"]["checkout_at"])


if __name__ == "__main__":
    unittest.main()
