"""Vòng rà soát 63 — đồng thời/race sâu lần hai.

BR1 sản phẩm không có version: form sửa mở từ trước ghi đè tồn kho sau
khi quầy khác đã bán (hàng đã bán sống lại); BR2 tài khoản không có
version: form cũ mở lại/hạ quyền ghi đè thay đổi của admin khác; BR3
cài đặt VietQR/DAHAHI không có version: form cũ ghi đè số tài khoản
nhận tiền/kết nối máy quét vừa đổi; BR4 danh sách đọc nhiều query
(hội viên/khuyến mại/lịch sử ra vào/cài đặt) không cùng snapshot nên
nửa trong nửa ngoài khi quầy khác ghi giữa lúc đọc; BR5 dọn ảnh mồ côi
của optimize chạy xen lượt quét của bản app khác (file ảnh vừa ghi,
tham chiếu chưa commit) xóa mất ảnh; BR6 hai tiến trình cùng mở/nâng
cấp DB cũ vỡ duplicate column và tạo trùng admin; BR7 đóng cửa chỉ
chặn bản app bấm nút, bản app khác cùng DB vẫn nhận ghi/quét sau khi
đã check-out hết và sao lưu; BR8 cấp tập thử không tăng version hội
viên nên form sửa cũ vẫn ghi đè được.
"""

from __future__ import annotations

import multiprocessing as mp
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db as db_module
from app import services
from app.db import connect, init_db, optimize_database


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit63.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_invoice(self, price=300000):
        self.seq += 1
        plan = services.create_plan(
            self.conn, {"price_vnd": price, "duration_months": 100 + self.seq})
        member = services.create_member(
            self.conn, {"full_name": f"Race {self.seq}",
                        "phone": f"09000063{self.seq:02d}"})
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        return member, plan, invoice


class ProductVersionTest(_Base):
    def test_stale_product_form_cannot_resurrect_sold_stock(self):
        product = services.create_product(
            self.conn, {"name": "Nước suối", "price_vnd": 10000, "stock": 10})
        version = product.get("version")
        self.assertIsNotNone(version, "sản phẩm phải có version cho khóa lạc quan")
        services.create_sale(
            self.conn, {"product_id": product["id"], "quantity": 3})
        self.assertEqual(services.get_product(self.conn, product["id"])["stock"], 7)
        # Form sửa mở từ trước khi bán, tồn cũ 10: lưu phải bị chặn.
        with self.assertRaises(services.GymError):
            services.update_product(self.conn, product["id"], {
                "name": "Nước suối", "price_vnd": 12000, "stock": 10,
                "is_active": True, "expected_version": version})
        fresh = services.get_product(self.conn, product["id"])
        self.assertEqual(fresh["stock"], 7)
        self.assertEqual(fresh["price_vnd"], 10000)
        # Version mới nhất thì sửa được, và version tăng tiếp.
        updated = services.update_product(self.conn, product["id"], {
            "name": "Nước suối", "price_vnd": 12000, "stock": 7,
            "is_active": True, "expected_version": fresh["version"]})
        self.assertGreater(updated["version"], fresh["version"])


class UserVersionTest(_Base):
    def test_stale_user_form_cannot_overwrite_role_change(self):
        user = services.create_user(self.conn, {
            "username": "letan63", "password": "secret63",
            "full_name": "Lễ Tân", "role": "staff"})
        listed = [u for u in services.list_users(self.conn)
                  if u["id"] == user["id"]][0]
        self.assertIn("version", listed)
        version = listed["version"]
        # Admin A hạ xuống PT trước.
        services.update_user(self.conn, user["id"], {
            "full_name": "Lễ Tân", "role": "trainer", "is_active": True,
            "expected_version": version})
        # Admin B lưu form cũ (vẫn staff, đang dùng) phải bị chặn.
        with self.assertRaises(services.GymError):
            services.update_user(self.conn, user["id"], {
                "full_name": "Lễ Tân Cũ", "role": "staff", "is_active": True,
                "expected_version": version})
        fresh = [u for u in services.list_users(self.conn)
                 if u["id"] == user["id"]][0]
        self.assertEqual(fresh["role"], "trainer")
        self.assertEqual(fresh["full_name"], "Lễ Tân")


