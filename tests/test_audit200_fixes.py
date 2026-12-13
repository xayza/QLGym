"""Vòng rà soát 200 — hội viên sâu lần mười bốn (67/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A1 Mã hội viên/mã mặt placeholder (UNKNOWN/0/null/none, N/A/---/...)
  đăng ký được nhưng lượt quét bỏ qua placeholder nên không bao giờ
  nhận diện được.
- A2 Nhiều dòng enrollment enrolled đời cũ: hồ sơ hiện mã mới nhất
  nhưng mã cũ vẫn quét/tìm/chặn người khác lấy.
- A3 Hội viên đời cũ mã/tên rỗng: hồ sơ hiện mã HV theo id nhưng tìm
  kiếm/quét không ra, người khác lấy đúng mã hiển thị đó được.
- A4 Ảnh avatar BMP/data URI kèm charset/base64 có khoảng trắng và
  /faces/-face.jpg, .hidden, face%20a bị JS/_clean_avatar_value bỏ,
  form sửa gửi avatar rỗng xóa mất ảnh.
- A5 Chỉ số cơ thể chữ số Ả Rập/Devanagari bị từ chối/hiện trống
  trong khi SĐT/version/tìm kiếm/ngày hồ sơ đều đọc chữ số Unicode.
- A6 Nhật ký chuyển nhượng biến thể action/dấu cách/dấu/chữ số toàn
  giác: danh sách và hồ sơ lệch trạng thái tập thử/người mới.
"""
from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit200.db")
        self.seq = 0
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Member200 {self.seq}",
                   "phone": f"09000020{self.seq:02d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)


class TestPlaceholderCodes(_Base):
    def test_member_code_placeholder_blocked(self):
        for code in ("UNKNOWN", "unknown", "0", "null", "none", "00"):
            with self.subTest(code=code):
                with self.assertRaises(services.GymError):
                    self.member(code=code)
        self.assertEqual(self.member(code="UNKNOWN1")["code"], "UNKNOWN1")
        self.assertEqual(self.member(code="NA1")["code"], "NA1")

    def test_face_code_placeholder_blocked(self):
        for face in ("unknown", "0", "N/A", "N.A.", "---", "...", "///",
                     "null", "0-0", "unknown-unknown"):
            with self.subTest(face=face):
                with self.assertRaises(services.GymError):
                    self.member(face_external_id=face)
        member = self.member(face_external_id="FACE-200")
        with self.assertRaises(services.GymError):
            services.set_member_face_code(
                self.conn, member["id"], {"external_member_id": "unknown"})
        with self.assertRaises(services.GymError):
            services.update_member(
                self.conn, member["id"], {"face_external_id": "N/A"})
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE-200"})["id"],
            member["id"])


class TestMultipleEnrollments(_Base):
    def test_only_latest_enrolled_code_is_live(self):
        member = self.member(face_external_id="FACE-OLD200")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, 'enrolled')",
            (member["id"], "FACE-NEW200"))
        self.conn.commit()
        self.assertEqual(services.get_member(
            self.conn, member["id"])["face_external_id"], "FACE-NEW200")
        with self.assertRaises(services.GymError):
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE-OLD200"})
        self.assertEqual(services.list_members(self.conn, "FACE-OLD200"), [])
        other = self.member(face_external_id="FACE-OLD200")
        self.assertEqual(other["face_external_id"], "FACE-OLD200")
        self.assertEqual(services.resolve_face_member(
            self.conn, {"external_member_id": "FACE-NEW200"})["id"],
            member["id"])

    def test_setting_code_disables_older_enrolled_rows(self):
        member = self.member(face_external_id="FACE-A200")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, ?, 'enrolled')",
            (member["id"], "FACE-B200"))
        self.conn.commit()
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE-C200"})
        rows = self.conn.execute(
            "SELECT external_member_id, status FROM member_face_enrollments"
            " WHERE member_id = ? ORDER BY id", (member["id"],)).fetchall()
        self.assertEqual(
            [(r["external_member_id"], r["status"]) for r in rows
             if r["status"] == "enrolled"],
            [("FACE-C200", "enrolled")])
        with self.assertRaises(services.GymError):
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE-A200"})

    def test_empty_latest_enrollment_wins(self):
        member = self.member(face_external_id="FACE-D200")
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status) VALUES (?, '', 'enrolled')",
            (member["id"],))
        self.conn.commit()
        profile = services.get_member(self.conn, member["id"])
        self.assertEqual(profile["face_external_id"], "")
        self.assertEqual(profile["face_code"], profile["code"])
        with self.assertRaises(services.GymError):
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE-D200"})
        self.assertEqual(self.member(
            face_external_id="FACE-D200")["face_external_id"], "FACE-D200")


