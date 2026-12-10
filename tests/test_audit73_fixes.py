"""Vòng 73: DB/migration/sao lưu sâu lần ba.

Lỗi tái hiện trước khi sửa:
- Bảng tạm rebuild sót (promotions_new/app_settings_new) từ lần nâng cấp
  bị tắt giữa chừng làm app không mở được DB cũ; app_settings có UNIQUE
  từng phần (partial) bị coi là đủ nên ON CONFLICT(key) vẫn vỡ.
- Gói bảo lưu của hội viên đã bị xóa cứng (mồ côi) vỡ FOREIGN KEY khi
  backfill lịch sử bảo lưu; queue_shift_days rác dạng chữ/số khổng lồ
  vỡ ValueError/OverflowError lúc mở app.
- Ảnh data URI viết hoa (DATA:IMAGE/JPEG;BASE64,) bị migration xóa
  thành rỗng; avatar Base64 thô và payload JSON dạng chuỗi đơn không
  được tách ra file; regex sửa JSON hỏng ăn mất chữ phía sau ảnh.
- Mã hóa đơn cũ sai dạng (HD123, ABC, có khoảng trắng giữa, 7 số,
  zero-width) giữ nguyên nên SePay không bao giờ khớp được.
- Thư mục DB chứa ?/# làm kiểm tra sao lưu mở nhầm file (has_data sai);
  health đếm cả sao lưu hỏng/rỗng là bản sao lưu; optimize xóa cả file
  không phải ảnh trong faces/ và cắt payload mặt lạ chưa gắn rồi xóa
  luôn ảnh của lượt đó.
- DB cũ thiếu UNIQUE mã hội viên/tên đăng nhập không được bổ sung chỉ
  mục duy nhất; chỉ mục trùng tên nhưng sai định nghĩa được giữ nguyên.
- Bảng cũ thiếu cột id làm app vỡ foreign key mismatch lúc mở.
"""
from __future__ import annotations

import base64
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.db import (
    _backup_file_ok,
    _backup_has_data,
    auto_backup_db,
    database_health,
    init_db,
    optimize_database,
    persist_face_image,
)

JPEG = b"\xff\xd8\xff" + b"x" * 120
JPEG_B64 = base64.b64encode(JPEG).decode()


class Audit73Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, script):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(script)
        conn.commit()
        conn.close()


class RebuildLeftoverTest(Audit73Base):
    def test_promotions_new_leftover_does_not_block_open(self):
        self.raw(
            """
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE promotions(id INTEGER PRIMARY KEY, name TEXT, start_date TEXT,
                end_date TEXT, plan_id INTEGER, benefit_type TEXT, discount_value INTEGER);
            INSERT INTO promotions VALUES(1,'P','2026-01-01','2026-12-31',NULL,'discount_percent',10);
            CREATE TABLE promotions_new(id INTEGER PRIMARY KEY, junk TEXT);
            INSERT INTO promotions_new VALUES(99,'sot');
            """
        )
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT name FROM promotions WHERE id = 1").fetchone()[0], "P"
            )
        finally:
            conn.close()

    def test_app_settings_new_leftover_and_partial_unique(self):
        self.raw(
            """
            CREATE TABLE app_settings(key TEXT, value TEXT, updated_at TEXT);
            CREATE UNIQUE INDEX ux_settings ON app_settings(key) WHERE value <> '';
            INSERT INTO app_settings VALUES('a','1',''),('a','','');
            CREATE TABLE app_settings_new(key TEXT PRIMARY KEY);
            """
        )
        conn = init_db(self.db_path)
        try:
            conn.execute(
                "INSERT INTO app_settings(key, value) VALUES('a','2')"
                " ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            )
            conn.commit()
            self.assertEqual(
                conn.execute("SELECT value FROM app_settings WHERE key = 'a'").fetchone()[0],
                "2",
            )
        finally:
            conn.close()


class LegacyCrashTest(Audit73Base):
    def test_orphan_freeze_does_not_block_open(self):
        self.raw(
            """
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY, member_id INTEGER,
                plan_id INTEGER, start_date TEXT, end_date TEXT,
                frozen_from TEXT, frozen_until TEXT);
            INSERT INTO subscriptions VALUES(1,999,1,'2026-01-01','2026-12-31',
                '2026-02-01','2026-02-10');
            """
        )
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0], 1
            )
        finally:
            conn.close()

    def test_queue_shift_garbage_does_not_block_open(self):
        for value in ("abc", 999999999, -5, 1.5):
            with self.subTest(value=value):
                path = Path(self.tmp.name) / f"q{abs(hash(str(value)))}.db"
                conn = init_db(path)
                conn.execute(
                    "INSERT INTO members(code, full_name, phone) VALUES('HV1','A','0901')"
                )
                conn.execute(
                    "INSERT INTO plans(name, price_vnd, duration_months) VALUES('1',100,1)"
                )
                conn.execute(
                    "INSERT INTO subscriptions(member_id, plan_id, start_date, end_date,"
                    " queue_shift_days) VALUES(1,1,'2026-01-01','2026-02-01',?)",
                    (value,),
                )
                conn.commit()
                conn.close()
                conn = init_db(path)
                try:
                    shift = conn.execute(
                        "SELECT queue_shift_days FROM subscriptions"
                    ).fetchone()[0]
                    self.assertIsInstance(shift, int)
                    self.assertGreaterEqual(shift, 0)
                    self.assertLessEqual(shift, 36600)
                finally:
                    conn.close()


