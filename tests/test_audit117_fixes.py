"""Vòng rà soát 117 — phân quyền/tài khoản sâu lần sáu.

DS1 session_version âm/rác chèn lúc app đang chạy: token cũ đã bị đá
    vì đổi mật khẩu sống lại khi session_version thành -5 (đọc về 0),
    đăng nhập mới cũng cấp token version 0; admin sửa họ tên khi
    session_version rác ghi lại 1 làm token version 1 cũ sống lại.
DS2 Tên tài khoản/PT/lớp nhập toàn giác lưu nguyên văn, nhật ký trả
    detail toàn giác nguyên văn, ngày tạo tài khoản biến thể trả raw,
    vai trò biến thể truyền thẳng vào hàm lọc PT/chuông/cài đặt không
    được nhận diện nên không lọc tài chính.
DS3 Hồ sơ PT hoa hồng >100% chèn lúc chạy tính hoa hồng vượt giá
    buổi; PT đã tắt/xóa vẫn xếp lịch; buổi PT giờ dd-mm-yyyy tương
    lai không chặn xóa PT, không vào đếm hôm nay, danh sách trả raw.
DS4 Lớp/đặt chỗ biến thể runtime: lớp tương lai dd-mm-yyyy biến mất
    khỏi danh sách/dashboard, đặt chỗ status/mã biến thể mất khỏi hồ
    sơ lớp, đếm booked sai, đặt vượt sức chứa, hủy không thăng hạng.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server, services
from app.db import init_db

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def legacy_day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).strftime("%d-%m-%Y")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit117.db")
        self.seq = 0
        self._tokens = dict(server.TOKENS)

    def tearDown(self) -> None:
        server.TOKENS.clear()
        server.TOKENS.update(self._tokens)
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member117 {self.seq}",
            "phone": f"09000117{self.seq:02d}",
        })
        plans = services.list_plans(self.conn)
        plan = plans[0] if plans else services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 1})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None})
        return member

    def variant(self, sql, params=()):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, params)
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")


class SessionVersionTest(_Base):
    def test_negative_session_version_does_not_revive_old_token(self):
        user = services.create_user(self.conn, {
            "username": "staff117", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        services.update_user(
            self.conn, user["id"], {"password": "secret2"}, user_id=1)
        server.TOKENS["old0"] = {
            "user_id": user["id"], "session_version": 0,
            "created_at": time.time()}
        self.assertIsNone(server.get_token_user("old0", conn=self.conn))

        self.variant(
            "UPDATE users SET session_version = -5 WHERE id = ?",
            (user["id"],))
        server.TOKENS["old0"] = {
            "user_id": user["id"], "session_version": 0,
            "created_at": time.time()}
        self.assertIsNone(server.get_token_user("old0", conn=self.conn))
        with self.assertRaises(services.GymError):
            services.authenticate(self.conn, "staff117", "secret2")

    def test_garbage_session_version_repair_does_not_revive_token(self):
        user = services.create_user(self.conn, {
            "username": "staff117b", "password": "secret1",
            "role": "staff", "full_name": "Staff"})
        services.update_user(
            self.conn, user["id"], {"password": "secret2"}, user_id=1)
        self.variant(
            "UPDATE users SET session_version = 'abc' WHERE id = ?",
            (user["id"],))
        services.update_user(
            self.conn, user["id"], {"full_name": "Staff Mới"}, user_id=1)
        stored = self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?",
            (user["id"],)).fetchone()[0]
        self.assertNotIn(stored, (0, 1))
        server.TOKENS["old1"] = {
            "user_id": user["id"], "session_version": 1,
            "created_at": time.time()}
        self.assertIsNone(server.get_token_user("old1", conn=self.conn))
        auth = services.authenticate(self.conn, "staff117b", "secret2")
        self.assertEqual(auth["_session_version"], stored)


class CanonicalTextRoleTest(_Base):
    def test_fullwidth_names_and_audit_detail_are_canonical(self):
        user = services.create_user(self.conn, {
            "username": "staff117c", "password": "secret1",
            "role": "staff", "full_name": "Ａｎ Ｎｇｕｙｅｎ"})
        stored = self.conn.execute(
            "SELECT full_name FROM users WHERE id = ?",
            (user["id"],)).fetchone()[0]
        self.assertEqual(stored, "An Nguyen")

        trainer = services.create_trainer(self.conn, {
            "full_name": "ＰＴ Ｄ", "phone": "０９０１２３",
            "specialty": "Ｙｏｇａ"})
        row = self.conn.execute(
            "SELECT full_name, phone, specialty FROM trainers WHERE id = ?",
            (trainer["id"],)).fetchone()
        self.assertEqual(tuple(row), ("PT D", "090123", "Yoga"))

        self.variant(
            "INSERT INTO audit_logs(user_id, action, detail)"
            " VALUES (1, 'ｌｏｇｉｎ＿ｓｕｃｃｅｓｓ', 'Ｔｅｓｔ １２３')")
        latest = services.list_audit_logs(self.conn, 1)[0]
        self.assertEqual(latest["action"], "login_success")
        self.assertEqual(latest["detail"], "Test 123")

        self.variant(
            "UPDATE users SET created_at = ?, updated_at = ? WHERE id = ?",
            (legacy_day(0) + " 09:00:00",
             TODAY.strftime("%Y-%m-%d").translate(
                 str.maketrans("0123456789", "０１２３４５６７８９")),
             user["id"]))
        listed = {item["id"]: item
                  for item in services.list_users(self.conn)}[user["id"]]
        json.dumps(listed)
        self.assertRegex(
            listed["created_at"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        # Ngày thuần ở cột *_at là nửa đêm địa phương đổi về UTC,
        # khớp chuẩn hóa khi mở DB (vòng 124).
        self.assertEqual(
            listed["updated_at"],
            datetime(TODAY.year, TODAY.month, TODAY.day).astimezone(
                timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))

    def test_variant_role_still_filters_trainer_financials(self):
        member = self.member()
        invoice = services.list_invoices(self.conn)[0]
        self.assertGreater(invoice["debt_vnd"], 0)
        for role in (" Trainer ", "Ｔｒａｉｎｅｒ", "trainer\u200b"):
            with self.subTest(role=role):
                stripped = services.strip_member_list_financials(
                    services.list_members(self.conn), role)
                self.assertEqual(stripped[0]["debt_vnd"], 0)
                self.assertEqual(stripped[0]["address"], "")
                trainers = services.strip_trainer_financials(
                    [{"commission_percent": 10,
                      "commission_total_vnd": 5000}], role)
                self.assertEqual(trainers[0]["commission_percent"], 0)
                sessions = services.strip_pt_session_financials(
                    [{"price_vnd": 100000, "commission_vnd": 10000}], role)
                self.assertEqual(sessions[0]["price_vnd"], 0)
                dash = services.strip_dashboard_financials(
                    {"revenue_today_vnd": 1, "revenue_month_vnd": 2,
                     "revenue_year_vnd": 3, "low_stock_products": [{}],
                     "expiring_soon": [{"phone": "0901"}],
                     "trials": [], "birthdays": []}, role)
                self.assertEqual(dash["revenue_today_vnd"], 0)
                self.assertEqual(dash["expiring_soon"][0]["phone"], "")
                notes = services.get_notifications(self.conn, role)
                self.assertFalse(any(
                    "công nợ" in item["detail"].lower()
                    or "nợ" in item["title"].lower() for item in notes))
        services.update_vietqr_settings(self.conn, {
            "bank": "MB", "account": "123456789",
            "account_name": "CLUB GYM"})
        settings = services.get_vietqr_settings(
            self.conn, for_role=" Ｔｒａｉｎｅｒ ")
        self.assertEqual(settings["account"], "")
        self.assertEqual(settings["account_name"], "")
        self.assertTrue(settings["configured"])
        self.assertEqual(member["id"], stripped[0]["id"])


class TrainerSessionTest(_Base):
    def test_commission_over_100_is_clamped(self):
        member = self.member()
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT A", "commission_percent": 10})
        self.variant(
            "UPDATE trainers SET commission_percent = 150 WHERE id = ?",
            (trainer["id"],))
        self.assertEqual(
            services.list_trainers(self.conn)[0]["commission_percent"], 100)
        session = services.create_pt_session(self.conn, {
            "trainer_id": trainer["id"], "member_id": member["id"],
            "scheduled_at": day(1) + " 10:00:00", "price_vnd": 200000})
        done = services.update_pt_session_status(
            self.conn, session["id"], {"status": "completed"})
        self.assertEqual(done["commission_vnd"], 200000)
        self.assertEqual(
            services.list_trainers(self.conn)[0]["commission_total_vnd"],
            200000)

    def test_inactive_or_deleted_trainer_cannot_take_session(self):
        member = self.member()
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT B"})
        self.variant(
            "UPDATE trainers SET is_active = 'false' WHERE id = ?",
            (trainer["id"],))
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {
                "trainer_id": trainer["id"], "member_id": member["id"],
                "scheduled_at": day(1) + " 10:00:00",
                "price_vnd": 100000})
        with self.assertRaises(services.GymError):
            services.create_class_session(self.conn, {
                "title": "Yoga", "trainer_id": trainer["id"],
                "starts_at": day(1) + " 09:00:00", "capacity": 5})

    def test_variant_scheduled_at_blocks_delete_and_counts_today(self):
        member = self.member()
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT C"})
        session = services.create_pt_session(self.conn, {
            "trainer_id": trainer["id"], "member_id": member["id"],
            "scheduled_at": day(1) + " 12:00:00", "price_vnd": 100000})
        self.variant(
            "UPDATE pt_sessions SET scheduled_at = ? WHERE id = ?",
            (legacy_day(1) + " 12:00:00", session["id"]))
        listed = services.list_pt_sessions(self.conn)
        self.assertEqual(listed[0]["scheduled_at"], day(1) + " 12:00:00")
        with self.assertRaises(services.GymError):
            services.delete_trainer(self.conn, trainer["id"])

        self.variant(
            "INSERT INTO pt_sessions"
            "(trainer_id, member_id, scheduled_at, price_vnd, status)"
            " VALUES (?, ?, ?, 100000, ' Scheduled ')",
            (trainer["id"], member["id"], legacy_day(0) + " 23:00:00"))
        self.assertEqual(
            services.dashboard(self.conn)["pt_sessions_today"], 1)


class ClassVariantTest(_Base):
    def test_variant_class_and_booking_are_recognized(self):
        member = self.member()
        other = self.member()
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT D"})
        cls = services.create_class_session(self.conn, {
            "title": "Ｙｏｇａ", "trainer_id": trainer["id"],
            "starts_at": day(1) + " 09:00:00", "capacity": 1,
            "note": "Ｎｏｔｅ"})
        self.assertEqual(cls["title"], "Yoga")
        booking = services.book_class(self.conn, cls["id"], member["id"])
        self.variant(
            "UPDATE class_sessions SET starts_at = ?, trainer_id = ?"
            " WHERE id = ?",
            (legacy_day(1) + " 09:00:00",
             str(trainer["id"]).encode(), cls["id"]))
        self.variant(
            "UPDATE class_bookings SET status = ' Ｂｏｏｋｅｄ ',"
            " member_id = ?, session_id = ? WHERE id = ?",
            (str(member["id"]).encode(),
             str(cls["id"]).translate(
                 str.maketrans("0123456789", "０１２３４５６７８９")),
             booking["id"]))

        listed = services.list_class_sessions(self.conn)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["starts_at"], day(1) + " 09:00:00")
        self.assertEqual(listed[0]["trainer_name"], "PT D")
        self.assertEqual(listed[0]["booked_count"], 1)

        detail = services.get_class_session(self.conn, cls["id"])
        json.dumps(detail)
        self.assertEqual(detail["booked_count"], 1)
        self.assertEqual(len(detail["bookings"]), 1)
        self.assertEqual(detail["bookings"][0]["status"], "booked")
        self.assertEqual(detail["bookings"][0]["member_id"], member["id"])

        wait = services.book_class(self.conn, cls["id"], other["id"])
        self.assertEqual(wait["status"], "waitlist")
        cancelled = services.cancel_class_booking(
            self.conn, booking["id"])
        self.assertEqual(cancelled["promoted_member_id"], other["id"])

    def test_variant_class_today_on_dashboard(self):
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT E"})
        cls = services.create_class_session(self.conn, {
            "title": "Today", "trainer_id": trainer["id"],
            "starts_at": day(0) + " 23:00:00", "capacity": 5})
        self.variant(
            "UPDATE class_sessions SET starts_at = ?, trainer_id = ?"
            " WHERE id = ?",
            (legacy_day(0) + " 23:00:00",
             str(trainer["id"]).encode(), cls["id"]))
        classes = services.dashboard(self.conn)["classes_today"]
        self.assertEqual(len(classes), 1)
        self.assertEqual(classes[0]["starts_at"], day(0) + " 23:00:00")
        self.assertEqual(classes[0]["trainer_name"], "PT E")


if __name__ == "__main__":
    unittest.main()
