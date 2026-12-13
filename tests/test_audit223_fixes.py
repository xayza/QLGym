"""Vong ra soat 223 — DB/sao luu sau lan 15 (90/100 chuoi 134-233).

A Bang tam rebuild sot khac hoa/thuong (ten bang/cot, promotions_new,
  app_settings_new) bi bo qua; rebuild bang chinh hong DROP mat bang
  tam sot con du lieu.
B Ban sao luu nong cot o bang phu (expenses/app_settings/promotions...)
  chi co id van duoc tin.
C Optimize/persist xoa avatar/anh payload tham chieu dang ma hoa
  (%2F, entity, slash Unicode/fullwidth, \\uXXXX, payload BLOB).
D Rebuild dung bien sql ro tu bang khac: thieu id mat rowid danh tinh.
E Prune khong don sidecar mo coi ngay khong that + tmp qlgym-*.db.tmp cu.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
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

    def raw(self):
        self.conn.close()
        return sqlite3.connect(self.path)


class TmpLeftoverCaseTest(_Base):
    def test_uppercase_tmp_name_and_columns_recovered(self):
        self.conn.execute(
            "CREATE TABLE Members__QLGYM_NEW(ID INTEGER PRIMARY KEY,"
            " CODE TEXT, FULL_NAME TEXT, PHONE TEXT)")
        self.conn.execute(
            "INSERT INTO Members__QLGYM_NEW VALUES(9,'HV9','Chin','0909')")
        self.conn.commit()
        conn = self.reopen()
        self.assertEqual(
            [tuple(r) for r in conn.execute("SELECT id, code FROM members")],
            [(9, "HV9")])

    def test_settings_tmp_uppercase_key_recovered(self):
        self.conn.execute("DELETE FROM app_settings")
        self.conn.execute(
            "CREATE TABLE app_settings__qlgym_new"
            "(KEY TEXT PRIMARY KEY, VALUE TEXT, UPDATED_AT TEXT)")
        self.conn.execute(
            "INSERT INTO app_settings__qlgym_new"
            " VALUES('vietqr_bank','MB','2026-01-01')")
        self.conn.commit()
        conn = self.reopen()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key='vietqr_bank'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "MB")

    def test_app_settings_new_uppercase_recovered(self):
        self.conn.execute("DELETE FROM app_settings")
        self.conn.execute(
            "CREATE TABLE APP_SETTINGS_NEW(KEY TEXT PRIMARY KEY, VALUE TEXT)")
        self.conn.execute(
            "INSERT INTO APP_SETTINGS_NEW VALUES('vietqr_bank','MB')")
        self.conn.commit()
        conn = self.reopen()
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key='vietqr_bank'"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "MB")

    def test_promotions_new_uppercase_recovered(self):
        self.conn.execute(
            "CREATE TABLE PROMOTIONS_NEW(ID INTEGER PRIMARY KEY, NAME TEXT,"
            " BENEFIT_TYPE TEXT, START_DATE TEXT, END_DATE TEXT)")
        self.conn.execute(
            "INSERT INTO PROMOTIONS_NEW VALUES"
            "(5,'Sale','discount_percent','2026-01-01','2026-12-31')")
        self.conn.commit()
        conn = self.reopen()
        self.assertEqual(
            [tuple(r) for r in conn.execute(
                "SELECT id, name FROM promotions")],
            [(5, "Sale")])

    def test_rebuild_broken_main_does_not_drop_leftover(self):
        raw = self.raw()
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("DROP TABLE members")
        raw.execute(
            "CREATE TABLE members(id INTEGER PRIMARY KEY,"
            " code TEXT CHECK(code<>'X'), full_name TEXT, phone TEXT)")
        raw.execute(
            "CREATE TABLE members__qlgym_new(id INTEGER PRIMARY KEY,"
            " code TEXT, full_name TEXT, phone TEXT)")
        raw.execute(
            "INSERT INTO members__qlgym_new VALUES(9,'HV9','Chin','0909')")
        raw.commit()
        raw.close()
        self.conn = init_db(self.path)
        self.assertEqual(
            [tuple(r) for r in self.conn.execute(
                "SELECT id, code FROM members")],
            [(9, "HV9")])

    def test_uppercase_tmp_ignored_when_main_has_data(self):
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('HV1','A','0901')")
        self.conn.execute(
            "CREATE TABLE Members__QLGYM_NEW(ID INTEGER PRIMARY KEY,"
            " CODE TEXT, FULL_NAME TEXT, PHONE TEXT)")
        self.conn.execute(
            "INSERT INTO Members__QLGYM_NEW VALUES(9,'HV9','Chin','0909')")
        self.conn.commit()
        conn = self.reopen()
        self.assertEqual(
            [r[0] for r in conn.execute("SELECT code FROM members")],
            ["HV1"])


class ShallowBackupTest(_Base):
    def _make_backup(self, day, shallow=()):
        backups = self.path.parent / "backups"
        backups.mkdir(exist_ok=True)
        dest = backups / f"qlgym-{day.isoformat()}.db"
        src = sqlite3.connect(self.path)
        dst = sqlite3.connect(dest)
        src.backup(dst)
        dst.close()
        src.close()
        if shallow:
            b = sqlite3.connect(dest)
            for table in shallow:
                b.execute(f"DROP TABLE {table}")
                b.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY)")
            b.commit()
            b.close()
        return dest

    def test_shallow_side_tables_not_trusted(self):
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('HV1','A','0901')")
        self.conn.execute(
            "INSERT INTO expenses(spent_on,category,amount_vnd)"
            " VALUES('2026-01-01','dien',500000)")
        self.conn.commit()
        dest = self._make_backup(
            date.today(),
            shallow=("expenses", "app_settings", "promotions",
                     "products", "sales", "refunds"))
        self.assertFalse(dbmod._backup_file_ok(dest))
        self.assertEqual(database_health(self.conn)["backups_count"], 0)
        out = auto_backup_db(self.path)
        self.assertEqual(out, dest)
        b = sqlite3.connect(dest)
        cols = {r[1] for r in b.execute("PRAGMA table_info(expenses)")}
        rows = b.execute("SELECT amount_vnd FROM expenses").fetchall()
        b.close()
        self.assertIn("amount_vnd", cols)
        self.assertEqual(rows, [(500000,)])

    def test_prune_shallow_newer_does_not_evict_good_old(self):
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('HV1','A','0901')")
        self.conn.commit()
        today = date.today()
        good_today = self._make_backup(today)
        shallow = self._make_backup(
            today - timedelta(days=1), shallow=("expenses",))
        good_old = self._make_backup(today - timedelta(days=3))
        auto_backup_db(self.path, keep_days=2)
        self.assertTrue(good_today.exists())
        self.assertTrue(good_old.exists(),
                        "ban tot cu bi ban nong moi hon day ra khoi keep")


class OptimizeEncodedRefTest(_Base):
    def test_encoded_refs_and_blob_payload_kept(self):
        faces = self.path.parent / "faces"
        faces.mkdir()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        payloads = [
            ('{"avatar":"/faces%2Fkeep1.jpg"}', "keep1.jpg"),
            ('{"avatar":"/faces&#47;keep2.jpg"}', "keep2.jpg"),
            ('{"avatar":"/faces\u2215keep3.jpg"}', "keep3.jpg"),
            ('{"avatar":"\uff0ffaces\uff0fkeep4.jpg"}', "keep4.jpg"),
            ('{"avatar":"/fac\\u0065s/keep5.jpg"}', "keep5.jpg"),
            ('{"avatar":"/faces%252Fkeep6.jpg"}', "keep6.jpg"),
        ]
        for i, (payload, name) in enumerate(payloads, 1):
            (faces / name).write_bytes(b"x")
            self.conn.execute(
                "INSERT INTO face_events(external_member_id,result,"
                "occurred_at,raw_payload) VALUES(?,?,?,?)",
                (f"F{i}", "rejected", now, payload))
        (faces / "keepblob.jpg").write_bytes(b"x")
        self.conn.execute(
            "INSERT INTO face_events(external_member_id,result,"
            "occurred_at,raw_payload) VALUES('FB','rejected',?,?)",
            (now, sqlite3.Binary(b'{"avatar":"/faces/keepblob.jpg"}')))
        (faces / "orphan.jpg").write_bytes(b"x")
        self.conn.commit()
        optimize_database(self.conn)
        for _payload, name in payloads:
            self.assertTrue((faces / name).exists(), name)
        self.assertTrue((faces / "keepblob.jpg").exists())
        self.assertFalse((faces / "orphan.jpg").exists())

    def test_avatar_encoded_slash_normalized_not_cleared(self):
        faces = self.path.parent / "faces"
        faces.mkdir()
        (faces / "keepA.jpg").write_bytes(b"x")
        (faces / "keepB.jpg").write_bytes(b"x")
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone,avatar_path)"
            " VALUES('HV1','A','0901','/faces%2FkeepA.jpg')")
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone,avatar_path)"
            " VALUES('HV2','B','0902','/faces&#47;keepB.jpg')")
        self.conn.commit()
        optimize_database(self.conn)
        self.assertEqual(
            [tuple(r) for r in self.conn.execute(
                "SELECT code, avatar_path FROM members ORDER BY code")],
            [("HV1", "/faces/keepA.jpg"), ("HV2", "/faces/keepB.jpg")])
        self.assertTrue((faces / "keepA.jpg").exists())
        self.assertTrue((faces / "keepB.jpg").exists())

    def test_persist_encoded_traversal_still_rejected(self):
        self.assertEqual(
            dbmod.persist_face_image("/faces%2F..%2Fsecret.jpg", None), "")
        self.assertEqual(
            dbmod.persist_face_image("/faces/../secret.jpg", None), "")
        self.assertEqual(
            dbmod.persist_face_image("/faces%2Fkeep.jpg", None),
            "/faces/keep.jpg")


class RebuildRowidTest(_Base):
    def test_missing_id_keeps_rowid_despite_other_without_rowid(self):
        raw = self.raw()
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("DROP TABLE members")
        raw.execute(
            "CREATE TABLE members(code TEXT, full_name TEXT, phone TEXT)")
        raw.execute(
            "INSERT INTO members(rowid,code,full_name,phone) VALUES"
            "(5,'HV5','Nam','0905'),(9,'HV9','Chin','0909')")
        raw.execute("DROP TABLE member_measurements")
        raw.execute(
            "CREATE TABLE member_measurements(id INTEGER PRIMARY KEY,"
            " member_id INTEGER, measured_on TEXT) WITHOUT ROWID")
        raw.commit()
        raw.close()
        self.conn = init_db(self.path)
        self.assertEqual(
            [tuple(r) for r in self.conn.execute(
                "SELECT id, code FROM members ORDER BY id")],
            [(5, "HV5"), (9, "HV9")])

    def test_without_rowid_missing_id_still_opens(self):
        raw = self.raw()
        raw.execute("PRAGMA foreign_keys=OFF")
        raw.execute("DROP TABLE members")
        raw.execute(
            "CREATE TABLE members(code TEXT PRIMARY KEY, full_name TEXT,"
            " phone TEXT) WITHOUT ROWID")
        raw.execute(
            "INSERT INTO members VALUES('HV5','Nam','0905'),"
            "('HV9','Chin','0909')")
        raw.commit()
        raw.close()
        self.conn = init_db(self.path)
        rows = [tuple(r) for r in self.conn.execute(
            "SELECT id, code FROM members ORDER BY code")]
        self.assertEqual([r[1] for r in rows], ["HV5", "HV9"])
        self.assertTrue(all(isinstance(r[0], int) and r[0] > 0
                            for r in rows))


class PruneJunkTest(_Base):
    def test_invalid_date_sidecar_and_stale_tmp_pruned(self):
        self.conn.execute(
            "INSERT INTO members(code,full_name,phone)"
            " VALUES('HV1','A','0901')")
        self.conn.commit()
        backups = self.path.parent / "backups"
        backups.mkdir()
        old = time.time() - 7200
        junk = ["qlgym-2020-13-01.db-wal", "qlgym-2020-01-01.db.tmp",
                "qlgym-2020-02-30.db-journal"]
        for name in junk:
            f = backups / name
            f.write_bytes(b"x")
            os.utime(f, (old, old))
        fresh = backups / "qlgym-2020-13-02.db-wal"
        fresh.write_bytes(b"x")
        manual = backups / "backup.tmp"
        manual.write_bytes(b"x")
        os.utime(manual, (old, old))
        auto_backup_db(self.path)
        for name in junk:
            self.assertFalse((backups / name).exists(), name)
        self.assertTrue(fresh.exists())
        self.assertTrue(manual.exists())


if __name__ == "__main__":
    unittest.main()
