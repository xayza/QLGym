"""Vòng 88: DB/migration/sao lưu sâu lần bốn.

Lỗi tái hiện trước khi sửa:
- Bản sao lưu hôm nay là SQLite hợp lệ nhưng schema rỗng (bảng junk)
  vẫn được tin: auto_backup không tạo lại, health báo có bản khôi
  phục; keep_days=inf vỡ OverflowError thay vì trả bản sao lưu.
- Tiền đời cũ: số tiền chữ 'abc' trong bảng có CHECK amount > 0 làm
  chuẩn hóa về 0 vỡ IntegrityError, app không mở được; invoice_id
  dạng chữ '1' làm paid_vnd suy lại thành 0; tiền nhóm nghìn
  '300.000' bị về 0 và hóa đơn thành đã trả đủ oan.
- Ảnh payload khóa camelCase (faceImage/imageUrl) và Base64 thô trong
  raw_payload không tách ra file, nằm nguyên hàng MB trong DB.
- deleted_at rỗng/khoảng trắng ở hội viên/gói/khuyến mại/PT làm bản
  ghi biến mất khỏi mọi danh sách; status/source/result đời cũ viết
  hoa/thừa khoảng trắng (' Active ', ' Face ') bị coi hết hạn;
  giá/thời hạn gói dạng chữ nhóm nghìn đăng ký không được.
- Cột chữ dạng BLOB (avatar_path, app_settings key/value) trả nguyên
  bytes làm JSON vỡ / cài đặt thành "b'MB'".
- Cột generated đời cũ (avatar_path GENERATED) làm _ensure thêm cột
  trùng tên vỡ lúc mở; view trùng tên bảng / bảng trùng tên chỉ mục
  chặn mở app.
"""
from __future__ import annotations

import base64
import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import services
from app.db import (
    _backup_file_ok,
    auto_backup_db,
    database_health,
    externalize_payload_images,
    init_db,
)

JPEG = b"\xff\xd8\xff" + b"x" * 120
JPEG_B64 = base64.b64encode(JPEG).decode()


class Audit88Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"

    def tearDown(self):
        self.tmp.cleanup()

    def raw(self, script):
        conn = sqlite3.connect(self.db_path)
        conn.executescript(script)
        conn.commit()
        conn.close()


class BackupEmptySchemaTest(Audit88Base):
    def test_junk_schema_backup_not_trusted_and_recreated(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone) VALUES('HV1','A','0901')"
        )
        conn.commit()
        backups = Path(self.tmp.name) / "backups"
        backups.mkdir()
        dest = backups / f"qlgym-{date.today().isoformat()}.db"
        junk = sqlite3.connect(dest)
        junk.execute("CREATE TABLE junk(a)")
        junk.commit()
        junk.close()
        self.assertFalse(_backup_file_ok(dest))
        health = database_health(conn)
        conn.close()
        self.assertEqual(health["backups_count"], 0)
        out = auto_backup_db(self.db_path)
        self.assertEqual(out, dest)
        check = sqlite3.connect(out)
        try:
            self.assertEqual(
                check.execute("SELECT COUNT(*) FROM members").fetchone()[0], 1
            )
        finally:
            check.close()

    def test_keep_days_infinity_does_not_crash(self):
        conn = init_db(self.db_path)
        conn.close()
        out = auto_backup_db(self.db_path, keep_days=float("inf"))
        self.assertIsNotNone(out)
        self.assertTrue(out.is_file())


