"""Vòng rà soát 148 — DB/sao lưu sâu lần tám.

EX1 Mã hóa đơn biến thể toàn giác/BLOB/dấu phân cách/vô hình/chữ số
    Ả Rập bị migration sinh mã mới, khác mã runtime/QR đã in trước khi
    khởi động lại app, tiền chuyển theo mã cũ không khớp.
EX2 Cột chữ nghiệp vụ affinity số (code/phone INTEGER)
    không rebuild: mã hội viên mất số 0 đầu, SĐT lưu thành số nguyên.
EX3 Sao lưu chỉ có gói/cài đặt bị coi rỗng nên sao lưu force từ DB
    trống đè mất; file phụ -wal cạnh bản sao lưu bị bỏ qua khi xét
    bản khôi phục được/có dữ liệu.
EX4 Optimize cắt raw_payload theo khoảng id (max-200): id thưa thì
    payload của gần mọi lượt bị cắt dù chưa tới 200 lượt.
EX5 Optimize xóa ảnh mặt còn tham chiếu dạng URL-encoded/kèm query/
    gạch chéo escape trong payload.
EX6 QLGYM_DB rỗng/toàn khoảng trắng làm app không mở được thay vì
    dùng đường dẫn mặc định.
EX7 JS toast tối ưu báo đã tạo sao lưu kể cả khi backup_file rỗng
    (harness JS riêng).
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as dbmod
from app import services
from app.db import init_db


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


class InvoiceCodeVariantMigrationTest(_Base):
    def test_variant_codes_canonical_not_regenerated(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES('HV1','A','0901')")
        for code in ("ＨＤ０００７７７", b"HD000778", "HD-000779",
                     "HD\u200b000780", "HD٠٠٠٧٨١"):
            self.conn.execute(
                "INSERT INTO invoices(member_id, total_vnd, code)"
                " VALUES(1,100,?)", (code,))
        self.conn.commit()
        conn = self.reopen()
        codes = [row[0] for row in conn.execute(
            "SELECT code FROM invoices ORDER BY id")]
        self.assertEqual(
            codes,
            ["HD000777", "HD000778", "HD000779", "HD000780", "HD000781"])


class ColumnAffinityTest(unittest.TestCase):
    def test_wrong_affinity_known_columns_rebuilt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "qlgym.db"
            raw = sqlite3.connect(path)
            raw.execute(
                "CREATE TABLE members(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " code INTEGER, full_name TEXT, phone INTEGER, email TEXT,"
                " avatar_path BLOB, note BLOB, is_locked TEXT)")
            raw.execute(
                "INSERT INTO members(code, full_name, phone)"
                " VALUES(123,'An',901234567)")
            raw.commit()
            raw.close()
            conn = init_db(path)
            try:
                member = services.create_member(conn, {
                    "code": "00456", "full_name": "Binh",
                    "phone": "0902222333"})
                self.assertEqual(member["code"], "00456")
                rows = [tuple(row) for row in conn.execute(
                    "SELECT code, typeof(code), phone, typeof(phone)"
                    " FROM members ORDER BY id")]
                self.assertEqual(rows[1], ("00456", "text",
                                           "0902222333", "text"))
                self.assertEqual(rows[0][3], "text")
            finally:
                conn.close()


class BackupHasDataTest(_Base):
    def test_plan_and_settings_backup_not_overwritten_by_empty(self):
        self.conn.execute(
            "INSERT INTO plans(name, price_vnd, duration_months)"
            " VALUES('1 tháng',300000,1)")
        self.conn.execute(
            "INSERT INTO app_settings(key, value)"
            " VALUES('vietqr_bank','MB')")
        self.conn.commit()
        dest = dbmod.auto_backup_db(self.path, force=True)
        self.assertIsNotNone(dest)
        self.assertTrue(dbmod._backup_has_data(dest))
        empty_path = Path(self.tmp.name) / "empty.db"
        empty = init_db(empty_path)
        empty.close()
        # Sao lưu force từ DB trống vào cùng thư mục backups: bản hôm
        # nay có gói/cài đặt không bị đè mất.
        result = dbmod.auto_backup_db(empty_path, force=True)
        self.assertEqual(result, dest)
        check = sqlite3.connect(dest)
        try:
            self.assertEqual(check.execute(
                "SELECT COUNT(*) FROM plans").fetchone()[0], 1)
            self.assertEqual(check.execute(
                "SELECT value FROM app_settings"
                " WHERE key='vietqr_bank'").fetchone()[0], "MB")
        finally:
            check.close()

    def test_wal_sidecar_not_standalone_but_has_data(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone)"
            " VALUES('HV1','A','0901')")
        self.conn.commit()
        dest = dbmod.auto_backup_db(self.path, force=True)
        self.assertTrue(dbmod._backup_file_ok(dest))
        Path(f"{dest}-wal").write_bytes(b"w" * 100)
        self.assertFalse(dbmod._backup_file_ok(dest))
        self.assertTrue(dbmod._backup_has_data(dest))


class OptimizePayloadTrimTest(_Base):
    def test_sparse_ids_keep_newest_200_rows(self):
        for i in range(5):
            self.conn.execute(
                "INSERT INTO face_events(id, external_member_id, result,"
                " occurred_at, raw_payload) VALUES(?,?,?,?,?)",
                (1000 + i * 1000, f"X{i}", "accepted",
                 "2026-12-01 00:00:00", '{"a":1}'))
        self.conn.commit()
        result = dbmod.optimize_database(self.conn)
        self.assertEqual(result["trimmed_payloads"], 0)
        payloads = [row[0] for row in self.conn.execute(
            "SELECT raw_payload FROM face_events ORDER BY id")]
        self.assertEqual(payloads, ['{"a":1}'] * 5)


class OptimizeReferencedFaceTest(_Base):
    def test_encoded_query_and_escaped_refs_kept(self):
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir()
        for name in ("ảnh123.jpg", "keep.jpg", "esc.jpg", "orphan.jpg"):
            (faces / name).write_bytes(b"x" * 10)
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path)"
            " VALUES('HV1','A','0901','/faces/%E1%BA%A3nh123.jpg')")
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path)"
            " VALUES('HV2','B','0902','/faces/keep.jpg?v=2')")
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, result,"
            " occurred_at, raw_payload) VALUES('X1','accepted',"
            " '2026-12-01 00:00:00', ?)",
            (r'{"avatar":"\/faces\/esc.jpg"}',))
        self.conn.commit()
        result = dbmod.optimize_database(self.conn)
        self.assertEqual(result["removed_orphan_files"], 1)
        self.assertEqual(
            sorted(p.name for p in faces.iterdir()),
            ["esc.jpg", "keep.jpg", "ảnh123.jpg"])


class EmptyDbPathEnvTest(unittest.TestCase):
    def test_empty_env_uses_default_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            default = Path(tmp) / "data" / "qlgym.db"
            for value in ("", "   "):
                with self.subTest(value=value), \
                        mock.patch.object(dbmod, "DEFAULT_DB_PATH", default), \
                        mock.patch.dict(os.environ, {"QLGYM_DB": value}):
                    conn = init_db()
                    try:
                        self.assertEqual(
                            dbmod.db_file_for_conn(conn), default.resolve())
                    finally:
                        conn.close()


if __name__ == "__main__":
    unittest.main()
