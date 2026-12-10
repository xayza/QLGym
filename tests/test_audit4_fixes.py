"""Vòng rà soát 4: múi giờ, SePay webhook, phiên đăng nhập, SĐT, DAHAHI, race, migration."""
from __future__ import annotations

import json
import os
import secrets
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

from app import services
from app.db import init_db

OLD_TZ = os.environ.get("TZ")


def set_tz_bangkok() -> None:
    os.environ["TZ"] = "Asia/Bangkok"
    if hasattr(time, "tzset"):
        time.tzset()


def restore_tz() -> None:
    if OLD_TZ is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = OLD_TZ
    if hasattr(time, "tzset"):
        time.tzset()


def utc_str_for_local(hour: int, minute: int = 0, days_ago: int = 0) -> str:
    """Chuỗi UTC của một giờ địa phương (vd 05:30 giờ Bangkok = 22:30 UTC hôm trước)."""
    local = datetime.now().astimezone().replace(hour=hour, minute=minute, second=0, microsecond=0)
    local -= timedelta(days=days_ago)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def recent_local_moment(minutes_ago: int = 30) -> datetime:
    """Mốc hôm nay đã qua; không ghi cứng 05:30 (tương lai lúc nửa đêm)."""
    now = datetime.now().astimezone()
    return max(now.replace(hour=0, minute=0, second=0, microsecond=0),
               now - timedelta(minutes=minutes_ago))


def recent_utc_str(minutes_ago: int = 30) -> str:
    return recent_local_moment(minutes_ago).astimezone(
        timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def local_date_str(days_ago: int = 0) -> str:
    return (datetime.now().astimezone() - timedelta(days=days_ago)).date().isoformat()


def local_now_str() -> str:
    """Giờ địa phương hiện tại — lượt quét DAHAHI không được ở tương lai
    (vòng 26 chặn >10 phút), nên test không ghi cứng 08:00 hôm nay."""
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def make_member_with_plan(self, phone="0901000001", price=300000, months=1):
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn An", "phone": phone})
        plan = services.create_plan(self.conn, {"duration_months": months, "price_vnd": price})
        sub = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"]})
        return member, plan, sub


class TimezoneTest(ServiceTest):
    """Máy Sếp chạy giờ Bangkok (UTC+7) nhưng SQLite lưu CURRENT_TIMESTAMP theo UTC."""

    def setUp(self) -> None:
        super().setUp()
        set_tz_bangkok()

    def tearDown(self) -> None:
        restore_tz()
        super().tearDown()

    def test_morning_checkin_can_checkout_by_face(self):
        member, _, sub = self.make_member_with_plan()
        # Vào lúc 05:30 giờ địa phương = 22:30 UTC hôm trước.
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at) VALUES (?, ?, 'face', 'accepted', ?)",
            (member["id"], sub["id"], recent_utc_str()),
        )
        self.conn.commit()
        res = services.face_scan(self.conn, {"external_member_id": member["code"], "external_event_id": "tz-out-1"})
        self.assertEqual(res["action"], "checkout", "Quét ra buổi sáng phải check-out, không được mở lượt mới")
        rows = self.conn.execute("SELECT checkout_at FROM checkins WHERE member_id = ?", (member["id"],)).fetchall()
        self.assertEqual(len(rows), 1, "Không được tạo thêm lượt điểm danh mới")

    def test_morning_checkin_counts_today(self):
        member, _, sub = self.make_member_with_plan()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at) VALUES (?, ?, 'face', 'accepted', ?)",
            (member["id"], sub["id"], recent_utc_str()),
        )
        self.conn.commit()
        self.assertEqual(services.dashboard(self.conn)["checkins_today"], 1)

    def test_morning_payment_counts_today(self):
        member, _, _ = self.make_member_with_plan()
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000, "method": "cash"})
        self.conn.execute("UPDATE payments SET paid_at = ? WHERE invoice_id = ?", (recent_utc_str(), invoice["id"]))
        self.conn.commit()
        self.assertEqual(services.dashboard(self.conn)["revenue_today_vnd"], 100000)

    def test_peak_hour_uses_local_hour(self):
        member, _, sub = self.make_member_with_plan()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at) VALUES (?, ?, 'face', 'accepted', ?)",
            (member["id"], sub["id"], recent_utc_str()),
        )
        self.conn.commit()
        report = services.report_summary(self.conn, local_date_str(), local_date_str())
        hours = {row["hour"]: row["total"] for row in report["peak_hours"]}
        self.assertEqual(hours.get(recent_local_moment().hour), 1,
                         "Giờ cao điểm phải là giờ địa phương")

    def test_workout_days_same_local_day(self):
        member, _, sub = self.make_member_with_plan()
        for minutes_ago in (50, 20):
            moment = recent_local_moment(minutes_ago)
            self.conn.execute(
                "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at, checkout_at) VALUES (?, ?, 'face', 'accepted', ?, ?)",
                (member["id"], sub["id"],
                 moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                 (moment + timedelta(minutes=10)).astimezone(
                     timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
            )
        self.conn.commit()
        enriched = services.get_member(self.conn, member["id"])
        self.assertEqual(enriched["workout_days_total"], 1, "Hai lượt cùng ngày địa phương chỉ tính 1 ngày tập")

    def test_stale_close_uses_local_date(self):
        member, _, sub = self.make_member_with_plan()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at) VALUES (?, ?, 'face', 'accepted', ?)",
            (member["id"], sub["id"], utc_str_for_local(5, 30, days_ago=1)),
        )
        self.conn.commit()
        services.close_stale_open_checkin(self.conn, member["id"])
        # Lưu UTC nhưng đọc ra phải là cuối ngày địa phương của lượt cũ.
        closed = services.get_checkin(
            self.conn,
            int(self.conn.execute("SELECT id FROM checkins WHERE member_id = ?", (member["id"],)).fetchone()["id"]),
        )
        self.assertEqual(closed["checkout_at"], f"{local_date_str(days_ago=1)} 23:59:59")


