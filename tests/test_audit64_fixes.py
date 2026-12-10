"""Vòng rà soát 64 — thời gian/ngày tháng sâu lần hai.

BS1 dữ liệu cũ có nhiều lượt mở quên check-out: close_stale chỉ đóng lượt
mới nhất nên lượt cũ còn "đang trong phòng" vĩnh viễn, check-in mới bị
chặn; quét mặt/đồng bộ DAHAHI cũng chỉ nhìn lượt mở mới nhất.
BS2 giờ sự kiện có offset/epoch rơi vào giờ lặp DST (fall-back) bị mất
fold: 01:10-05:00 thành 01:10 giờ tường rồi đổi UTC như lần lặp đầu,
check-out thật sau check-in bị từ chối/sai 1 giờ; epoch dạng chuỗi thập
phân không parse được; offset đẩy năm địa phương ra ngoài 2000-2100 vẫn lọt.
BS3 chuyển nhượng gói đang/đã bảo lưu: cửa sổ bảo lưu lịch sử vẫn thuộc
người bán còn cột trên gói thuộc người mua, hai người cùng được nghỉ có
phép cho cùng quãng (streak/at-risk lệch).
BS4 danh sách lớp lọc "từ hôm qua" theo ngày UTC (date('now')) thay vì
ngày địa phương như mọi nghiệp vụ khác.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit64.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, start: date | None = None, months: int = 6):
        self.seq += 1
        member = services.create_member(
            self.conn,
            {"full_name": f"Time64 {self.seq}",
             "phone": f"09000064{self.seq:02d}"},
        )
        plan = services.create_plan(
            self.conn,
            {"price_vnd": 300000, "duration_months": months + self.seq},
        )
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "start_date": (start or (date.today() - timedelta(days=30))).isoformat(),
             "promotion_id": None},
        )
        return member, sub

    def open_checkin(self, member_id: int, sub_id: int, local_text: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at)"
            " VALUES (?, ?, ?)",
            (member_id, sub_id, services._to_utc_text(local_text)),
        )
        self.conn.commit()
        return int(cur.lastrowid)


class StaleOpenCheckinsTest(_Base):
    def test_manual_checkin_closes_every_stale_open_row(self):
        member, sub = self.member()
        for days_ago in (3, 2):
            day = date.today() - timedelta(days=days_ago)
            self.open_checkin(
                member["id"], sub["id"], day.isoformat() + " 09:00:00")
        result = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertIsNone(result["checkout_at"])
        rows = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins ORDER BY id"
        ).fetchall()
        self.assertEqual(len(rows), 3)
        for row, days_ago in zip(rows[:2], (3, 2)):
            day = date.today() - timedelta(days=days_ago)
            self.assertEqual(
                services._to_local_text(row["checkout_at"]),
                day.isoformat() + " 23:59:59")
        self.assertIsNone(rows[2]["checkout_at"])

    def test_face_scan_closes_stale_row_behind_current_open_row(self):
        member, sub = self.member()
        stale_day = date.today() - timedelta(days=2)
        stale_id = self.open_checkin(
            member["id"], sub["id"], stale_day.isoformat() + " 09:00:00")
        current = datetime.now() - timedelta(minutes=10)
        self.open_checkin(
            member["id"], sub["id"],
            current.strftime("%Y-%m-%d %H:%M:%S"))
        services.face_scan(self.conn, {"external_member_id": member["code"]})
        stale = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?", (stale_id,)
        ).fetchone()
        self.assertEqual(
            services._to_local_text(stale["checkout_at"]),
            stale_day.isoformat() + " 23:59:59")
        open_rows = self.conn.execute(
            "SELECT COUNT(*) AS total FROM checkins"
            " WHERE member_id = ? AND checkout_at IS NULL",
            (member["id"],),
        ).fetchone()["total"]
        self.assertLessEqual(open_rows, 1)

    def test_dahahi_import_closes_stale_row_behind_current_open_row(self):
        member, sub = self.member()
        stale_day = date.today() - timedelta(days=2)
        stale_id = self.open_checkin(
            member["id"], sub["id"], stale_day.isoformat() + " 09:00:00")
        current = datetime.now() - timedelta(minutes=10)
        self.open_checkin(
            member["id"], sub["id"],
            current.strftime("%Y-%m-%d %H:%M:%S"))
        summary = services.import_dahahi_records(self.conn, [{
            "employee_code": member["code"],
            "attenTime": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "direction": "out",
        }])
        self.assertEqual(summary["rejected"], 0)
        stale = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?", (stale_id,)
        ).fetchone()
        self.assertEqual(
            services._to_local_text(stale["checkout_at"]),
            stale_day.isoformat() + " 23:59:59")


class DstRepeatedHourTest(_Base):
    def test_offset_and_epoch_keep_repeated_hour_instant(self):
        # 01:10-05:00 ngày fall-back 2025-11-02 là 06:10 UTC, không phải
        # 05:10 UTC của lần lặp đầu 01:10-04:00.
        for value in ("2025-11-02T01:10:00-05:00", 1762063800,
                      "1762063800", "1762063800.0"):
            moment = services._parse_event_datetime(value)
            self.assertIsNotNone(moment, value)
            self.assertEqual(
                services._utc_text_of_local(moment),
                "2025-11-02 06:10:00", value)
        first = services._parse_event_datetime("2025-11-02T01:50:00-04:00")
        self.assertEqual(
            services._utc_text_of_local(first), "2025-11-02 05:50:00")

    def test_checkout_in_second_repeated_hour_after_checkin(self):
        member, _sub = self.member(start=date(2025, 10, 1))
        cur = self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at) VALUES (?, ?)",
            (member["id"], "2025-11-02 05:50:00"),
        )
        self.conn.commit()
        result = services.check_out(
            self.conn, int(cur.lastrowid), "2025-11-02T01:10:00-05:00")
        self.assertEqual(
            result["checkout_at"],
            services._to_local_text("2025-11-02 06:10:00"))
        stored = self.conn.execute(
            "SELECT checkout_at FROM checkins WHERE id = ?",
            (int(cur.lastrowid),),
        ).fetchone()["checkout_at"]
        self.assertEqual(stored, "2025-11-02 06:10:00")

    def test_dahahi_import_sorts_repeated_hour_by_instant(self):
        member, _sub = self.member(start=date(2025, 10, 1))
        summary = services.import_dahahi_records(self.conn, [
            {"employee_code": member["code"],
             "attenTime": "2025-11-02T01:10:00-05:00", "direction": "out"},
            {"employee_code": member["code"],
             "attenTime": "2025-11-02T01:50:00-04:00", "direction": "in"},
        ])
        self.assertEqual(summary["checkin"], 1)
        self.assertEqual(summary["checkout"], 1)
        self.assertEqual(summary["rejected"], 0)
        row = self.conn.execute(
            "SELECT checkin_at, checkout_at FROM checkins WHERE member_id = ?",
            (member["id"],),
        ).fetchone()
        self.assertEqual(row["checkin_at"], "2025-11-02 05:50:00")
        self.assertEqual(row["checkout_at"], "2025-11-02 06:10:00")

    def test_offset_year_bound_applies_to_local_year(self):
        for value in ("2100-12-31T23:30:00-05:00",
                      "2000-01-01T00:30:00+14:00"):
            local_year = datetime.fromisoformat(value).astimezone().year
            parsed = services._parse_event_datetime(value)
            if 2000 <= local_year <= 2100:
                self.assertIsNotNone(parsed, value)
            else:
                self.assertIsNone(parsed, value)


class TransferFreezeWindowTest(_Base):
    def test_current_freeze_window_splits_at_transfer_day(self):
        seller, sub = self.member()
        buyer = services.create_member(
            self.conn, {"full_name": "Buyer64", "phone": "0900006499"})
        workout_day = date.today() - timedelta(days=2)
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, checkin_at,"
            " checkout_at) VALUES (?, ?, ?, ?)",
            (seller["id"], sub["id"],
             services._to_utc_text(workout_day.isoformat() + " 09:00:00"),
             services._to_utc_text(workout_day.isoformat() + " 10:00:00")),
        )
        self.conn.commit()
        services.freeze_subscription(self.conn, sub["id"], {"days": 3})
        yesterday = date.today() - timedelta(days=1)
        tomorrow = date.today() + timedelta(days=1)
        # Bảo lưu thực tế bắt đầu hôm qua (freeze hôm nay rồi lùi cửa sổ).
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (yesterday.isoformat(), tomorrow.isoformat(), sub["id"]),
        )
        self.conn.execute(
            "UPDATE subscription_freezes SET frozen_from = ?,"
            " frozen_until = ? WHERE subscription_id = ?",
            (yesterday.isoformat(), tomorrow.isoformat(), sub["id"]),
        )
        self.conn.commit()
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        windows = services._freeze_windows(
            self.conn, [seller["id"], buyer["id"]])
        self.assertEqual(windows.get(seller["id"]), [(yesterday, yesterday)])
        self.assertEqual(
            windows.get(buyer["id"]), [(date.today(), tomorrow)])
        self.assertEqual(
            services.member_detail(self.conn, seller["id"])
            ["attendance"]["current_streak_days"], 1)
        self.assertIn(
            "bảo lưu",
            services.subscription_block_reason(self.conn, buyer["id"]))

    def test_past_freeze_window_stays_with_seller_after_transfer(self):
        seller, sub = self.member()
        buyer = services.create_member(
            self.conn, {"full_name": "Buyer64b", "phone": "0900006498"})
        frozen_from = date.today() - timedelta(days=10)
        frozen_until = date.today() - timedelta(days=8)
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (frozen_from.isoformat(), frozen_until.isoformat(), sub["id"]),
        )
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], seller["id"],
             frozen_from.isoformat(), frozen_until.isoformat()),
        )
        self.conn.commit()
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        windows = services._freeze_windows(
            self.conn, [seller["id"], buyer["id"]])
        self.assertEqual(
            windows.get(seller["id"]), [(frozen_from, frozen_until)])
        self.assertNotIn(buyer["id"], windows)


class ClassListLocalDayTest(_Base):
    def test_class_list_uses_local_yesterday_not_utc(self):
        for title, day in (("Yesterday", "2030-01-14"),
                           ("TwoDaysAgo", "2030-01-13")):
            self.conn.execute(
                "INSERT INTO class_sessions(title, starts_at, capacity)"
                " VALUES (?, ?, 10)",
                (title, day + " 18:00:00"),
            )
        self.conn.commit()
        with mock.patch.object(
                services, "today", return_value=date(2030, 1, 15)):
            titles = [row["title"]
                      for row in services.list_class_sessions(self.conn)]
        self.assertEqual(titles, ["Yesterday"])


if __name__ == "__main__":
    unittest.main()
