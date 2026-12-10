"""Vòng rà soát 133 — DB/sao lưu sâu lần bảy (vòng cuối chuỗi 34–133).

EI1 View/index trùng tên bảng tạm rebuild (promotions_new,
    members__qlgym_new...) làm DROP TABLE vỡ "use DROP VIEW/INDEX",
    app không mở được DB cũ.
EI2 Cột nghiệp vụ dạng GENERATED (avatar_path/full_name) không bị
    rebuild: thêm hội viên vỡ "cannot INSERT into generated column".
EI3 Avatar/raw_payload dạng BLOB chèn lúc app đang chạy: optimize
    xóa avatar BLOB (data URI/bytes ảnh thật) thành rỗng thay vì
    tách ra file như migration lúc mở DB.
EI4 Bản sao lưu nông chỉ có users+members (thiếu plans/subscriptions/
    invoices/payments/checkins) vẫn được tin: auto_backup không tạo
    bản hôm nay thật, health báo có đường khôi phục giả.
EI5 Ảnh mặt tên file Unicode (/faces/ảnh123.jpg): persist coi rác
    xóa avatar, optimize xóa luôn file đang tham chiếu, server không
    giải mã %XX nên trình duyệt xin ảnh cũng 404.
EI6 JS toast tối ưu cắt cụt dung lượng thập phân, tên bản sao lưu
    hiện nguyên văn biến thể (harness JS riêng).
"""
from __future__ import annotations

import base64
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbmod
from app import services
from app.db import init_db

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 200
DATAURI = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "qlgym.db"
        self.conn = init_db(self.path)

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()


class TestTmpNameCollisions(_Base):
    def _reopen(self):
        self.conn.close()
        self.conn = init_db(self.path)
        return self.conn

    def test_view_promotions_new_old_check(self):
        self.conn.execute("CREATE VIEW promotions_new AS SELECT 1 AS x")
        self.conn.commit()
        self.conn.close()
        raw = sqlite3.connect(self.path)
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("ALTER TABLE promotions RENAME TO promotions_old")
        raw.execute(
            "CREATE TABLE promotions(id INTEGER PRIMARY KEY AUTOINCREMENT,"
            "name TEXT NOT NULL,start_date TEXT NOT NULL,end_date TEXT NOT NULL,"
            "plan_id INTEGER,benefit_type TEXT NOT NULL CHECK(benefit_type IN"
            " ('discount_percent','gift_plan')),discount_value INTEGER NOT NULL"
            " DEFAULT 0,bonus_days INTEGER NOT NULL DEFAULT 0,applies_to TEXT"
            " NOT NULL DEFAULT 'all',usage_limit INTEGER,is_active INTEGER NOT"
            " NULL DEFAULT 1,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            "updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,deleted_at TEXT,"
            "version INTEGER NOT NULL DEFAULT 0)")
        raw.execute("DROP TABLE promotions_old")
        raw.commit()
        raw.close()
        conn = self._reopen()
        self.assertIsNotNone(conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name='promotions'").fetchone())

    def test_view_and_index_rebuild_tmp_name(self):
        for kind in ("view", "index"):
            with self.subTest(kind=kind), \
                    tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "qlgym.db"
                conn = init_db(path)
                if kind == "view":
                    conn.execute(
                        "CREATE VIEW members__qlgym_new AS SELECT 1 AS x")
                else:
                    conn.execute(
                        "CREATE INDEX members__qlgym_new ON members(code)")
                conn.execute(
                    "ALTER TABLE members ADD COLUMN legacy_note TEXT NOT NULL")
                conn.commit()
                conn.close()
                conn = init_db(path)
                try:
                    member = services.create_member(conn, {
                        "code": "M1", "full_name": "An",
                        "phone": "0901234567"})
                    self.assertEqual(member["code"], "M1")
                finally:
                    conn.close()


class TestGeneratedColumns(unittest.TestCase):
    def test_generated_known_columns_rebuilt(self):
        for col, expr in (("avatar_path", "'/faces/x.jpg'"),
                          ("full_name", "code")):
            with self.subTest(col=col), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "qlgym.db"
                raw = sqlite3.connect(path)
                cols = ("id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT,"
                        " full_name TEXT, phone TEXT, avatar_path TEXT")
                cols = cols.replace(
                    f"{col} TEXT",
                    f"{col} TEXT GENERATED ALWAYS AS ({expr}) VIRTUAL")
                raw.execute(f"CREATE TABLE members({cols})")
                raw.execute(
                    "INSERT INTO members(code, phone) VALUES('OLD','0901234567')"
                    if col == "full_name" else
                    "INSERT INTO members(code, full_name, phone)"
                    " VALUES('OLD','Cũ','0901234567')")
                raw.commit()
                raw.close()
                conn = init_db(path)
                try:
                    member = services.create_member(conn, {
                        "code": "M1", "full_name": "An",
                        "phone": "0901234568"})
                    self.assertEqual(member["full_name"], "An")
                    old = conn.execute(
                        "SELECT full_name FROM members WHERE code='OLD'"
                    ).fetchone()
                    self.assertTrue(old[0])
                finally:
                    conn.close()


class TestBlobAvatarOptimize(_Base):
    def test_blob_avatar_and_payload_externalized(self):
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone,avatar_path)"
            " VALUES('M1','A','0901234567',?)",
            (sqlite3.Binary(DATAURI.encode()),))
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone,avatar_path)"
            " VALUES('M2','B','0901234568',?)",
            (sqlite3.Binary(JPEG),))
        payload = json.dumps({"image": DATAURI})
        self.conn.execute(
            "INSERT INTO face_events(external_member_id,result,occurred_at,"
            "raw_payload) VALUES('X','rejected',CURRENT_TIMESTAMP,?)",
            (sqlite3.Binary(payload.encode()),))
        self.conn.commit()
        dbmod.optimize_database(self.conn)
        avatars = [row[0] for row in self.conn.execute(
            "SELECT avatar_path FROM members ORDER BY code")]
        for avatar in avatars:
            self.assertTrue(str(avatar).startswith("/faces/"), avatar)
            self.assertTrue(
                (Path(self.tmp.name) / "faces"
                 / str(avatar).removeprefix("/faces/")).is_file())
        raw_payload = self.conn.execute(
            "SELECT raw_payload FROM face_events").fetchone()[0]
        self.assertNotIn("data:image", str(raw_payload))