class LegacyMoneyDeepTest(Audit88Base):
    def test_text_amount_in_check_table_does_not_block_open(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone) VALUES('HV1','A','0901')"
        )
        conn.execute(
            "INSERT INTO invoices(id, member_id, total_vnd) VALUES(1,1,300000)"
        )
        conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd) VALUES(1,'abc')"
        )
        conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES('2026-01-01','x','abc')"
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM members").fetchone()[0], 1
            )
            # Khoản tiền rác không được tính vào công nợ/doanh thu.
            self.assertEqual(services.list_invoices(conn)[0]["paid_vnd"], 0)
        finally:
            conn.close()

    def test_text_invoice_id_keeps_paid(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            INSERT INTO members VALUES(1,'HV1','A','0901');
            CREATE TABLE invoices(id INTEGER PRIMARY KEY, member_id INTEGER,
                total_vnd INTEGER, discount_vnd INTEGER, paid_vnd INTEGER,
                status TEXT);
            INSERT INTO invoices VALUES(1,1,300000,0,300000,'paid');
            CREATE TABLE payments(id INTEGER PRIMARY KEY, invoice_id TEXT,
                amount_vnd INTEGER, method TEXT, paid_at TEXT, note TEXT);
            INSERT INTO payments VALUES(1,'1',300000,'cash',
                '2026-01-01 00:00:00','');
            """
        )
        conn = init_db(self.db_path)
        try:
            listed = services.list_invoices(conn)[0]
            self.assertEqual(listed["paid_vnd"], 300000)
            self.assertEqual(listed["status"], "paid")
            self.assertEqual(listed["debt_vnd"], 0)
        finally:
            conn.close()

    def test_grouped_thousand_money_text_keeps_value(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            INSERT INTO members VALUES(1,'HV1','A','0901');
            CREATE TABLE invoices(id INTEGER PRIMARY KEY, member_id INTEGER,
                total_vnd TEXT, discount_vnd INTEGER, paid_vnd INTEGER,
                status TEXT);
            INSERT INTO invoices VALUES(1,1,'300.000',0,0,'unpaid');
            CREATE TABLE payments(id INTEGER PRIMARY KEY, invoice_id INTEGER,
                amount_vnd TEXT, method TEXT, paid_at TEXT, note TEXT);
            INSERT INTO payments VALUES(1,1,'300,000','cash',
                '2026-01-01 00:00:00','');
            """
        )
        conn = init_db(self.db_path)
        try:
            listed = services.list_invoices(conn)[0]
            self.assertEqual(listed["total_vnd"], 300000)
            self.assertEqual(listed["paid_vnd"], 300000)
            self.assertEqual(listed["status"], "paid")
        finally:
            conn.close()


