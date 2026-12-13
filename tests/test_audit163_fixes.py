"""Vòng rà soát 163 — DB/sao lưu/tối ưu sâu lần chín.

KG1 Bản sao lưu hôm nay rỗng nhưng hợp lệ chặn làm mới: app khởi động
    lúc DB còn trống thì sao lưu bản rỗng, thêm hội viên trong ngày rồi
    khởi động lại (không force) vẫn trả bản rỗng — đường khôi phục hôm
    nay không có dữ liệu thật, mất điện trước lúc đóng cửa là mất ngày.
KG2 Health đếm bản sao lưu rỗng là có đường khôi phục: DB đã có hội
    viên mà bản sao lưu hôm nay rỗng vẫn báo "1 bản, mới nhất hôm nay".
KG3 Prune xóa file .db cũ nhưng để lại file phụ -wal/-shm/-journal
    cạnh nó: rác tích lại trong thư mục backups, bản cùng tên sau này
    có thể bị áp WAL cũ.
"""
from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbmod
from app.db import auto_backup_db, database_health, init_db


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

    def _add_member(self, code="HV1"):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES(?, 'Nguyen A', '0901111111')",
            (code,),
        )
        self.conn.commit()

    def _backup_members(self, dest):
        check = sqlite3.connect(dest)
        try:
            return check.execute("SELECT COUNT(*) FROM members").fetchone()[0]
        finally:
            check.close()


class EmptyTodayBackupTest(_Base):
    def test_empty_today_backup_refreshed_when_db_has_data(self):
        # KG1: sao lưu lúc DB trống, thêm hội viên, gọi lại không force
        # (như khởi động app lần hai trong ngày) phải có dữ liệu thật.
        dest = auto_backup_db(self.path)
        self.assertIsNotNone(dest)
        self.assertEqual(self._backup_members(dest), 0)
        self._add_member()
        result = auto_backup_db(self.path)
        self.assertEqual(result, dest)
        self.assertEqual(self._backup_members(dest), 1)

    def test_good_today_backup_kept_when_db_emptied(self):
        # Chiều ngược lại: bản hôm nay có dữ liệu thì DB bị cắt trống
        # cũng không được đè mất bản tốt (giữ guard vòng 58/148).
        self._add_member()
        dest = auto_backup_db(self.path)
        self.assertEqual(self._backup_members(dest), 1)
        self.conn.close()
        self.path.write_bytes(b"")
        for suffix in ("-wal", "-shm"):
            Path(str(self.path) + suffix).unlink(missing_ok=True)
        self.conn = init_db(self.path)
        result = auto_backup_db(self.path)
        self.assertEqual(result, dest)
        self.assertEqual(self._backup_members(dest), 1)

    def test_empty_backup_kept_when_db_still_empty(self):
        dest = auto_backup_db(self.path)
        result = auto_backup_db(self.path)
        self.assertEqual(result, dest)
        self.assertEqual(self._backup_members(dest), 0)


class HealthEmptyBackupTest(_Base):
    def test_health_does_not_count_empty_backup_when_db_has_data(self):
        # KG2: DB có hội viên, bản sao lưu hôm nay rỗng thì health
        # không được báo đã có đường khôi phục.
        auto_backup_db(self.path)
        self._add_member()
        health = database_health(self.conn)
        self.assertEqual(health["backups_count"], 0)
        self.assertEqual(health["latest_backup"], "")

    def test_health_counts_empty_backup_when_db_empty(self):
        # DB trống thì bản sao lưu rỗng vẫn là ảnh đúng của DB:
        # giữ hành vi vòng 73 (health đếm 1 bản).
        auto_backup_db(self.path)
        health = database_health(self.conn)
        self.assertEqual(health["backups_count"], 1)
        self.assertEqual(
            health["latest_backup"], f"qlgym-{date.today().isoformat()}.db")

    def test_health_counts_backup_with_data(self):
        self._add_member()
        dest = auto_backup_db(self.path)
        health = database_health(self.conn)
        self.assertEqual(health["backups_count"], 1)
        self.assertEqual(health["latest_backup"], dest.name)


class PruneSidecarTest(_Base):
    def _old_backup_with_sidecar(self):
        backups = self.path.parent / "backups"
        today = auto_backup_db(self.path)
        old = backups / "qlgym-2026-01-01.db"
        shutil.copy(today, old)
        sidecar = Path(str(old) + "-wal")
        sidecar.write_bytes(b"x" * 100)
        return today, old, sidecar

    def test_prune_removes_sidecars_of_deleted_backup(self):
        # KG3: prune xóa bản cũ thì file phụ -wal cạnh nó cũng phải đi.
        today, old, sidecar = self._old_backup_with_sidecar()
        self.assertTrue(old.is_file())
        self.assertTrue(sidecar.is_file())
        auto_backup_db(self.path, keep_days=1, force=True)
        self.assertTrue(today.is_file())
        self.assertFalse(old.exists())
        self.assertFalse(sidecar.exists())

    def test_prune_removes_sidecars_of_deleted_garbage(self):
        # Bản rác ngoài cửa sổ keep cũng bị xóa thì file phụ cũng đi.
        backups = self.path.parent / "backups"
        backups.mkdir(exist_ok=True)
        today = auto_backup_db(self.path)
        old = backups / "qlgym-2026-01-01.db"
        old.write_bytes(b"junk" * 100)
        sidecar = Path(str(old) + "-journal")
        sidecar.write_bytes(b"y" * 50)
        auto_backup_db(self.path, keep_days=1, force=True)
        self.assertTrue(today.is_file())
        self.assertFalse(old.exists())
        self.assertFalse(sidecar.exists())


if __name__ == "__main__":
    unittest.main()
