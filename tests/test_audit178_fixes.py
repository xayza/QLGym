"""Vòng rà soát 178 — DB/sao lưu/tối ưu sâu lần mười.

B1 Bảng tạm rebuild sót sau khi DROP bảng cũ mà chưa kịp RENAME (tắt
    máy giữa chừng): dữ liệu nằm ở <bảng>__qlgym_new, bảng chính vừa
    được SCHEMA tạo trống — mở lại app là dữ liệu mồ côi trong bảng
    tạm, không ai khôi phục (chỉ promotions_new/app_settings_new từng
    có đường khôi phục riêng).
B2 Chỉ mục trùng tên bảng nghiệp vụ chặn mở app: index 'members' hay
    'subscription_freezes' trên bảng khác làm CREATE TABLE vỡ
    "there is already an index named ..." — _rename_schema_collisions
    chỉ đổi tên view/index/trigger trùng tên bảng tạm rebuild hoặc
    view trùng tên bảng, không đổi tên index trùng tên bảng.
B3 Bảng cũ thiếu cột id được rebuild đánh lại id 1..N thay vì giữ
    rowid: subscriptions rowid 5, 9 thành id 1, 2 nên hóa đơn tham
    chiếu subscription_id 5 thành mồ côi (JOIN ra 0 dòng).
B4 Optimize không dọn file .tmp cũ trong faces/ khi tên không bắt đầu
    bằng dấu chấm: chỉ file tạm dot-prefixed mới được xét, file
    "stale.tmp" cũ nằm lại mãi dù nhiệm vụ là "chỉ dọn ảnh mồ côi
    và .tmp cũ".
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import init_db, optimize_database


class Audit178Base(unittest.TestCase):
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


class LeftoverRebuildTmpTest(Audit178Base):
    def test_members_tmp_restored_when_main_dropped(self):
        # B1: crash sau DROP members, trước RENAME tmp -> main.
        self.raw(
            "CREATE TABLE members__qlgym_new ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " code TEXT NOT NULL DEFAULT '',"
            " full_name TEXT NOT NULL DEFAULT '',"
            " phone TEXT NOT NULL DEFAULT '');"
            "INSERT INTO members__qlgym_new(code, full_name, phone)"
            " VALUES ('HV0001','Nguyen A','0901'),"
            " ('HV0002','Tran B','0902');"
        )
        conn = self.open_app()
        try:
            names = [row[0] for row in conn.execute(
                "SELECT full_name FROM members ORDER BY id")]
            self.assertEqual(names, ["Nguyen A", "Tran B"])
        finally:
            conn.close()

    def test_plans_tmp_restored_when_main_dropped(self):
        # B1: cùng đường khôi phục cho bảng khác (plans).
        self.raw(
            "CREATE TABLE plans__qlgym_new ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " name TEXT NOT NULL DEFAULT '',"
            " price_vnd INTEGER NOT NULL DEFAULT 0,"
            " duration_months INTEGER NOT NULL DEFAULT 1);"
            "INSERT INTO plans__qlgym_new(name, price_vnd, duration_months)"
            " VALUES ('6 thang', 300000, 6);"
        )
        conn = self.open_app()
        try:
            row = conn.execute(
                "SELECT name, price_vnd FROM plans WHERE name='6 thang'"
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row[1], 300000)
        finally:
            conn.close()

    def test_tmp_ignored_when_main_has_data(self):
        # Guard: crash trước DROP bảng cũ thì bảng chính vẫn có dữ
        # liệu thật — bảng tạm chỉ là bản sao, không được đè mất.
        self.raw(
            "CREATE TABLE members (id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " code TEXT NOT NULL DEFAULT '', full_name TEXT NOT NULL"
            " DEFAULT '', phone TEXT NOT NULL DEFAULT '');"
            "INSERT INTO members(code, full_name, phone)"
            " VALUES ('HV0001','Nguyen A','0901');"
            "CREATE TABLE members__qlgym_new ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " code TEXT NOT NULL DEFAULT '',"
            " full_name TEXT NOT NULL DEFAULT '',"
            " phone TEXT NOT NULL DEFAULT '');"
            "INSERT INTO members__qlgym_new(code, full_name, phone)"
            " VALUES ('HV0009','Ban Sao','0909');"
        )
        conn = self.open_app()
        try:
            names = [row[0] for row in conn.execute(
                "SELECT full_name FROM members")]
            self.assertEqual(names, ["Nguyen A"])
        finally:
            conn.close()

    def test_empty_tmp_does_not_block_open(self):
        self.raw(
            "CREATE TABLE members__qlgym_new ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " code TEXT NOT NULL DEFAULT '');"
        )
        conn = self.open_app()
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM members").fetchone()[0],
                0)
        finally:
            conn.close()


class IndexTableNameCollisionTest(Audit178Base):
    def test_index_named_members_does_not_block_open(self):
        # B2: index 'members' trên bảng khác chặn CREATE TABLE members.
        self.raw(
            "CREATE TABLE other (id INTEGER PRIMARY KEY, x TEXT);"
            "CREATE INDEX members ON other(x);"
        )
        conn = self.open_app()
        try:
            kind = conn.execute(
                "SELECT type FROM sqlite_master"
                " WHERE name='members'").fetchone()[0]
            self.assertEqual(kind, "table")
            conn.execute(
                "INSERT INTO members(code, full_name, phone)"
                " VALUES('HV0001','A','0901')")
            conn.commit()
        finally:
            conn.close()

    def test_index_named_subscription_freezes_does_not_block_open(self):
        # B2: cùng lỗi với bảng khác trong SCHEMA.
        self.raw(
            "CREATE TABLE other (id INTEGER PRIMARY KEY, x TEXT);"
            "CREATE INDEX subscription_freezes ON other(x);"
        )
        conn = self.open_app()
        try:
            kind = conn.execute(
                "SELECT type FROM sqlite_master"
                " WHERE name='subscription_freezes'").fetchone()[0]
            self.assertEqual(kind, "table")
        finally:
            conn.close()


class MissingIdRowidTest(Audit178Base):
    def test_subscriptions_without_id_keep_rowid(self):
        # B3: rowid 5, 9 là danh tính mà hóa đơn đang tham chiếu.
        self.raw(
            "CREATE TABLE subscriptions ("
            " member_id INTEGER NOT NULL DEFAULT 0,"
            " plan_id INTEGER NOT NULL DEFAULT 0,"
            " start_date TEXT NOT NULL DEFAULT '',"
            " end_date TEXT NOT NULL DEFAULT '',"
            " status TEXT NOT NULL DEFAULT 'active');"
            "INSERT INTO subscriptions(rowid, member_id, plan_id,"
            " start_date, end_date) VALUES"
            " (5, 1, 1, '2026-12-01', '2027-01-01'),"
            " (9, 2, 1, '2026-12-01', '2027-01-01');"
            "CREATE TABLE invoices (id INTEGER PRIMARY KEY,"
            " member_id INTEGER, subscription_id INTEGER,"
            " total_vnd INTEGER);"
            "INSERT INTO invoices VALUES (1, 1, 5, 300000);"
        )
        conn = self.open_app()
        try:
            ids = [row[0] for row in conn.execute(
                "SELECT id FROM subscriptions ORDER BY id")]
            self.assertEqual(ids, [5, 9])
            joined = conn.execute(
                "SELECT COUNT(*) FROM invoices i"
                " JOIN subscriptions s ON s.id = i.subscription_id"
            ).fetchone()[0]
            self.assertEqual(joined, 1)
        finally:
            conn.close()

    def test_members_without_id_keep_rowid_and_seq(self):
        # B3: id mới sau rebuild nối tiếp rowid lớn nhất, không về 1.
        self.raw(
            "CREATE TABLE members (code TEXT, full_name TEXT, phone TEXT);"
            "INSERT INTO members(rowid, code, full_name, phone) VALUES"
            " (3, 'HV0003', 'A', '0901'), (4, 'HV0004', 'B', '0902');"
        )
        conn = self.open_app()
        try:
            ids = [row[0] for row in conn.execute(
                "SELECT id FROM members ORDER BY id")]
            self.assertEqual(ids, [3, 4])
            cur = conn.execute(
                "INSERT INTO members(code, full_name, phone)"
                " VALUES ('HV0005','C','0903')")
            self.assertEqual(cur.lastrowid, 5)
            conn.commit()
        finally:
            conn.close()

    def test_without_rowid_without_id_still_opens(self):
        # Guard: bảng WITHOUT ROWID không có rowid để giữ thì đánh
        # lại 1..N như cũ, không được sập.
        self.raw(
            "CREATE TABLE members (code TEXT PRIMARY KEY,"
            " full_name TEXT, phone TEXT)"
            " WITHOUT ROWID;"
            "INSERT INTO members(code, full_name, phone)"
            " VALUES ('HV0001','A','0901');"
        )
        conn = self.open_app()
        try:
            ids = [row[0] for row in conn.execute(
                "SELECT id FROM members")]
            self.assertEqual(ids, [1])
        finally:
            conn.close()


class OptimizeStaleTmpTest(Audit178Base):
    def _faces_with(self, files):
        conn = self.open_app()
        faces = self.db_path.parent / "faces"
        faces.mkdir(exist_ok=True)
        old = time.time() - 7200
        for name, mtime in files:
            path = faces / name
            path.write_bytes(b"x")
            if mtime == "old":
                os.utime(path, (old, old))
        return conn, faces

    def test_old_non_dot_tmp_removed(self):
        # B4: stale.tmp cũ (>1 giờ) phải đi như file tạm dot-prefixed.
        conn, faces = self._faces_with([("stale.tmp", "old")])
        try:
            optimize_database(conn)
        finally:
            conn.close()
        self.assertFalse((faces / "stale.tmp").exists())

    def test_fresh_non_dot_tmp_kept(self):
        # Guard: .tmp mới có thể đang được luồng khác ghi thì giữ.
        conn, faces = self._faces_with([("fresh.tmp", "new")])
        try:
            optimize_database(conn)
        finally:
            conn.close()
        self.assertTrue((faces / "fresh.tmp").exists())

    def test_old_dot_tmp_still_removed(self):
        # Guard: hành vi cũ với file tạm dot-prefixed vẫn giữ.
        conn, faces = self._faces_with([(".old.abc.tmp", "old")])
        try:
            optimize_database(conn)
        finally:
            conn.close()
        self.assertFalse((faces / ".old.abc.tmp").exists())


if __name__ == "__main__":
    unittest.main()