class TestEmptyLegacyCode(_Base):
    def _legacy(self):
        cur = self.conn.execute(
            "INSERT INTO members(code, full_name, phone, email)"
            " VALUES ('', '', '0900002999', '')")
        self.conn.commit()
        return int(cur.lastrowid)

    def test_fallback_code_searchable_and_scannable(self):
        member_id = self._legacy()
        code = f"HV{member_id:04d}"
        profile = services.get_member(self.conn, member_id)
        self.assertEqual(profile["code"], code)
        self.assertEqual(profile["full_name"], f"Hội viên {code}")
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, code)],
            [member_id])
        self.assertEqual(
            [m["id"] for m in services.list_members(self.conn, "Hội viên")],
            [member_id])
        self.assertEqual(services.resolve_face_member(
            self.conn, {"external_member_id": code})["id"], member_id)
        with self.assertRaises(services.GymError):
            self.member(code=code)
        with self.assertRaises(services.GymError):
            self.member(face_external_id=code)

    def test_restore_empty_code_resets_face_to_fallback(self):
        member_id = self._legacy()
        code = f"HV{member_id:04d}"
        self.conn.execute(
            "INSERT INTO member_face_enrollments"
            "(member_id, external_member_id, status)"
            " VALUES (?, 'FACE-REST200', 'enrolled')", (member_id,))
        self.conn.execute(
            "UPDATE members SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?",
            (member_id,))
        self.conn.commit()
        self.member(face_external_id="FACE-REST200")
        restored = services.restore_member(self.conn, member_id)
        self.assertEqual(restored["face_external_id"], code)
        self.assertEqual(services.resolve_face_member(
            self.conn, {"external_member_id": code})["id"], member_id)


class TestAvatarVariants(_Base):
    def test_clean_avatar_value_variants(self):
        bmp = "data:image/bmp;base64," + base64.b64encode(
            b"BM" + b"x" * 60).decode()
        png = ("data:image/png;charset=utf-8;base64,"
               + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 60).decode())
        spaced = "data:image/png;base64,iVBORw0K Ggo="
        for value in (bmp, png, spaced, "/faces/-face.jpg",
                      "/faces/.hidden.jpg", "/faces/face%20a.jpg",
                      "/faces/face+a.jpg"):
            with self.subTest(value=value[:40]):
                self.assertEqual(services._clean_avatar_value(value), value)
        for value in ("data:image/svg+xml;base64,PHN2Zz4=",
                      "/faces/../secret.jpg", "/faces/%2e%2e%2fsecret.jpg",
                      "https://user:pass@example.com/a.jpg",
                      "javascript:alert(1)"):
            with self.subTest(value=value[:40]):
                self.assertEqual(services._clean_avatar_value(value), "")

    def test_legacy_bmp_avatar_in_checkin(self):
        bmp = "data:image/bmp;base64," + base64.b64encode(
            b"BM" + b"x" * 60).decode()
        cur = self.conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path)"
            " VALUES ('HV9200', 'Legacy Bmp', '0900002988', ?)", (bmp,))
        member_id = int(cur.lastrowid)
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at, result)"
            " VALUES (?, ?, ?, 'accepted')",
            (member_id, f"{YESTERDAY.isoformat()} 10:00:00",
             f"{YESTERDAY.isoformat()} 11:00:00"))
        self.conn.commit()
        detail = services.member_detail(self.conn, member_id)
        self.assertEqual(detail["member"]["avatar_path"], bmp)
        self.assertEqual(detail["checkins"][0]["member_avatar"], bmp)
        self.assertEqual(detail["checkins"][0]["member_code"], "HV9200")


