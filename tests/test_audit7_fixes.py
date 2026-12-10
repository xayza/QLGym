"""Vòng rà soát 7: rà route, race mã hội viên, lý do quét mặt bị từ chối,
BMI, POS, tài khoản, tìm kiếm toàn app, đăng xuất."""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import date, timedelta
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


def d(days: int) -> date:
    return date.today() + timedelta(days=days)


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        set_tz_bangkok()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()
        restore_tz()

    def _member(self, name="Nguyễn Văn An"):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": f"0901000{self._phone:03d}"}
        )

    def _plan(self, price=300000, months=1, sessions=None):
        payload = {"name": f"{months} tháng", "price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def _subscribe(self, member_id, plan_id, start=None, promotion_id=None):
        payload = {"member_id": member_id, "plan_id": plan_id, "promotion_id": promotion_id}
        if start is not None:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def _scan(self, member):
        return services.face_scan(self.conn, {"external_member_id": member["code"]})

    # --- C2: race mã hội viên ---
    def test_concurrent_member_creation_all_succeed(self):
        errors, codes = [], []

        def make_member(i):
            try:
                conn = init_db(self.db_path)
                try:
                    member = services.create_member(
                        conn, {"full_name": f"Race {i}", "phone": f"0902000{i:03d}"}
                    )
                    codes.append(member["code"])
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001 - ghi lại lỗi race
                errors.append(str(exc))

        threads = [threading.Thread(target=make_member, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [], "Hai lễ tân thêm hội viên cùng lúc không được mất dữ liệu")
        self.assertEqual(len(set(codes)), 8, "Mã hội viên phải khác nhau")

    def test_invoice_codes_unique_under_concurrency(self):
        plan = self._plan()
        members = [self._member(f"Sub {i}") for i in range(8)]
        codes, errors = [], []

        def make_sub(member):
            try:
                conn = init_db(self.db_path)
                try:
                    sub = services.create_subscription(
                        conn, {"member_id": member["id"], "plan_id": plan["id"], "start_date": "2026-12-07"}
                    )
                    row = conn.execute(
                        "SELECT code FROM invoices WHERE subscription_id = ?", (sub["id"],)
                    ).fetchone()
                    codes.append(row["code"])
                finally:
                    conn.close()
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))

        threads = [threading.Thread(target=make_sub, args=(m,)) for m in members]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(set(codes)), 8, "Mã hóa đơn tạo song song không được trùng")

    # --- Lý do quét mặt bị từ chối phải rõ từng trường hợp ---
    def test_face_scan_rejects_expired_with_clear_reason(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"], start=d(-60))
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("hết hạn", res["message"])

    def test_face_scan_rejects_locked_with_clear_reason(self):
        member = self._member()
        self.conn.execute("UPDATE members SET is_locked = 1 WHERE id = ?", (member["id"],))
        self.conn.commit()
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("tạm khóa", res["message"])

    def test_face_scan_rejects_frozen_with_clear_reason(self):
        member = self._member()
        sub = self._subscribe(member["id"], self._plan()["id"])
        services.freeze_subscription(self.conn, sub["id"], {"days": 5}, 1)
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("bảo lưu", res["message"])

    def test_face_scan_rejects_exhausted_sessions(self):
        member = self._member()
        self._subscribe(member["id"], self._plan(sessions=1)["id"])
        checkin = services.check_in(self.conn, {"member_id": member["id"], "source": "manual"})
        services.check_out(self.conn, checkin["id"])
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("hết buổi", res["message"])

    def test_face_scan_rejects_future_plan(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"], start=d(5))
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("chưa tới ngày", res["message"])

    def test_face_scan_rejects_expired_trial(self):
        member = self._member()
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?", (d(-1).isoformat(), member["id"])
        )
        self.conn.commit()
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("hết hạn tập thử", res["message"])

    def test_face_scan_rejects_member_without_plan(self):
        member = self._member()
        res = self._scan(member)
        self.assertFalse(res["accepted"])
        self.assertIn("chưa đăng ký gói", res["message"])

    def test_checkin_stores_occurred_at_as_utc(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"], start=d(-10))
        # Hôm qua 10:00: ghi hôm nay 10:00 chạy test sáng sớm thành tương
        # lai bị chặn (vòng 34).
        day = d(-1).isoformat()
        checkin = services.check_in(
            self.conn,
            {"member_id": member["id"], "source": "manual", "occurred_at": f"{day} 10:00:00"},
        )
        row = self.conn.execute(
            "SELECT checkin_at FROM checkins WHERE id = ?", (checkin["id"],)
        ).fetchone()
        # Giờ địa phương 10:00 ở Bangkok (+7) phải lưu thành 03:00 UTC như CURRENT_TIMESTAMP.
        self.assertEqual(row["checkin_at"], f"{day} 03:00:00")

    def test_face_scan_duplicate_within_30s_of_local_checkin(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"])
        recent = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 10))
        services.check_in(
            self.conn, {"member_id": member["id"], "source": "manual", "occurred_at": recent}
        )
        res = self._scan(member)
        self.assertTrue(res["accepted"])
        self.assertEqual(res["action"], "duplicate")

    def test_dahahi_import_then_face_scan_checkouts(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"],
                        start=services.today() - timedelta(days=1))
        hour_ago = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 600))
        summary = services.import_dahahi_records(
            self.conn,
            [{"external_member_id": member["code"], "attenTime": hour_ago, "attenId": "evt-1"}],
            "",
        )
        self.assertEqual(summary["checkin"], 1)
        res = self._scan(member)
        self.assertTrue(res["accepted"])
        self.assertEqual(res["action"], "checkout")

    def test_face_scan_second_scan_checks_out(self):
        member = self._member()
        self._subscribe(member["id"], self._plan()["id"],
                        start=services.today() - timedelta(days=1))
        # Vào từ 10 phút trước (qua cửa sổ trùng, còn ân hạn nửa đêm) rồi quét lại phải check-out.
        hour_ago = (time.localtime(time.time() - 600))
        occurred = time.strftime("%Y-%m-%d %H:%M:%S", hour_ago)
        services.check_in(
            self.conn, {"member_id": member["id"], "source": "manual", "occurred_at": occurred}
        )
        res = self._scan(member)
        self.assertTrue(res["accepted"])
        self.assertEqual(res["action"], "checkout")

    # --- BMI / chỉ số cơ thể ---
    def test_measurement_rejects_impossible_values(self):
        member = self._member()
        for bad in (
            {"weight_kg": 9999},
            {"weight_kg": 0},
            {"weight_kg": -5},
            {"weight_kg": "nan"},
            {"height_cm": 400},
            {"height_cm": 0},
            {"body_fat_percent": 101},
            {"body_fat_percent": -1},
        ):
            with self.assertRaises(services.GymError, msg=str(bad)):
                services.add_measurement(self.conn, member["id"], bad)

    def test_measurement_bmi_correct(self):
        member = self._member()
        services.add_measurement(
            self.conn, member["id"], {"weight_kg": 70, "height_cm": 175}
        )
        rows = services.list_measurements(self.conn, member["id"])
        self.assertEqual(rows[0]["bmi"], 22.9)

    # --- POS ---
    def test_walk_in_sale_counts_in_report(self):
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 10}
        )
        sale = services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 2, "method": "cash"}, 1
        )
        self.assertIsNone(sale["member_id"])
        report = services.report_summary(self.conn)
        self.assertEqual(report["pos_revenue_vnd"], 20000)
        self.assertEqual(report["revenue_vnd"], 20000)

    def test_delete_product_keeps_old_sales(self):
        product = services.create_product(
            self.conn, {"name": "Khăn", "price_vnd": 50000, "stock": 5}
        )
        services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1, "method": "cash"}, 1
        )
        services.delete_product(self.conn, product["id"])
        sales = services.list_sales(self.conn)
        self.assertEqual(len(sales), 1)
        self.assertEqual(sales[0]["total_vnd"], 50000)

    def test_price_change_does_not_change_old_sale(self):
        product = services.create_product(
            self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5}
        )
        services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 1, "method": "cash"}, 1
        )
        services.update_product(self.conn, product["id"], {"price_vnd": 20000})
        sales = services.list_sales(self.conn)
        self.assertEqual(sales[0]["total_vnd"], 10000)


class LiveServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from http.server import ThreadingHTTPServer

        from app.server import QLGymHandler

        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "live.db"
        os.environ["QLGYM_DB"] = str(cls.db_path)
        init_db(cls.db_path).close()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), QLGymHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.admin_token = cls._api("POST", "/api/login", {"username": "admin", "password": "admin123"})["token"]
        staff = cls._api(
            "POST", "/api/users",
            {"username": "nv7", "password": "test1234", "role": "staff"},
            token=cls.admin_token,
        )
        trainer = cls._api(
            "POST", "/api/users",
            {"username": "pt7", "password": "test1234", "role": "trainer"},
            token=cls.admin_token,
        )
        cls.staff_token = cls._api("POST", "/api/login", {"username": "nv7", "password": "test1234"})["token"]
        cls.trainer_token = cls._api("POST", "/api/login", {"username": "pt7", "password": "test1234"})["token"]
        cls.staff_id = staff["id"]
        cls.trainer_id = trainer["id"]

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

    def test_staff_cannot_update_vietqr_settings(self):
        res = self._api(
            "PUT", "/api/settings/vietqr",
            {"bank": "VCB", "account": "999888777", "account_name": "Kẻ lạ"},
            token=self.staff_token,
        )
        self.assertEqual(res.get("_status"), 401, "Nhân viên không được đổi tài khoản nhận tiền VietQR")

    def test_staff_cannot_update_dahahi_settings(self):
        res = self._api(
            "PUT", "/api/settings/dahahi",
            {"domain": "evil.example.com", "api_url": "", "app_key": "x", "secret_key": "", "device_code": "", "poll_minutes": 10},
            token=self.staff_token,
        )
        self.assertEqual(res.get("_status"), 401, "Nhân viên không được đổi kết nối máy quét mặt")

    def test_trainer_cannot_fetch_vietqr(self):
        member = self._api("POST", "/api/members", {"full_name": "QR Test", "phone": "0901000777"}, token=self.admin_token)
        plan = self._api("POST", "/api/plans", {"name": "1 tháng", "price_vnd": 300000, "duration_months": 1}, token=self.admin_token)
        sub = self._api("POST", "/api/subscriptions", {"member_id": member["id"], "plan_id": plan["id"]}, token=self.admin_token)
        invoice = self._api("GET", "/api/invoices", token=self.admin_token)[0]
        for path in (f"/api/vietqr?invoice_id={invoice['id']}", f"/api/vietqr/status?invoice_id={invoice['id']}"):
            res = self._api("GET", path, token=self.trainer_token)
            self.assertEqual(res.get("_status"), 401, f"PT không được xem tiền qua {path}")

    def test_admin_can_update_vietqr_settings(self):
        res = self._api(
            "PUT", "/api/settings/vietqr",
            {"bank": "MB", "account": "0123456789", "account_name": "CLUB GYM BAC CUONG"},
            token=self.admin_token,
        )
        self.assertNotEqual(res.get("_status"), 401)
        self.assertEqual(res.get("bank"), "MB")

    def test_staff_can_read_vietqr_settings(self):
        res = self._api("GET", "/api/settings/vietqr", token=self.staff_token)
        self.assertNotEqual(res.get("_status"), 401, "Nhân viên vẫn xem được cài đặt VietQR để hiện mã QR cho khách")


if __name__ == "__main__":
    unittest.main()
