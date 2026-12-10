"""Vòng rà soát 96 — gói/đăng ký sâu lần năm.

CX1 hủy gói đang bảo lưu không kéo chuỗi xếp hàng về vị trí gốc.
CX2 chuyển gói xếp hàng bị bảo lưu dời sau khi ngày gốc đã qua làm
    người mua nhận gói đã hết hạn/mất ngày.
CX3 đổi gói đã hết hạn khi gói gia hạn đang chạy tạo hai gói chồng nhau
    thay vì xếp hàng sau gói đang chạy.
CX4 đổi gói không gửi promotion_id thì tự áp dụng bỏ mất chính
    khuyến mại giới hạn suất/người mới của gói cũ.
CX5 cửa sổ bảo lưu chỉ nằm trong lịch sử: mở bảo lưu bị từ chối,
    bảo lưu lần hai cộng hạn hai lần; cửa sổ vượt ngày hết hạn làm
    mở bảo lưu tạo khoảng ngày ngược.
CX6 số/mã gói và đăng ký đời cũ dạng BLOB/chữ rác bị phá khi mở lại
    DB (giá/thời hạn/buổi/is_active, FK, bonus_days_applied).
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import timedelta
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
        self.db_path = Path(self.tmp.name) / "audit96.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.seq += 1
        payload = {
            "full_name": f"Member96 {self.seq}",
            "phone": f"09000096{self.seq:02d}",
        }
        payload.update(kw)
        return services.create_member(self.conn, payload)

    def plan(self, months=1, price=300000, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def sub(self, member_id, plan_id, start=None, **kw):
        payload = {
            "member_id": member_id,
            "plan_id": plan_id,
            "promotion_id": None,
        }
        if start is not None:
            payload["start_date"] = start
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def pay_full(self, subscription_id):
        invoice = next(
            item for item in services.list_invoices(self.conn)
            if item["subscription_id"] == subscription_id)
        if invoice["debt_vnd"]:
            services.record_payment(self.conn, {
                "invoice_id": invoice["id"],
                "amount_vnd": invoice["debt_vnd"],
                "method": "cash",
            })
        return invoice

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class CancelFrozenQueueTest(_Base):
    def test_cancel_frozen_pulls_shifted_queue_back(self):
        member = self.member()
        plan = self.plan()
        current = self.sub(member["id"], plan["id"])
        queued = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None})
        original_start = queued["start_date"]
        original_due = next(
            item["due_date"] for item in services.list_invoices(self.conn)
            if item["subscription_id"] == queued["id"])
        services.freeze_subscription(
            self.conn, current["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(shifted["queue_shift_days"], 10)

        services.cancel_subscription(self.conn, current["id"], {})

        restored = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(restored["start_date"], original_start)
        self.assertEqual(restored["queue_shift_days"], 0)
        due = next(
            item["due_date"] for item in services.list_invoices(self.conn)
            if item["subscription_id"] == queued["id"])
        self.assertEqual(due, original_due)


class TransferShiftedQueuedTest(_Base):
    def test_transfer_after_original_period_preserves_duration_from_today(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan()
        current = self.sub(seller["id"], plan["id"])
        queued = services.renew_subscription(
            self.conn, current["id"], {"promotion_id": None})
        self.pay_full(queued["id"])
        # Mô phỏng đã chờ 90/100 ngày bảo lưu: gói xếp hàng còn bắt đầu
        # sau 10 ngày nhưng ngày gốc của nó đã qua từ lâu.
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " queue_shift_days = 100 WHERE id = ?",
            (day(10), day(40), queued["id"]))
        self.conn.execute(
            "UPDATE invoices SET due_date = ? WHERE subscription_id = ?",
            (day(10), queued["id"]))
        self.conn.commit()

        moved = services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": buyer["id"]})

        self.assertEqual(moved["start_date"], day(0))
        self.assertEqual(moved["end_date"], day(30))
        self.assertEqual(moved["queue_shift_days"], 0)
        due = next(
            item["due_date"] for item in services.list_invoices(self.conn)
            if item["subscription_id"] == queued["id"])
        self.assertEqual(due, day(0))


class ChangeExpiredTest(_Base):
    def test_change_expired_queues_after_current_renewal(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(months=3, price=800000)
        old = self.sub(member["id"], plan["id"], start=day(-40))
        renewal = services.renew_subscription(
            self.conn, old["id"], {"promotion_id": None})
        self.assertLessEqual(renewal["start_date"], day(0))

        changed = services.change_subscription(
            self.conn, old["id"],
            {"plan_id": bigger["id"], "promotion_id": None})

        renewal_after = services.get_subscription(self.conn, renewal["id"])
        self.assertGreater(changed["start_date"], renewal_after["end_date"])
        active_today = [
            item for item in services.list_subscriptions(
                self.conn, member["id"])
            if item["status"] == "active"
            and item["start_date"] <= day(0) <= item["end_date"]]
        self.assertEqual([item["id"] for item in active_today], [renewal["id"]])


class ChangeAutoPromotionTest(_Base):
    def test_change_without_promotion_id_reuses_own_limited_promotion(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(months=3, price=800000)
        services.create_promotion(self.conn, {
            "name": "Người mới giảm 10%",
            "benefit_type": "discount_percent",
            "discount_value": 10,
            "applies_to": "new_member",
            "usage_limit": 1,
            "start_date": day(-1),
            "end_date": day(30),
        })
        # Không gửi promotion_id: tự áp dụng như thêm hội viên.
        current = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"]})
        self.pay_full(current["id"])

        changed = services.change_subscription(
            self.conn, current["id"], {"plan_id": bigger["id"]})

        invoice = next(
            item for item in services.list_invoices(self.conn)
            if item["subscription_id"] == changed["id"])
        # Khuyến mại 80k + credit 270k trên gói 800k.
        self.assertEqual(invoice["debt_vnd"], 450000)


class FreezeHistoryOnlyTest(_Base):
    def _history_only(self, end_offset=40, frozen_days=6):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ?, frozen_from = NULL,"
            " frozen_until = NULL WHERE id = ?",
            (day(end_offset), sub["id"]))
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], member["id"], day(0), day(frozen_days - 1)))
        self.conn.commit()
        return member, sub

    def test_history_only_freeze_blocks_second_freeze_and_resumes(self):
        _member, sub = self._history_only()
        listed = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(listed["frozen_until"], day(5))
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, sub["id"], {"days": 6})

        resumed = services.resume_subscription(self.conn, sub["id"])

        self.assertEqual(resumed["end_date"], day(34))

    def test_resume_window_beyond_end_keeps_valid_interval(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ?, frozen_from = ?,"
            " frozen_until = ? WHERE id = ?",
            (day(2), day(0), day(30), sub["id"]))
        self.conn.commit()

        resumed = services.resume_subscription(self.conn, sub["id"])

        self.assertGreaterEqual(resumed["end_date"], resumed["start_date"])
        self.assertEqual(resumed["end_date"], day(0))


class LegacyBlobSubscriptionTest(_Base):
    def test_blob_plan_and_subscription_values_survive_reopen(self):
        member = self.member()
        plan = self.plan(months=3, price=800000, sessions=10)
        sub = self.sub(member["id"], plan["id"])
        # Dữ liệu nhập từ nguồn ngoài lúc FK tắt mới có mã dạng BLOB.
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            "UPDATE plans SET price_vnd = ?, duration_months = ?,"
            " session_limit = ?, is_active = ? WHERE id = ?",
            (b"800000", b"3", b"10", b"true", plan["id"]))
        self.conn.execute(
            "UPDATE subscriptions SET member_id = ?, plan_id = ?,"
            " sessions_total = ?, sessions_used = ?,"
            " bonus_days_applied = ?, renewed_from_id = 'abc'"
            " WHERE id = ?",
            (str(member["id"]).encode(), str(plan["id"]).encode(),
             b"10", b"3", b"7", sub["id"]))
        self.conn.execute(
            "UPDATE invoices SET subscription_id = ?"
            " WHERE subscription_id = ?",
            (str(sub["id"]).encode(), sub["id"]))
        self.conn.commit()
        self.reopen()

        listed_plan = services.list_plans(self.conn)[0]
        self.assertEqual(
            (listed_plan["price_vnd"], listed_plan["duration_months"],
             listed_plan["session_limit"], listed_plan["is_active"]),
            (800000, 3, 10, 1))
        self.assertEqual(
            services.get_plan(self.conn, plan["id"])["price_vnd"], 800000)
        listed = services.list_subscriptions(self.conn, member["id"])
        json.dumps(listed)
        self.assertEqual(listed[0]["member_name"], member["full_name"])
        self.assertEqual(
            (listed[0]["sessions_total"], listed[0]["sessions_used"],
             listed[0]["bonus_days_applied"], listed[0]["renewed_from_id"]),
            (10, 3, 7, None))
        self.assertIsNotNone(
            services.get_member(self.conn, member["id"])["active_subscription"])
        with self.assertRaises(services.GymError):
            services.delete_plan(self.conn, plan["id"])

        services.cancel_subscription(self.conn, sub["id"], {})
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # Hủy tìm đúng hóa đơn qua mã blob đã chuẩn hóa: phần chưa dùng
        # 7/10 buổi trừ nợ, còn nợ đúng phần đã dùng 3/10.
        self.assertEqual(invoice["debt_vnd"], 240000)

    def test_garbage_bonus_days_do_not_crash_notifications(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.conn.execute(
            "UPDATE subscriptions SET end_date = ?,"
            " bonus_days_applied = 'abc' WHERE id = ?",
            (day(3), sub["id"]))
        self.conn.commit()
        self.reopen()

        items = services.get_notifications(self.conn)

        self.assertTrue(any(item["kind"] == "expiring" for item in items))
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])
            ["bonus_days_applied"], 0)


if __name__ == "__main__":
    unittest.main()