class InlineImageTest(Audit73Base):
    def test_uppercase_data_uri_avatar_survives(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path) VALUES('HV1','A','0901',?)",
            (f"DATA:IMAGE/JPEG;BASE64,{JPEG_B64}",),
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            avatar = conn.execute("SELECT avatar_path FROM members").fetchone()[0]
            self.assertTrue(avatar.startswith("/faces/"), avatar)
            self.assertTrue((Path(self.tmp.name) / "faces" / Path(avatar).name).is_file())
        finally:
            conn.close()

    def test_raw_base64_avatar_and_scalar_payload_externalized(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path) VALUES('HV1','A','0901',?)",
            (JPEG_B64,),
        )
        conn.execute(
            "INSERT INTO face_events(raw_payload) VALUES(?)",
            (json.dumps(f"data:image/jpeg;base64,{JPEG_B64}"),),
        )
        conn.execute(
            "INSERT INTO face_events(raw_payload) VALUES(?)",
            (json.dumps({"image": f"DATA:IMAGE/JPEG;BASE64,{JPEG_B64}"}),),
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            avatar = conn.execute("SELECT avatar_path FROM members").fetchone()[0]
            self.assertTrue(avatar.startswith("/faces/"), avatar)
            payloads = [
                row[0] for row in conn.execute(
                    "SELECT raw_payload FROM face_events ORDER BY id"
                )
            ]
            for payload in payloads:
                self.assertNotIn(JPEG_B64, payload)
                self.assertIn("/faces/", payload)
        finally:
            conn.close()

    def test_broken_json_regex_keeps_following_words(self):
        conn = init_db(self.db_path)
        payload = (
            '{"image": data:image/jpeg;base64,' + JPEG_B64 + " hello world note}"
        )
        conn.execute("INSERT INTO face_events(raw_payload) VALUES(?)", (payload,))
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            cleaned = conn.execute("SELECT raw_payload FROM face_events").fetchone()[0]
            self.assertIn("hello world note", cleaned)
            self.assertIn("/faces/", cleaned)
        finally:
            conn.close()

    def test_persist_face_image_case_insensitive(self):
        result = persist_face_image(
            f"Data:Image/Jpeg;Base64,{JPEG_B64}", Path(self.tmp.name)
        )
        self.assertTrue(result.startswith("/faces/"), result)


class InvoiceCodeFormatTest(Audit73Base):
    def test_nonconforming_codes_regenerated(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone) VALUES('HV1','A','0901')"
        )
        for code in ("HD123", "ABC", "HD 000123", "HD0001234", "HD\u200b000123",
                     "hd000009"):
            conn.execute(
                "INSERT INTO invoices(member_id, total_vnd, code) VALUES(1,100,?)",
                (code,),
            )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            codes = [
                row[0] for row in conn.execute(
                    "SELECT code FROM invoices ORDER BY id"
                )
            ]
            self.assertEqual(codes[-1], "HD000009")
            for code in codes:
                self.assertRegex(code, r"^HD[0-9]{6}$")
            self.assertEqual(len(set(codes)), len(codes))
        finally:
            conn.close()