class SettingsVersionTest(_Base):
    def test_stale_vietqr_form_cannot_overwrite_account(self):
        settings = services.get_vietqr_settings(self.conn)
        self.assertIn("version", settings)
        version = settings["version"]
        saved = services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "111222333", "account_name": "GYM",
            "expected_version": version})
        self.assertGreater(saved["version"], version)
        with self.assertRaises(services.GymError):
            services.update_vietqr_settings(self.conn, {
                "bank": "VCB", "account": "999888777", "account_name": "CU",
                "expected_version": version})
        self.assertEqual(
            services.get_vietqr_settings(self.conn)["account"], "111222333")

    def test_stale_dahahi_form_cannot_overwrite_domain(self):
        settings = services.get_dahahi_settings(self.conn)
        self.assertIn("version", settings)
        version = settings["version"]
        saved = services.update_dahahi_settings(self.conn, {
            "domain": "gym.dahahi.local", "expected_version": version})
        self.assertGreater(saved["version"], version)
        with self.assertRaises(services.GymError):
            services.update_dahahi_settings(self.conn, {
                "domain": "cu.dahahi.local", "expected_version": version})
        self.assertEqual(
            services.get_dahahi_settings(self.conn)["domain"],
            "gym.dahahi.local")


class ReadSnapshotTest(_Base):
    def test_list_members_reads_one_snapshot(self):
        member, _plan, invoice = self.member_with_invoice()
        original = services._batch_enrich_members
        other = connect(self.db_path)

        def enrich_after_payment(conn, rows):
            # Quầy khác thu đủ tiền commit giữa lúc danh sách đang đọc.
            services.record_payment(other, {
                "invoice_id": invoice["id"], "amount_vnd": 300000})
            return original(conn, rows)

        try:
            with mock.patch.object(
                    services, "_batch_enrich_members", enrich_after_payment):
                members = services.list_members(self.conn)
        finally:
            other.close()
        row = [m for m in members if m["id"] == member["id"]][0]
        self.assertEqual(row["debt_vnd"], 300000,
                         "danh sách phải đọc một snapshot, không nửa vời")

    def test_list_promotions_reads_one_snapshot(self):
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 63})
        promo = services.create_promotion(self.conn, {
            "name": "Giảm 10%", "start_date": "2020-01-01",
            "end_date": "2999-12-31", "benefit_type": "discount_percent",
            "discount_value": 10, "usage_limit": 1})
        member = services.create_member(
            self.conn, {"full_name": "Snapshot", "phone": "0900006399"})
        original = services.enrich_promotion
        other = connect(self.db_path)
        done = []

        def enrich_after_use(promotion, conn=None):
            if not done:
                done.append(True)
                services.create_subscription(other, {
                    "member_id": member["id"], "plan_id": plan["id"],
                    "promotion_id": promo["id"]})
            return original(promotion, conn)

        try:
            with mock.patch.object(
                    services, "enrich_promotion", enrich_after_use):
                promos = services.list_promotions(self.conn)
        finally:
            other.close()
        row = [p for p in promos if p["id"] == promo["id"]][0]
        self.assertEqual(row["used_count"], 0)

    def test_list_checkins_reads_one_snapshot(self):
        member, _plan, _invoice = self.member_with_invoice()
        visit = services.check_in(self.conn, {"member_id": member["id"]})
        original = services._matches_search
        other = connect(self.db_path)
        done = []

        def match_after_checkout(query, haystack):
            if not done:
                done.append(True)
                services.check_out(other, visit["id"])
            return original(query, haystack)

        try:
            with mock.patch.object(
                    services, "_matches_search", match_after_checkout):
                rows = services.list_checkins(self.conn, query="Race")
        finally:
            other.close()
        row = [r for r in rows if r["id"] == visit["id"]][0]
        self.assertIsNone(row["checkout_at"])

    def test_vietqr_settings_read_one_snapshot(self):
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "111222333", "account_name": "GYM"})
        original = services.get_setting
        other = connect(self.db_path)
        done = []

        def setting_after_change(conn, key, default=""):
            value = original(conn, key, default)
            if not done:
                done.append(True)
                services.update_vietqr_settings(other, {
                    "bank": "VCB", "account": "999888777",
                    "account_name": "MOI"})
            return value

        try:
            with mock.patch.object(
                    services, "get_setting", setting_after_change):
                settings = services.get_vietqr_settings(self.conn)
        finally:
            other.close()
        self.assertEqual(settings["bank"], "MB")
        self.assertEqual(settings["account"], "111222333")


