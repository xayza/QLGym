"""Vòng rà soát 109 — thời gian/ngày tháng sâu lần sáu.

Mốc giờ đời cũ AM/PM, dd-mm-yyyy, compact kèm dấu hai chấm, epoch
và ISO một chữ số chưa được chuẩn hóa như giờ máy quét nên báo cáo/
lọc ngày mất bản ghi; ngày đời cũ một chữ số/dạng chấm bị coi rác;
gộp cửa sổ bảo lưu chạm 9999-12-31 tràn ngày.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import _legacy_local_timestamp, init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit109.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member_sub(self):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Time109 {self.seq}",
            "phone": f"090000109{self.seq}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": 300000, "duration_months": 12 + self.seq})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })
        return member, plan, sub

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class LegacyTimestampVariantTest(_Base):
    def test_ampm_ddmmyyyy_compact_epoch_normalized_on_open(self):
        member, _plan, sub = self.member_sub()
        yesterday = (datetime.now() - timedelta(days=1)).replace(
            hour=22, minute=0, second=0, microsecond=0)
        expected_utc = yesterday.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, ?, 'accepted')",
            (member["id"], sub["id"],
             yesterday.strftime("%Y-%m-%d 10:00:00 PM"),
             int((yesterday + timedelta(hours=1)).timestamp())))
        self.conn.execute(
            "INSERT INTO face_events(external_member_id, member_id, result,"
            " occurred_at) VALUES ('FACE109', ?, 'checkin', ?)",
            (member["id"], yesterday.strftime("%d-%m-%Y %H:%M:%S")))
        self.conn.execute(
            "UPDATE members SET created_at = ? WHERE id = ?",
            (yesterday.strftime("%d/%m/%Y 10:00 PM"), member["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET created_at = ? WHERE id = ?",
            (yesterday.strftime("%Y%m%d %H:%M:%S"), sub["id"]))
        invoice = self.conn.execute(
            "SELECT id FROM invoices WHERE subscription_id = ?",
            (sub["id"],)).fetchone()
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, paid_at)"
            " VALUES (?, 1000, ?)",
            (invoice["id"], str(int(yesterday.timestamp()))))
        trainer = services.create_trainer(self.conn, {
            "full_name": "PT109", "phone": "0900001099"})
        tomorrow = (datetime.now() + timedelta(days=1)).replace(
            hour=10, minute=0, second=0, microsecond=0)
        cur = self.conn.execute(
            "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at)"
            " VALUES (?, ?, ?)",
            (trainer["id"], member["id"],
             str(int(tomorrow.timestamp() * 1000))))
        pt_id = int(cur.lastrowid)
        cur = self.conn.execute(
            "INSERT INTO class_sessions(title, starts_at) VALUES (?, ?)",
            ("Lớp 109", "2027-2-9 10:00:00"))
        class_id = int(cur.lastrowid)
        self.conn.commit()
        self.reopen()

        checkin = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins"
            " WHERE member_id = ?", (member["id"],)).fetchone()
        self.assertEqual(checkin["checkin_at"], expected_utc)
        self.assertEqual(
            checkin["checkout_at"],
            (yesterday + timedelta(hours=1)).astimezone(
                timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        event = self.conn.execute(
            "SELECT occurred_at FROM face_events"
            " WHERE external_member_id = 'FACE109'").fetchone()
        self.assertEqual(event["occurred_at"], expected_utc)
        created = self.conn.execute(
            "SELECT created_at FROM members WHERE id = ?",
            (member["id"],)).fetchone()
        self.assertEqual(created["created_at"], expected_utc)
        sub_created = self.conn.execute(
            "SELECT created_at FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()
        self.assertEqual(sub_created["created_at"], expected_utc)
        paid = self.conn.execute(
            "SELECT paid_at FROM payments WHERE invoice_id = ?",
            (invoice["id"],)).fetchone()
        self.assertEqual(paid["paid_at"], expected_utc)
        pt = self.conn.execute(
            "SELECT scheduled_at FROM pt_sessions WHERE id = ?",
            (pt_id,)).fetchone()
        self.assertEqual(
            pt["scheduled_at"], tomorrow.strftime("%Y-%m-%d %H:%M:%S"))
        cls = self.conn.execute(
            "SELECT starts_at FROM class_sessions WHERE id = ?",
            (class_id,)).fetchone()
        self.assertEqual(cls["starts_at"], "2027-02-09 10:00:00")
        listed = services.list_checkins(
            self.conn, day=yesterday.date().isoformat())
        self.assertTrue(any(
            item["member_id"] == member["id"] for item in listed))
        report = services.report_summary(
            self.conn, yesterday.date().isoformat(),
            yesterday.date().isoformat())
        self.assertEqual(report["membership_revenue_vnd"], 1000)

    def test_runtime_legacy_moment_still_reads_local_date(self):
        member, _plan, sub = self.member_sub()
        yesterday = (datetime.now() - timedelta(days=1)).replace(
            hour=22, minute=0, second=0, microsecond=0)
        # Chèn sau khi mở DB (import đời cũ lúc app đang chạy): hồ sơ
        # vẫn phải đọc đúng giờ địa phương thay vì trả nguyên văn.
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at, result) VALUES (?, ?, ?, NULL, 'accepted')",
            (member["id"], sub["id"],
             yesterday.strftime("%d-%m-%Y 10:00:00 PM")))
        self.conn.commit()
        raw = yesterday.strftime("%d-%m-%Y 10:00:00 PM")
        self.assertEqual(
            services._to_local_text(raw),
            yesterday.strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(
            services._local_date_of(raw),
            yesterday.date().isoformat())


    def test_compact_joined_and_midnight_24(self):
        self.assertEqual(
            _legacy_local_timestamp("20261209220000"),
            "2026-12-09 22:00:00")
        self.assertEqual(
            _legacy_local_timestamp("2026-12-09 24:00:00"),
            "2026-12-10 00:00:00")


class LegacyDateVariantTest(_Base):
    def test_single_digit_and_dotted_dates_normalized_on_open(self):
        member, _plan, sub = self.member_sub()
        today = services.today()
        start = today - timedelta(days=1)
        end = today + timedelta(days=30)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?",
            (f"{start.year}-{start.month}-{start.day}",
             f"{end.year}-{end.month}-{end.day}", sub["id"]))
        cur = self.conn.execute(
            "INSERT INTO promotions(name, start_date, end_date,"
            " benefit_type, discount_value) VALUES"
            " ('KM109', '2027-2-1', '2027-2-28', 'discount_percent', 10)")
        promotion_id = int(cur.lastrowid)
        self.conn.execute(
            "UPDATE members SET trial_until = ?, birth_date = ?"
            " WHERE id = ?",
            ((today + timedelta(days=1)).strftime("%d.%m.%Y"),
             "09.12.1990", member["id"]))
        self.conn.execute(
            "INSERT INTO expenses(spent_on, category, amount_vnd)"
            " VALUES (?, 'Điện', 5000)",
            (start.strftime("%d.%m.%Y"),))
        self.conn.commit()
        self.reopen()

        row = self.conn.execute(
            "SELECT start_date, end_date FROM subscriptions WHERE id = ?",
            (sub["id"],)).fetchone()
        self.assertEqual(row["start_date"], start.isoformat())
        self.assertEqual(row["end_date"], end.isoformat())
        promotion = self.conn.execute(
            "SELECT start_date, end_date FROM promotions WHERE id = ?",
            (promotion_id,)).fetchone()
        self.assertEqual(promotion["start_date"], "2027-02-01")
        self.assertEqual(promotion["end_date"], "2027-02-28")
        member_row = self.conn.execute(
            "SELECT trial_until, birth_date FROM members WHERE id = ?",
            (member["id"],)).fetchone()
        self.assertEqual(
            member_row["trial_until"],
            (today + timedelta(days=1)).isoformat())
        self.assertEqual(member_row["birth_date"], "1990-12-09")
        listed = services.list_members(self.conn)
        mine = next(m for m in listed if m["id"] == member["id"])
        self.assertEqual(mine["status"], "active")
        report = services.report_summary(
            self.conn, start.isoformat(), start.isoformat())
        self.assertEqual(report["expenses_vnd"], 5000)


class OverlapOverflowTest(unittest.TestCase):
    def test_overlap_days_at_date_max(self):
        windows = [
            (date(9999, 12, 30), date.max),
            (date.max, date.max),
        ]
        self.assertEqual(
            services._overlap_days(
                windows, date(9999, 12, 1), date.max),
            2)


if __name__ == "__main__":
    unittest.main()