class BackupHealthOptimizeTest(Audit73Base):
    def test_backup_check_path_with_question_and_hash(self):
        sub = Path(self.tmp.name) / "a?b#c"
        sub.mkdir()
        path = sub / "x.db"
        conn = init_db(path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone) VALUES('HV1','A','0901')"
        )
        conn.commit()
        conn.close()
        dest = auto_backup_db(path, force=True)
        self.assertIsNotNone(dest)
        self.assertTrue(_backup_file_ok(dest))
        self.assertTrue(_backup_has_data(dest))

    def test_health_counts_only_valid_backups(self):
        conn = init_db(self.db_path)
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        (backups / "qlgym-2026-12-07.db").write_bytes(b"garbage" * 100)
        (backups / "qlgym-2026-12-08.db").write_bytes(b"")
        conn.commit()
        good = auto_backup_db(self.db_path, force=True)
        self.assertIsNotNone(good)
        health = database_health(conn)
        conn.close()
        self.assertEqual(health["backups_count"], 1)
        self.assertEqual(health["latest_backup"], good.name)

    def test_optimize_keeps_non_image_and_unknown_face_image(self):
        conn = init_db(self.db_path)
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir(exist_ok=True)
        (faces / "notes.txt").write_text("keep me", encoding="utf-8")
        (faces / "unknown.jpg").write_bytes(JPEG)
        (faces / "orphan.jpg").write_bytes(JPEG)
        conn.execute(
            "INSERT INTO face_events(result, external_member_id, raw_payload, occurred_at)"
            " VALUES('rejected','FACE1',?,datetime('now'))",
            (json.dumps({"image": "/faces/unknown.jpg"}),),
        )
        for _ in range(250):
            conn.execute(
                "INSERT INTO face_events(result, raw_payload) VALUES('accepted','{}')"
            )
        conn.commit()
        result = optimize_database(conn)
        payload = conn.execute(
            "SELECT raw_payload FROM face_events WHERE external_member_id = 'FACE1'"
        ).fetchone()[0]
        conn.close()
        self.assertTrue((faces / "notes.txt").is_file())
        self.assertTrue((faces / "unknown.jpg").is_file())
        self.assertFalse((faces / "orphan.jpg").exists())
        self.assertIn("/faces/unknown.jpg", payload)
        self.assertGreaterEqual(result["removed_orphan_files"], 1)


class LegacyUniqueIndexTest(Audit73Base):
    def test_unique_indexes_added_for_code_and_username(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT, full_name TEXT, phone TEXT);
            INSERT INTO members VALUES(1,'HV1','A','0901');
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT,
                role TEXT, is_active INTEGER);
            INSERT INTO users VALUES(1,'boss','x','admin',1);
            """
        )
        conn = init_db(self.db_path)
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO members(code, full_name, phone) VALUES('hv1','B','0902')"
                )
            conn.rollback()
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO users(username, password_hash, role, is_active)"
                    " VALUES('BOSS','y','staff',1)"
                )
            conn.rollback()
        finally:
            conn.close()

    def test_wrong_index_definition_recreated(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT, full_name TEXT,
                phone TEXT, deleted_at TEXT);
            CREATE INDEX idx_members_phone_active ON members(full_name);
            INSERT INTO members VALUES(1,'HV1','A','0901',NULL);
            """
        )
        conn = init_db(self.db_path)
        try:
            sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'idx_members_phone_active'"
            ).fetchone()[0]
            self.assertIn("UNIQUE", sql.upper())
            self.assertIn("phone", sql)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO members(code, full_name, phone) VALUES('HV2','B','0901')"
                )
            conn.rollback()
        finally:
            conn.close()


class MissingIdTableTest(Audit73Base):
    def test_members_without_id_rebuilt(self):
        self.raw(
            """
            CREATE TABLE members(code TEXT, full_name TEXT, phone TEXT);
            INSERT INTO members VALUES('HV1','A','0901'),('HV2','B','0902');
            """
        )
        conn = init_db(self.db_path)
        try:
            rows = conn.execute(
                "SELECT id, code FROM members ORDER BY code"
            ).fetchall()
            self.assertEqual([row[1] for row in rows], ["HV1", "HV2"])
            self.assertTrue(all(isinstance(row[0], int) for row in rows))
            conn.execute(
                "INSERT INTO members(code, full_name, phone) VALUES('HV3','C','0903')"
            )
            conn.commit()
        finally:
            conn.close()
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 3
            )
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
