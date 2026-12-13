"""Vong ra soat 193 — DB/sao luu/toi uu sau lan 11 (60/100 chuoi 134–233).

B1 Khuyen mai doi cu plan_id = 0 bi tat khi mo lai app
   (app/db.py _normalize_legacy_promotions): plan_id 0/"0"/"0.0"/toan
   giac roi vao nhanh else cung voi rac that nen bi ha NULL kem
   is_active = 0, trai luat vong 187 (0 la "moi goi": chi ha NULL,
   khong tat chuong trinh). Nay parsed == 0 chi ha ve NULL (giữ
   nguyen is_active); chi rac that/khong parse duoc hoac am moi tat.
B2 Prune xoa ban tot cu de giu ban nong co du lieu
   (app/db.py _auto_backup_db_once prune): ban sao luu co du lieu
   nhung khong khoi phuc duoc (_backup_file_ok False) van duoc tinh
   la valid nen chiem suat keep_days, day ban tot cu ra khoi vong
   giu — trai chu thich "ban khoi phuc duoc luon giu du suat".
   Nay valid chi gom ban _backup_file_ok; ban co du lieu nhung
   khong ok chi duoc giu nhu file rac trong cua so moi nhat.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import (
    _backup_file_ok,
    _backup_has_data,
    auto_backup_db,
    init_db,
)


def _promo_dates():
    today = date.today()
    return ((today - timedelta(days=1)).isoformat(),
            (today + timedelta(days=30)).isoformat())


class _PromoBase(unittest.TestCase):
    def _open_with_promo(self, raw_plan_id, *, active=1):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit193.db"
        conn = init_db(self.path)
        start, end = _promo_dates()
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO promotions(name, start_date, end_date, plan_id,"
            " benefit_type, discount_value, bonus_days, applies_to,"
            " usage_limit, is_active)"
            " VALUES (?, ?, ?, ?, 'discount_percent', 10, 0, 'all', NULL, ?)",
            ("KM193", start, end, raw_plan_id, active))
        conn.commit()
        conn.close()
        self.conn = init_db(self.path)
        return self.conn.execute(
            "SELECT * FROM promotions").fetchone()

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        try:
            self.tmp.cleanup()
        except Exception:
            pass


class PlanIdZeroMigrationTest(_PromoBase):
    def test_plan_id_zero_variants_stay_active(self):
        for raw in (0, "0", "0.0", "\uff10"):
            with self.subTest(raw=raw):
                row = self._open_with_promo(raw)
                self.assertEqual(row["is_active"], 1)
                self.assertIn(row["plan_id"], (None, 0))
                self.assertEqual(
                    services.promotion_status(dict(row)), "active")
                self.tearDown()

    def test_plan_id_garbage_still_deactivated(self):
        for raw in ("abc", -1):
            with self.subTest(raw=raw):
                row = self._open_with_promo(raw)
                self.assertEqual(row["is_active"], 0)
                self.assertIsNone(row["plan_id"])
                self.tearDown()

    def test_plan_id_zero_already_inactive_stays_inactive(self):
        row = self._open_with_promo(0, active=0)
        self.assertEqual(row["is_active"], 0)


class _BackupBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "audit193.db"
        self.conn = init_db(self.path)
        services.create_member(
            self.conn, {"full_name": "M193", "phone": "0900000193"})
        self.conn.close()
        self.backups = self.path.parent / "backups"
        self.backups.mkdir(parents=True, exist_ok=True)
        self.today = date.today()

    def tearDown(self) -> None:
        try:
            self.conn.close()
        except Exception:
            pass
        self.tmp.cleanup()

    def _good_backup(self, day: date) -> Path:
        dest = self.backups / f"qlgym-{day.isoformat()}.db"
        shutil.copy(self.path, dest)
        self.assertTrue(_backup_file_ok(dest))
        return dest

    def _shallow_backup(self, day: date) -> Path:
        dest = self.backups / f"qlgym-{day.isoformat()}.db"
        conn = sqlite3.connect(dest)
        conn.execute(
            "CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT,"
            " password_hash TEXT)")
        conn.execute(
            "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,"
            " full_name TEXT, phone TEXT)")
        conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES ('HV001', 'Nong', '0901')")
        conn.commit()
        conn.close()
        self.assertFalse(_backup_file_ok(dest))
        self.assertTrue(_backup_has_data(dest))
        return dest


class PruneKeepSlotsTest(_BackupBase):
    def test_shallow_backup_does_not_push_out_good_backup(self):
        # Ban tot hom nay + nong hom kia + tot 3 hom truoc, keep=2:
        # 2 ban khoi phuc duoc phai duoc giu (hom nay + 3 hom truoc),
        # ban nong chi o lai vi nam trong cua so moi nhat.
        auto_backup_db(self.path, keep_days=10)
        good_old = self._good_backup(self.today - timedelta(days=3))
        shallow = self._shallow_backup(self.today - timedelta(days=2))
        auto_backup_db(self.path, keep_days=2)
        self.assertTrue(good_old.is_file())
        self.assertTrue(shallow.is_file())

    def test_shallow_backup_outside_newest_window_is_removed(self):
        # Ban nong ngoai cua so keep_days moi nhat thi don, ban tot
        # trong vong giu khong bi day ra.
        auto_backup_db(self.path, keep_days=10)
        good_new = self._good_backup(self.today - timedelta(days=1))
        good_old = self._good_backup(self.today - timedelta(days=2))
        shallow = self._shallow_backup(self.today - timedelta(days=3))
        auto_backup_db(self.path, keep_days=3)
        self.assertFalse(shallow.is_file())
        self.assertTrue(good_new.is_file())
        self.assertTrue(good_old.is_file())


if __name__ == "__main__":
    unittest.main()
