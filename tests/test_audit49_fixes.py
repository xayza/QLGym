"""Vòng rà soát 49 — thời gian/ngày tháng sâu.

AS1 đổi giờ UTC<->địa phương dùng offset của hôm nay nên ngày ở mùa DST
khác lệch 1 giờ (lệch cả ngày gần nửa đêm), kể cả modifier SQL;
AS2 quét bù trước ngày bảo lưu bị chặn oan vì chỉ xét frozen_until,
cửa sổ bảo lưu trong lịch sử không được xét;
AS3 khuyến mại thiếu/null ngày chạy tự thành hôm nay (sửa từng phần ghi
đè ngày cũ); AS4 gia hạn/xếp hàng sau gói kết thúc 9999-12-31 vỡ
OverflowError thô; AS5 lịch PT/lớp nhận giờ rác, dạng chữ T lách kiểm
tra quá khứ; AS6 giờ sự kiện offset +07/+07:00:00 bị coi giờ tường;
AS7 ngày đo lưu nguyên dạng lạ, ngày chi/đo năm 0001 lọt.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "audit49.db")
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, with_plan_months: int | None = 6, start_days_ago: int = 0):
        self.seq += 1
        member = services.create_member(
            self.conn,
            {"full_name": f"Time {self.seq}", "phone": f"09000049{self.seq:02d}"},
        )
        sub = None
        if with_plan_months:
            plan = services.create_plan(
                self.conn,
                {"price_vnd": 300000, "duration_months": with_plan_months + self.seq},
            )
            start = (date.today() - timedelta(days=start_days_ago)).isoformat()
            sub = services.create_subscription(
                self.conn,
                {"member_id": member["id"], "plan_id": plan["id"],
                 "start_date": start, "promotion_id": None},
            )
        return member, sub


class DstConversionTest(_Base):
    def test_utc_local_conversion_uses_offset_at_that_moment(self):
        # Tháng 1 và tháng 7 ở múi giờ có DST (America/New_York) khác
        # offset nhau; dùng offset của hôm nay cho cả hai thì một trong
        # hai lệch 1 giờ. Kỳ vọng tính độc lập bằng datetime aware.
        for utc_text in ("2026-01-15 05:30:00", "2026-07-15 04:30:00"):
            aware_utc = datetime.strptime(utc_text, "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=timezone.utc)
            expected_local = aware_utc.astimezone().strftime("%Y-%m-%d %H:%M:%S")
            self.assertEqual(services._to_local_text(utc_text), expected_local)
            self.assertEqual(
                services._local_date_of(utc_text), expected_local[:10])
            self.assertEqual(services._to_utc_text(expected_local), utc_text)

    def test_sql_day_filter_and_report_use_dst_of_row(self):
        member, _ = self.member(with_plan_months=None)
        utc_text = "2026-07-15 04:30:00"
        local_day = datetime(2026, 7, 15, 4, 30, tzinfo=timezone.utc) \
            .astimezone().date().isoformat()
        self.conn.execute(
            "INSERT INTO checkins(member_id, checkin_at, checkout_at)"
            " VALUES (?, ?, ?)",
            (member["id"], utc_text, "2026-07-15 06:30:00"),
        )
        product = services.create_product(
            self.conn, {"name": "Nước", "price_vnd": 10000, "stock": 5})
        self.conn.execute(
            "INSERT INTO sales(product_id, quantity, total_vnd, created_at)"
            " VALUES (?, 1, 10000, ?)",
            (product["id"], utc_text),
        )
        self.conn.commit()
        rows = services.list_checkins(self.conn, day=local_day)
        self.assertEqual([r["member_id"] for r in rows], [member["id"]])
        report = services.report_summary(self.conn, local_day, local_day)
        self.assertEqual(report["pos_revenue_vnd"], 10000)
        self.assertEqual(report["checkins"], 1)


class FreezeBackfillTest(_Base):
    def test_backfill_before_freeze_allowed_during_freeze_blocked(self):
        member, sub = self.member(start_days_ago=60)
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        before = date.today() - timedelta(days=5)
        self.assertIsNotNone(
            services.active_subscription(self.conn, member["id"], before))
        result = services.check_in(self.conn, {
            "member_id": member["id"],
            "occurred_at": before.isoformat() + " 09:00:00",
        })
        services.check_out(
            self.conn, result["id"], before.isoformat() + " 10:00:00")
        # Trong cửa sổ bảo lưu (hôm nay) vẫn bị chặn đúng lý do.
        self.assertIsNone(
            services.active_subscription(self.conn, member["id"], date.today()))
        self.assertIn(
            "bảo lưu",
            services.subscription_block_reason(
                self.conn, member["id"], date.today()))

    def test_freeze_history_window_blocks_only_its_days(self):
        member, sub = self.member(start_days_ago=60)
        frozen_from = date.today() - timedelta(days=5)
        frozen_until = date.today() - timedelta(days=3)
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], member["id"],
             frozen_from.isoformat(), frozen_until.isoformat()),
        )
        self.conn.commit()
        self.assertIsNone(services.active_subscription(
            self.conn, member["id"], date.today() - timedelta(days=4)))
        self.assertIsNotNone(services.active_subscription(
            self.conn, member["id"], date.today() - timedelta(days=2)))
        self.assertIsNotNone(services.active_subscription(
            self.conn, member["id"], date.today() - timedelta(days=6)))


class PromotionDateTest(_Base):
    def test_promotion_missing_dates_rejected_null_update_keeps_current(self):
        with self.assertRaises(services.GymError):
            services.create_promotion(self.conn, {
                "name": "NoDates", "benefit_type": "discount_percent",
                "discount_value": 10,
            })
        promo = services.create_promotion(self.conn, {
            "name": "Dated", "start_date": "2026-01-01",
            "end_date": "2026-12-31", "benefit_type": "discount_percent",
            "discount_value": 10, "applies_to": "all",
        })
        updated = services.update_promotion(
            self.conn, promo["id"], {"start_date": None, "end_date": None})
        self.assertEqual(updated["start_date"], "2026-01-01")
        self.assertEqual(updated["end_date"], "2026-12-31")


class ExtremeDateTest(_Base):
    def test_renew_and_queue_after_max_end_date_friendly_error(self):
        member, _ = self.member(with_plan_months=None)
        plan = services.create_plan(
            self.conn, {"price_vnd": 100000, "duration_months": 1})
        promo = services.create_promotion(self.conn, {
            "name": "Bonus31", "start_date": date.today().isoformat(),
            "end_date": date.today().isoformat(),
            "benefit_type": "bonus_days", "bonus_days": 31,
            "applies_to": "all",
        })
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "start_date": "9999-11-01", "promotion_id": promo["id"],
        })
        self.assertEqual(sub["end_date"], "9999-12-31")
        with self.assertRaises(services.GymError):
            services.renew_subscription(
                self.conn, sub["id"], {"promotion_id": None})
        with self.assertRaises(services.GymError):
            services.create_subscription(self.conn, {
                "member_id": member["id"], "plan_id": plan["id"],
                "start_date": "9999-11-15", "promotion_id": None,
            })


class ScheduleTimeTest(_Base):
    def test_pt_and_class_garbage_time_rejected_t_format_normalized(self):
        member, _ = self.member()
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT49", "commission_percent": 10})
        future = (date.today() + timedelta(days=7)).isoformat()
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {
                "trainer_id": trainer["id"], "member_id": member["id"],
                "scheduled_at": future + " 99:99:99", "price_vnd": 100000,
            })
        session = services.create_pt_session(self.conn, {
            "trainer_id": trainer["id"], "member_id": member["id"],
            "scheduled_at": future + "T18:00", "price_vnd": 100000,
        })
        self.assertEqual(session["scheduled_at"], future + " 18:00:00")
        with self.assertRaises(services.GymError):
            services.create_class_session(self.conn, {
                "title": "Cls", "starts_at": "garbage", "capacity": 10,
            })
        cls = services.create_class_session(self.conn, {
            "title": "Cls", "starts_at": future + "T19:00", "capacity": 10,
        })
        self.assertEqual(cls["starts_at"], future + " 19:00:00")

    def test_pt_past_time_with_t_separator_blocked(self):
        member, _ = self.member()
        trainer = services.create_trainer(
            self.conn, {"full_name": "PT49b", "commission_percent": 10})
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        with self.assertRaises(services.GymError):
            services.create_pt_session(self.conn, {
                "trainer_id": trainer["id"], "member_id": member["id"],
                "scheduled_at": yesterday + "T23:59", "price_vnd": 100000,
            })


class EventOffsetTest(_Base):
    def test_offset_variants_converted_not_wall_time(self):
        for text in ("2026-12-09 10:00:00+07", "2026-12-09 10:00:00+07:00:00"):
            expected = datetime(2026, 12, 9, 10, 0,
                                tzinfo=timezone(timedelta(hours=7))) \
                .astimezone().replace(tzinfo=None)
            self.assertEqual(services._parse_event_datetime(text), expected)


class RecordDateTest(_Base):
    def test_measurement_date_normalized_and_ancient_dates_rejected(self):
        member, _ = self.member(with_plan_months=None)
        services.add_measurement(self.conn, member["id"], {
            "measured_on": date.today().strftime("%Y%m%d"), "weight_kg": 70,
        })
        rows = services.list_measurements(self.conn, member["id"])
        self.assertEqual(rows[0]["measured_on"], date.today().isoformat())
        with self.assertRaises(services.GymError):
            services.add_measurement(self.conn, member["id"], {
                "measured_on": "0001-01-01", "weight_kg": 70,
            })
        with self.assertRaises(services.GymError):
            services.create_expense(self.conn, {
                "category": "Điện", "amount_vnd": 1000,
                "spent_on": "0001-01-01",
            })


if __name__ == "__main__":
    unittest.main()