class ReportTest(ServiceTest):
    def test_by_plan_counts_payment_by_payment_date(self):
        member, plan, _ = self.make_member_with_plan()
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # Hóa đơn phát hành tháng trước, trả tiền tháng này.
        last_month = (datetime.now().replace(day=1) - timedelta(days=1)).strftime("%Y-%m-15 10:00:00")
        self.conn.execute("UPDATE invoices SET issued_at = ? WHERE id = ?", (last_month, invoice["id"]))
        self.conn.commit()
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 300000, "method": "cash"})
        start = datetime.now().strftime("%Y-%m-01")
        end = datetime.now().strftime("%Y-%m-%d")
        report = services.report_summary(self.conn, start, end)
        by_plan = {row["plan_name"]: row["revenue_vnd"] for row in report["by_plan"]}
        self.assertEqual(report["membership_revenue_vnd"], 300000)
        self.assertEqual(by_plan.get("1 tháng"), 300000, "Doanh thu theo gói phải khớp tiền đã thu trong kỳ")

    def test_report_expenses_filtered_by_period(self):
        self.conn.execute("INSERT INTO expenses(spent_on, category, amount_vnd) VALUES (?, 'Điện', 100000)", (local_date_str(),))
        old = (datetime.now() - timedelta(days=60)).strftime("%Y-%m-%d")
        self.conn.execute("INSERT INTO expenses(spent_on, category, amount_vnd) VALUES (?, 'Nước', 50000)", (old,))
        self.conn.commit()
        start = datetime.now().strftime("%Y-%m-01")
        end = datetime.now().strftime("%Y-%m-%d")
        report = services.report_summary(self.conn, start, end)
        self.assertEqual(report["expenses_vnd"], 100000)
        self.assertEqual(len(report["expenses"]), 1, "Bảng chi phí trong báo cáo chỉ hiện chi phí trong kỳ")
        self.assertEqual(report["expenses"][0]["category"], "Điện")


