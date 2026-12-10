"""Vòng rà soát 95 — hội viên/hồ sơ sâu lần năm.

CW1 tập thử hồi sinh sau khi chuyển nhượng gói đã bắt đầu (trạng thái,
    danh sách, check-in, PT/lớp vẫn nhận trial_until tương lai).
CW2 hồ sơ/mã/mã mặt đời cũ toàn giác, thừa khoảng trắng, vô hình:
    quét không nhận diện, tạo trùng mã/mã mặt, tên hiện dòng trống;
    avatar scheme lạ/mất file/URL chứa credential vẫn nằm hồ sơ.
CW3 result lượt quét mặt đời cũ ' Checkin '/'CHECKOUT' không chuẩn hóa
    nên hồ sơ báo chờ quét mặt dù đã quét.
CW4 sửa hồ sơ từng phần gửi null xóa mất avatar/mã mặt hoặc báo lỗi
    tên/SĐT/khóa thay vì giữ nguyên như không gửi.
CW5 công nợ hồ sơ/danh sách lệch hóa đơn đời cũ (status biến thể,
    tiền dạng chữ) so với danh sách hóa đơn.
CW6 chỉ số cơ thể: số toàn giác/thập phân .5 bị từ chối, lịch sử
    ngày rác/tương lai xếp đầu, không giới hạn số dòng hồ sơ;
    sinh nhật tương lai đời cũ lên tổng quan; email dấu chấm đôi.
CW7 khôi phục/tạo/sửa va chạm mã/SĐT/mã mặt dạng biến thể chuẩn hóa
    của hội viên khác mà kiểm tra trùng chính xác bỏ qua.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit95.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.seq += 1
        payload = {
            "full_name": f"Member95 {self.seq}",
            "phone": f"09000095{self.seq:02d}",
        }
        payload.update(kw)
        return services.create_member(self.conn, payload)

    def plan(self):
        return services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 1})

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class TrialTransferTest(_Base):
    def test_trial_does_not_revive_after_transferring_started_package(self):
        seller = self.member(trial_days=30)
        buyer = self.member()
        sub = services.create_subscription(self.conn, {
            "member_id": seller["id"], "plan_id": self.plan()["id"],
            "promotion_id": None})
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        self.assertNotEqual(
            services.get_member(self.conn, seller["id"])["status"], "trial")
        listed = {m["id"]: m for m in services.list_members(self.conn)}
        self.assertNotEqual(listed[seller["id"]]["status"], "trial")
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": seller["id"]})

    def test_pt_and_class_trial_cover_ends_once_package_started(self):
        member = self.member(trial_days=30)
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": self.plan()["id"],
            "promotion_id": None})
        services.cancel_subscription(self.conn, sub["id"], {})
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT95"})
        when = (datetime.now() + timedelta(days=1)).strftime(
            "%Y-%m-%d %H:%M:%S")
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {
                "trainer_id": trainer["id"], "member_id": member["id"],
                "scheduled_at": when, "price_vnd": 100000})
        session = services.create_class_session(self.conn, {
            "title": "Lớp95", "starts_at": when, "capacity": 5})
        with self.assertRaises(services.GymError):
            services.book_class(self.conn, session["id"], member["id"])


class LegacyIdentityTest(_Base):
    def test_legacy_fullwidth_identity_normalized_on_reopen(self):
        member = self.member(code="HV9001", face_external_id="FACE9")
        self.conn.execute(
            "UPDATE members SET full_name = ?, code = ' ＨＶ9001 ',"
            " email = 'Ａ＠example.com',"
            " avatar_path = 'javascript:alert(1)' WHERE id = ?",
            ("\u200b\u0301", member["id"]))
        self.conn.execute(
            "UPDATE member_face_enrollments"
            " SET external_member_id = ' ＦＡＣＥ9 ' WHERE member_id = ?",
            (member["id"],))
        self.conn.commit()
        self.reopen()
        got = services.get_member(self.conn, member["id"])
        self.assertEqual(got["code"], "HV9001")
        self.assertEqual(got["face_external_id"], "FACE9")
        self.assertTrue(any(ch.isalnum() for ch in got["full_name"]))
        self.assertEqual(got["email"], "A@example.com")
        self.assertEqual(got["avatar_path"], "")
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "HV9001"})["id"],
            member["id"])
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE9"})["id"],
            member["id"])
        with self.assertRaises(services.GymError):
            self.member(code="HV9001")
        with self.assertRaises(services.GymError):
            self.member(face_external_id="FACE9")

    def test_legacy_avatar_missing_file_and_credentials_cleared(self):
        first = self.member(avatar_path="https://example.com/a.jpg")
        second = self.member(avatar_path="https://example.com/b.jpg")
        self.conn.execute(
            "UPDATE members SET avatar_path = '/faces/missing95.jpg'"
            " WHERE id = ?", (first["id"],))
        self.conn.execute(
            "UPDATE members SET avatar_path ="
            " 'https://user:secret@example.com/b.jpg' WHERE id = ?",
            (second["id"],))
        self.conn.commit()
        self.reopen()
        self.assertEqual(
            services.get_member(self.conn, first["id"])["avatar_path"], "")
        self.assertEqual(
            services.get_member(self.conn, second["id"])["avatar_path"], "")

    def test_legacy_face_result_variants_normalized(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO face_events(member_id, external_member_id, result)"
            " VALUES (?, ?, ' Checkin ')",
            (member["id"], member["code"]))
        self.conn.commit()
        self.reopen()
        self.assertTrue(
            services.get_member(self.conn, member["id"])["face_seen"])
        self.assertTrue(services.list_members(self.conn)[0]["face_seen"])


class UpdateNullTest(_Base):
    def test_null_fields_keep_current_values(self):
        member = self.member(
            email="a@example.com",
            avatar_path="https://example.com/a.jpg",
            face_external_id="FACE9")
        got = services.update_member(self.conn, member["id"], {
            "full_name": None, "phone": None, "email": None,
            "address": None, "note": None, "gender": None,
            "birth_date": None, "avatar_path": None,
            "face_external_id": None, "is_locked": None})
        self.assertEqual(got["full_name"], member["full_name"])
        self.assertEqual(got["phone"], member["phone"])
        self.assertEqual(got["email"], "a@example.com")
        self.assertEqual(got["avatar_path"], "https://example.com/a.jpg")
        self.assertEqual(got["face_external_id"], "FACE9")
        self.assertEqual(got["is_locked"], 0)


class DebtLegacyTest(_Base):
    def test_profile_debt_matches_invoice_list_for_legacy_rows(self):
        member = self.member()
        # Hóa đơn đời cũ chèn thẳng (schema cũ không có CHECK status):
        # status biến thể + tiền dạng chữ phải cho cùng công nợ 0 như
        # danh sách hóa đơn, không báo nợ oan ở hồ sơ/danh sách.
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "INSERT INTO invoices(member_id, total_vnd, discount_vnd,"
            " paid_vnd, status) VALUES (?, '300000', 0, 0, ' Cancelled ')",
            (member["id"],))
        self.conn.execute(
            "INSERT INTO invoices(member_id, total_vnd, discount_vnd,"
            " paid_vnd, status) VALUES (?, 'abc', 0, 0, 'unpaid')",
            (member["id"],))
        self.conn.commit()
        self.assertEqual(
            services.get_member(self.conn, member["id"])["debt_vnd"], 0)
        self.assertEqual(services.list_members(self.conn)[0]["debt_vnd"], 0)


class MeasurementAndProfileTest(_Base):
    def test_measurement_number_variants(self):
        member = self.member()
        services.add_measurement(
            self.conn, member["id"], {"weight_kg": "７０,５"})
        services.add_measurement(
            self.conn, member["id"], {"body_fat_percent": ".5"})
        rows = services.list_measurements(self.conn, member["id"])
        self.assertEqual(rows[0]["body_fat_percent"], 0.5)
        self.assertEqual(rows[1]["weight_kg"], 70.5)

    def test_measurement_history_sorted_capped_and_note_cleaned(self):
        member = self.member()
        future = (TODAY + timedelta(days=365)).isoformat()
        self.conn.execute(
            "INSERT INTO member_measurements(member_id, measured_on,"
            " weight_kg, note) VALUES (?, ?, 70, ?)",
            (member["id"], future, "\u200bnote"))
        self.conn.execute(
            "INSERT INTO member_measurements(member_id, measured_on,"
            " weight_kg) VALUES (?, 'garbage', 71)", (member["id"],))
        self.conn.executemany(
            "INSERT INTO member_measurements(member_id, measured_on,"
            " weight_kg) VALUES (?, '2026-01-01', 70)",
            [(member["id"],)] * 150)
        self.conn.commit()
        rows = services.list_measurements(self.conn, member["id"])
        self.assertLessEqual(len(rows), 100)
        self.assertEqual(rows[0]["measured_on"], "2026-01-01")
        detail = services.member_detail(self.conn, member["id"])
        self.assertLessEqual(len(detail["measurements"]), 100)

    def test_future_birth_date_not_on_dashboard_birthdays(self):
        member = self.member()
        future = (TODAY + timedelta(days=365)).isoformat()
        self.conn.execute(
            "UPDATE members SET birth_date = ? WHERE id = ?",
            (future, member["id"]))
        self.conn.commit()
        ids = [b["id"] for b in services.dashboard(self.conn)["birthdays"]]
        self.assertNotIn(member["id"], ids)

    def test_email_consecutive_dots_rejected(self):
        with self.assertRaises(services.GymError):
            self.member(email="a..b@example.com")
        with self.assertRaises(services.GymError):
            self.member(email=".a@example.com")


class NormalizedCollisionTest(_Base):
    def test_restore_blocked_by_normalized_phone_collision(self):
        self.member(phone="0901111111")
        other = self.member(phone="0903333333")
        self.conn.execute(
            "UPDATE members SET phone = '+84 0901111111',"
            " deleted_at = CURRENT_TIMESTAMP WHERE id = ?",
            (other["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.restore_member(self.conn, other["id"])

    def test_create_blocked_by_normalized_legacy_identity(self):
        member = self.member(code="HV9001", face_external_id="FACE9")
        self.conn.execute(
            "UPDATE members SET code = ' ＨＶ9001 ',"
            " phone = '+84 0900009501' WHERE id = ?", (member["id"],))
        self.conn.execute(
            "UPDATE member_face_enrollments"
            " SET external_member_id = ' ＦＡＣＥ9 ' WHERE member_id = ?",
            (member["id"],))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            self.member(code="HV9001")
        with self.assertRaises(services.GymError):
            self.member(face_external_id="FACE9")
        with self.assertRaises(services.GymError):
            self.member(phone="0900009501")


if __name__ == "__main__":
    unittest.main()
