"""Vong ra soat 208 — DB/sao luu sau lan 14 (75/100 chuoi 134-233).

A Bang tam rebuild sot: app_settings__qlgym_new bi vong khoi phuc bo
  qua (chi app_settings_new co duong rieng), users__qlgym_new khi bang
  chinh chi con admin seed mac dinh, bang tam thieu cot id.
B Health: DB chi co chi phi/cai dat ma ban sao luu rong van duoc dem.
C Khuyen mai plan_id='' (moi goi) lam hong khoa ngoai, ban sao luu
  chua no khong duoc tin.
D Optimize xoa anh con duoc payload tham chieu dang bien the
  (/FACES/, gach cheo nguoc, tuong doi, \\u002f, khoang trang, NFD).
E Ban sao luu nong du bang loi nhung thieu bang tien (expenses...)
  van duoc tin, auto_backup khong tao lai ban day du.
F Prune khong don file phu -wal/-journal mo coi (file .db da mat).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unicodedata
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbmod
from app.db import auto_backup_db, database_health, init_db, optimize_database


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

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.path)
        return self.conn


class TmpLeftoverTest(_Base):
    def test_app_settings_rebuild_tmp_recovered(self):
        self.conn.execute("DELETE FROM app_settings")
        self.conn.execute(
            "CREATE TABLE app_settings__qlgym_new"
            "(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
        self.conn.execute(
            "INSERT INTO app_settings__qlgym_new VALUES"
            "('vietqr_bank', 'MB', '2026-01-01 00:00:00')")
        self.conn.commit()
        conn = self.reopen()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'vietqr_bank'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "MB")

    def test_users_tmp_recovered_when_main_only_seed_admin(self):
        self.conn.execute(
            "CREATE TABLE users__qlgym_new(id INTEGER PRIMARY KEY,"
            " username TEXT, password_hash TEXT, full_name TEXT,"
            " role TEXT, is_active INTEGER, created_at TEXT,"
            " updated_at TEXT)")
        self.conn.execute(
            "INSERT INTO users__qlgym_new VALUES(7, 'boss', ?, 'Boss',"
            " 'admin', 1, '', '')",
            (dbmod.hash_password("boss123"),))
        self.conn.commit()
        conn = self.reopen()
        rows = [tuple(r) for r in conn.execute(
            "SELECT id, username FROM users")]
        self.assertEqual(rows, [(7, "boss")])

    def test_members_tmp_without_id_recovered(self):
        self.conn.execute(
            "CREATE TABLE members__qlgym_new"
            "(code TEXT, full_name TEXT, phone TEXT)")
        self.conn.execute(
            "INSERT INTO members__qlgym_new VALUES"
            "('HV9', 'Chin', '0909'), ('HV10', 'Muoi', '0910')")
        self.conn.commit()
        conn = self.reopen()
        rows = [tuple(r) for r in conn.execute(
            "SELECT id, code FROM members ORDER BY id")]
        self.assertEqual([r[1] for r in rows], ["HV9", "HV10"])
        self.assertTrue(all(isinstance(r[0], int) and r[0] > 0
                            for r in rows))

    def test_tmp_ignored_when_main_has_real_data(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES('HV1', 'A', '0901')")
        self.conn.execute(
            "CREATE TABLE members__qlgym_new(id INTEGER PRIMARY KEY,"
            " code TEXT, full_name TEXT, phone TEXT)")
        self.conn.execute(
            "INSERT INTO members__qlgym_new VALUES(9, 'HV9', 'Chin', '0909')")
        self.conn.commit()
        conn = self.reopen()
        codes = [r[0] for r in conn.execute("SELECT code FROM members")]
        self.assertEqual(codes, ["HV1"])


class HealthBusinessDataTest(_Base):
    def _empty_backup_today(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        empty_path = Path(other.name) / "empty.db"
        init_db(empty_path).close()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"qlgym-{date.today().isoformat()}.db"
        shutil.copy(empty_path, dest)
        return dest

    def test_expenses_only_db_empty_backup_not_counted(self):
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES(?, 'dien', 100000)",
            ((date.today() - timedelta(days=1)).isoformat(),))
        self.conn.commit()
        self._empty_backup_today()
        health = database_health(self.conn)
        self.assertEqual(health["backups_count"], 0)
        self.assertEqual(health["latest_backup"], "")

    def test_settings_only_db_empty_backup_not_counted(self):
        self.conn.execute(
            "INSERT INTO app_settings(key, value)"
            " VALUES('vietqr_bank', 'MB')")
        self.conn.commit()
        self._empty_backup_today()
        self.assertEqual(database_health(self.conn)["backups_count"], 0)

    def test_empty_db_empty_backup_still_counted(self):
        self._empty_backup_today()
        self.assertEqual(database_health(self.conn)["backups_count"], 1)


class PromotionEmptyPlanIdTest(_Base):
    def test_empty_plan_id_becomes_null_and_backup_ok(self):
        today = date.today()
        self.conn.execute("PRAGMA foreign_keys=OFF")
        self.conn.execute(
            "INSERT INTO promotions(name, start_date, end_date, plan_id,"
            " benefit_type, discount_value, applies_to, is_active)"
            " VALUES('KM', ?, ?, '', 'discount_percent', 10, 'all', 1)",
            ((today - timedelta(days=1)).isoformat(),
             (today + timedelta(days=30)).isoformat()))
        self.conn.commit()
        conn = self.reopen()
        row = conn.execute(
            "SELECT plan_id, is_active FROM promotions").fetchone()
        self.assertIsNone(row[0])
        self.assertEqual(row[1], 1)
        self.assertEqual(
            conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        conn.close()
        dest = auto_backup_db(self.path, force=True)
        self.assertIsNotNone(dest)
        self.assertTrue(dbmod._backup_file_ok(dest))
        self.conn = init_db(self.path)


class OptimizeReferencedVariantsTest(_Base):
    def test_payload_variant_refs_keep_files(self):
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir(exist_ok=True)
        nfd_name = unicodedata.normalize("NFD", "ảnh.jpg")
        names = ["upper.jpg", "back.jpg", "rel.jpg", "esc.jpg",
                 "sp ace.jpg", nfd_name]
        for name in names:
            (faces / name).write_bytes(b"\xff\xd8\xffx")
        (faces / "orphan.jpg").write_bytes(b"\xff\xd8\xffx")
        payloads = [
            r'{"a":"/FACES/upper.jpg"}',
            r'{"a":"\\faces\\back.jpg"}',
            r'{"a":"faces/rel.jpg"}',
            r'{"a":"\u002ffaces\u002fesc.jpg"}',
            r'{"a":"/faces/sp ace.jpg"}',
            '{"a":"/faces/' + unicodedata.normalize("NFC", "ảnh.jpg") + '"}',
        ]
        for payload in payloads:
            self.conn.execute(
                "INSERT INTO face_events(result, occurred_at, raw_payload)"
                " VALUES('accepted', datetime('now'), ?)", (payload,))
        self.conn.commit()
        result = optimize_database(self.conn)
        for name in names:
            self.assertTrue((faces / name).exists(), name)
        self.assertFalse((faces / "orphan.jpg").exists())
        self.assertEqual(result["removed_orphan_files"], 1)


class ShallowBackupTablesTest(_Base):
    def test_core_only_backup_not_trusted_and_recreated_full(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES('HV1', 'A', '0901')")
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES(?, 'dien', 100000)",
            ((date.today() - timedelta(days=1)).isoformat(),))
        self.conn.commit()
        self.conn.close()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"qlgym-{date.today().isoformat()}.db"
        raw = sqlite3.connect(dest)
        raw.executescript(
            """
            CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT,
                password_hash TEXT);
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                duration_months INTEGER, price_vnd INTEGER);
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                member_id INTEGER, plan_id INTEGER, start_date TEXT,
                end_date TEXT);
            CREATE TABLE invoices(id INTEGER PRIMARY KEY,
                member_id INTEGER, total_vnd INTEGER);
            CREATE TABLE payments(id INTEGER PRIMARY KEY,
                invoice_id INTEGER, amount_vnd INTEGER);
            CREATE TABLE checkins(id INTEGER PRIMARY KEY,
                member_id INTEGER, checkin_at TEXT);
            INSERT INTO members VALUES(1, 'HV1', 'A', '0901');
            """)
        raw.commit()
        raw.close()
        self.assertFalse(dbmod._backup_file_ok(dest))
        out = auto_backup_db(self.path)
        self.assertEqual(out, dest)
        check = sqlite3.connect(dest)
        try:
            tables = {r[0] for r in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertIn("expenses", tables)
            self.assertEqual(check.execute(
                "SELECT COUNT(*) FROM expenses").fetchone()[0], 1)
        finally:
            check.close()
        self.conn = init_db(self.path)


class OrphanSidecarPruneTest(_Base):
    def test_old_orphan_sidecars_pruned_fresh_kept(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES('HV1', 'A', '0901')")
        self.conn.commit()
        self.conn.close()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir(exist_ok=True)
        old_day = (date.today() - timedelta(days=30)).isoformat()
        old_wal = backups / f"qlgym-{old_day}.db-wal"
        old_journal = backups / f"qlgym-{old_day}.db-journal"
        for sidecar in (old_wal, old_journal):
            sidecar.write_bytes(b"x" * 100)
            old = time.time() - 7200
            os.utime(sidecar, (old, old))
        fresh_day = (date.today() - timedelta(days=1)).isoformat()
        fresh_wal = backups / f"qlgym-{fresh_day}.db-wal"
        fresh_wal.write_bytes(b"x" * 100)
        auto_backup_db(self.path, keep_days=2)
        self.assertFalse(old_wal.exists())
        self.assertFalse(old_journal.exists())
        self.assertTrue(fresh_wal.exists())
        self.conn = init_db(self.path)


if __name__ == "__main__":
    unittest.main()