class TestMeasurementUnicodeDigits(_Base):
    def test_arabic_and_devanagari_input(self):
        member = self.member()
        services.add_measurement(self.conn, member["id"], {
            "measured_on": TODAY.isoformat(),
            "weight_kg": "٧٠٫٥", "height_cm": "١٧٠",
            "body_fat_percent": "१५.५"})
        item = services.list_measurements(self.conn, member["id"])[0]
        self.assertEqual(item["weight_kg"], 70.5)
        self.assertEqual(item["height_cm"], 170.0)
        self.assertEqual(item["body_fat_percent"], 15.5)
        self.assertIsNotNone(item["bmi"])
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, member["id"], {"weight_kg": "٧٠ كجم"})

    def test_legacy_arabic_measurement_reads(self):
        member = self.member()
        self.conn.execute(
            "INSERT INTO member_measurements"
            "(member_id, measured_on, weight_kg, height_cm, body_fat_percent)"
            " VALUES (?, ?, '٧١', '١٧٠', '١٦')",
            (member["id"], YESTERDAY.isoformat()))
        self.conn.commit()
        item = services.list_measurements(self.conn, member["id"])[0]
        self.assertEqual(
            (item["weight_kg"], item["height_cm"], item["body_fat_percent"]),
            (71.0, 170.0, 16.0))


class TestTransferAuditVariants(_Base):
    def _scenario(self, action, detail_template):
        seller = self.member()
        buyer = self.member()
        plan = services.create_plan(self.conn, {
            "name": "1 thang", "price_vnd": 100000,
            "duration_months": seller["id"],
            "session_limit": None, "description": "", "is_active": True})
        sub = services.create_subscription(self.conn, {
            "member_id": buyer["id"], "plan_id": plan["id"],
            "start_date": YESTERDAY.isoformat()})
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((TODAY + timedelta(days=2)).isoformat(), seller["id"]))
        detail = detail_template.format(
            sid=sub["id"], mid=seller["id"], bid=buyer["id"])
        self.conn.execute(
            "INSERT INTO audit_logs(action, detail) VALUES (?, ?)",
            (action, detail))
        self.conn.commit()
        return seller

    def test_variant_transfer_blocks_trial_everywhere(self):
        variants = [
            (" Transfer_Subscription ",
             "Gói #{sid} chuyển từ hội viên {mid} sang {bid}"),
            ("ｔｒａｎｓｆｅｒ＿ｓｕｂｓｃｒｉｐｔｉｏｎ",
             "Gói  #{sid}  chuyển  từ  hội viên  {mid}  sang  {bid}."),
            ("transfer_subscription",
             "Goi #{sid} chuyen tu hoi vien {mid} sang {bid}"),
        ]
        for action, template in variants:
            with self.subTest(action=action):
                seller = self._scenario(action, template)
                listed = [m for m in services.list_members(self.conn)
                          if m["id"] == seller["id"]][0]
                profile = services.get_member(self.conn, seller["id"])
                self.assertEqual(listed["status"], "expired")
                self.assertEqual(profile["status"], "expired")
                self.assertTrue(listed["has_previous_subscription"])
                self.assertTrue(profile["has_previous_subscription"])

    def test_fullwidth_digit_transfer_detail(self):
        def fw(number):
            return "".join(chr(0xFF10 + int(d)) for d in str(number))
        seller = self.member()
        buyer = self.member()
        plan = services.create_plan(self.conn, {
            "name": "1 thang", "price_vnd": 100000, "duration_months": 1,
            "session_limit": None, "description": "", "is_active": True})
        sub = services.create_subscription(self.conn, {
            "member_id": buyer["id"], "plan_id": plan["id"],
            "start_date": YESTERDAY.isoformat()})
        self.conn.execute(
            "INSERT INTO audit_logs(action, detail) VALUES (?, ?)",
            ("transfer_subscription",
             f"Gói #{fw(sub['id'])} chuyển từ hội viên {fw(seller['id'])}"
             f" sang {fw(buyer['id'])}"))
        self.conn.commit()
        self.assertTrue(services._member_started_package(
            self.conn, seller["id"], TODAY.isoformat()))
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 1)


if __name__ == "__main__":
    unittest.main()
