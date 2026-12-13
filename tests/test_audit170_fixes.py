"""Vòng rà soát 170 — hội viên/hồ sơ sâu lần mười một (37/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- LA1 Tập thử hồi sinh sau khi chuyển nhượng gói có ngày bắt đầu dạng
  biến thể: `_member_started_package` đọc ngày gói đã chuyển nhượng
  bằng `_safe_parse_date` trên dòng thô, trong khi vòng chính qua
  `_subscription_rows` đã chuẩn hóa ngày về ISO bằng
  `_member_date_value`. Ngày đời cũ dạng tên tháng ("10 Dec 2026")
  hoặc dạng Việt ("10 tháng 12 năm 2026") thành None nên người bán
  được cấp tập thử lại dù gói đã bắt đầu, trạng thái về "trial" và
  quét mặt vào tập miễn phí — dù vòng 156 đã sửa cùng lớp lỗi cho
  cửa sổ bảo lưu khi chuyển nhượng.
- LA2 (JS) Poll tự gắn mã mặt lạ cũ nhất cho hội viên đang chờ đăng ký
  mặt khi hai người lạ quét cùng một đợt poll (2,5 giây): lễ tân tạo
  hội viên rồi bảo khách quét máy DAH-1017, người lạ khác quét xen
  vào cùng đợt thì mã của người lạ được gắn cho hội viên mới.
  Xem `tests/js_audit/test_audit170_face_poll.js`.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit170.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member170 {self.seq}",
            "phone": f"090000170{self.seq}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def plan(self, months=1, price=500000):
        return services.create_plan(self.conn, {
            "name": f"{months} thang", "price_vnd": price,
            "duration_months": months, "session_limit": None,
            "description": "", "is_active": True})

    def started_subscription(self, member_id, plan_id, start=None):
        payload = {"member_id": member_id, "plan_id": plan_id}
        if start is not None:
            payload["start_date"] = start
        return services.create_subscription(self.conn, payload)


class TransferredVariantStartTrialTest(_Base):
    """LA1: người bán đã bắt đầu gói rồi chuyển nhượng đi thì không
    được tập thử lại, kể cả khi ngày bắt đầu gói lưu dạng biến thể."""

    def _transfer_started_package(self, start_text):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.started_subscription(seller["id"], plan["id"])
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        # Giả lập dữ liệu đời cũ: ngày bắt đầu gói đã chuyển về dạng
        # biến thể sau khi chuyển nhượng.
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start_text, sub["id"]))
        self.conn.commit()
        return seller

    def test_transfer_month_name_start_blocks_trial(self):
        start = (TODAY - timedelta(days=10)).strftime("%d %b %Y")
        seller = self._transfer_started_package(start)
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 3)

    def test_transfer_vietnamese_start_blocks_trial(self):
        day = TODAY - timedelta(days=10)
        start = (f"{day.day:02d} tháng {day.month:02d} "
                 f"năm {day.year}")
        seller = self._transfer_started_package(start)
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 3)

    def test_transfer_month_name_start_blocks_trial_status(self):
        start = (TODAY - timedelta(days=10)).strftime("%d %b %Y")
        seller = self._transfer_started_package(start)
        member = services.get_member(self.conn, seller["id"])
        self.assertNotEqual(member["status"], "trial")
        self.assertFalse(services._trial_active(
            self.conn, seller["id"], member.get("trial_until"),
            TODAY.isoformat()))

    def test_transfer_iso_start_still_blocks_trial(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.started_subscription(seller["id"], plan["id"])
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 3)

    def test_transfer_garbage_start_does_not_block_trial(self):
        # Ngày thật sự rác không tính đã bắt đầu (thiết kế CJ5 vòng 81):
        # chỉ ngày biến thể đọc được mới chặn.
        seller = self._transfer_started_package("not-a-date")
        result = services.start_trial(self.conn, seller["id"], 3)
        self.assertEqual(
            result["trial_until"],
            (TODAY + timedelta(days=2)).isoformat())

    def test_transfer_future_start_allows_trial(self):
        # Gói đã chuyển nhượng nhưng chưa bắt đầu tính tới hôm nay:
        # người bán chưa từng bắt đầu gói nào nên vẫn được tập thử
        # (gói tương lai nay thuộc về người mua, không chặn người bán).
        day = TODAY + timedelta(days=5)
        start = day.strftime("%d %b %Y")
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.started_subscription(
            seller["id"], plan["id"], start=TODAY.isoformat())
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start, sub["id"]))
        self.conn.commit()
        result = services.start_trial(self.conn, seller["id"], 3)
        self.assertEqual(
            result["trial_until"],
            (TODAY + timedelta(days=2)).isoformat())


class VariantStartTrialGuardTest(_Base):
    """Guard: các đường tập thử khác đã đọc ngày biến thể đúng từ
    trước (vòng chính qua _subscription_rows), khóa lại để vòng này
    không làm hỏng khi sửa nhánh chuyển nhượng."""

    def test_expired_package_month_name_blocks_trial(self):
        member = self.member()
        plan = self.plan()
        sub = self.started_subscription(member["id"], plan["id"])
        start = (TODAY - timedelta(days=20)).strftime("%d %b %Y")
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?",
            (start, (TODAY - timedelta(days=5)).isoformat(), sub["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 3)

    def test_future_package_vietnamese_blocks_trial(self):
        member = self.member()
        plan = self.plan()
        day = TODAY + timedelta(days=5)
        sub = self.started_subscription(
            member["id"], plan["id"], start=day.isoformat())
        start = (f"{day.day:02d} tháng {day.month:02d} "
                 f"năm {day.year}")
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start, sub["id"]))
        self.conn.commit()
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 3)

    def test_trial_once_and_capped_at_30_days(self):
        member = self.member(trial_days=30)
        self.assertEqual(
            member["trial_until"],
            (TODAY + timedelta(days=29)).isoformat())
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 1)
        with self.assertRaises(services.GymError):
            self.member(trial_days=31)


if __name__ == "__main__":
    unittest.main()
