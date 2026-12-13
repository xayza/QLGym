"""Vòng rà soát 156 — gói tập/đăng ký vòng đời sâu lần chín (23/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- FF1 Chuyển nhượng bỏ qua cửa sổ bảo lưu dạng tên tháng trong lịch
  sử subscription_freezes: transfer dùng _safe_parse_date trên dòng
  thô nên '11 Dec 2026' thành None, cửa sổ vẫn thuộc người bán —
  người bán giữ ngày nghỉ có phép, người mua mất ngày bảo lưu
  (cả cửa sổ đang chạy lẫn cửa sổ tương lai).
- FF6 Đổi gói khi đang bảo lưu không đóng cửa sổ bảo lưu của gói cũ
  (hủy gói thì đóng ở hôm qua): hội viên vừa đổi gói vừa được tính
  nghỉ có phép trong streak/at-risk dù gói mới đã chạy từ hôm nay;
  chuỗi gia hạn xếp hàng phía sau vẫn phải dời theo gói mới.

Đã kiểm chứng KHÔNG phải lỗi (quyết định đã chốt vòng 81 CJ5,
không sửa): xóa gói / đăng ký gói mới khi gói đang chạy có end_date
rác — chỉ ngày thật còn hiệu lực mới chặn, ngày rác không chặn để
khỏi kẹt vĩnh viễn; test_audit81_fixes đã khóa hành vi này.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit156.db"
        self.conn = init_db(self.db_path)
        self.seq = 0
        services.closing_event().clear()

    def tearDown(self) -> None:
        services.closing_event().clear()
        self.conn.close()
        self.tmp.cleanup()

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member156 {self.seq}",
            "phone": f"090000156{self.seq}",
        })

    def plan(self, months, price, sessions=None):
        payload = {"duration_months": months, "price_vnd": price}
        if sessions is not None:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def subscribe(self, member, plan):
        return services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })


def _month_name(value: date) -> str:
    return value.strftime("%d %b %Y")


class TransferFreezeWindowTest(_Base):
    def test_transfer_splits_month_name_freeze_window(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan(6, 1500000)
        sub = self.subscribe(seller, plan)
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 5})
        # Lịch sử bảo lưu chèn lúc app đang chạy ở dạng tên tháng.
        start = date.fromisoformat(frozen["frozen_from"])
        until = date.fromisoformat(frozen["frozen_until"])
        self.conn.execute(
            "UPDATE subscription_freezes SET frozen_from=?, frozen_until=?"
            " WHERE subscription_id=?",
            (_month_name(start), _month_name(until), sub["id"]),
        )
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=? WHERE id=?",
            (_month_name(start), _month_name(until), sub["id"]),
        )
        self.conn.commit()
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        self.assertEqual(moved["member_id"], buyer["id"])
        windows = services._freeze_windows(self.conn, [seller["id"], buyer["id"]])
        self.assertEqual(windows.get(seller["id"], []), [])
        self.assertEqual(windows.get(buyer["id"], []), [(start, until)])

    def test_transfer_reassigns_future_month_name_freeze_window(self):
        seller = self.member()
        buyer = self.member()
        plan = self.plan(6, 1500000)
        sub = self.subscribe(seller, plan)
        future_from = TODAY + timedelta(days=30)
        future_until = TODAY + timedelta(days=34)
        self.conn.execute(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (sub["id"], seller["id"], _month_name(future_from),
             _month_name(future_until)),
        )
        self.conn.commit()
        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        row = self.conn.execute(
            "SELECT member_id FROM subscription_freezes WHERE subscription_id=?",
            (sub["id"],),
        ).fetchone()
        self.assertEqual(row["member_id"], buyer["id"])


class CreateSubscriptionGarbageDateTest(_Base):
    def test_new_subscription_not_blocked_by_garbage_end_date(self):
        # Khóa hành vi đã chốt vòng 81 CJ5 cho đường đăng ký: gói đang
        # chạy có end_date rác không chặn đăng ký gói mới (chỉ ngày
        # thật còn hiệu lực mới xếp hàng/chồng chéo).
        member = self.member()
        plan1 = self.plan(1, 300000)
        plan2 = self.plan(3, 800000)
        first = self.subscribe(member, plan1)
        self.conn.execute(
            "UPDATE subscriptions SET end_date='not-a-date' WHERE id=?",
            (first["id"],),
        )
        self.conn.commit()
        second = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan2["id"],
            "promotion_id": None,
        })
        self.assertEqual(second["start_date"], TODAY.isoformat())


class ChangeFrozenSubscriptionTest(_Base):
    def test_change_closes_freeze_window_like_cancel(self):
        member = self.member()
        old_plan = self.plan(6, 1500000)
        new_plan = self.plan(3, 800000)
        sub = self.subscribe(member, old_plan)
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        changed = services.change_subscription(self.conn, sub["id"], {
            "plan_id": new_plan["id"], "promotion_id": None,
        })
        self.assertIsNone(changed.get("frozen_from"))
        self.assertIsNone(changed.get("frozen_until"))
        old = services.get_subscription(self.conn, sub["id"])
        self.assertEqual(old["status"], "changed")
        self.assertEqual(old.get("frozen_until"), YESTERDAY.isoformat())
        self.assertEqual(
            services._freeze_windows(self.conn, [member["id"]]).get(
                member["id"], []), [])

    def test_change_frozen_with_queued_renewal_keeps_chain(self):
        member = self.member()
        old_plan = self.plan(1, 300000)
        new_plan = self.plan(3, 800000)
        sub = self.subscribe(member, old_plan)
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        queued = services.renew_subscription(self.conn, sub["id"], {
            "promotion_id": None,
        })
        changed = services.change_subscription(self.conn, sub["id"], {
            "plan_id": new_plan["id"], "promotion_id": None,
        })
        after = services.get_subscription(self.conn, queued["id"])
        self.assertEqual(
            after["start_date"],
            (date.fromisoformat(changed["end_date"]) + timedelta(days=1))
            .isoformat())
        self.assertEqual(
            services._freeze_windows(self.conn, [member["id"]]).get(
                member["id"], []), [])


if __name__ == "__main__":
    unittest.main()
