"""Vòng 32: đồng thời/race toàn hệ thống (8-16 luồng, mỗi luồng 1 connection).

Các đường ghi chưa có @_serialized nên kiểm tra-rồi-ghi xen kẽ nhau:
- sửa gói/khuyến mại cùng expected_version: cả 8 lượt cùng lọt khóa lạc quan;
  tạo gói trùng thời hạn/số buổi: nhiều gói trùng cùng sinh.
- xóa hội viên đua đăng ký gói/check-in: hội viên đã xóa vẫn có gói đang
  chạy/lượt mở; khôi phục đua thêm hội viên cùng SĐT vỡ IntegrityError thô;
  xóa gói đua đăng ký: gói đã xóa vẫn có hội viên đang tập.
- tập thử 8 lượt cùng lúc gia hạn nhiều lần; check-out 8 lượt cùng thành
  công + ghi nhật ký trùng.
- đặt lớp vượt sức chứa (8 người cùng booked vào lớp 1 chỗ), PT trùng lịch,
  hủy đặt chỗ trùng lượt.
- tạo tài khoản biến thể hoa/thường cùng lúc sinh 4 tài khoản trùng tên
  không phân biệt hoa thường; hai admin hạ quyền lẫn nhau còn 0 admin.
- đồng bộ DAHAHI cùng một bản ghi 4 luồng: lượt thua thành rejected +
  ghi trùng face_events thay vì skipped.
- đăng nhập sai song song mất đếm lần sai (16 lượt chỉ ghi 1) nên khóa
  tạm 5 lần không bao giờ kích hoạt.
- đóng cửa: check-in lọt vào cửa sổ 1 giây chờ tắt server, lượt mở còn
  nguyên sau khi đóng cửa.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from app import server as server_module
from app import services
from app.db import connect, init_db


class Audit32Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit32.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.seq += 1
        payload = {"full_name": f"Hội viên {self.seq}", "phone": f"0930000{self.seq:03d}"}
        payload.update(kw)
        return services.create_member(self.conn, payload)

    def plan(self, **kw):
        self.seq += 1
        payload = {"price_vnd": 300000, "duration_months": 100 + self.seq}
        payload.update(kw)
        return services.create_plan(self.conn, payload)

    def member_with_plan(self, **plan_kw):
        member = self.member()
        plan = self.plan(**plan_kw)
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        return member, plan

    def race(self, fns):
        """Mỗi luồng tự mở connection, cùng xuất phát qua barrier."""
        barrier = threading.Barrier(len(fns))
        out: list = [None] * len(fns)

        def worker(i, fn):
            conn = connect(self.db_path)
            try:
                barrier.wait(timeout=10)
                out[i] = ("ok", fn(conn))
            except Exception as exc:  # noqa: BLE001 - ghi lại lỗi race
                out[i] = ("err", f"{type(exc).__name__}: {exc}")
                try:
                    conn.rollback()
                except Exception:
                    pass
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(fns)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        return out

    @staticmethod
    def oks(out) -> int:
        return sum(1 for status, _ in out if status == "ok")

    @staticmethod
    def errs(out) -> list:
        return [value for status, value in out if status == "err"]


class VersionAndDuplicateRaceTest(Audit32Base):
    def test_update_plan_same_version_only_one_wins(self):
        plan = self.plan()
        out = self.race([
            lambda c, i=i: services.update_plan(
                c, plan["id"], {"price_vnd": 300000 + i, "expected_version": plan["version"]})
            for i in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)

    def test_update_promotion_same_version_only_one_wins(self):
        today = services.today()
        promo = services.create_promotion(self.conn, {
            "name": "Khuyến mại", "start_date": today.isoformat(),
            "end_date": today.isoformat(), "benefit_type": "discount_percent",
            "discount_value": 10, "applies_to": "all",
        })
        out = self.race([
            lambda c, i=i: services.update_promotion(
                c, promo["id"], {"discount_value": 10 + i, "expected_version": promo["version"]})
            for i in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)

    def test_create_plan_duplicate_only_one(self):
        out = self.race([
            lambda c: services.create_plan(c, {"price_vnd": 1000, "duration_months": 599})
            for _ in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)


class DeleteRaceTest(Audit32Base):
    def test_delete_member_vs_create_subscription(self):
        for _ in range(15):
            member = self.member()
            plan = self.plan()
            self.race([
                lambda c: services.delete_member(c, member["id"]),
                lambda c: services.create_subscription(c, {
                    "member_id": member["id"], "plan_id": plan["id"], "promotion_id": None}),
            ])
            deleted = self.conn.execute(
                "SELECT deleted_at FROM members WHERE id = ?", (member["id"],)).fetchone()[0]
            live = self.conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE member_id = ? AND status = 'active'",
                (member["id"],)).fetchone()[0]
            self.assertFalse(deleted and live, "hội viên đã xóa vẫn có gói đang chạy")

    def test_delete_member_vs_check_in(self):
        for _ in range(15):
            member = self.member()
            services.start_trial(self.conn, member["id"], days=1)
            self.race([
                lambda c: services.delete_member(c, member["id"]),
                lambda c: services.check_in(c, {"member_id": member["id"]}),
            ])
            deleted = self.conn.execute(
                "SELECT deleted_at FROM members WHERE id = ?", (member["id"],)).fetchone()[0]
            open_rows = self.conn.execute(
                "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL",
                (member["id"],)).fetchone()[0]
            self.assertFalse(deleted and open_rows, "hội viên đã xóa vẫn còn lượt mở")

    def test_restore_vs_create_same_phone_no_raw_integrity_error(self):
        for _ in range(15):
            member = self.member()
            services.delete_member(self.conn, member["id"])
            out = self.race([
                lambda c: services.restore_member(c, member["id"]),
                lambda c: services.create_member(
                    c, {"full_name": "Người mới", "phone": member["phone"]}),
            ])
            self.assertEqual(self.oks(out), 1, out)
            for err in self.errs(out):
                self.assertNotIn("IntegrityError", err)
            active = self.conn.execute(
                "SELECT COUNT(*) FROM members WHERE phone = ? AND deleted_at IS NULL",
                (member["phone"],)).fetchone()[0]
            self.assertEqual(active, 1)

    def test_delete_plan_vs_create_subscription(self):
        for _ in range(15):
            plan = self.plan()
            members = [self.member() for _ in range(4)]
            self.race(
                [lambda c: services.delete_plan(c, plan["id"])]
                + [lambda c, m=m: services.create_subscription(c, {
                    "member_id": m["id"], "plan_id": plan["id"], "promotion_id": None})
                   for m in members]
            )
            deleted = self.conn.execute(
                "SELECT deleted_at FROM plans WHERE id = ?", (plan["id"],)).fetchone()[0]
            live = self.conn.execute(
                "SELECT COUNT(*) FROM subscriptions WHERE plan_id = ? AND status = 'active'",
                (plan["id"],)).fetchone()[0]
            self.assertFalse(deleted and live, "gói đã xóa vẫn có hội viên đang tập")


class TrialCheckoutRaceTest(Audit32Base):
    def test_start_trial_only_once(self):
        member = self.member()
        out = self.race([
            lambda c, i=i: services.start_trial(c, member["id"], days=i + 1)
            for i in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)

    def test_check_out_only_once_and_single_audit(self):
        member, _plan = self.member_with_plan()
        checkin = services.check_in(self.conn, {"member_id": member["id"]}, user_id=1)
        out = self.race([
            lambda c: services.check_out(c, checkin["id"], user_id=1) for _ in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)
        audits = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'check_out' AND detail LIKE ?",
            (f"%#{member['id']}%",)).fetchone()[0]
        self.assertEqual(audits, 1)


class ClassAndPtRaceTest(Audit32Base):
    def test_book_class_respects_capacity(self):
        starts = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        session = services.create_class_session(
            self.conn, {"title": "Lớp", "starts_at": starts, "capacity": 1})
        plan = self.plan()
        members = []
        for _ in range(8):
            member = self.member()
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
            members.append(member)
        self.race([
            lambda c, m=m: services.book_class(c, session["id"], m["id"]) for m in members
        ])
        booked = self.conn.execute(
            "SELECT COUNT(*) FROM class_bookings WHERE session_id = ? AND status = 'booked'",
            (session["id"],)).fetchone()[0]
        self.assertEqual(booked, 1)

    def test_cancel_class_booking_only_once(self):
        starts = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        session = services.create_class_session(
            self.conn, {"title": "Lớp", "starts_at": starts, "capacity": 1})
        plan = self.plan()
        bookings = []
        for _ in range(3):
            member = self.member()
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
            bookings.append(services.book_class(self.conn, session["id"], member["id"]))
        out = self.race([
            lambda c: services.cancel_class_booking(c, bookings[0]["id"]) for _ in range(8)
        ])
        self.assertEqual(self.oks(out), 1, out)
        booked = self.conn.execute(
            "SELECT COUNT(*) FROM class_bookings WHERE session_id = ? AND status = 'booked'",
            (session["id"],)).fetchone()[0]
        self.assertEqual(booked, 1, "chỉ một người chờ được đôn lên")

    def test_create_pt_session_no_overlap(self):
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT", "commission_percent": 10})
        plan = self.plan()
        members = []
        for _ in range(8):
            member = self.member()
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
            members.append(member)
        when = (datetime.now() + timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        out = self.race([
            lambda c, m=m: services.create_pt_session(c, {
                "trainer_id": trainer["id"], "member_id": m["id"],
                "scheduled_at": when, "price_vnd": 100000})
            for m in members
        ])
        self.assertEqual(self.oks(out), 1, out)


class UserRaceTest(Audit32Base):
    def test_create_user_case_variants_only_one(self):
        names = ["RaceUser", "raceuser", "RACEUSER", "RaCeUsEr"] * 2
        out = self.race([
            lambda c, n=n: services.create_user(
                c, {"username": n, "password": "secret1", "role": "staff"})
            for n in names
        ])
        self.assertEqual(self.oks(out), 1, out)
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM users WHERE LOWER(username) = 'raceuser'").fetchone()[0]
        self.assertEqual(rows, 1)

    def test_two_admins_cannot_demote_each_other_to_zero(self):
        self.conn.execute("UPDATE users SET role = 'staff' WHERE username = 'admin'")
        self.conn.commit()
        for round_no in range(5):
            a = services.create_user(self.conn, {
                "username": f"admA{round_no}", "password": "secret1", "role": "admin"})
            b = services.create_user(self.conn, {
                "username": f"admB{round_no}", "password": "secret1", "role": "admin"})
            self.race([
                lambda c: services.update_user(c, b["id"], {"role": "staff"}, user_id=a["id"]),
                lambda c: services.update_user(c, a["id"], {"role": "staff"}, user_id=b["id"]),
            ])
            admins = self.conn.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin' AND is_active = 1"
            ).fetchone()[0]
            self.assertGreaterEqual(admins, 1, "không còn quản trị viên nào")
            self.conn.execute("UPDATE users SET role = 'staff' WHERE role = 'admin'")
            self.conn.commit()


class DahahiImportRaceTest(Audit32Base):
    def test_same_record_imported_concurrently_skipped_not_rejected(self):
        member, _plan = self.member_with_plan(session_limit=10)
        services.set_member_face_code(
            self.conn, member["id"], {"external_member_id": "FACE32"})
        record = {
            "external_member_id": "FACE32",
            "occurred_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "event_id": "EV32",
        }
        out = self.race([
            lambda c: services.import_dahahi_records(c, [dict(record)]) for _ in range(4)
        ])
        summaries = [value for status, value in out if status == "ok"]
        self.assertEqual(len(summaries), 4, out)
        self.assertEqual(sum(s["checkin"] for s in summaries), 1, summaries)
        self.assertEqual(sum(s["skipped"] for s in summaries), 3, summaries)
        self.assertEqual(sum(s["rejected"] for s in summaries), 0, summaries)
        events = self.conn.execute(
            "SELECT COUNT(*) FROM face_events WHERE external_member_id = 'FACE32'"
        ).fetchone()[0]
        self.assertEqual(events, 1)
        used = self.conn.execute(
            "SELECT sessions_used FROM subscriptions WHERE member_id = ?",
            (member["id"],)).fetchone()[0]
        self.assertEqual(used, 1)


class LoginRaceTest(Audit32Base):
    def tearDown(self) -> None:
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        super().tearDown()

    def test_parallel_wrong_passwords_still_lock(self):
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.race([
            lambda c: services.authenticate(c, "admin", "sai-mat-khau")
            for _ in range(16)
        ])
        self.assertGreaterEqual(len(services._login_failures.get("admin", [])), 5)
        with self.assertRaises(services.GymError) as ctx:
            services.authenticate(self.conn, "admin", "admin123")
        self.assertIn("quá nhiều lần", str(ctx.exception))


class ShutdownRaceTest(Audit32Base):
    def test_checkin_after_shutdown_started_is_rejected(self):
        member, _plan = self.member_with_plan()
        env = dict(os.environ)
        env["QLGYM_DB"] = str(self.db_path)
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_module.QLGymHandler)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        with mock.patch.dict(os.environ, {"QLGYM_DB": str(self.db_path)}):
            thread.start()
            try:
                def request(path, body, token=None):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}{path}",
                        data=json.dumps(body).encode(),
                        headers={"Content-Type": "application/json",
                                 **({"Authorization": f"Bearer {token}"} if token else {})},
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read() or b"{}")
                    except urllib.error.HTTPError as exc:
                        return exc.code, json.loads(exc.read() or b"{}")

                status, login = request(
                    "/api/login", {"username": "admin", "password": "admin123"})
                self.assertEqual(status, 200, login)
                token = login["token"]
                status, _ = request("/api/shutdown", {}, token)
                self.assertEqual(status, 200)
                # Cửa sổ 1 giây chờ tắt: lượt check-in lúc này không được
                # tạo lượt mở còn sót sau khi đóng cửa.
                status, _ = request(
                    "/api/checkins", {"member_id": member["id"]}, token)
                self.assertNotEqual(status, 200)
                open_rows = self.conn.execute(
                    "SELECT COUNT(*) FROM checkins WHERE member_id = ?"
                    " AND checkout_at IS NULL", (member["id"],)).fetchone()[0]
                self.assertEqual(open_rows, 0)
            finally:
                thread.join(timeout=5)
                httpd.server_close()
                if hasattr(server_module, "_CLOSING"):
                    server_module._CLOSING.clear()


if __name__ == "__main__":
    unittest.main()