class WebhookTest(ServiceTest):
    def _setup_invoice(self, debt=300000):
        member, _, _ = self.make_member_with_plan(price=debt)
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return invoice

    def test_webhook_rejected_without_configured_token(self):
        invoice = self._setup_invoice()
        with self.assertRaises(services.GymError):
            services.apply_sepay_webhook(
                self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "id": "REF1"}, None
            )

    def test_webhook_wrong_token_rejected(self):
        invoice = self._setup_invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "secret-token")
        with self.assertRaises(services.GymError):
            services.apply_sepay_webhook(
                self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "id": "REF1"}, "wrong"
            )

    def test_webhook_empty_ref_two_different_amounts(self):
        invoice = self._setup_invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "secret-token")
        first = services.apply_sepay_webhook(
            self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000}, "secret-token"
        )
        second = services.apply_sepay_webhook(
            self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 50000}, "secret-token"
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"], "Hai lần chuyển khác nhau không có mã giao dịch đều phải được ghi")
        self.assertFalse(second.get("duplicate", False))
        self.assertEqual(services.invoice_debt(services.get_invoice(self.conn, invoice["id"])), 150000)

    def test_webhook_same_ref_twice_is_duplicate(self):
        invoice = self._setup_invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "secret-token")
        payload = {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "id": "REF9"}
        self.assertTrue(services.apply_sepay_webhook(self.conn, payload, "secret-token")["ok"])
        again = services.apply_sepay_webhook(self.conn, payload, "secret-token")
        self.assertTrue(again.get("duplicate"), "Gửi lại cùng mã giao dịch phải báo trùng, không thu thêm")

    def test_webhook_cancelled_invoice_returns_not_ok(self):
        invoice = self._setup_invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "secret-token")
        self.conn.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ?", (invoice["id"],))
        self.conn.commit()
        result = services.apply_sepay_webhook(
            self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 100000, "id": "REFX"}, "secret-token"
        )
        self.assertEqual(result["ok"], False, "Hóa đơn đã hủy thì webhook trả ok=False, không ném lỗi 400")


class PhoneTest(ServiceTest):
    def test_phone_normalized_on_create(self):
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0901 000 001"})
        self.assertEqual(member["phone"], "0901000001")

    def test_phone_duplicate_across_formats(self):
        services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0901000001"})
        with self.assertRaises(services.GymError):
            services.create_member(self.conn, {"full_name": "Trần Thị B", "phone": "+84901000001"})

    def test_phone_search_by_spaced_digits(self):
        services.create_member(self.conn, {"full_name": "Nguyễn Văn A", "phone": "0901000001"})
        found = services.list_members(self.conn, "0901 000 001")
        self.assertEqual(len(found), 1)

    def test_face_resolve_by_spaced_phone(self):
        member, _, _ = self.make_member_with_plan()
        found = services.resolve_face_member(self.conn, {"external_member_id": "0901 000 001"})
        self.assertEqual(found["id"], member["id"])

    def test_phone_migration_normalizes_existing(self):
        self.conn.execute(
            "INSERT INTO members(code, full_name, phone) VALUES ('HV9001', 'Cũ', '0901 000 002')"
        )
        self.conn.commit()
        from app.db import init_db as _init

        _init(self.db_path).close()
        row = self.conn.execute("SELECT phone FROM members WHERE code = 'HV9001'").fetchone()
        self.assertEqual(row["phone"], "0901000002")


class SearchTest(ServiceTest):
    def test_search_without_diacritics(self):
        services.create_member(self.conn, {"full_name": "Nguyễn Văn An", "phone": "0901000001"})
        found = services.list_members(self.conn, "nguyen")
        self.assertEqual(len(found), 1, "Tìm 'nguyen' phải ra 'Nguyễn Văn An'")

    def test_search_code_case_insensitive(self):
        member = services.create_member(self.conn, {"full_name": "Nguyễn Văn An", "phone": "0901000001"})
        found = services.list_members(self.conn, member["code"].lower())
        self.assertEqual(len(found), 1)

    def test_checkins_search_without_diacritics(self):
        member, _, _ = self.make_member_with_plan()
        services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        found = services.list_checkins(self.conn, "nguyen")
        self.assertEqual(len(found), 1)