class OptimizeOrphanRaceTest(_Base):
    def test_optimize_does_not_delete_image_of_inflight_scan(self):
        faces = Path(self.tmp.name) / "faces"
        faces.mkdir(exist_ok=True)
        image = faces / "inflight63.jpg"
        other = connect(self.db_path)
        original = db_module.db_dir_for_conn
        calls = []

        def dir_with_inflight_scan(conn):
            calls.append(1)
            if len(calls) == 2:
                # Bản app khác đang quét: giữ khóa ghi, đã ghi file ảnh,
                # tham chiếu trong DB chưa commit.
                other.execute("BEGIN IMMEDIATE")
                image.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")
            return original(conn)

        self.conn.execute("PRAGMA busy_timeout = 300")
        try:
            with mock.patch.object(
                    db_module, "db_dir_for_conn", dir_with_inflight_scan):
                try:
                    optimize_database(self.conn)
                except sqlite3.OperationalError:
                    pass  # báo bận là đúng; xóa ảnh mới là lỗi
        finally:
            other.rollback()
            other.close()
        self.assertTrue(image.is_file(),
                        "ảnh của lượt quét đang chạy bị dọn mồ côi xóa mất")


def _mp_init_old_db(path, barrier, queue):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from app.db import init_db as _init

    try:
        barrier.wait(timeout=10)
        conn = _init(path)
        admins = conn.execute(
            "SELECT COUNT(*) FROM users WHERE username = 'admin'"
        ).fetchone()[0]
        conn.close()
        queue.put(("ok", admins))
    except Exception as exc:  # noqa: BLE001
        queue.put(("err", f"{type(exc).__name__}: {exc}"))


class CrossProcessInitTest(unittest.TestCase):
    def test_two_processes_open_old_db_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "old.db")
            raw = sqlite3.connect(path)
            for table in (
                    "users", "members", "plans", "promotions",
                    "subscriptions", "invoices", "payments", "checkins",
                    "products", "sales", "expenses", "trainers",
                    "pt_sessions", "class_sessions", "class_bookings",
                    "face_events", "app_settings", "audit_logs", "refunds",
                    "member_measurements", "face_devices",
                    "member_face_enrollments", "subscription_freezes"):
                raw.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            raw.commit()
            raw.close()
            barrier = mp.Barrier(4)
            queue = mp.Queue()
            procs = [mp.Process(target=_mp_init_old_db,
                                args=(path, barrier, queue))
                     for _ in range(4)]
            for proc in procs:
                proc.start()
            results = [queue.get(timeout=60) for _ in procs]
            for proc in procs:
                proc.join(timeout=60)
            self.assertEqual([r[0] for r in results], ["ok"] * 4, results)
            self.assertEqual([r[1] for r in results], [1] * 4, results)


class CrossProcessClosingTest(_Base):
    def test_other_instance_cannot_write_after_close(self):
        member, _plan, invoice = self.member_with_invoice()
        services.check_in(self.conn, {"member_id": member["id"]})
        result = services.close_all_open_checkins(self.conn)
        self.assertEqual(result["closed"], 1)
        other = connect(self.db_path)
        try:
            with self.assertRaises(services.GymError):
                services.check_in(other, {"member_id": member["id"]})
            with self.assertRaises(services.GymError):
                services.record_payment(other, {
                    "invoice_id": invoice["id"], "amount_vnd": 1000})
            open_rows = other.execute(
                "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
            ).fetchone()[0]
            self.assertEqual(open_rows, 0)
            # Mở lại app (run() gọi clear) thì ghi được như cũ.
            services.clear_shop_closed(other)
            visit = services.check_in(other, {"member_id": member["id"]})
            self.assertIsNone(visit["checkout_at"])
        finally:
            other.close()


class TrialVersionTest(_Base):
    def test_start_trial_bumps_member_version(self):
        member = services.create_member(
            self.conn, {"full_name": "Thử", "phone": "0900006377"})
        version = services.get_member(self.conn, member["id"])["version"]
        services.start_trial(self.conn, member["id"], 1)
        with self.assertRaises(services.GymError):
            services.update_member(self.conn, member["id"], {
                "full_name": "Thử Cũ", "phone": "0900006377",
                "expected_version": version})


if __name__ == "__main__":
    unittest.main()
