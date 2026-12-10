"""Vòng 103: DB/migration/sao lưu sâu lần năm.

Lỗi tái hiện trước khi sửa:
- Hình dạng schema đời cũ chặn mở app: CHECK cũ (role 'Admin',
  status 'Active') vỡ khi chuẩn hóa giá trị; tên bảng/cột/view khác
  hoa thường (Members/Code) vỡ duplicate column / no such column /
  foreign key mismatch; id không phải INTEGER PRIMARY KEY (trùng,
  NULL, dạng chữ, khóa ghép, WITHOUT ROWID kể cả app_settings) vỡ
  foreign key mismatch / no such column: rowid.
- Cột thừa đời cũ NOT NULL không mặc định / UNIQUE / FK tới bảng
  không tồn tại: app mở được nhưng thêm hội viên vỡ NOT NULL /
  no such table (ứng viên ghi nhận từ vòng 88).
- Sao lưu: file rác đúng tên ngày chiếm suất keep_days làm prune xóa
  mất bản tốt cũ; bản sao lưu schema nông (users/members chỉ có id)
  hoặc hỏng khóa ngoại vẫn được tin là khôi phục được nên
  auto_backup không tạo lại.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path

from app.db import _backup_file_ok, auto_backup_db, database_health, init_db


class Audit103Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "qlgym.db"

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, script):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(script)
        conn.commit()
        conn.close()

    def open_app(self):
        return init_db(self.db_path)


class LegacySchemaShapeTest(Audit103Base):
    def test_legacy_check_constraints_do_not_block_open(self):
        self.raw(
            """
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT,
                password_hash TEXT,
                role TEXT CHECK(role IN ('Admin','Staff')),
                is_active INTEGER);
            INSERT INTO users VALUES(1,'boss','x','Admin',1);
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                price_vnd INTEGER, duration_months INTEGER);
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                member_id INTEGER, plan_id INTEGER, start_date TEXT,
                end_date TEXT,
                status TEXT CHECK(status IN ('Active','Expired')));
            INSERT INTO members VALUES(1,'HV0','A','0900');
            INSERT INTO plans VALUES(1,'1 tháng',100,1);
            INSERT INTO subscriptions VALUES
                (1,1,1,'2026-01-01','2026-02-01','Active');
            """
        )
        conn = self.open_app()
        try:
            self.assertEqual(
                conn.execute(
                    "SELECT role FROM users WHERE username='boss'"
                ).fetchone()[0],
                "admin",
            )
            self.assertEqual(
                conn.execute("SELECT status FROM subscriptions").fetchone()[0],
                "active",
            )
            conn.execute(
                "INSERT INTO users(username,password_hash,role)"
                " VALUES('staff1','x','staff')")
            conn.commit()
        finally:
            conn.close()

    def test_name_case_variants_open_and_keep_data(self):
        for script in (
            "CREATE TABLE Members(id INTEGER PRIMARY KEY, code TEXT);"
            "INSERT INTO Members VALUES(1,'HV0');",
            "CREATE TABLE members(ID INTEGER PRIMARY KEY, Code TEXT,"
            " Full_Name TEXT, Phone TEXT);"
            "INSERT INTO members VALUES(1,'HV0','A','0900');",
            "CREATE VIEW Members AS SELECT 1 AS id;",
        ):
            with self.subTest(script=script[:40]):
                self.db_path.unlink(missing_ok=True)
                self.raw(script)
                conn = self.open_app()
                try:
                    conn.execute(
                        "INSERT INTO members(code,full_name,phone)"
                        " VALUES('HV9','B','0909')")
                    conn.commit()
                    codes = {
                        row[0] for row in conn.execute(
                            "SELECT code FROM members")}
                    self.assertIn("HV9", codes)
                finally:
                    conn.close()

    def test_id_shape_variants_open_and_insert(self):
        cases = {
            "dup-null-id": (
                "CREATE TABLE members(id INTEGER, code TEXT,"
                " full_name TEXT, phone TEXT);"
                "INSERT INTO members VALUES(1,'HV0','A','0900'),"
                "(1,'HV1','B','0901'),(NULL,'HV2','C','0902');"
            ),
            "text-id": (
                "CREATE TABLE members(id TEXT, code TEXT,"
                " full_name TEXT, phone TEXT);"
                "INSERT INTO members VALUES('1','HV0','A','0900'),"
                "('abc','HV1','B','0901');"
            ),
            "composite-pk": (
                "CREATE TABLE members(id INTEGER, code TEXT,"
                " full_name TEXT, phone TEXT, PRIMARY KEY(id,code));"
                "INSERT INTO members VALUES(1,'HV0','A','0900');"
            ),
            "without-rowid": (
                "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
                " full_name TEXT, phone TEXT) WITHOUT ROWID;"
                "INSERT INTO members VALUES(1,'HV0','A','0900');"
            ),
            "settings-without-rowid": (
                "CREATE TABLE app_settings(key TEXT PRIMARY KEY,"
                " value TEXT, updated_at TEXT) WITHOUT ROWID;"
                "INSERT INTO app_settings VALUES('vietqr_bank','MB','');"
            ),
        }
        for name, script in cases.items():
            with self.subTest(name=name):
                self.db_path.unlink(missing_ok=True)
                self.raw(script)
                conn = self.open_app()
                try:
                    cur = conn.execute(
                        "INSERT INTO members(code,full_name,phone)"
                        " VALUES('HV9','Z','0909')")
                    conn.commit()
                    row = conn.execute(
                        "SELECT id FROM members WHERE code='HV9'"
                    ).fetchone()
                    self.assertIsInstance(row[0], int)
                    self.assertEqual(row[0], cur.lastrowid)
                    ids = [r[0] for r in conn.execute(
                        "SELECT id FROM members")]
                    self.assertEqual(len(ids), len(set(ids)))
                    self.assertTrue(all(isinstance(i, int) for i in ids))
                    if name == "settings-without-rowid":
                        self.assertEqual(
                            conn.execute(
                                "SELECT value FROM app_settings"
                                " WHERE key='vietqr_bank'").fetchone()[0],
                            "MB",
                        )
                finally:
                    conn.close()

    def test_extra_blocking_columns_do_not_break_inserts(self):
        cases = {
            "notnull": (
                "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
                " full_name TEXT, phone TEXT,"
                " legacy_note TEXT NOT NULL);"
                "INSERT INTO members VALUES(1,'HV0','A','0900','hi');"
            ),
            "unique-notnull": (
                "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
                " full_name TEXT, phone TEXT,"
                " legacy_code TEXT UNIQUE NOT NULL);"
                "INSERT INTO members VALUES(1,'HV0','A','0900','X');"
            ),
            "fk-missing": (
                "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
                " full_name TEXT, phone TEXT,"
                " gym_id INTEGER REFERENCES gyms(id));"
                "INSERT INTO members VALUES(1,'HV0','A','0900',NULL);"
            ),
        }
        for name, script in cases.items():
            with self.subTest(name=name):
                self.db_path.unlink(missing_ok=True)
                self.raw(script)
                conn = self.open_app()
                try:
                    conn.execute(
                        "INSERT INTO members(code,full_name,phone)"
                        " VALUES('HV9','Z','0909')")
                    conn.execute(
                        "INSERT INTO members(code,full_name,phone)"
                        " VALUES('HV10','Y','0910')")
                    conn.commit()
                    self.assertEqual(
                        conn.execute(
                            "SELECT COUNT(*) FROM members").fetchone()[0],
                        3,
                    )
                finally:
                    conn.close()

    def test_virtual_table_members_rebuilt(self):
        self.raw(
            "CREATE VIRTUAL TABLE members USING fts5(code, full_name,"
            " phone);"
            "INSERT INTO members VALUES('HV0','A','0900');"
        )
        conn = self.open_app()
        try:
            conn.execute(
                "INSERT INTO members(code,full_name,phone)"
                " VALUES('HV9','Z','0909')")
            conn.commit()
            self.assertEqual(
                {row[0] for row in conn.execute(
                    "SELECT code FROM members")},
                {"HV0", "HV9"},
            )
        finally:
            conn.close()

    def test_index_name_case_wrong_definition_replaced(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            CREATE INDEX IDX_MEMBERS_NAME ON members(phone);
            """
        )
        conn = self.open_app()
        try:
            rows = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index'"
                " AND lower(name)='idx_members_name'").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertIn("full_name", rows[0][0])
        finally:
            conn.close()