class DahahiTest(ServiceTest):
    def _enable(self):
        self.conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('dahahi_domain', 'http://127.0.0.1:9')")
        self.conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('dahahi_secret_key', 'secret')")
        self.conn.commit()

    def _fetcher_ok(self, records):
        def fetch(url, headers, params):
            return {"data": records}

        return fetch

    def test_dahahi_invalid_records_counted(self):
        self._enable()
        member, _, _ = self.make_member_with_plan()
        records = [
            {"person_id": member["code"], "check_time": local_now_str(), "attenId": "A1"},
            {"person_id": member["code"]},  # thiếu giờ
            {"check_time": local_date_str() + " 08:05:00"},  # thiếu mã
            {"person_id": "", "check_time": local_date_str() + " 08:10:00"},  # mã rỗng
        ]
        result = services.sync_dahahi(self.conn, fetcher=self._fetcher_ok(records))
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["rejected"], 3, "Lượt quét thiếu mã/giờ phải được đếm, không lặng lẽ biến mất")

    def test_dahahi_tries_next_url_when_first_empty(self):
        self._enable()
        member, _, _ = self.make_member_with_plan()
        calls = {"n": 0}

        def fetch(url, headers, params):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"data": []}
            return {"data": [{"person_id": member["code"], "check_time": local_now_str(), "attenId": "B1"}]}

        result = services.sync_dahahi(self.conn, fetcher=fetch)
        self.assertEqual(result["checkin"], 1, "Endpoint đầu trả rỗng thì phải thử endpoint tiếp theo")
        self.assertGreaterEqual(calls["n"], 2)

    def test_dahahi_unknown_face_recorded(self):
        self._enable()
        result = services.sync_dahahi(
            self.conn, fetcher=self._fetcher_ok([{"person_id": "LẠ-001", "check_time": local_now_str(), "attenId": "C1"}])
        )
        self.assertEqual(result["rejected"], 1)
        row = self.conn.execute("SELECT member_id, result FROM face_events WHERE external_member_id = 'LẠ-001'").fetchone()
        self.assertIsNotNone(row)
        self.assertIsNone(row["member_id"])

    def test_dahahi_duplicate_not_double(self):
        self._enable()
        member, _, _ = self.make_member_with_plan()
        records = [{"person_id": member["code"], "check_time": local_now_str(), "attenId": "D1"}]
        first = services.sync_dahahi(self.conn, fetcher=self._fetcher_ok(records))
        second = services.sync_dahahi(self.conn, fetcher=self._fetcher_ok(records))
        self.assertEqual(first["checkin"], 1)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(second["checkin"], 0)


