"""Vòng rà soát 185 — hội viên sâu lần mười hai (52/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- A1 Trạng thái danh sách của người bán sau khi chuyển nhượng gói có
  ngày bắt đầu dạng biến thể về "trial" trong khi hồ sơ về "expired":
  `_batch_enrich_members` (đường danh sách hội viên) đọc ngày bắt đầu
  gói đã chuyển nhượng bằng `_safe_parse_date` trên dòng thô của
  UNION, trong khi `_member_started_package` (đường hồ sơ/cấp tập
  thử, đã sửa ở vòng 170) đọc bằng `_member_date_value`. Ngày đời cũ
  dạng tên tháng ("10 Dec 2026") hoặc dạng Việt ("10 tháng 12 năm
  2026") thành None nên người bán không vào `started_ids` — danh
  sách và chuông tập thử báo người này đang tập thử, dù `start_trial`
  vẫn chặn đúng và hồ sơ báo hết hạn. Cùng lớp lỗi ngày biến thể khi
  chuyển nhượng như LA1 vòng 170, chỉ khác đường đọc (batch list).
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
        self.db_path = Path(self.tmp.name) / "audit185.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        services._login_failures.clear()
        services._login_lockout_reported.clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **extra):
        self.seq += 1
        payload = {
            "full_name": f"Member185 {self.seq}",
            "phone": f"090000185{self.seq:02d}",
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


class TransferredVariantStartListStatusTest(_Base):
    """A1: danh sách (batch) phải khớp hồ sơ sau khi chuyển nhượng gói
    có ngày bắt đầu dạng biến thể."""

    def _transfer_started_package(self, start_text):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.started_subscription(seller["id"], plan["id"])
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        # Người bán từng tập thử trước khi mua gói: trial_until còn
        # hạn trong DB nên danh sách chỉ sai khi started_ids thiếu.
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((TODAY + timedelta(days=5)).isoformat(), seller["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start_text, sub["id"]))
        self.conn.commit()
        return seller

    def _listed_status(self, member_id):
        rows = [m for m in services.list_members(self.conn)
                if m["id"] == member_id]
        self.assertEqual(len(rows), 1)
        return rows[0]["status"]

    def test_transfer_month_name_start_list_not_trial(self):
        start = (TODAY - timedelta(days=10)).strftime("%d %b %Y")
        seller = self._transfer_started_package(start)
        self.assertNotEqual(self._listed_status(seller["id"]), "trial")
        self.assertNotEqual(
            services.get_member(self.conn, seller["id"])["status"],
            "trial")
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 3)

    def test_transfer_vietnamese_start_list_not_trial(self):
        day = TODAY - timedelta(days=10)
        start = (f"{day.day:02d} tháng {day.month:02d} "
                 f"năm {day.year}")
        seller = self._transfer_started_package(start)
        self.assertNotEqual(self._listed_status(seller["id"]), "trial")
        self.assertNotEqual(
            services.get_member(self.conn, seller["id"])["status"],
            "trial")
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, seller["id"], 3)

    def test_transfer_iso_start_list_not_trial(self):
        seller = self._transfer_started_package(
            (TODAY - timedelta(days=10)).isoformat())
        self.assertNotEqual(self._listed_status(seller["id"]), "trial")

    def test_transfer_future_variant_start_list_still_trial(self):
        # Gói đã chuyển nhưng chưa bắt đầu thì tập thử vẫn dùng được
        # tới ngày gói bắt đầu (như _trial_active): danh sách trial.
        day = TODAY + timedelta(days=5)
        start = (f"{day.day:02d} tháng {day.month:02d} "
                 f"năm {day.year}")
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        sub = self.started_subscription(
            seller["id"], plan["id"],
            start=(TODAY + timedelta(days=5)).isoformat())
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((TODAY + timedelta(days=5)).isoformat(), seller["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (start, sub["id"]))
        self.conn.commit()
        self.assertEqual(self._listed_status(seller["id"]), "trial")
        self.assertEqual(
            services.get_member(self.conn, seller["id"])["status"],
            "trial")

    def test_transfer_garbage_start_list_still_trial(self):
        # Ngày thật sự rác không tính đã bắt đầu (thiết kế CJ5 vòng
        # 81): danh sách và hồ sơ cùng về trial.
        seller = self._transfer_started_package("ngay khong ro")
        self.assertEqual(self._listed_status(seller["id"]), "trial")
        self.assertEqual(
            services.get_member(self.conn, seller["id"])["status"],
            "trial")

    def test_own_variant_start_list_not_trial(self):
        # Đối chứng: gói của chính mình dạng biến thể đã được vòng
        # chuẩn hóa thứ hai trong batch phủ, danh sách vốn đúng.
        seller = self.member()
        plan = self.plan()
        self.started_subscription(seller["id"], plan["id"])
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?"
            " WHERE member_id = ?",
            ((TODAY - timedelta(days=10)).strftime("%d %b %Y"),
             seller["id"]))
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((TODAY + timedelta(days=5)).isoformat(), seller["id"]))
        self.conn.commit()
        self.assertNotEqual(self._listed_status(seller["id"]), "trial")


if __name__ == "__main__":
    unittest.main()
