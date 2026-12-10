"""Vòng 29: DB/migration/sao lưu/hiệu năng/máy yếu.

Lỗi tái hiện trước khi sửa:
- DB schema cũ nhiều đời (thiếu external_event_id, avatar_path, deleted_at...)
  không mở được vì SCHEMA tạo index trên cột chưa migrate; SĐT trùng sẵn
  làm CREATE UNIQUE INDEX sập; mã hóa đơn trùng không được khử.
- Nhiều luồng cùng mở DB mới/cũ: ALTER TABLE trùng cột.
- faces/ là file (đĩa đầy/quyền): persist_face_image ném OSError làm sập
  lượt quét; auto_backup_db ném OSError làm app không khởi động được.
- Bản sao lưu hôm nay rỗng/hỏng vẫn được tin, prune xóa bản cũ tốt.
- optimize xóa nhầm ảnh còn tham chiếu trong raw_payload không phải JSON
  chuẩn; file mồ côi không đuôi/.tmp cũ không dọn; health đếm cả thư mục.
- Chuông thông báo gọi list_members 3 lần; poll tính lại lý do rejected
  cho từng sự kiện dù cùng một hội viên (N+1).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from app import services
from app.db import auto_backup_db, database_health, db_session, init_db, optimize_database, persist_face_image

JPG = b"\xff\xd8\xff\xe0" + b"x" * 100
JPG_URI = "data:image/jpeg;base64," + base64.b64encode(JPG).decode()


def make_ancient(path: Path, *, member_avatar: bool = True, promo_deleted: bool = True,
                 dup_phone: bool = False, promo_version: bool = False) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT,
            full_name TEXT, role TEXT, is_active INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE plans(id INTEGER PRIMARY KEY, name TEXT, price_vnd INTEGER,
            duration_months INTEGER, session_limit INTEGER, description TEXT,
            is_active INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE subscriptions(id INTEGER PRIMARY KEY, member_id INTEGER, plan_id INTEGER,
            start_date TEXT, end_date TEXT, sessions_total INTEGER, sessions_used INTEGER,
            frozen_until TEXT, status TEXT, created_at TEXT, updated_at TEXT);
        CREATE TABLE invoices(id INTEGER PRIMARY KEY, member_id INTEGER, subscription_id INTEGER,
            total_vnd INTEGER, discount_vnd INTEGER, paid_vnd INTEGER, status TEXT,
            issued_at TEXT, note TEXT, code TEXT);
        CREATE TABLE face_events(id INTEGER PRIMARY KEY, device_id INTEGER, member_id INTEGER,
            external_member_id TEXT, match_score REAL, result TEXT, occurred_at TEXT, raw_payload TEXT);
        """
    )
    if member_avatar:
        conn.execute(
            "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT, full_name TEXT, phone TEXT,"
            " email TEXT, gender TEXT, birth_date TEXT, address TEXT, avatar_path TEXT,"
            " is_locked INTEGER, deleted_at TEXT, note TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO members VALUES(1,'HV0001','Nguyen A','0901 000 001',NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,'2020-01-01','2020-01-01')"
        )
        if dup_phone:
            conn.execute(
                "INSERT INTO members VALUES(2,'HV0002','Nguyen B','0901000001','','','','',NULL,0,NULL,'','2020-01-01','2020-01-01')"
            )
    else:
        conn.execute(
            "CREATE TABLE members(id INTEGER PRIMARY KEY, code TEXT, full_name TEXT, phone TEXT,"
            " email TEXT, gender TEXT, birth_date TEXT, address TEXT, note TEXT,"
            " created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "INSERT INTO members VALUES(1,'HV0001','Nguyen A','0901000001','','','','','n','2020-01-01','2020-01-01')"
        )
    version_col = ", version INTEGER" if promo_version else ""
    deleted_col = ", deleted_at TEXT" if promo_deleted else ""
    conn.execute(
        "CREATE TABLE promotions(id INTEGER PRIMARY KEY, name TEXT, start_date TEXT, end_date TEXT,"
        " plan_id INTEGER, benefit_type TEXT CHECK(benefit_type IN"
        " ('discount_percent','discount_fixed','gift_plan')), discount_value INTEGER,"
        f" gift_plan_id INTEGER, is_active INTEGER, created_at TEXT, updated_at TEXT{deleted_col}{version_col})"
    )
    cols = "id,name,start_date,end_date,plan_id,benefit_type,discount_value,gift_plan_id,is_active,created_at,updated_at"
    vals = "1,'Tang goi','2020-01-01','2030-01-01',NULL,'gift_plan',0,1,1,'2020-01-01','2020-01-01'"
    if promo_deleted:
        cols += ",deleted_at"
        vals += ",NULL"
    if promo_version:
        cols += ",version"
        vals += ",7"
    conn.execute(f"INSERT INTO promotions({cols}) VALUES({vals})")
    conn.execute("INSERT INTO users VALUES(1,'admin','x','A','admin',1,'2020-01-01','2020-01-01')")
    conn.execute("INSERT INTO plans VALUES(1,'1 thang',300000,1,NULL,'',1,'2020-01-01','2020-01-01')")
    today = date.today()
    conn.execute(
        "INSERT INTO subscriptions VALUES(1,1,1,?,?,NULL,0,NULL,'active','2020-01-01','2020-01-01')",
        ((today - timedelta(days=1)).isoformat(), (today + timedelta(days=30)).isoformat()),
    )
    # Mã hóa đơn trùng sẵn từ dữ liệu cũ: webhook SePay tra theo mã sẽ
    # ghi tiền vào hóa đơn nào cũng được nếu không khử trùng khi migrate.
    conn.execute("INSERT INTO invoices VALUES(1,1,1,300000,0,0,'unpaid','2020-01-01','','HD000001')")
    conn.execute("INSERT INTO invoices VALUES(2,1,1,300000,0,0,'unpaid','2020-01-01','','HD000001')")
    conn.commit()
    conn.close()