class MigrationTest(unittest.TestCase):
    def _old_db(self, with_gift_plan_id: bool):
        tmp = tempfile.TemporaryDirectory()
        path = Path(tmp.name) / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL, full_name TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT 'staff',
                is_active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE members (id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL UNIQUE,
                full_name TEXT NOT NULL, phone TEXT NOT NULL, email TEXT NOT NULL DEFAULT '',
                gender TEXT NOT NULL DEFAULT '', birth_date TEXT, address TEXT NOT NULL DEFAULT '',
                avatar_path TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
                is_locked INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, deleted_at TEXT);
            CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                price_vnd INTEGER NOT NULL CHECK (price_vnd >= 0), duration_months INTEGER NOT NULL CHECK (duration_months > 0),
                session_limit INTEGER, description TEXT NOT NULL DEFAULT '', is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at TEXT);
            CREATE TABLE subscriptions (id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
                sessions_total INTEGER, sessions_used INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'active', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE invoices (id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL,
                subscription_id INTEGER, total_vnd INTEGER NOT NULL CHECK (total_vnd >= 0),
                discount_vnd INTEGER NOT NULL DEFAULT 0, paid_vnd INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'unpaid', issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                note TEXT NOT NULL DEFAULT '');
            CREATE TABLE app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
            """
        )
        gift_col = ", gift_plan_id INTEGER" if with_gift_plan_id else ""
        conn.execute(
            f"""CREATE TABLE promotions (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                start_date TEXT NOT NULL, end_date TEXT NOT NULL, plan_id INTEGER,
                benefit_type TEXT NOT NULL CHECK (benefit_type IN ('discount_percent', 'discount_fixed', 'gift_plan')),
                discount_value INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1{gift_col},
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at TEXT)"""
        )
        conn.execute("INSERT INTO plans(id, name, price_vnd, duration_months) VALUES (1, '6 tháng', 1500000, 6)")
        if with_gift_plan_id:
            conn.execute(
                "INSERT INTO promotions(id, name, start_date, end_date, plan_id, benefit_type, discount_value, gift_plan_id)"
                " VALUES (1, 'Tặng gói', '2026-01-01', '2026-12-31', 1, 'gift_plan', 0, 1)"
            )
        else:
            conn.execute(
                "INSERT INTO promotions(id, name, start_date, end_date, plan_id, benefit_type, discount_value)"
                " VALUES (1, 'Giảm 10%', '2026-01-01', '2026-12-31', 1, 'discount_percent', 10)"
            )
        conn.commit()
        return tmp, path, conn

    def test_migrate_old_db_with_gift_plan(self):
        tmp, path, conn = self._old_db(with_gift_plan_id=True)
        try:
            conn.close()
            db = init_db(path)
            row = db.execute("SELECT benefit_type, bonus_days FROM promotions WHERE id = 1").fetchone()
            self.assertEqual(row["benefit_type"], "bonus_days")
            self.assertEqual(row["bonus_days"], 180, "Tặng gói 6 tháng đổi thành tặng 180 ngày")
            db.close()
            db = init_db(path)  # chạy lần 2 không lỗi
            db.close()
        finally:
            tmp.cleanup()

    def test_migrate_old_db_without_gift_plan_id(self):
        tmp, path, conn = self._old_db(with_gift_plan_id=False)
        try:
            conn.close()
            db = init_db(path)  # không được sập vì thiếu cột gift_plan_id
            row = db.execute("SELECT benefit_type FROM promotions WHERE id = 1").fetchone()
            self.assertEqual(row["benefit_type"], "discount_percent")
            db.close()
            db = init_db(path)
            db.close()
        finally:
            tmp.cleanup()

    def test_migrate_twice_fresh(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            path = Path(tmp.name) / "fresh.db"
            db = init_db(path)
            db.close()
            db = init_db(path)
            db.close()
        finally:
            tmp.cleanup()


class RaceTest(ServiceTest):
    def _run_threads(self, fn, count=8):
        """Mỗi thread tự mở connection rồi cùng xuất phát qua barrier."""
        results = []
        errors = []
        barrier = threading.Barrier(count)

        def worker():
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(fn(conn))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return results, errors

    def test_concurrent_payments_no_overpay(self):
        member, _, _ = self.make_member_with_plan(price=300000)
        invoice = services.list_invoices(self.conn, member["id"])[0]

        def pay(conn):
            return services.record_payment(conn, {"invoice_id": invoice["id"], "amount_vnd": 300000, "method": "cash"})

        results, errors = self._run_threads(pay)
        self.assertEqual(len(results), 1, f"Chỉ 1 lượt thu được chấp nhận, lỗi còn lại: {errors}")
        row = self.conn.execute("SELECT paid_vnd FROM invoices WHERE id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(row["paid_vnd"], 300000, "Không được thu vượt công nợ")

    def test_concurrent_checkin_single_open(self):
        member, _, _ = self.make_member_with_plan()

        def checkin(conn):
            return services.check_in(conn, {"member_id": member["id"], "source": "manual"})

        results, errors = self._run_threads(checkin)
        self.assertEqual(len(results), 1, f"Chỉ 1 lượt check-in được chấp nhận, lỗi còn lại: {errors}")
        open_rows = self.conn.execute(
            "SELECT COUNT(*) AS total FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted'",
            (member["id"],),
        ).fetchone()["total"]
        self.assertEqual(open_rows, 1, "Không được tạo 2 lượt mở cùng lúc")

    def test_concurrent_sale_single_stock(self):
        product = services.create_product(self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 1})

        def sell(conn):
            return services.create_sale(conn, {"product_id": product["id"], "quantity": 1, "method": "cash"})

        results, errors = self._run_threads(sell)
        self.assertEqual(len(results), 1)
        row = self.conn.execute("SELECT stock FROM products WHERE id = ?", (product["id"],)).fetchone()
        self.assertEqual(row["stock"], 0)


class MiscTest(ServiceTest):
    def test_vietqr_account_rejects_non_ascii_digits(self):
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {"bank": "MB", "account": "١٢٣٤٥٦", "account_name": "Test"})

    def test_stock_notification_opens_pos(self):
        services.create_product(self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 2})
        items = [i for i in services.get_notifications(self.conn) if i["kind"] == "stock"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["page"], "pos", "Bấm thông báo sắp hết hàng phải mở trang Bán hàng")

    def test_lockout_expires_after_5_minutes(self):
        for _ in range(5):
            with self.assertRaises(services.GymError):
                services.authenticate(self.conn, "admin", "sai-mat-khau")
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "admin", "admin123")
        # Giả lập 5 phút đã trôi qua (cả bộ nhớ lẫn sổ dùng chung trong
        # DB từ vòng 78).
        services._login_failures["admin"] = [time.time() - 301]
        services._store_db_login_failures(
            self.conn, "admin", [time.time() - 301], True)
        self.conn.commit()
        user = services.authenticate(self.conn, "admin", "admin123")
        self.assertEqual(user["username"], "admin")

    def test_report_matches_raw_sql(self):
        member, _, _ = self.make_member_with_plan()
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {"invoice_id": invoice["id"], "amount_vnd": 200000, "method": "cash"})
        services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        report = services.report_summary(self.conn)
        raw_rev = self.conn.execute("SELECT COALESCE(SUM(amount_vnd), 0) AS t FROM payments").fetchone()["t"]
        raw_pos = self.conn.execute("SELECT COALESCE(SUM(total_vnd), 0) AS t FROM sales").fetchone()["t"]
        self.assertEqual(report["revenue_vnd"], int(raw_rev) + int(raw_pos))
        self.assertEqual(report["membership_revenue_vnd"], int(raw_rev))
        dashboard = services.dashboard(self.conn)
        self.assertEqual(dashboard["revenue_today_vnd"], int(raw_rev) + int(raw_pos))
        self.assertEqual(dashboard["checkins_today"], 1)


class LiveServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.server import QLGymHandler

        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "live.db"
        os.environ["QLGYM_DB"] = str(cls.db_path)
        init_db(cls.db_path).close()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.token = cls._api("POST", "/api/login", {"username": "admin", "password": "admin123"})["token"]

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()
        os.environ.pop("QLGYM_DB", None)

    @classmethod
    def _api(cls, method, path, body=None, token=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{cls.port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return {"_status": exc.code, **json.loads(exc.read().decode("utf-8"))}

    def test_logout_token_reused_is_rejected(self):
        token = self._api("POST", "/api/login", {"username": "admin", "password": "admin123"})["token"]
        self._api("POST", "/api/logout", {}, token=token)
        res = self._api("GET", "/api/dashboard", token=token)
        self.assertEqual(res.get("_status"), 401, "Đăng xuất xong token cũ phải hết hiệu lực")

    def test_token_invalid_after_role_change(self):
        staff = self._api("POST", "/api/users", {"username": "nvtest4", "password": "test1234", "role": "staff"}, token=self.token)
        staff_token = self._api("POST", "/api/login", {"username": "nvtest4", "password": "test1234"})["token"]
        self.assertEqual(self._api("GET", "/api/dashboard", token=staff_token).get("_status", 200), 200)
        self._api("PUT", f"/api/users/{staff['id']}", {"role": "trainer"}, token=self.token)
        res = self._api("GET", "/api/dashboard", token=staff_token)
        self.assertEqual(res.get("_status"), 401, "Đổi vai trò thì phiên cũ phải bị đá ra ngay")

    def test_token_invalid_after_deactivate(self):
        staff = self._api("POST", "/api/users", {"username": "nvtest5", "password": "test1234", "role": "staff"}, token=self.token)
        staff_token = self._api("POST", "/api/login", {"username": "nvtest5", "password": "test1234"})["token"]
        self._api("PUT", f"/api/users/{staff['id']}", {"is_active": False}, token=self.token)
        res = self._api("GET", "/api/dashboard", token=staff_token)
        self.assertEqual(res.get("_status"), 401, "Khóa tài khoản thì phiên cũ phải bị đá ra ngay")

    def test_token_invalid_after_password_change(self):
        staff = self._api("POST", "/api/users", {"username": "nvtest6", "password": "test1234", "role": "staff"}, token=self.token)
        staff_token = self._api("POST", "/api/login", {"username": "nvtest6", "password": "test1234"})["token"]
        self._api("PUT", f"/api/users/{staff['id']}", {"password": "mat-khau-moi"}, token=self.token)
        res = self._api("GET", "/api/dashboard", token=staff_token)
        self.assertEqual(res.get("_status"), 401, "Đổi mật khẩu thì phiên cũ phải bị đá ra ngay")

    def test_token_survives_profile_edit(self):
        staff = self._api("POST", "/api/users", {"username": "nvtest7", "password": "test1234", "role": "staff"}, token=self.token)
        staff_token = self._api("POST", "/api/login", {"username": "nvtest7", "password": "test1234"})["token"]
        self._api("PUT", f"/api/users/{staff['id']}", {"full_name": "Nhân viên Bảy"}, token=self.token)
        res = self._api("GET", "/api/dashboard", token=staff_token)
        self.assertNotEqual(res.get("_status"), 401, "Sửa tên hiển thị không được đá phiên đang dùng")

    def test_csv_export_has_bom_and_rows(self):
        self._api("POST", "/api/members", {"full_name": "Nguyễn Văn CSV", "phone": "0901000777"}, token=self.token)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/reports/export?kind=members",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
        text = raw.decode("utf-8-sig")
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CSV phải có BOM để Excel mở đúng tiếng Việt")
        lines = [line for line in text.strip().splitlines() if line.strip()]
        self.assertGreaterEqual(len(lines), 2, "CSV phải có tiêu đề và ít nhất 1 dòng")
        self.assertIn("Nguyễn Văn CSV", text)


class PortInUseTest(unittest.TestCase):
    def test_run_port_in_use_exits_cleanly(self):
        from app import server as server_module

        tmp = tempfile.TemporaryDirectory()
        os.environ["QLGYM_DB"] = str(Path(tmp.name) / "port.db")
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.listen(1)
        outcome = {}

        def run_server():
            try:
                server_module.run("127.0.0.1", port)
                outcome["exit"] = "no-exit"
            except SystemExit as exc:
                outcome["exit"] = exc.code
            except Exception as exc:  # noqa: BLE001
                outcome["exit"] = f"error:{type(exc).__name__}"

        thread = threading.Thread(target=run_server, daemon=True)
        thread.start()
        thread.join(timeout=10)
        sock.close()
        try:
            tmp.cleanup()
        except OSError:
            pass  # file WAL còn mở bởi vòng lặp nền đã dừng cùng tiến trình
        os.environ.pop("QLGYM_DB", None)
        self.assertEqual(outcome.get("exit"), 1, "Cổng đã có người dùng thì thoát mã 1 với thông báo rõ ràng")


if __name__ == "__main__":
    unittest.main()
