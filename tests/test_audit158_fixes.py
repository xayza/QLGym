"""Vòng rà soát 158 — tiền/hóa đơn sâu lần chín.

GH1 Giờ thanh toán ở hồ sơ hội viên lệch +7 tiếng: server
    member_detail đã đổi paid_at về giờ địa phương
    (_localize_times, như checkin/invoice trong cùng hồ sơ) nhưng
    openMemberDetail vẫn bọc thêm fmtUtcToLocal — hàm này chỉ đúng
    cho trang Thanh toán, nơi list_payments trả paid_at UTC nguyên
    văn. Thanh toán 10:00 giờ VN hiện 17:00, thanh toán 18:30 nhảy
    sang 01:30 ngày hôm sau. Sửa phía JS (bỏ fmtUtcToLocal ở hồ sơ);
    các test Python dưới đây khóa hợp đồng hai phía để vòng sau
    không sửa lệch lại: list_payments giữ UTC, member_detail giữ
    giờ địa phương, cùng một instant.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


def day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit158.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member_with_invoice(self, price=300000):
        self.seq += 1
        member = services.create_member(self.conn, {
            "full_name": f"Member158 {self.seq}",
            "phone": f"09000158{self.seq:02d}",
        })
        plan = services.create_plan(self.conn, {
            "price_vnd": price, "duration_months": self.seq})
        services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": day(0), "promotion_id": None})
        rows = services.list_invoices(self.conn, member["id"])
        self.assertEqual(len(rows), 1)
        return member, rows[0]

    def insert_payment(self, invoice_id, amount, paid_at):
        cur = self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method,"
            " received_by, note, paid_at) VALUES (?, ?, ?, ?, ?, ?)",
            (invoice_id, amount, "cash", 1, "", paid_at))
        self.conn.commit()
        return int(cur.lastrowid)


class MemberPaymentTimeContractTest(_Base):
    def test_list_payments_utc_member_detail_local_same_instant(self):
        # Khoản thu 1 tiếng trước: list_payments giữ UTC nguyên văn,
        # member_detail đổi về giờ địa phương, cùng một instant.
        member, invoice = self.member_with_invoice()
        moment_utc = datetime.now(timezone.utc) - timedelta(hours=1)
        utc_text = moment_utc.strftime("%Y-%m-%d %H:%M:%S")
        local_text = moment_utc.astimezone().strftime("%Y-%m-%d %H:%M:%S")
        self.insert_payment(invoice["id"], 100000, utc_text)
        listed = [p for p in services.list_payments(self.conn)
                  if p["invoice_id"] == invoice["id"]]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["paid_at"], utc_text)
        detail = services.member_detail(self.conn, member["id"])
        detail_payments = [p for p in detail["payments"]
                           if p["invoice_id"] == invoice["id"]]
        self.assertEqual(len(detail_payments), 1)
        self.assertEqual(detail_payments[0]["paid_at"], local_text)

    def test_evening_payment_stays_same_local_day_in_detail(self):
        # Thanh toán 18:30 giờ địa phương hôm qua: hồ sơ phải giữ
        # đúng ngày hôm qua, không nhảy sang hôm nay.
        member, invoice = self.member_with_invoice()
        local_evening = datetime(
            TODAY.year, TODAY.month, TODAY.day,
            18, 30, 0).astimezone() - timedelta(days=1)
        utc_text = local_evening.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")
        local_text = local_evening.strftime("%Y-%m-%d %H:%M:%S")
        self.insert_payment(invoice["id"], 100000, utc_text)
        detail = services.member_detail(self.conn, member["id"])
        detail_payments = [p for p in detail["payments"]
                           if p["invoice_id"] == invoice["id"]]
        self.assertEqual(len(detail_payments), 1)
        self.assertEqual(detail_payments[0]["paid_at"], local_text)

    def test_legacy_month_name_payment_normalized_to_utc_in_list(self):
        # Giờ thanh toán đời cũ dạng tên tháng (giờ tường địa phương)
        # về UTC chuẩn ở list_payments để trang Thanh toán đổi đúng
        # một lần, không lệch như hồ sơ trước vòng này.
        member, invoice = self.member_with_invoice()
        self.insert_payment(
            invoice["id"], 100000, "10 Dec 2026 10:00:00")
        expected_utc = datetime(
            2026, 12, 10, 10, 0, 0).astimezone().astimezone(
                timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        listed = [p for p in services.list_payments(self.conn)
                  if p["invoice_id"] == invoice["id"]]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["paid_at"], expected_utc)


if __name__ == "__main__":
    unittest.main()
