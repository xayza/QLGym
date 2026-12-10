"""Vòng 118: DB/migration/sao lưu sâu lần sáu.

Lỗi tái hiện trước khi sửa:
- Health/optimize xét mặt lạ bằng SQL nguyên văn: result toàn giác
  không đếm, giờ dd-mm-yyyy gần đây bị xóa như rác cũ >7 ngày.
- Sao lưu bảng viết hoa (Members) được tin khôi phục được nhưng
  _backup_has_data không thấy dữ liệu nên sao lưu force đè bản tốt
  có hội viên bằng bản rỗng.
- Rebuild bảng hỏng mất sqlite_sequence (id bị tái dùng va bản ghi
  mồ côi) và id dạng chữ khổng lồ làm OverflowError chặn mở app.
- Cột chữ BLOB trùng khóa/mã dạng text làm IntegrityError chặn mở
  app; avatar BLOB WebP bị xóa mất.
- Ảnh payload khóa toàn giác không tách ra file.
"""
from __future__ import annotations

import base64
import shutil
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.db import (
    _backup_file_ok,
    _backup_has_data,
    auto_backup_db,
    database_health,
    externalize_payload_images,
    init_db,
    optimize_database,
)


class Audit118Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "qlgym.db"

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, script, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(script)
        conn.commit()
        conn.close()


class HealthOptimizeVariantTest(Audit118Base):
    def test_unknown_face_variant_counted_and_recent_kept(self):
        conn = init_db(self.db_path)
        try:
            now = datetime.now(timezone.utc)
            recent = (now - timedelta(days=1)).strftime("%d-%m-%Y %H:%M:%S")
            old = (now - timedelta(days=30)).strftime("%d-%m-%Y %H:%M:%S")
            rows = [
                ("FACE1", "ｒｅｊｅｃｔｅｄ", recent),
                ("FACE2", "rejected", recent),
                ("FACE3", "rejected", old),
                ("\u200b", "rejected", recent),
            ]
            conn.executemany(
                "INSERT INTO face_events(member_id, external_member_id,"
                " result, occurred_at, raw_payload)"
                " VALUES(NULL, ?, ?, ?, '{}')", rows)
            conn.commit()
            self.assertEqual(database_health(conn)["unknown_faces"], 3)
            result = optimize_database(conn)
            self.assertEqual(result["deleted_stale_unknown"], 1)
            remaining = {
                row[0] for row in conn.execute(
                    "SELECT external_member_id FROM face_events")}
            self.assertEqual(remaining, {"FACE1", "FACE2", "\u200b"})
        finally:
            conn.close()


class BackupCapitalTableTest(Audit118Base):
    def test_capital_table_backup_has_data_not_overwritten(self):
        conn = init_db(self.db_path)
        conn.close()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        dest = backups / f"qlgym-{date.today()}.db"
        backup = sqlite3.connect(dest)
        backup.executescript(
            "CREATE TABLE Users(id INTEGER PRIMARY KEY, username TEXT,"
            " password_hash TEXT);"
            "CREATE TABLE Members(id INTEGER PRIMARY KEY, code TEXT,"
            " full_name TEXT, phone TEXT);"
            "INSERT INTO Members VALUES(1,'HV0','A','0900');")
        backup.commit()
        backup.close()
        # Vòng 133: bản nông thiếu bảng lõi không còn được tin là bản
        # sao lưu đầy đủ, nhưng có dữ liệu hội viên thì sao lưu force
        # từ DB rỗng vẫn không được đè mất nó.
        self.assertFalse(_backup_file_ok(dest))
        self.assertTrue(_backup_has_data(dest))
        self.assertEqual(auto_backup_db(self.db_path, force=True), dest)
        check = sqlite3.connect(dest)
        try:
            self.assertEqual(
                check.execute("SELECT code FROM Members").fetchone()[0],
                "HV0")
        finally:
            check.close()


class RebuildSequenceTest(Audit118Base):
    def test_rebuild_keeps_autoincrement_sequence(self):
        self.raw(
            "CREATE TABLE members(id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " code TEXT, full_name TEXT, phone TEXT,"
            " legacy_note TEXT NOT NULL);"
            "INSERT INTO members VALUES(999,'HV0','A','0900','x');"
            "DELETE FROM members;")
        conn = init_db(self.db_path)
        try:
            cur = conn.execute(
                "INSERT INTO members(code,full_name,phone)"
                " VALUES('HV9','Z','0909')")
            conn.commit()
            self.assertEqual(cur.lastrowid, 1000)
        finally:
            conn.close()

    def test_huge_text_id_does_not_block_open(self):
        self.raw(
            "CREATE TABLE members(id TEXT, code TEXT, full_name TEXT,"
            " phone TEXT);"
            "INSERT INTO members VALUES"
            "('99999999999999999999999','HV0','A','0900');")
        conn = init_db(self.db_path)
        try:
            row = conn.execute(
                "SELECT id, code FROM members").fetchone()
            self.assertIsInstance(row[0], int)
            self.assertEqual(row[1], "HV0")
        finally:
            conn.close()


class BlobTextCollisionTest(Audit118Base):
    def test_blob_settings_key_collision_last_wins(self):
        self.raw(
            "CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT,"
            " updated_at TEXT);"
            "INSERT INTO app_settings VALUES('vietqr_bank','MB','');"
            "INSERT INTO app_settings VALUES"
            "(CAST('vietqr_bank' AS BLOB),'VCB','');")
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM app_settings"
                    " WHERE key='vietqr_bank'").fetchone()[0],
                "VCB")
        finally:
            conn.close()

    def test_blob_member_code_collision_opens(self):
        self.raw(
            "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT UNIQUE,"
            " full_name TEXT, phone TEXT);"
            "INSERT INTO members VALUES(1,'HV0','A','0900');"
            "INSERT INTO members VALUES"
            "(2,CAST('HV0' AS BLOB),'B','0901');")
        conn = init_db(self.db_path)
        try:
            codes = [row[0] for row in conn.execute(
                "SELECT code FROM members ORDER BY id")]
            self.assertEqual(len(codes), 2)
            self.assertTrue(all(isinstance(code, str) for code in codes))
            self.assertEqual(len(set(codes)), 2)
        finally:
            conn.close()

    def test_blob_webp_avatar_extracted(self):
        webp = b"RIFF\x10\x00\x00\x00WEBPVP8 " + b"x" * 20
        conn = sqlite3.connect(self.db_path)
        conn.execute(
            "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
            " full_name TEXT, phone TEXT, avatar_path BLOB)")
        conn.execute(
            "INSERT INTO members VALUES(1,'HV0','A','0900',?)", (webp,))
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            avatar = conn.execute(
                "SELECT avatar_path FROM members").fetchone()[0]
            self.assertTrue(avatar.startswith("/faces/"), avatar)
            self.assertTrue(avatar.endswith(".webp"), avatar)
            self.assertTrue(
                (Path(self.tmp.name) / "faces"
                 / avatar.removeprefix("/faces/")).is_file())
        finally:
            conn.close()


class PayloadImageKeyTest(Audit118Base):
    def test_fullwidth_image_key_externalized(self):
        jpg = b"\xff\xd8\xff" + b"x" * 200
        payload = {
            "ｉｍａｇｅ": "data:image/jpeg;base64,"
            + base64.b64encode(jpg).decode(),
        }
        cleaned = externalize_payload_images(
            payload, Path(self.tmp.name))
        self.assertTrue(
            cleaned["ｉｍａｇｅ"].startswith("/faces/"), cleaned)


if __name__ == "__main__":
    unittest.main()
