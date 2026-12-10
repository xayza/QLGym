"""Vòng rà soát 80 — hội viên/hồ sơ sâu lần ba.

CI1 chữ vô hình/đảo chiều trong tên/giới tính/địa chỉ/ghi chú/mã mặt/
ghi chú chỉ số và avatar URL lưu nguyên; avatar /faces/ mất file thay
mất ảnh tốt.
CI2 SĐT +84 kèm số 0 đầu (hoặc 0084, chữ số toàn giác) thành số khác,
trùng người với dạng 0xxxxxxxxx; tìm kiếm dạng đó cũng không ra.
CI3 hồ sơ sập vì thanh toán mồ côi, chỉ số/buổi tập/ngày gói đời cũ
dạng rác; snapshot tên gói toàn khoảng trắng hiện dòng trống.
CI4 bảo lưu của gói đã hết hạn/chưa bắt đầu vẫn báo đang bảo lưu; gói
mà gói tập bị xóa cứng (mồ côi) báo hết hạn, không check-in được dù
snapshot còn và xóa hội viên bị chặn vì gói còn hiệu lực.
CI5 is_locked đời cũ 'false'/2 báo khóa oan hoặc không sửa được hồ sơ;
sửa từng phần bị trường cũ rác (email/ngày sinh/giới tính/ghi chú)
chặn; đổi mã hội viên qua API bị bỏ qua lặng lẽ.
CI6 đổi mã mặt xong vẫn báo "Đã nhận mặt" dù mã mới chưa từng quét.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db, normalize_phone


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit80.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def reopen(self) -> None:
        self.conn.close()
        self.conn = init_db(self.db_path)

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Member80 {self.seq}",
                   "phone": f"09000080{self.seq:02d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def plan(self):
        self.seq += 1
        return services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 1 + self.seq})


class InvisibleTextTest(_Base):
    def test_invisible_member_text_rejected(self):
        for extra in (
            {"full_name": "\u200b\u200b"},
            {"full_name": "An\u202e123"},
            {"full_name": "\u0301"},
            {"gender": "\u200b"},
            {"address": "\u202eabc"},
            {"note": "a\u200bb"},
            {"face_external_id": "FACE\u200b1"},
            {"face_external_id": "FACE\u202e1"},
        ):
            with self.subTest(extra=extra):
                with self.assertRaises(services.GymError):
                    self.member(**extra)

    def test_set_face_code_invisible_rejected(self):
        member = self.member()
        with self.assertRaises(services.GymError):
            services.set_member_face_code(
                self.conn, member["id"], {"external_member_id": "FACE\u200b9"})

    def test_measurement_note_control_rejected(self):
        member = self.member()
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, member["id"], {"weight_kg": 70, "note": "a\x00b"})

    def test_avatar_invisible_url_and_missing_file(self):
        member = self.member(avatar_path="https://example.com/a.jpg")
        updated = services.update_member(self.conn, member["id"], {
            "avatar_path": "https://example.com/\u200ba.jpg"})
        self.assertEqual(updated["avatar_path"], "https://example.com/a.jpg")
        updated = services.update_member(self.conn, member["id"], {
            "avatar_path": "/faces/missing-xyz.jpg"})
        self.assertEqual(updated["avatar_path"], "https://example.com/a.jpg")
        created = self.member(avatar_path="/faces/missing-xyz.jpg")
        self.assertEqual(created["avatar_path"], "")


class PhoneNormalizeTest(_Base):
    def test_country_code_with_trunk_zero(self):
        for raw in ("+84 0901234567", "0084901234567", "0084 0901234567",
                    "+84901234567", "84901234567", "０９０１２３４５６７"):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_phone(raw), "0901234567")

    def test_duplicate_and_search_country_code_trunk(self):
        member = self.member(phone="0901234567")
        with self.assertRaises(services.GymError):
            self.member(phone="+84 0901234567")
        found = services.list_members(self.conn, "+84 0901234567")
        self.assertEqual([m["id"] for m in found], [member["id"]])

    def test_legacy_stored_trunk_phone_normalized_on_open(self):
        member = self.member(phone="0901234567")
        self.conn.execute("UPDATE members SET phone = '00901234567' WHERE id = ?",
                          (member["id"],))
        self.conn.commit()
        self.reopen()
        self.assertEqual(services.get_member(self.conn, member["id"])["phone"],
                         "0901234567")


class ProfileLegacyCrashTest(_Base):
    def test_detail_with_orphan_payment(self):
        member = self.member()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method)"
            " VALUES (99999, 1000, 'cash')")
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["payments"], [])

    def test_legacy_measurement_values(self):
        member = self.member()
        today = services.today().isoformat()
        for weight, height in (("abc", 170), ("inf", 170), (-70, 170),
                               (70, -170), (70, "inf")):
            with self.subTest(weight=weight, height=height):
                self.conn.execute(
                    "DELETE FROM member_measurements WHERE member_id = ?",
                    (member["id"],))
                self.conn.execute(
                    "INSERT INTO member_measurements"
                    "(member_id, measured_on, weight_kg, height_cm)"
                    " VALUES (?, ?, ?, ?)",
                    (member["id"], today, weight, height))
                self.conn.commit()
                rows = services.list_measurements(self.conn, member["id"])
                self.assertIsNone(rows[0]["bmi"])

    def test_legacy_sessions_garbage_no_crash(self):
        member = self.member()
        plan = self.plan()
        today = services.today()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, sessions_total, sessions_used)"
            " VALUES (?, ?, ?, ?, 'active', 'abc', 'xyz')",
            (member["id"], plan["id"], today.isoformat(),
             (today + timedelta(days=30)).isoformat()))
        self.conn.commit()
        listed = [m for m in services.list_members(self.conn)
                  if m["id"] == member["id"]]
        self.assertEqual(len(listed), 1)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["member"]["id"], member["id"])

    def test_list_subscriptions_garbage_dates(self):
        member = self.member()
        plan = self.plan()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status, created_at)"
            " VALUES (?, ?, '9999-99-99', '9999-99-99', 'active', '')",
            (member["id"], plan["id"]))
        self.conn.commit()
        rows = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual(rows[0]["missed_promotions"], [])

    def test_snapshot_whitespace_falls_back(self):
        member = self.member()
        plan = self.plan()
        today = services.today()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id,"
            " plan_name_snapshot, promotion_name_snapshot, start_date,"
            " end_date, status) VALUES (?, ?, '   ', '  ', ?, ?, 'active')",
            (member["id"], plan["id"], today.isoformat(),
             (today + timedelta(days=30)).isoformat()))
        self.conn.commit()
        current = services.get_member(self.conn, member["id"])["current_subscription"]
        self.assertEqual(current["plan_name"], plan["name"])
        self.assertFalse(current["promotion_name"])


class StatusOrphanFrozenTest(_Base):
    def _sub(self, member_id, plan_id, start, end, **extra):
        cols = ["member_id", "plan_id", "start_date", "end_date", "status"]
        vals = [member_id, plan_id, start.isoformat(), end.isoformat(), "active"]
        for key, value in extra.items():
            cols.append(key)
            vals.append(value.isoformat() if hasattr(value, "isoformat") else value)
        self.conn.execute(
            f"INSERT INTO subscriptions({', '.join(cols)})"
            f" VALUES ({', '.join('?' for _ in vals)})", vals)
        self.conn.commit()

    def test_frozen_expired_or_queued_not_frozen_status(self):
        today = services.today()
        plan = self.plan()
        expired = self.member()
        self._sub(expired["id"], plan["id"], today - timedelta(days=60),
                  today - timedelta(days=30),
                  frozen_from=today - timedelta(days=1),
                  frozen_until=today + timedelta(days=5))
        queued = self.member()
        self._sub(queued["id"], plan["id"], today + timedelta(days=10),
                  today + timedelta(days=40),
                  frozen_from=today, frozen_until=today + timedelta(days=5))
        listed = {m["id"]: m["status"] for m in services.list_members(self.conn)}
        self.assertEqual(services.get_member(self.conn, expired["id"])["status"],
                         "expired")
        self.assertEqual(listed[expired["id"]], "expired")
        self.assertEqual(services.get_member(self.conn, queued["id"])["status"],
                         "pending")
        self.assertEqual(listed[queued["id"]], "pending")

    def test_orphan_plan_subscription_still_active(self):
        today = services.today()
        member = self.member()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self._sub(member["id"], 99999, today, today + timedelta(days=30),
                  plan_name_snapshot="Gói cũ")
        self.conn.execute("PRAGMA foreign_keys = ON")
        enriched = services.get_member(self.conn, member["id"])
        self.assertEqual(enriched["status"], "active")
        self.assertEqual(enriched["current_subscription"]["plan_name"], "Gói cũ")
        listed = [m for m in services.list_members(self.conn)
                  if m["id"] == member["id"]][0]
        self.assertEqual(listed["status"], "active")
        sub_id = enriched["current_subscription"]["id"]
        self.assertEqual(
            services.get_subscription(self.conn, sub_id)["plan_name"], "Gói cũ")
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertEqual(checkin["subscription_id"], sub_id)


class LegacyLockedPartialUpdateTest(_Base):
    def test_legacy_is_locked_normalized_on_open(self):
        member = self.member()
        for raw, expected_status, expected_locked in (
                ("false", "expired", 0), (2, "locked", 1), ("yes", "locked", 1)):
            with self.subTest(raw=raw):
                self.conn.execute("UPDATE members SET is_locked = ? WHERE id = ?",
                                  (raw, member["id"]))
                self.conn.commit()
                self.reopen()
                enriched = services.get_member(self.conn, member["id"])
                self.assertEqual(enriched["is_locked"], expected_locked)
                self.assertEqual(enriched["status"], expected_status)

    def test_partial_update_not_blocked_by_legacy_fields(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET email = 'not-an-email',"
            " birth_date = '9999-99-99', gender = ?, note = ? WHERE id = ?",
            ("x" * 40, "a\x00b", member["id"]))
        self.conn.commit()
        updated = services.update_member(
            self.conn, member["id"], {"phone": "0909999888"})
        self.assertEqual(updated["phone"], "0909999888")
        self.assertEqual(updated["email"], "not-an-email")

    def test_update_code_change_not_silently_ignored(self):
        member = self.member()
        same = services.update_member(
            self.conn, member["id"], {"code": member["code"].lower()})
        self.assertEqual(same["code"], member["code"])
        with self.assertRaises(services.GymError):
            services.update_member(
                self.conn, member["id"], {"code": "NEWCODE1"})


class FaceSeenTest(_Base):
    def test_face_seen_resets_when_face_code_changes(self):
        plan = self.plan()
        member = self.member(face_external_id="FACE80A")
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        scanned = services.face_scan(
            self.conn, {"external_member_id": "FACE80A"})
        self.assertEqual(scanned["member"]["face_status"], "Đã nhận mặt")
        changed = services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE80B"})
        self.assertEqual(changed["face_status"], "Chờ quét mặt")
        listed = [m for m in services.list_members(self.conn)
                  if m["id"] == member["id"]][0]
        self.assertEqual(listed["face_status"], "Chờ quét mặt")


if __name__ == "__main__":
    unittest.main()
