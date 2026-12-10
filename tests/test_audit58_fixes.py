"""Vòng 58: DB/migration/sao lưu sâu lần hai.

Lỗi tái hiện trước khi sửa:
- DB cũ promotions chưa có 'bonus_days' trong CHECK mà có gói đăng ký
  tham chiếu khuyến mại: rebuild bảng vỡ FOREIGN KEY (PRAGMA
  foreign_keys=OFF đặt trong transaction nên không có tác dụng), app
  không mở được dữ liệu cũ.
- Mã hóa đơn cũ dạng thường/khoảng trắng/trùng khác hoa thường không
  được chuẩn hóa: SePay tra mã HDxxxxxx chính xác nên tiền chuyển vào
  mã đó không ghi được vào hóa đơn.
- app_settings cũ thiếu cột key hoặc trùng key không có UNIQUE:
  đọc/ghi cài đặt vỡ OperationalError (ON CONFLICT(key) không khớp).
- Sao lưu force (đóng cửa/tối ưu) ghi đè bản sao lưu tốt hôm nay bằng
  DB rỗng (file dữ liệu bị cắt về 0 rồi app tạo schema trống), mất
  đường khôi phục; file tạm sao lưu sót không được dọn.
- raw_payload lồng sâu hàng nghìn tầng làm externalize/migrate vỡ
  RecursionError, app không mở được.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from app import services
from app.db import auto_backup_db, externalize_payload_images, init_db


class Audit58Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def raw_conn(self):
        return sqlite3.connect(self.db_path)


class PromotionsRebuildTest(Audit58Base):
    def test_rebuild_with_referencing_subscription(self):
        conn = self.raw_conn()
        conn.executescript(
            """
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT, price_vnd INTEGER, duration_months INTEGER);
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT, full_name TEXT, phone TEXT);
            CREATE TABLE promotions(id INTEGER PRIMARY KEY, name TEXT, start_date TEXT, end_date TEXT,
                plan_id INTEGER, benefit_type TEXT CHECK(benefit_type IN ('discount_percent','gift_plan')),
                discount_value INTEGER DEFAULT 0, bonus_days INTEGER DEFAULT 0, gift_plan_id INTEGER,
                is_active INTEGER DEFAULT 1, created_at TEXT, updated_at TEXT, deleted_at TEXT,
                version INTEGER NOT NULL DEFAULT 0);
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY, member_id INTEGER, plan_id INTEGER,
                promotion_id INTEGER REFERENCES promotions(id), start_date TEXT, end_date TEXT,
                status TEXT DEFAULT 'active');
            INSERT INTO plans VALUES(1,'1 tháng',300000,1),(2,'2 tháng',500000,2);
            INSERT INTO members VALUES(1,'HV1','A','0901111111');
            INSERT INTO promotions VALUES(1,'Tặng gói','2026-01-01','2026-12-31',1,'gift_plan',0,0,2,1,'','',NULL,7);
            INSERT INTO subscriptions VALUES(1,1,1,1,'2026-12-01','2026-12-31','active');
            """
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            row = conn.execute(
                "SELECT benefit_type, bonus_days, version FROM promotions WHERE id = 1"
            ).fetchone()
            self.assertEqual(tuple(row), ("bonus_days", 60, 7))
            self.assertEqual(
                conn.execute("SELECT promotion_id FROM subscriptions WHERE id = 1").fetchone()[0], 1
            )
            self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            conn.close()
        # Mở lần hai không rebuild lại, dữ liệu nguyên.
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT bonus_days FROM promotions WHERE id = 1").fetchone()[0], 60
            )
        finally:
            conn.close()


class InvoiceCodeNormalizeTest(Audit58Base):
    def test_codes_normalized_and_deduped_case_insensitively(self):
        conn = init_db(self.db_path)
        conn.execute("INSERT INTO members(code,full_name,phone) VALUES('HV1','A','0901111111')")
        for code in ("hd000777", " HD000778 ", "HD000777", "hd000778"):
            conn.execute(
                "INSERT INTO invoices(member_id,total_vnd,code) VALUES(1,1000,?)", (code,)
            )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            codes = [r[0] for r in conn.execute("SELECT code FROM invoices ORDER BY id")]
            self.assertEqual(codes[0], "HD000777")
            self.assertEqual(codes[1], "HD000778")
            self.assertEqual(len(set(codes)), 4)
            for code in codes:
                self.assertRegex(code, r"^HD\d{6}$")
        finally:
            conn.close()


class AppSettingsMigrationTest(Audit58Base):
    def test_missing_key_column(self):
        conn = self.raw_conn()
        conn.execute("CREATE TABLE app_settings(value TEXT)")
        conn.execute("INSERT INTO app_settings VALUES('x')")
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            self.assertEqual(services.get_setting(conn, "vietqr_bank", "MB"), "MB")
            services.set_setting(conn, "vietqr_bank", "VCB")
            conn.commit()
            self.assertEqual(services.get_setting(conn, "vietqr_bank"), "VCB")
        finally:
            conn.close()

    def test_duplicate_keys_without_unique(self):
        conn = self.raw_conn()
        conn.executescript(
            """
            CREATE TABLE app_settings(key TEXT, value TEXT, updated_at TEXT);
            INSERT INTO app_settings VALUES('vietqr_bank','MB',''),('vietqr_bank','VCB','');
            """
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            # Dòng ghi sau là giá trị mới nhất.
            self.assertEqual(services.get_setting(conn, "vietqr_bank"), "VCB")
            services.set_setting(conn, "vietqr_bank", "TCB")
            conn.commit()
            self.assertEqual(services.get_setting(conn, "vietqr_bank"), "TCB")
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM app_settings WHERE key = 'vietqr_bank'"
                ).fetchone()[0],
                1,
            )
        finally:
            conn.close()


class BackupGuardTest(Audit58Base):
    def test_force_backup_empty_db_keeps_good_backup(self):
        conn = init_db(self.db_path)
        conn.execute("INSERT INTO members(code,full_name,phone) VALUES('HV1','A','0901111111')")
        conn.commit()
        conn.close()
        dest = auto_backup_db(self.db_path)
        self.assertIsNotNone(dest)
        good_size = dest.stat().st_size
        # File dữ liệu bị cắt về 0 (đĩa lỗi/chép nhầm): app mở lại tạo
        # schema trống, đóng cửa sao lưu force không được đè bản tốt.
        self.db_path.write_bytes(b"")
        for suffix in ("-wal", "-shm"):
            Path(str(self.db_path) + suffix).unlink(missing_ok=True)
        conn = init_db(self.db_path)
        conn.close()
        result = auto_backup_db(self.db_path, force=True)
        self.assertEqual(dest.stat().st_size, good_size)
        check = sqlite3.connect(dest)
        try:
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM members").fetchone()[0], 1
            )
        finally:
            check.close()
        self.assertEqual(result, dest)

    def test_stale_backup_tmp_cleaned(self):
        conn = init_db(self.db_path)
        conn.close()
        dest = auto_backup_db(self.db_path)
        stale = dest.parent / ".qlgym-2020-01-01.db.abcd1234.tmp"
        stale.write_bytes(b"junk")
        old = time.time() - 7200
        os.utime(stale, (old, old))
        fresh = dest.parent / ".qlgym-2020-01-02.db.abcd1234.tmp"
        fresh.write_bytes(b"junk")
        auto_backup_db(self.db_path, force=True)
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())


class DeepPayloadTest(Audit58Base):
    def _deep_payload(self, depth=3000):
        payload = cur = {}
        for _ in range(depth):
            cur["data"] = {}
            cur = cur["data"]
        cur["avatar"] = "data:image/png;base64,iVBORw0KGgo="
        return payload

    def test_externalize_deep_payload_no_crash(self):
        out = externalize_payload_images(self._deep_payload(), Path(self.tmp.name))
        self.assertIsInstance(out, dict)

    def test_migrate_deep_raw_payload_opens(self):
        conn = init_db(self.db_path)
        text = (
            '{"data":' * 3000
            + '{"avatar":"data:image/png;base64,iVBORw0KGgo="}'
            + "}" * 3000
        )
        conn.execute(
            "INSERT INTO face_events(external_member_id,result,raw_payload) VALUES('X','rejected',?)",
            (text,),
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            stored = conn.execute("SELECT raw_payload FROM face_events").fetchone()[0]
            self.assertNotIn("data:image/", stored)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
