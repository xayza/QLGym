"""Vòng rà soát 10 — QLGym.

Các lỗi vòng 10 (viết test fail trước rồi mới sửa):
- F1: hàng đợi thông báo quét mặt không giới hạn — 20 người quét trong 5 giây
  thì 20 thông báo × 5 giây = hơn 100 giây hiện liên tiếp (xem harness JS
  test_audit10_toast_queue_cap.js + kiểm chứng live bằng Playwright).
- F2: thao tác trên gói (gia hạn/đổi/bảo lưu/mở/hủy/chuyển nhượng) và
  create_subscription không có khóa ghi lẫn không kiểm tra version — server
  chạy đa luồng nên hai thao tác cùng lúc xen kẽ nhau: gia hạn 2 lần tạo 2
  gói xếp hàng + 2 hóa đơn; bảo lưu xen kẽ hủy thì gói đã hủy vẫn bị cộng
  ngày bảo lưu; đăng ký gói cùng lúc cho 1 hội viên thì trùng ngày bắt đầu.
- F3: nút "In biên nhận" vẫn hiện với hóa đơn đã hủy — in ra biên nhận cho
  hóa đơn đã hủy là gây hiểu lầm (xem harness JS
  test_audit10_no_print_cancelled_receipt.js).
- Kiểm tra lại vòng 9: migration cột version trên DB cũ; API không gửi
  expected_version thì cho qua (đúng thiết kế — chỉ form mới khóa); nhật ký
  đăng nhập thất bại chỉ admin xem được; xuất CSV đủ 4 loại; nhật ký/lượt
  quét không làm chậm app khi đầy (5000 dòng).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from datetime import date
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


def _run_threads(fn, count=8):
    """Mỗi thread tự mở connection rồi cùng xuất phát qua barrier."""
    barrier = threading.Barrier(count)
    errors: list[str] = []

    def worker(*args):
        barrier.wait(timeout=10)
        try:
            fn(*args)
        except Exception as exc:  # noqa: BLE001 - ghi lại lỗi race
            errors.append(str(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


class Audit10Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_active_plan(self, phone: str, months: int = 12) -> dict:
        member = services.create_member(self.conn, {"full_name": "Race Gói", "phone": phone})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": months})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
        )
        return member

    def _active_subscription(self, member_id: int) -> dict:
        subs = services.list_subscriptions(self.conn, member_id)
        active = [s for s in subs if s["status"] == "active"]
        assert active, "phải có gói đang hoạt động"
        return active[0]


class SubscriptionRaceTest(Audit10Base):
    def test_concurrent_renew_creates_single_renewal(self) -> None:
        member = self._member_with_active_plan("0901001001")
        sub = self._active_subscription(member["id"])

        def renew(_i):
            conn = init_db(self.db_path)
            try:
                services.renew_subscription(conn, sub["id"], {}, user_id=1)
            finally:
                conn.close()

        _run_threads(renew, count=8)
        renewals = [
            s
            for s in services.list_subscriptions(self.conn, member["id"])
            if s.get("renewed_from_id") == sub["id"] and s["status"] == "active"
        ]
        self.assertEqual(len(renewals), 1, "Gia hạn 8 lần cùng lúc chỉ được tạo 1 gói gia hạn, không phải 8")

    def test_concurrent_freeze_cancel_leaves_consistent_state(self) -> None:
        member = self._member_with_active_plan("0901001002")
        sub = self._active_subscription(member["id"])

        def freeze_or_cancel(i):
            conn = init_db(self.db_path)
            try:
                if i % 2 == 0:
                    services.freeze_subscription(conn, sub["id"], {"days": 7}, user_id=1)
                else:
                    services.cancel_subscription(conn, sub["id"], {"reason": "race"}, user_id=1)
            except services.GymError:
                pass
            finally:
                conn.close()

        _run_threads(freeze_or_cancel, count=8)
        final = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(final["status"], "cancelled", "Đã có lệnh hủy thì gói phải hủy")
        # Vòng 14: hủy giữ lại cửa sổ đã bảo lưu (frozen_until về hôm qua)
        # để streak không đứt oan — nhưng gói đã hủy không được ĐANG bảo lưu.
        self.assertTrue(
            final.get("frozen_until") is None or final["frozen_until"] < date.today().isoformat(),
            "Gói đã hủy không được mang ngày bảo lưu còn hiệu lực (bảo lưu xen kẽ hủy đã cộng ngày vào gói hủy)",
        )

    def test_concurrent_create_subscription_no_overlap(self) -> None:
        member = services.create_member(self.conn, {"full_name": "Race Mua", "phone": "0901001003"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})

        def create(_i):
            conn = init_db(self.db_path)
            try:
                services.create_subscription(
                    conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}
                )
            finally:
                conn.close()

        _run_threads(create, count=8)
        subs = [s for s in services.list_subscriptions(self.conn, member["id"]) if s["status"] == "active"]
        self.assertEqual(len(subs), 8)
        ranges = sorted((s["start_date"], s["end_date"]) for s in subs)
        for prev, cur in zip(ranges, ranges[1:]):
            self.assertGreater(
                cur[0], prev[1], f"Hai gói xếp hàng không được trùng ngày: {prev} và {cur}"
            )


class VersionMigrationTest(Audit10Base):
    def test_version_migration_on_old_db(self) -> None:
        # Giả lập DB cũ chưa có cột version (trước vòng 9): xóa cột rồi chạy
        # migrate lại bằng init_db.
        for table in ("members", "plans", "promotions"):
            self.conn.execute(f"ALTER TABLE {table} DROP COLUMN version")
        self.conn.commit()
        self.conn.close()
        conn2 = init_db(self.db_path)
        try:
            cols = [r[1] for r in conn2.execute("PRAGMA table_info(members)").fetchall()]
            self.assertIn("version", cols, "Migrate phải thêm lại cột version cho DB cũ")
            member = services.create_member(conn2, {"full_name": "DB Cũ", "phone": "0901001004"})
            services.update_member(conn2, member["id"], {"full_name": "DB Cũ Đã Sửa"}, user_id=1)
            self.assertEqual(services.get_member(conn2, member["id"])["version"], 1)
        finally:
            conn2.close()
        self.conn = init_db(self.db_path)

    def test_update_without_expected_version_allowed(self) -> None:
        # Đúng thiết kế vòng 9: chỉ form gửi expected_version mới khóa lạc
        # quan; gọi API trực tiếp không gửi thì vẫn cho qua.
        member = services.create_member(self.conn, {"full_name": "Không Version", "phone": "0901001005"})
        updated = services.update_member(self.conn, member["id"], {"full_name": "Vẫn Sửa Được"}, user_id=1)
        self.assertEqual(updated["full_name"], "Vẫn Sửa Được")


class AuditGrowthTest(Audit10Base):
    def test_audit_log_and_face_events_stay_fast_at_5000_rows(self) -> None:
        member = self._member_with_active_plan("0901001006")
        for i in range(5000):
            self.conn.execute(
                "INSERT INTO audit_logs(user_id, action, detail, created_at) VALUES (1, 'check_in', ?, CURRENT_TIMESTAMP)",
                (f"lượt {i}",),
            )
            self.conn.execute(
                "INSERT INTO face_events(external_member_id, member_id, result, occurred_at) VALUES (?, ?, 'checkin', CURRENT_TIMESTAMP)",
                (f"FACE-{i}", member["id"]),
            )
        self.conn.commit()
        for fn, limit in (
            (lambda: services.list_audit_logs(self.conn), 100),
            (lambda: services.list_face_events(self.conn), 50),
        ):
            start = time.monotonic()
            rows = fn()
            elapsed = time.monotonic() - start
            self.assertLessEqual(len(rows), limit, "Danh sách phải giới hạn số dòng hiện")
            self.assertLess(elapsed, 2.0, f"Danh sách 5000 dòng phải trả dưới 2 giây, thực tế {elapsed:.2f}s")


class ExportAndAuditHttpTest(unittest.TestCase):
    PORT = 8768

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "http.db"
        env = dict(os.environ)
        env["QLGYM_DB"] = str(cls.db_path)
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 10")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def _request(self, method: str, path: str, token: str | None = None, body: dict | None = None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def _login(self, username: str, password: str) -> str:
        status, _headers, data = self._request(
            "POST", "/api/login", body={"username": username, "password": password}
        )
        self.assertEqual(status, 200, f"Đăng nhập {username} phải thành công")
        return json.loads(data)["token"]

    def test_csv_export_kinds(self) -> None:
        token = self._login("admin", "admin123")
        for kind in ("members", "payments", "checkins", "subscriptions"):
            status, headers, data = self._request("GET", f"/api/reports/export?kind={kind}", token=token)
            self.assertEqual(status, 200, f"Xuất CSV {kind} phải 200")
            self.assertTrue(data.startswith(b"\xef\xbb\xbf"), f"CSV {kind} phải có BOM để Excel đọc đúng tiếng Việt")
            disp = headers.get("Content-Disposition", "")
            self.assertIn(kind, disp, f"Tên file CSV {kind} phải ghi rõ loại")
            self.assertRegex(disp, r"20\d{6}", "Tên file CSV phải có ngày")
        status, _headers, _data = self._request("GET", "/api/reports/export?kind=bogus", token=token)
        self.assertEqual(status, 400, "Loại xuất không có trong danh sách phải trả 400")

    def test_login_failed_visible_to_admin_only(self) -> None:
        admin = self._login("admin", "admin123")
        # Tạo nhân viên rồi đăng nhập sai để có nhật ký login_failed.
        status, _h, _d = self._request(
            "POST",
            "/api/users",
            token=admin,
            body={"username": "nv_audit10", "password": "matkhau123", "full_name": "NV 10", "role": "staff"},
        )
        self.assertEqual(status, 200, "Admin tạo tài khoản nhân viên phải được")
        staff = self._login("nv_audit10", "matkhau123")
        status, _h, _d = self._request(
            "POST", "/api/login", body={"username": "nv_audit10", "password": "sai_mat_khau"}
        )
        self.assertEqual(status, 400, "Đăng nhập sai phải báo lỗi (GymError -> 400 theo quy ước app)")
        status, _h, data = self._request("GET", "/api/audit-logs", token=admin)
        self.assertEqual(status, 200, "Admin phải xem được nhật ký")
        rows = json.loads(data)
        failed = [r for r in rows if r.get("action") == "login_failed"]
        self.assertTrue(
            any("nv_audit10" in (r.get("detail") or "") for r in failed),
            "Nhật ký phải có mục đăng nhập sai của nv_audit10 để admin xem",
        )
        status, _h, _d = self._request("GET", "/api/audit-logs", token=staff)
        self.assertEqual(status, 401, "Nhân viên không được xem nhật ký đăng nhập của người khác")


if __name__ == "__main__":
    unittest.main()
