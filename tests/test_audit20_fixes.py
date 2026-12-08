"""Vòng 20: dữ liệu Base64 cũ lồng/hỏng JSON, sao lưu tên ngày lạ,
đồng bộ DAHAHI direction + avatar inline, at_risk bảo lưu chồng nhau."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path

from app import services
from app.db import auto_backup_db, init_db

JPEG = "data:image/jpeg;base64," + base64.b64encode(
    b"\xff\xd8\xff\xe0" + b"X" * 3000 + b"\xff\xd9"
).decode()


class Audit20Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test20.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_plan(self, phone: str = "0900000020"):
        member = services.create_member(self.conn, {"full_name": "Vòng 20", "phone": phone})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        return member

    def test_old_nested_and_broken_json_inline_images_externalized_on_reopen(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Cũ", "phone": "0900000021"})
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id, result, raw_payload) VALUES (?,?,?,?)",
            (member["id"], member["code"], "rejected", json.dumps({"data": {"attenImage": JPEG}})),
        )
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id, result, raw_payload) VALUES (?,?,?,?)",
            (member["id"], member["code"], "rejected", '{"attenImage": "' + JPEG),
        )
        self.conn.commit()
        self.conn.close()
        self.conn = init_db(self.db_path)
        payloads = [r[0] for r in self.conn.execute("SELECT raw_payload FROM face_events ORDER BY id")]
        for payload in payloads:
            self.assertNotIn("data:image/", payload)
            self.assertLess(len(payload), 300)
        self.assertIn("/faces/", payloads[0])

    def test_backup_invalid_or_future_date_names_do_not_prune_today(self) -> None:
        self.conn.close()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        for name in ("qlgym-2026-13-99.db", "qlgym-9999-12-31.db"):
            (backups / name).write_bytes(b"junk")
        dest = auto_backup_db(self.db_path, keep_days=1, force=True)
        self.assertIsNotNone(dest)
        self.assertTrue(dest.exists(), "bản sao lưu hôm nay bị file tên ngày lạ đẩy ra xóa")
        self.assertTrue((backups / "qlgym-9999-12-31.db").exists())
        self.conn = init_db(self.db_path)

    def test_dahahi_sync_direction_and_avatar_externalized(self) -> None:
        member = self._member_with_plan()
        now = datetime.now()
        summary = services.import_dahahi_records(
            self.conn,
            [{
                "external_member_id": member["code"],
                "attenTime": now.strftime("%Y-%m-%d %H:%M:%S"),
                "direction": "checkout",
                "attenImage": JPEG,
                "id": "dir-out-1",
            }],
        )
        self.assertEqual(summary["rejected"], 1)
        self.assertEqual(summary["checkin"], 0)
        open_count = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL", (member["id"],)
        ).fetchone()[0]
        self.assertEqual(open_count, 0)
        avatar = self.conn.execute(
            "SELECT avatar_path FROM members WHERE id = ?", (member["id"],)
        ).fetchone()[0]
        self.assertTrue(avatar.startswith("/faces/"), avatar[:40])

        # Vào thật, rồi sync direction=checkin khi đang trong phòng: duplicate, không check-out.
        t_in = (now - timedelta(seconds=120)).strftime("%Y-%m-%d %H:%M:%S")
        services.import_dahahi_records(
            self.conn,
            [{"external_member_id": member["code"], "attenTime": t_in, "id": "dir-in-1"}],
        )
        summary = services.import_dahahi_records(
            self.conn,
            [{
                "external_member_id": member["code"],
                "attenTime": now.strftime("%Y-%m-%d %H:%M:%S"),
                "direction": "checkin",
                "id": "dir-in-2",
            }],
        )
        self.assertEqual(summary["duplicate"], 1)
        self.assertEqual(summary["checkout"], 0)
        open_count = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL", (member["id"],)
        ).fetchone()[0]
        self.assertEqual(open_count, 1)

    def test_at_risk_overlapping_freeze_windows_not_double_excused(self) -> None:
        member = self._member_with_plan("0900000022")
        today = date.today()
        start = (today - timedelta(days=60)).isoformat()
        end = (today + timedelta(days=60)).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE member_id = ?",
            (start, end, member["id"]),
        )
        # Gói thứ hai cùng cửa sổ bảo lưu chồng khít gói thứ nhất.
        plan_id = self.conn.execute("SELECT plan_id FROM subscriptions WHERE member_id = ?", (member["id"],)).fetchone()[0]
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date, end_date, status) VALUES (?,?,?,?, 'active')",
            (member["id"], plan_id, start, end),
        )
        frozen_from = (today - timedelta(days=25)).isoformat()
        frozen_until = (today - timedelta(days=16)).isoformat()  # 10 ngày
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ? WHERE member_id = ?",
            (frozen_from, frozen_until, member["id"]),
        )
        last = (today - timedelta(days=30)).strftime("%Y-%m-%d 08:00:00")
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at, result, source) VALUES (?,?,?,?, 'face')",
            (member["id"], services._to_utc_text(last), services._to_utc_text(last), "accepted"),
        )
        self.conn.commit()
        report = services.report_summary(self.conn)
        at_risk_ids = {r["id"] for r in report["at_risk"]}
        # Vắng 30 ngày, bảo lưu thật 10 ngày (chồng nhau không tính đôi) -> còn 20 ngày, phải liệt kê.
        self.assertIn(member["id"], at_risk_ids)


if __name__ == "__main__":
    unittest.main()