class BackupTrustTest(Audit103Base):
    def make_db_with_member(self):
        conn = self.open_app()
        conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('HV0','A','0900')")
        conn.commit()
        conn.close()

    def test_prune_junk_does_not_delete_good_backup(self):
        self.make_db_with_member()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        today = date.today()
        good = backups / f"qlgym-{today - timedelta(days=5)}.db"
        shutil.copy(self.db_path, good)
        old = time.time() - 7200
        for days in (1, 2, 3):
            junk = backups / f"qlgym-{today - timedelta(days=days)}.db"
            junk.write_bytes(b"junk" * 100)
            os.utime(junk, (old, old))
        result = auto_backup_db(self.db_path, keep_days=2, force=True)
        self.assertIsNotNone(result)
        self.assertTrue(good.exists(), "bản tốt cũ bị prune xóa mất")
        self.assertTrue(_backup_file_ok(good))

    def test_shallow_schema_backup_not_trusted(self):
        self.make_db_with_member()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        dest = backups / f"qlgym-{date.today()}.db"
        conn = sqlite3.connect(dest)
        conn.execute("CREATE TABLE users(id INTEGER)")
        conn.execute("CREATE TABLE members(id INTEGER)")
        conn.commit()
        conn.close()
        self.assertFalse(_backup_file_ok(dest))
        # Kiểm tra sao lưu không để lại file phụ -wal/-shm: bản sao lưu
        # mới thay vào cùng tên mà file phụ cũ còn sót thì lần mở sau
        # SQLite có thể áp WAL cũ vào bản mới.
        self.assertFalse(Path(f"{dest}-wal").exists())
        self.assertFalse(Path(f"{dest}-shm").exists())
        result = auto_backup_db(self.db_path)
        self.assertEqual(result, dest)
        self.assertFalse(Path(f"{dest}-wal").exists())
        self.assertFalse(Path(f"{dest}-shm").exists())
        conn = sqlite3.connect(dest)
        try:
            self.assertEqual(
                conn.execute("SELECT code FROM members").fetchone()[0],
                "HV0",
            )
        finally:
            conn.close()

    def test_fk_broken_backup_not_trusted(self):
        self.make_db_with_member()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        dest = backups / f"qlgym-{date.today()}.db"
        shutil.copy(self.db_path, dest)
        conn = sqlite3.connect(dest)
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO subscriptions(member_id,plan_id,start_date,"
            "end_date) VALUES(999,999,'2026-01-01','2026-02-01')")
        conn.commit()
        conn.close()
        self.assertFalse(_backup_file_ok(dest))
        conn = self.open_app()
        try:
            self.assertEqual(database_health(conn)["backups_count"], 0)
        finally:
            conn.close()
        auto_backup_db(self.db_path)
        conn = sqlite3.connect(dest)
        try:
            self.assertEqual(
                conn.execute(
                    "PRAGMA foreign_key_check").fetchall(), [])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