class PayloadImageCamelTest(Audit88Base):
    def test_camel_case_image_keys_externalized(self):
        out = externalize_payload_images(
            {
                "faceImage": f"data:image/jpeg;base64,{JPEG_B64}",
                "imageUrl": JPEG_B64,
                "photoUrl": JPEG_B64,
            },
            Path(self.tmp.name),
        )
        for value in out.values():
            self.assertTrue(value.startswith("/faces/"), value)

    def test_raw_base64_payload_migrated_on_open(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO face_events(raw_payload) VALUES(?)",
            (json.dumps({"image": JPEG_B64}),),
        )
        conn.execute(
            "INSERT INTO face_events(raw_payload) VALUES(?)",
            (json.dumps({"faceImage": f"data:image/jpeg;base64,{JPEG_B64}"}),),
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            payloads = [
                row[0]
                for row in conn.execute(
                    "SELECT raw_payload FROM face_events ORDER BY id"
                )
            ]
            for payload in payloads:
                self.assertNotIn(JPEG_B64, payload)
                self.assertIn("/faces/", payload)
        finally:
            conn.close()


class LegacySoftDeleteStatusPlanTest(Audit88Base):
    def test_empty_deleted_at_not_deleted(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone, deleted_at)"
            " VALUES('HV1','A','0901','')"
        )
        conn.execute(
            "INSERT INTO plans(name, price_vnd, duration_months, deleted_at)"
            " VALUES('1 thang',300000,1,'  ')"
        )
        conn.execute(
            "INSERT INTO promotions(name, start_date, end_date, benefit_type,"
            " discount_value, deleted_at) VALUES('P','2020-01-01',"
            "'2099-01-01','discount_percent',10,'')"
        )
        conn.execute(
            "INSERT INTO trainers(full_name, deleted_at) VALUES('PT','')"
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            self.assertEqual(len(services.list_members(conn)), 1)
            self.assertEqual(len(services.list_plans(conn)), 1)
            self.assertEqual(len(services.list_promotions(conn)), 1)
            self.assertEqual(len(services.list_trainers(conn)), 1)
        finally:
            conn.close()

    def test_legacy_status_and_plan_numbers(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT);
            INSERT INTO members VALUES(1,'HV1','A','0901');
            CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT,
                price_vnd, duration_months, session_limit);
            INSERT INTO plans VALUES(1,'1 thang','300.000','1','10');
            CREATE TABLE subscriptions(id INTEGER PRIMARY KEY,
                member_id INTEGER, plan_id INTEGER, start_date TEXT,
                end_date TEXT, status TEXT);
            INSERT INTO subscriptions VALUES(1,1,1,
                date('now','localtime'),
                date('now','localtime','+30 days'),' Active ');
            CREATE TABLE checkins(id INTEGER PRIMARY KEY, member_id INTEGER,
                checkin_at TEXT, source TEXT, result TEXT);
            INSERT INTO checkins VALUES(1,1,datetime('now'),' Face ',
                ' Accepted ');
            """
        )
        conn = init_db(self.db_path)
        try:
            self.assertEqual(services.list_members(conn)[0]["status"], "active")
            plan = services.list_plans(conn)[0]
            self.assertEqual(plan["price_vnd"], 300000)
            self.assertEqual(plan["duration_months"], 1)
            self.assertEqual(plan["session_limit"], 10)
            row = conn.execute(
                "SELECT source, result FROM checkins"
            ).fetchone()
            self.assertEqual(tuple(row), ("face", "accepted"))
        finally:
            conn.close()


class BlobTextTest(Audit88Base):
    def test_blob_avatar_and_settings_decoded(self):
        conn = init_db(self.db_path)
        conn.execute(
            "INSERT INTO members(code, full_name, phone, avatar_path)"
            " VALUES('HV1','A','0901',?)",
            (sqlite3.Binary(b"hello"),),
        )
        conn.execute(
            "INSERT INTO app_settings(key, value) VALUES('vietqr_bank',?)",
            (sqlite3.Binary(b"MB"),),
        )
        conn.execute(
            "INSERT INTO app_settings(key, value) VALUES(?,'x')",
            (sqlite3.Binary(b"dahahi_domain"),),
        )
        conn.commit()
        conn.close()
        conn = init_db(self.db_path)
        try:
            member = services.list_members(conn)[0]
            self.assertIsInstance(member["avatar_path"], str)
            json.dumps(member)
            self.assertEqual(services.get_setting(conn, "vietqr_bank"), "MB")
            self.assertEqual(services.get_setting(conn, "dahahi_domain"), "x")
        finally:
            conn.close()


class SchemaCollisionTest(Audit88Base):
    def test_generated_avatar_column_opens(self):
        self.raw(
            """
            CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT,
                full_name TEXT, phone TEXT,
                avatar_path TEXT GENERATED ALWAYS AS ('/faces/x.jpg') VIRTUAL);
            INSERT INTO members(id, code, full_name, phone)
            VALUES(1,'HV1','A','0901');
            """
        )
        conn = init_db(self.db_path)
        try:
            self.assertEqual(len(services.list_members(conn)), 1)
        finally:
            conn.close()

    def test_view_and_index_name_collisions_open(self):
        self.raw("CREATE VIEW members AS SELECT 1 AS id;")
        conn = init_db(self.db_path)
        conn.close()
        path2 = Path(self.tmp.name) / "second.db"
        raw = sqlite3.connect(path2)
        raw.execute("CREATE TABLE idx_members_name(x)")
        raw.execute("INSERT INTO idx_members_name VALUES('keep')")
        raw.commit()
        raw.close()
        conn = init_db(path2)
        try:
            names = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            self.assertIn("idx_members_name", names)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
