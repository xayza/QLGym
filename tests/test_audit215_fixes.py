"""Vòng rà soát 215 — hội viên sâu lần mười lăm (82/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A Trạng thái enum chèn dấu tổ hợp (act́ive/enrólled/sched́uled/
  cancélled/fálse) JS đọc đúng nhưng server _variant_key không bỏ
  Mn/Me: gói đang tập thành hết hạn, xóa được hội viên còn gói, mã
  mặt enrolled không nhận, hội viên chưa xóa biến mất.
- B SĐT ngăn bằng gạch dài/chấm giữa/tab (dán từ Word/web) bị từ
  chối dù normalize_phone đọc đúng cùng một số.
- C Avatar /FACES/ hoa bị xóa mất, /faces/x.jpg?v=1 và face%20a.jpg
  hồ sơ hiện nhưng _avatar_usable coi mất file nên tạo mới bị bỏ;
  JS safeAvatarPath nhận URL credential/gạch ngược server đã loại.
- D is_locked tiếng Việt (bật/khóa/locked/tạm khóa) đời cũ đọc
  thành chưa khóa, nhập mới bị từ chối, JS checkbox không tick;
  is_active 'bật' server đọc tắt lệch JS/settings.
- E Giới tính ký hiệu ♂/♀ và địa chỉ emoji lưu thành rỗng lặng lẽ;
  ghi chú chỉ dấu tổ hợp vô hình vẫn lưu/hiện nguyên.
- F Mã hội viên/mã mặt chữ số Ả Rập và dấu tổ hợp: tạo mã HV١٢٣ bị
  từ chối, quét FACE123 không khớp mã mặt FACE١٢٣/COMB́INE đã đăng
  ký, JS faceCodeKey lệch khóa nhận diện server.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db, persist_face_image

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)
TOMORROW = TODAY + timedelta(days=1)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit215.db")
        self.conn.execute("PRAGMA ignore_check_constraints=ON")
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {"full_name": f"Member215 {self.seq}",
                   "phone": f"091500{self.seq:04d}"}
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def plan(self):
        self.conn.execute(
            "INSERT INTO plans(id,name,price_vnd,duration_months)"
            " VALUES(1,'P215',100000,1)")
        self.conn.commit()


class TestCombiningEnumStatus(_Base):
    def test_active_subscription_combining(self):
        self.plan()
        m = self.member()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id,plan_id,start_date,"
            "end_date,status) VALUES(?,1,?,?,'act\u0301ive')",
            (m["id"], YESTERDAY.isoformat(), TOMORROW.isoformat()))
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, m["id"])["status"],
                         "active")
        listed = [x for x in services.list_members(self.conn)
                  if x["id"] == m["id"]][0]
        self.assertEqual(listed["status"], "active")
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, m["id"])

    def test_enrolled_combining_and_deleted_false_combining(self):
        m = self.member()
        self.conn.execute(
            "UPDATE member_face_enrollments SET status='enro\u0301lled',"
            "external_member_id='FACE-COMB215' WHERE member_id=?",
            (m["id"],))
        self.conn.execute(
            "UPDATE members SET deleted_at='fa\u0301lse' WHERE id=?",
            (m["id"],))
        self.conn.commit()
        got = services.get_member(self.conn, m["id"])
        self.assertEqual(got["face_external_id"], "FACE-COMB215")
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE-COMB215"})["id"],
            m["id"])

    def test_delete_blockers_combining(self):
        m = self.member()
        self.conn.execute("INSERT INTO trainers(id,full_name) VALUES(1,'T')")
        self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id,member_id,scheduled_at,"
            "status) VALUES(1,?,?,'sched\u0301uled')",
            (m["id"], TOMORROW.isoformat() + " 10:00:00"))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, m["id"])
        # Lớp đã hủy dạng dấu tổ hợp thì không chặn xóa oan.
        m2 = self.member()
        self.conn.execute(
            "INSERT INTO class_sessions(id,title,starts_at,capacity)"
            " VALUES(1,'C',?,10)", (TOMORROW.isoformat() + " 10:00:00",))
        self.conn.execute(
            "INSERT INTO class_bookings(session_id,member_id,status)"
            " VALUES(1,?,'cance\u0301lled')", (m2["id"],))
        self.conn.commit()
        self.assertEqual(services.delete_member(self.conn, m2["id"]),
                         {"ok": True})

    def test_guard_unknown_status_still_not_active(self):
        self.plan()
        m = self.member()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id,plan_id,start_date,"
            "end_date,status) VALUES(?,1,?,?,'activex')",
            (m["id"], YESTERDAY.isoformat(), TOMORROW.isoformat()))
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, m["id"])["status"],
                         "expired")


class TestPhoneSeparators(_Base):
    def test_dash_dot_tab_separators(self):
        phones = ["0916\u2013123\u2013456", "0916\u2014123457",
                  "0916\u00b7123\u00b7458", "0916\u2022123459",
                  "0916\t123460", "0916\u2212123461"]
        for phone in phones:
            with self.subTest(phone=phone):
                got = self.member(phone=phone)
                self.assertTrue(got["phone"].isdigit())
                self.assertEqual(len(got["phone"]), 10)

    def test_guard_letters_still_rejected(self):
        with self.assertRaises(services.GymError):
            self.member(phone="0916abc123456")


class TestAvatarVariants(_Base):
    def test_faces_uppercase_and_query_usable(self):
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir(exist_ok=True)
        (faces / "x215.jpg").write_bytes(b"\xff\xd8\xffx")
        (faces / "face a215.jpg").write_bytes(b"\xff\xd8\xffx")
        self.assertEqual(persist_face_image("/FACES/x215.jpg", None),
                         "/faces/x215.jpg")
        self.assertEqual(
            services._clean_avatar_value("/FACES/x215.jpg"),
            "/faces/x215.jpg")
        for avatar in ("/faces/x215.jpg?v=1", "/faces/x215.jpg#frag",
                       "/faces/face%20a215.jpg", "/FACES/x215.jpg"):
            with self.subTest(avatar=avatar):
                self.assertTrue(services._avatar_usable(self.conn, avatar))
                got = self.member(avatar_path=avatar)
                self.assertTrue(got["avatar_path"])
        # Legacy raw /FACES/ hiện đúng hồ sơ thay vì mất ảnh.
        m = self.member()
        self.conn.execute(
            "UPDATE members SET avatar_path='/FACES/x215.jpg' WHERE id=?",
            (m["id"],))
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, m["id"])["avatar_path"],
                         "/faces/x215.jpg")

    def test_guard_credential_avatar_not_usable(self):
        self.assertFalse(services._avatar_usable(
            self.conn, "https://user:pass@host/x.jpg"))
        self.assertFalse(services._avatar_usable(
            self.conn, "https://host\\x.jpg"))
        self.assertEqual(persist_face_image("/faces/../x.jpg", None), "")


class TestVietnameseBoolLock(_Base):
    def test_legacy_locked_words(self):
        for value in ("bật", "bat", "khóa", "khoa", "locked",
                      "tạm khóa", "đang khóa", "true\u0301"):
            with self.subTest(value=value):
                m = self.member()
                self.conn.execute(
                    "UPDATE members SET is_locked=? WHERE id=?",
                    (value, m["id"]))
                self.conn.commit()
                got = services.get_member(self.conn, m["id"])
                self.assertEqual(got["is_locked"], 1)
                self.assertEqual(got["status"], "locked")

    def test_legacy_unlocked_words(self):
        for value in ("tắt", "tat", "mở khóa", "unlocked", "false"):
            with self.subTest(value=value):
                m = self.member()
                self.conn.execute(
                    "UPDATE members SET is_locked=? WHERE id=?",
                    (value, m["id"]))
                self.conn.commit()
                self.assertEqual(
                    services.get_member(self.conn, m["id"])["is_locked"], 0)

    def test_create_update_locked_words(self):
        m = self.member(is_locked="khóa")
        self.assertEqual(m["is_locked"], 1)
        m2 = self.member()
        got = services.update_member(self.conn, m2["id"],
                                     {"is_locked": "tạm khóa"})
        self.assertEqual(got["is_locked"], 1)
        got = services.update_member(self.conn, m2["id"],
                                     {"is_locked": "mở khóa"})
        self.assertEqual(got["is_locked"], 0)

    def test_bool_bat_tat_generic(self):
        self.assertEqual(services._bool_value("bật"), 1)
        self.assertEqual(services._bool_value("tắt"), 0)
        self.assertEqual(services._legacy_active_value("bật"), 1)
        self.assertEqual(services._legacy_active_value("tắt"), 0)


class TestSymbolTextFields(_Base):
    def test_gender_address_symbols_preserved(self):
        m = self.member(gender="♂", address="🏠")
        self.assertEqual(m["gender"], "♂")
        self.assertEqual(m["address"], "🏠")
        m2 = self.member(gender="♀")
        self.assertEqual(m2["gender"], "♀")
        got = services.update_member(self.conn, m2["id"],
                                     {"gender": "♂", "address": "🏠 12"})
        self.assertEqual(got["gender"], "♂")
        self.assertIn("🏠", got["address"])

    def test_combining_only_note_rejected_and_legacy_cleaned(self):
        with self.assertRaises(services.GymError):
            self.member(note="\u0301")
        m = self.member()
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, m["id"], {"weight_kg": 70, "note": "\u0301"})
        self.conn.execute(
            "UPDATE members SET note='\u0301' WHERE id=?", (m["id"],))
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, m["id"])["note"], "")

    def test_guard_note_emoji_kept(self):
        m = self.member(note="👨")
        self.assertEqual(m["note"], "👨")


class TestIdentityUnicodeDigits(_Base):
    def test_member_code_arabic_digits(self):
        m = self.member(code="HV١٢٣")
        self.assertEqual(m["code"], "HV123")
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "HV123"})["id"], m["id"])
        with self.assertRaises(services.GymError):
            self.member(code="HV123")

    def test_face_code_arabic_and_combining_scan(self):
        m = self.member(face_external_id="FACE١٢٣")
        self.assertEqual(m["face_external_id"], "FACE123")
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "FACE123"})["id"], m["id"])
        m2 = self.member(face_external_id="COMB\u0301INE215")
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "COMBINE215"})["id"],
            m2["id"])
        # Legacy mã mặt Ả Rập chèn lúc app chạy vẫn quét ASCII ra.
        m3 = self.member()
        self.conn.execute(
            "UPDATE member_face_enrollments SET"
            " external_member_id='LEGACY٤٥٦' WHERE member_id=?",
            (m3["id"],))
        self.conn.commit()
        self.assertEqual(
            services.resolve_face_member(
                self.conn, {"external_member_id": "LEGACY456"})["id"],
            m3["id"])


if __name__ == "__main__":
    unittest.main()