class TestShallowBackup(_Base):
    def test_backup_missing_core_tables_not_trusted(self):
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        fake = backups / f"qlgym-{date.today().isoformat()}.db"
        raw = sqlite3.connect(fake)
        raw.execute("CREATE TABLE users(id INTEGER PRIMARY KEY,"
                    " username TEXT, password_hash TEXT)")
        raw.execute("CREATE TABLE members(id INTEGER PRIMARY KEY,"
                    " code TEXT, full_name TEXT, phone TEXT)")
        raw.execute("INSERT INTO members VALUES(1,'M1','A','0901234567')")
        raw.commit()
        raw.close()
        self.assertFalse(dbmod._backup_file_ok(fake))
        self.assertEqual(dbmod.database_health(self.conn)["backups_count"], 0)
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('REAL','Thật','0901234567')")
        self.conn.commit()
        dest = dbmod.auto_backup_db(self.path)
        check = sqlite3.connect(dest)
        try:
            codes = [row[0] for row in check.execute(
                "SELECT code FROM members")]
        finally:
            check.close()
        self.assertIn("REAL", codes)


class TestUnicodeFaceFile(_Base):
    def test_unicode_face_avatar_kept(self):
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir()
        (faces / "ảnh123.jpg").write_bytes(JPEG)
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone,avatar_path)"
            " VALUES('M1','A','0901234567','/faces/ảnh123.jpg')")
        self.conn.commit()
        dbmod.optimize_database(self.conn)
        self.assertTrue((faces / "ảnh123.jpg").is_file())
        avatar = self.conn.execute(
            "SELECT avatar_path FROM members").fetchone()[0]
        self.assertEqual(avatar, "/faces/ảnh123.jpg")
        member = services.create_member(self.conn, {
            "code": "M2", "full_name": "B", "phone": "0901234568",
            "avatar_path": "/faces/ảnh123.jpg"})
        self.assertEqual(member["avatar_path"], "/faces/ảnh123.jpg")


if __name__ == "__main__":
    unittest.main()
