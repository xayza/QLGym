"""Vòng rà soát 50 — hội viên/hồ sơ sâu.

AT1 mã hội viên trùng SĐT người khác (và ngược lại SĐT trùng mã người
khác) làm quét mặt nhận nhầm người, mã chứa khoảng trắng/ký tự lạ vẫn
lưu; AT2 danh sách hội viên không xét cửa sổ bảo lưu trong lịch sử nên
trạng thái lệch hồ sơ; AT3 khôi phục/list chỉ số id khổng lồ vỡ
OverflowError; AT4 avatar_path dạng /faces/../ hoặc chứa dấu ngoặc vẫn
lưu nguyên; AT5 chỉ số cơ thể nhận "1_0"/"1e2" và từ chối thập phân
phẩy kiểu Việt "70,5"; AT6 lượt đang trong phòng cũ hơn 300 lượt gần
nhất biến mất khỏi danh sách ra vào (nút Check-out/đếm đóng cửa sai);
AT7 ảnh mặt từ lượt quét/gắn mã mặt không tăng version nên form sửa cũ
ghi đè mất ảnh mới.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db, persist_face_image


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit50.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, phone: str | None = None, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member {self.seq}",
            "phone": phone or f"09000050{self.seq:02d}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)


class CodePhoneCollisionTest(_Base):
    def test_code_equal_other_phone_rejected(self):
        self.member(phone="0901111111")
        with self.assertRaises(services.GymError):
            self.member(phone="0902222222", code="0901111111")

    def test_phone_equal_other_code_rejected_create_and_update(self):
        self.member(phone="0901111111", code="0902222222")
        with self.assertRaises(services.GymError):
            self.member(phone="0902222222")
        other = self.member(phone="0903333333")
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, other["id"], {"phone": "0902222222"})

    def test_code_charset(self):
        for bad in ("HV 777", "HV/777", "HV\n777", "-HV777", "HV.777"):
            with self.subTest(code=bad):
                with self.assertRaises(services.GymError):
                    self.member(code=bad)
        ok = self.member(code="HV-777_A")
        self.assertEqual(ok["code"], "HV-777_A")

    def test_restore_blocked_when_code_now_collides_with_phone(self):
        a = self.member(phone="0901111111", code="0902222222")
        services.delete_member(self.conn, a["id"])
        self.member(phone="0902222222")
        with self.assertRaises(services.GymError):
            services.restore_member(self.conn, a["id"])

    def test_own_code_equal_own_phone_allowed(self):
        m = self.member(phone="0904444444", code="0904444444")
        found = services.resolve_face_member(self.conn, {"code": "0904444444"})
        self.assertEqual(found["id"], m["id"])


class BatchFrozenHistoryTest(_Base):
    def test_list_status_matches_profile_for_history_freeze(self):
        today = date.today()
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 6})
        m = self.member()
        sub = services.create_subscription(
            self.conn,
            {"member_id": m["id"], "plan_id": plan["id"],
             "start_date": today.isoformat(), "promotion_id": None},
        )
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], m["id"], (today - timedelta(days=1)).isoformat(),
             (today + timedelta(days=5)).isoformat()),
        )
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, m["id"])["status"], "frozen")
        listed = services.list_members(self.conn, m["full_name"])
        self.assertEqual(listed[0]["status"], "frozen")
        self.assertIsNone(listed[0]["active_subscription"])


class HugeIdTest(_Base):
    def test_restore_and_measurements_huge_id(self):
        with self.assertRaises(services.GymError):
            services.restore_member(self.conn, 10**30)
        with self.assertRaises(services.GymError):
            services.restore_member(self.conn, True)
        with self.assertRaises(services.GymError):
            services.list_measurements(self.conn, 10**30)


class AvatarPathTest(_Base):
    def test_junk_avatar_paths_dropped(self):
        base = Path(self.tmp.name)
        for bad in (
            "/faces/../app.db",
            '/faces/x.jpg" onerror="alert(1)',
            "/faces/sub/x.jpg",
            "https://example.com/x y.jpg",
            'https://example.com/x".jpg',
            "https://example.com\\x.jpg",
        ):
            with self.subTest(avatar=bad):
                self.assertEqual(persist_face_image(bad, base), "")
        self.assertEqual(
            persist_face_image("/faces/abc123.jpg", base), "/faces/abc123.jpg")
        self.assertEqual(
            persist_face_image("https://example.com/face.jpg?v=1&x=2", base),
            "https://example.com/face.jpg?v=1&x=2",
        )


class MeasurementParseTest(_Base):
    def test_measurement_number_forms(self):
        m = self.member()
        for bad in ("1_0", "1e2", "nan", "inf", "0x10"):  # 70kg hợp lệ từ vòng 230
            with self.subTest(weight=bad):
                with self.assertRaises(services.GymError):
                    services.add_measurement(self.conn, m["id"], {"weight_kg": bad})
        services.add_measurement(self.conn, m["id"], {"weight_kg": "70,5", "height_cm": "170"})
        rows = services.list_measurements(self.conn, m["id"])
        self.assertEqual(rows[0]["weight_kg"], 70.5)


class OpenCheckinBeyondLimitTest(_Base):
    def test_open_checkin_included_beyond_300_recent(self):
        today = date.today()
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 6})
        inside = self.member()
        services.create_subscription(
            self.conn,
            {"member_id": inside["id"], "plan_id": plan["id"],
             "start_date": today.isoformat(), "promotion_id": None},
        )
        open_row = services.check_in(self.conn, {"member_id": inside["id"]})
        # 305 lượt ra vào mới hơn của người khác đẩy lượt mở ra khỏi 300.
        other = self.member()
        for i in range(305):
            self.conn.execute(
                "INSERT INTO checkins(member_id, source, result, checkin_at, checkout_at)"
                " VALUES (?, 'manual', 'accepted',"
                " datetime('now', ?), datetime('now', ?))",
                (other["id"], f"+{i + 1} seconds", f"+{i + 2} seconds"),
            )
        self.conn.commit()
        ids = [c["id"] for c in services.list_checkins(self.conn)]
        self.assertIn(open_row["id"], ids)


class VersionBumpTest(_Base):
    def test_face_code_and_scan_avatar_bump_version(self):
        m = self.member()
        v0 = m["version"]
        updated = services.set_member_face_code(
            self.conn, m["id"], {"external_member_id": "FACE50"})
        self.assertEqual(updated["version"], v0 + 1)
        with self.assertRaises(services.GymError):
            services.update_member(
                self.conn, m["id"],
                {"full_name": "Tên cũ", "expected_version": v0})

        m2 = self.member(trial_days=3)
        v2 = m2["version"]
        result = services.face_scan(
            self.conn,
            {"identifier": m2["code"], "image": "https://example.com/face50.jpg"},
        )
        self.assertTrue(result["accepted"], result)
        after = services.get_member(self.conn, m2["id"])
        self.assertEqual(after["avatar_path"], "https://example.com/face50.jpg")
        self.assertEqual(after["version"], v2 + 1)


if __name__ == "__main__":
    unittest.main()
