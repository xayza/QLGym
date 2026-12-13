"""Vòng rà soát 140 — hội viên/hồ sơ sâu lần tám.

Độ dài chữ hồ sơ đo trước NFKC/gộp khoảng trắng nên ligature nở qua
trần vẫn lưu rồi form sửa gửi lại bị chặn; is_locked toàn giác/BLOB
số không khóa; version nhóm nghìn/BLOB bị migration reset; SĐT chữ
số Unicode/dấu ngăn và ngày sinh/ngày đo dạng Việt bị từ chối dù dữ
liệu cũ dạng đó vẫn đọc được.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = date.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit140.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member140 {self.seq}",
            "phone": f"090000140{self.seq}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class MemberTextLengthTest(_Base):
    def test_ligature_expansion_measured_after_normalization(self):
        with self.assertRaises(services.GymError):
            self.member(full_name="ﬁ" * 60)
        with self.assertRaises(services.GymError):
            self.member(address="ﬁ" * 150)
        with self.assertRaises(services.GymError):
            self.member(note="ﬁ" * 600)
        with self.assertRaises(services.GymError):
            self.member(gender="ﬁ" * 20)
        # Khoảng trắng thừa gộp lại như khi đọc hồ sơ: tên nhìn thấy
        # ngắn không bị chặn oan vì khoảng trắng ở giữa.
        member = self.member(full_name="A" + " " * 150 + "B",
                             address="C" + " " * 250 + "D")
        self.assertEqual(member["full_name"], "A B")
        self.assertEqual(member["address"], "C D")

    def test_legacy_overlong_unchanged_form_save_allowed(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET full_name = ?, address = ?, note = ?,"
            " gender = ? WHERE id = ?",
            ("ﬁ" * 60, "ﬁ" * 150, "ﬁ" * 600, "ﬁ" * 20, member["id"]))
        self.conn.commit()
        current = services.get_member(self.conn, member["id"])
        self.assertGreater(len(current["full_name"]), 100)
        # Form sửa gửi lại nguyên văn đã đọc + đổi SĐT: không chặn oan.
        result = services.update_member(self.conn, member["id"], {
            "full_name": current["full_name"],
            "address": current["address"],
            "note": current["note"],
            "gender": current["gender"],
            "phone": "0900001499",
        })
        self.assertEqual(result["phone"], "0900001499")
        # Đặt giá trị mới vẫn vượt trần thì vẫn chặn.
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {
                "full_name": "ﬁ" * 60 + "x",
            })

    def test_measurement_note_ligature_length(self):
        member = self.member()
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, member["id"],
                {"weight_kg": 70, "note": "ﬁ" * 600})


class MemberLockedVariantTest(_Base):
    def test_locked_numeric_variants_runtime_and_migration(self):
        member = self.member()
        for value in ("２", b"2", "2.0"):
            self.conn.execute(
                "UPDATE members SET is_locked = ? WHERE id = ?",
                (value, member["id"]))
            self.conn.commit()
            current = services.get_member(self.conn, member["id"])
            self.assertEqual(current["is_locked"], 1, repr(value))
            self.assertEqual(current["status"], "locked", repr(value))
            listed = services.list_members(self.conn)[0]
            self.assertEqual(listed["status"], "locked", repr(value))
            self.reopen()
            current = services.get_member(self.conn, member["id"])
            self.assertEqual(current["is_locked"], 1, repr(value))
            self.assertEqual(current["status"], "locked", repr(value))
        for value in ("0.5", "false", b"0"):
            self.conn.execute(
                "UPDATE members SET is_locked = ? WHERE id = ?",
                (value, member["id"]))
            self.conn.commit()
            self.assertEqual(
                services.get_member(self.conn, member["id"])["is_locked"],
                0, repr(value))


class MemberVersionMigrationTest(_Base):
    def test_grouped_and_blob_version_survive_reopen(self):
        member = self.member()
        for value, expected in (
                ("1.000.000", 1000000),
                (b"1.000", 1000),
                ("1000.00", 1000)):
            self.conn.execute(
                "UPDATE members SET version = ? WHERE id = ?",
                (value, member["id"]))
            self.conn.commit()
            self.assertEqual(
                services.get_member(self.conn, member["id"])["version"],
                expected, repr(value))
            self.reopen()
            self.assertEqual(
                services.get_member(self.conn, member["id"])["version"],
                expected, repr(value))


class MemberContactDateVariantTest(_Base):
    def test_phone_unicode_digits_and_separators(self):
        arabic = self.member(phone="٠٩٠٠٠٠١٤٠٤")
        self.assertEqual(arabic["phone"], "0900001404")
        slash = self.member(phone="0900/001/405")
        self.assertEqual(slash["phone"], "0900001405")
        underscore = self.member(phone="0900_001_406")
        self.assertEqual(underscore["phone"], "0900001406")
        with self.assertRaises(services.GymError):
            self.member(phone="0900a001407")

    def test_birth_and_measurement_date_variants(self):
        born = date(TODAY.year - 30, TODAY.month, TODAY.day)
        for value in (born.strftime("%d/%m/%Y"),
                      born.strftime("%Y/%m/%d"),
                      born.strftime("%d-%m-%Y"),
                      born.isoformat() + " 10:00:00"):
            member = self.member(birth_date=value)
            self.assertEqual(member["birth_date"], born.isoformat(), value)
        member = self.member()
        services.add_measurement(self.conn, member["id"], {
            "weight_kg": 70,
            "measured_on": TODAY.strftime("%d/%m/%Y"),
        })
        rows = services.list_measurements(self.conn, member["id"])
        self.assertEqual(rows[0]["measured_on"], TODAY.isoformat())

    def test_legacy_birth_datetime_and_month_name_profile(self):
        born = date(TODAY.year - 30, TODAY.month, TODAY.day)
        month_name = born.strftime("%d %b %Y")
        for value in (born.isoformat() + " 10:00:00", month_name):
            member = self.member()
            self.conn.execute(
                "UPDATE members SET birth_date = ? WHERE id = ?",
                (value, member["id"]))
            self.conn.commit()
            current = services.get_member(self.conn, member["id"])
            self.assertEqual(current["birth_date"], born.isoformat(), value)
            birthday_ids = [
                item["id"]
                for item in services.dashboard(self.conn)["birthdays"]]
            self.assertIn(member["id"], birthday_ids, value)


if __name__ == "__main__":
    unittest.main()
