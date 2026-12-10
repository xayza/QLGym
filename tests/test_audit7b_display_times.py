"""Vòng 7b: giờ ra/vào lưu UTC nhưng phải hiện giờ địa phương (hoàn thiện B44).

B44 đổi chiều ghi sang UTC mà quên chiều đọc: bảng Lịch sử hiện 22:30 cho
lượt vào 05:30 sáng, "Lần cuối" lệch sang hôm trước, lọc "hôm nay" trượt.
Các test cũ (test_dahahi_import, test_close_all_open_checkins) vốn đã mong
đợi giờ địa phương — chúng chỉ pass lại khi chiều đọc đổi đúng.
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db


class DisplayLocalTimeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)
        # Dùng hôm qua: ghi cứng 05:30/06:15 HÔM NAY thì chạy test lúc
        # 00:13 UTC thành giờ tương lai bị chặn (rớt sáng 09/12 vòng 34).
        self.day = (date.today() - timedelta(days=1)).isoformat()

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_plan(self, phone: str) -> dict:
        member = services.create_member(self.conn, {"full_name": "Giờ Địa Phương", "phone": phone})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None,
             "start_date": (date.today() - timedelta(days=10)).isoformat()},
        )
        return member

    def test_early_morning_checkin_displays_local_time(self) -> None:
        member = self._member_with_plan("0900000901")
        visit = services.check_in(
            self.conn, {"member_id": member["id"], "occurred_at": f"{self.day} 05:30:00"}
        )
        # Lưu UTC (22:30 hôm trước) nhưng trả về phải là giờ địa phương.
        self.assertEqual(visit["checkin_at"], f"{self.day} 05:30:00")
        listed = services.list_checkins(self.conn)
        self.assertEqual(listed[0]["checkin_at"], f"{self.day} 05:30:00")
        self.assertEqual(listed[0]["checkin_at"][:10], self.day)
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["checkins"][0]["checkin_at"], f"{self.day} 05:30:00")
        self.assertEqual(detail["attendance"]["dates"][0]["first_in"], f"{self.day} 05:30:00")

    def test_last_checkin_shows_local_date(self) -> None:
        member = self._member_with_plan("0900000902")
        services.check_in(self.conn, {"member_id": member["id"], "occurred_at": f"{self.day} 05:30:00"})
        enriched = services.get_member(self.conn, member["id"])
        self.assertEqual(str(enriched["last_checkin_at"])[:10], self.day)
        self.assertEqual(str(enriched["last_checkin_at"]), f"{self.day} 05:30:00")

    def test_face_event_time_displays_local(self) -> None:
        member = self._member_with_plan("0900000903")
        services.record_face_event(
            self.conn,
            {"external_member_id": member["code"], "occurred_at": f"{self.day} 06:15:00"},
            member["id"],
            "checkin",
        )
        events = services.list_face_events(self.conn)
        self.assertEqual(events[0]["occurred_at"], f"{self.day} 06:15:00")


if __name__ == "__main__":
    unittest.main()