class Audit29Test(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ancient_schema_generations_open_twice_and_keep_data(self) -> None:
        variants = [
            ("full", {}),
            ("no-avatar", {"member_avatar": False}),
            ("promo-no-deleted", {"promo_deleted": False}),
            ("dup-phone", {"dup_phone": True}),
            ("promo-version", {"promo_version": True}),
        ]
        for name, kwargs in variants:
            with self.subTest(name=name):
                path = self.dir / f"{name}.db"
                make_ancient(path, **kwargs)
                for _ in range(2):  # migrate hai lần không vỡ
                    conn = init_db(path)
                    try:
                        promo = conn.execute(
                            "SELECT benefit_type, bonus_days, applies_to, version FROM promotions WHERE id = 1"
                        ).fetchone()
                        self.assertEqual(promo["benefit_type"], "bonus_days")
                        self.assertEqual(promo["bonus_days"], 30)
                        if kwargs.get("promo_version"):
                            self.assertEqual(promo["version"], 7, "rebuild promotions làm mất version")
                        codes = [r[0] for r in conn.execute("SELECT code FROM invoices ORDER BY id")]
                        self.assertEqual(len(set(codes)), 2, f"mã hóa đơn còn trùng: {codes}")
                        members = services.list_members(conn)
                        self.assertEqual(len(members), 2 if kwargs.get("dup_phone") else 1)
                        self.assertEqual(members[0]["full_name"], "Nguyen A")
                        for table, column in [
                            ("face_events", "external_event_id"), ("face_events", "reason"),
                            ("subscriptions", "queue_shift_days"), ("subscriptions", "frozen_from"),
                            ("members", "version"), ("members", "trial_until"),
                            ("invoices", "due_date"),
                        ]:
                            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                            self.assertIn(column, cols)
                    finally:
                        conn.close()

    def test_concurrent_first_open_fresh_and_ancient(self) -> None:
        for name, ancient in [("fresh", False), ("ancient", True)]:
            with self.subTest(name=name):
                path = self.dir / f"race-{name}.db"
                if ancient:
                    make_ancient(path)
                errors: list[str] = []

                def worker() -> None:
                    try:
                        with db_session(path) as conn:
                            conn.execute("SELECT COUNT(*) FROM members").fetchone()
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"{type(exc).__name__}: {exc}")

                threads = [threading.Thread(target=worker) for _ in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join()
                self.assertEqual(errors, [])
                conn = init_db(path)
                try:
                    admins = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE username = 'admin'"
                    ).fetchone()[0]
                    self.assertEqual(admins, 1)
                finally:
                    conn.close()

    def test_persist_face_image_disk_failure_keeps_image_not_crash(self) -> None:
        (self.dir / "faces").write_text("not a dir")
        # Đĩa/quyền hỏng: không sập lượt quét, giữ nguyên ảnh inline để
        # lần mở app sau tách lại được.
        self.assertEqual(persist_face_image(JPG_URI, self.dir), JPG_URI)

        other = self.dir / "other"
        faces = other / "faces"
        faces.mkdir(parents=True)
        digest = hashlib.sha256(JPG).hexdigest()[:20]
        (faces / f"{digest}.jpg").mkdir()  # đích là thư mục
        self.assertEqual(persist_face_image(JPG_URI, other), JPG_URI)
        self.assertEqual([p.name for p in faces.iterdir() if p.name.endswith(".tmp")], [])

    def test_auto_backup_failures_are_graceful_and_corrupt_today_recreated(self) -> None:
        path = self.dir / "qlgym.db"
        init_db(path).close()
        (self.dir / "backups").write_text("not a dir")
        self.assertIsNone(auto_backup_db(path))

        path2 = self.dir / "sub" / "qlgym.db"
        path2.parent.mkdir()
        init_db(path2).close()
        backups = path2.parent / "backups"
        backups.mkdir()
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        (backups / f"qlgym-{yesterday}.db").write_bytes(b"old")
        today_dest = backups / f"qlgym-{date.today().isoformat()}.db"
        today_dest.write_bytes(b"")  # bản hôm nay rỗng/hỏng
        dest = auto_backup_db(path2, keep_days=10)
        self.assertEqual(dest, today_dest)
        check = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            check.close()

        # Đích hôm nay là thư mục: không sập, health không đếm nó là sao lưu.
        path3 = self.dir / "sub3" / "qlgym.db"
        path3.parent.mkdir()
        conn = init_db(path3)
        try:
            b3 = path3.parent / "backups"
            b3.mkdir()
            (b3 / f"qlgym-{date.today().isoformat()}.db").mkdir()
            self.assertIsNone(auto_backup_db(path3, force=True))
            health = database_health(conn)
            self.assertEqual(health["backups_count"], 0)
            self.assertEqual(health["latest_backup"], "")
        finally:
            conn.close()

    def test_optimize_keeps_referenced_and_cleans_real_orphans(self) -> None:
        path = self.dir / "qlgym.db"
        conn = init_db(path)
        try:
            faces = self.dir / "faces"
            faces.mkdir(exist_ok=True)
            for name in ["keep1.jpg", "keep2.jpg", "keep3.jpg", "orphan.jpg", "orphan-noext"]:
                (faces / name).write_bytes(b"x" * 10)
            old_tmp = faces / ".keep1.jpg.abcd.tmp"
            old_tmp.write_bytes(b"x")
            old = time.time() - 7200
            os.utime(old_tmp, (old, old))
            fresh_tmp = faces / ".keep2.jpg.ef01.tmp"
            fresh_tmp.write_bytes(b"x")
            (faces / "dir.jpg").mkdir()
            conn.execute(
                "INSERT INTO members(code,full_name,phone,avatar_path)"
                " VALUES('HV1','A','0901000001','/faces/keep1.jpg')"
            )
            conn.execute(
                "INSERT INTO face_events(external_member_id,result,raw_payload) VALUES('x','rejected',?)",
                (json.dumps({"avatar": "/faces/keep2.jpg"}),),
            )
            # Payload cắt cụt/không phải JSON chuẩn vẫn tham chiếu ảnh.
            conn.execute(
                "INSERT INTO face_events(external_member_id,result,raw_payload)"
                " VALUES('y','rejected','{\"avatar\":(/faces/keep3.jpg)}')"
            )
            conn.commit()
            health = database_health(conn)
            self.assertEqual(health["faces_count"], 4, "health đếm cả thư mục/file tạm/file không phải ảnh")
            result = optimize_database(conn)
            remaining = {p.name for p in faces.iterdir()}
            self.assertTrue({"keep1.jpg", "keep2.jpg", "keep3.jpg", "dir.jpg"} <= remaining)
            self.assertNotIn("orphan.jpg", remaining)
            self.assertNotIn("orphan-noext", remaining)
            self.assertNotIn(old_tmp.name, remaining)
            self.assertIn(fresh_tmp.name, remaining, "xóa file tạm đang ghi dở")
            self.assertGreaterEqual(result["removed_orphan_files"], 3)
        finally:
            conn.close()

    def test_optimize_with_broken_backups_dir_does_not_crash(self) -> None:
        path = self.dir / "qlgym.db"
        conn = init_db(path)
        try:
            (self.dir / "backups").write_text("not a dir")
            result = optimize_database(conn)
            self.assertEqual(result["backup_file"], "")
        finally:
            conn.close()

    def test_server_starts_despite_backup_failure_and_friendly_db_path_error(self) -> None:
        from app import server

        path = self.dir / "qlgym.db"
        init_db(path).close()
        (self.dir / "backups").write_text("not a dir")
        served = []

        class FakeServer:
            def __init__(self, addr, handler):
                served.append(addr)

            def serve_forever(self):
                raise KeyboardInterrupt

        with mock.patch.dict(os.environ, {"QLGYM_DB": str(path)}), \
                mock.patch.object(server, "ThreadingHTTPServer", FakeServer), \
                mock.patch.object(server, "dahahi_poll_loop", lambda: None):
            with self.assertRaises(KeyboardInterrupt):
                server.run("127.0.0.1", 18765)
        self.assertEqual(len(served), 1, "sao lưu hỏng làm app không khởi động")

        blocker = self.dir / "afile"
        blocker.write_text("x")
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(blocker / "qlgym.db")}):
            with self.assertRaises(SystemExit) as ctx:
                server.run("127.0.0.1", 18766)
        self.assertEqual(ctx.exception.code, 1)

    def test_notifications_and_poll_query_counts(self) -> None:
        path = self.dir / "qlgym.db"
        conn = init_db(path)
        try:
            today = date.today()
            conn.execute("INSERT INTO plans(id,name,price_vnd,duration_months) VALUES(1,'1 thang',300000,1)")
            for i in range(1, 31):
                conn.execute(
                    "INSERT INTO members(id,code,full_name,phone) VALUES(?,?,?,?)",
                    (i, f"HV{i:04d}", f"Hoi Vien {i}", f"09{i:08d}"),
                )
                conn.execute(
                    "INSERT INTO subscriptions(id,member_id,plan_id,start_date,end_date,status)"
                    " VALUES(?,?,1,?,?,'active')",
                    (i, i, (today - timedelta(days=10)).isoformat(),
                     (today + timedelta(days=20)).isoformat()),
                )
            for i in range(20):
                conn.execute(
                    "INSERT INTO face_events(member_id,external_member_id,external_event_id,result,reason,occurred_at)"
                    " VALUES(1,'HV0001',?,'rejected','',?)",
                    (f"old-{i}", f"{today.isoformat()} 10:00:00"),
                )
            conn.commit()

            def count_queries(fn):
                counter = [0]
                conn.set_trace_callback(lambda _sql: counter.__setitem__(0, counter[0] + 1))
                try:
                    result = fn()
                finally:
                    conn.set_trace_callback(None)
                return result, counter[0]

            _items, notif_queries = count_queries(lambda: services.get_notifications(conn, "admin"))
            self.assertLessEqual(notif_queries, 32, f"chuông chạy {notif_queries} query (list_members lặp)")
            events, poll_queries = count_queries(lambda: services.list_face_events(conn, 0))
            self.assertEqual(len(events), 20)
            self.assertTrue(all(e["reason"] for e in events))
            self.assertLessEqual(poll_queries, 10, f"poll chạy {poll_queries} query cho 20 sự kiện cùng người")
        finally:
            conn.close()

    def test_backup_while_writing_is_consistent(self) -> None:
        path = self.dir / "qlgym.db"
        conn = init_db(path)
        conn.execute("INSERT INTO members(id,code,full_name,phone) VALUES(1,'HV1','A','0901000001')")
        conn.execute("INSERT INTO invoices(id,member_id,total_vnd,code) VALUES(1,1,100000,'HD000001')")
        conn.commit()
        conn.close()
        stop = threading.Event()
        errors: list[str] = []

        def writer() -> None:
            w = sqlite3.connect(path, timeout=10)
            try:
                while not stop.is_set():
                    w.execute("INSERT INTO payments(invoice_id,amount_vnd) VALUES(1,1000)")
                    w.commit()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                w.close()

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            dest = auto_backup_db(path, force=True)
        finally:
            stop.set()
            thread.join()
        self.assertEqual(errors, [])
        self.assertIsNotNone(dest)
        check = sqlite3.connect(f"file:{dest}?mode=ro", uri=True)
        try:
            self.assertEqual(check.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        finally:
            check.close()


if __name__ == "__main__":
    unittest.main()
