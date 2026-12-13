"""Vòng rà soát 171 — gói tập/đăng ký vòng đời sâu lần mười một (38/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- K1 Hủy/chuyển gói đang bảo lưu chỉ kéo chuỗi xếp hàng về theo số ngày
  CÒN LẠI của cửa sổ bảo lưu, không phải toàn bộ độ dời chuỗi đã chịu:
  bảo lưu 14 ngày từ 10 ngày trước, hủy lúc còn 4 ngày thì gói xếp hàng
  vẫn trễ 10 ngày so với vị trí gốc (dù chú thích trong code nói chuỗi
  "phải về vị trí gốc"). `_shift_contiguous_queued_back` nhận `remaining`
  làm ngân sách kéo về. Cùng lỗi ở cả `cancel_subscription` và
  `transfer_subscription`. Đợt bảo lưu–mở sớm–bảo lưu lại và đợt đổi gói
  khi đang bảo lưu rồi bảo lưu gói mới cũng về thiếu vì ngân sách chỉ
  tính cửa sổ hiện tại.
- K2 Hủy/chuyển gói đổi từ gói cũ không thấy lượt mở trong phòng mang mã
  gói cũ: hội viên check-in dưới gói A rồi đổi sang gói B thì lượt mở
  vẫn mang subscription_id của A; hủy B chỉ đóng lượt mang mã B nên
  người kẹt trong phòng, chuyển B thì lọt qua chặn "đang trong phòng"
  dù người đang tập dưới gói của chuỗi đó. Hủy gói xếp hàng mua riêng
  thì vẫn phải giữ lượt mở (không đóng oan).
- K3 Kẹp an toàn đi kèm K1: gói xếp hàng mua trong lúc bảo lưu dài mà
  kéo về đúng vị trí gốc (đã ở quá khứ) thì hết hạn ngay, mất cả gói
  đã trả tiền — kéo về không được đẩy ngày bắt đầu xuống quá khứ.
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
        self.db_path = Path(self.tmp.name) / "audit171.db"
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
            "full_name": f"Member171 {self.seq}",
            "phone": f"090000171{self.seq}",
        }
        payload.update(extra)
        return services.create_member(self.conn, payload)

    def plan(self, months=1, price=300000, sessions=None):
        # Gói trùng thời hạn + số buổi bị chặn nên mỗi gói dùng một
        # thời hạn khác nhau trong cùng một DB test.
        return services.create_plan(self.conn, {
            "name": f"{months} thang", "price_vnd": price,
            "duration_months": months, "session_limit": sessions,
            "description": "", "is_active": True})

    def started_subscription(self, member_id, plan_id, start=None):
        payload = {"member_id": member_id, "plan_id": plan_id}
        if start is not None:
            payload["start_date"] = start
        return services.create_subscription(self.conn, payload)

    def shift_window_back(self, sub_id, days_back, length):
        """Giả lập cửa sổ bảo lưu đã bắt đầu `days_back` ngày trước
        (vẫn còn hiệu lực hôm nay), giữ nguyên độ dài cửa sổ."""
        new_from = (TODAY - timedelta(days=days_back)).isoformat()
        new_until = (
            TODAY - timedelta(days=days_back) + timedelta(days=length - 1)
        ).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from=?, frozen_until=?"
            " WHERE id=?", (new_from, new_until, sub_id))
        self.conn.execute(
            "UPDATE subscription_freezes SET frozen_from=?, frozen_until=?"
            " WHERE subscription_id=?", (new_from, new_until, sub_id))
        self.conn.commit()

    def frozen_pair(self, freeze_days=14, window_back=10):
        """Hội viên có gói A đang chạy + gói B xếp hàng, A bảo lưu
        `freeze_days` ngày với cửa sổ đã bắt đầu `window_back` ngày
        trước. Trả (member, A, B, ngày bắt đầu gốc của B)."""
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=20)).isoformat())
        sub_b = self.started_subscription(member["id"], plan_b["id"])
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": freeze_days}, user_id=1)
        self.shift_window_back(sub_a["id"], window_back, freeze_days)
        return member, sub_a, sub_b, sub_b["start_date"]


class CancelFrozenChainTest(_Base):
    """K1: hủy gói đang bảo lưu kéo chuỗi xếp hàng về vị trí gốc."""

    def test_cancel_frozen_plan_returns_chain_to_original(self):
        member, sub_a, sub_b, orig_start = self.frozen_pair()
        services.cancel_subscription(
            self.conn, sub_a["id"], {"reason": "huy K1"}, user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], orig_start)
        self.assertEqual(after["queue_shift_days"], 0)

    def test_cancel_frozen_plan_on_freeze_day_returns_chain(self):
        member, sub_a, sub_b, orig_start = self.frozen_pair(window_back=0)
        services.cancel_subscription(
            self.conn, sub_a["id"], {"reason": "huy K1b"}, user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], orig_start)

    def test_cancel_after_freeze_resume_freeze_returns_chain(self):
        # K4a: bảo lưu 14 ngày -> mở sớm ngay -> bảo lưu lại 7 ngày
        # (cửa sổ đã bắt đầu 4 ngày trước) -> hủy: chuỗi về gốc.
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=20)).isoformat())
        sub_b = self.started_subscription(member["id"], plan_b["id"])
        orig_start = sub_b["start_date"]
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": 14}, user_id=1)
        services.resume_subscription(self.conn, sub_a["id"], user_id=1)
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": 7}, user_id=1)
        self.shift_window_back(sub_a["id"], 4, 7)
        services.cancel_subscription(
            self.conn, sub_a["id"], {"reason": "huy K4a"}, user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], orig_start)

    def test_cancel_after_change_while_frozen_returns_chain(self):
        # K4b: đổi gói khi đang bảo lưu rồi bảo lưu gói mới, hủy gói
        # mới: chuỗi về gốc (độ dời gồm cả bảo lưu của gói trước).
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=20)).isoformat())
        sub_b = self.started_subscription(member["id"], plan_b["id"])
        orig_start = sub_b["start_date"]
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": 14}, user_id=1)
        new_sub = services.change_subscription(
            self.conn, sub_a["id"], {"plan_id": plan_b["id"]}, user_id=1)
        services.freeze_subscription(
            self.conn, new_sub["id"], {"days": 7}, user_id=1)
        self.shift_window_back(new_sub["id"], 5, 7)
        services.cancel_subscription(
            self.conn, new_sub["id"], {"reason": "huy K4b"}, user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], orig_start)

    def test_cancel_long_frozen_plan_caps_queued_start_at_today(self):
        # K3: bảo lưu dài, vị trí gốc của gói xếp hàng đã ở quá khứ
        # thì gói bắt đầu hôm nay, không hết hạn ngay. Dữ liệu dựng
        # trực tiếp như dữ liệu đời cũ: gói A bắt đầu 100 ngày trước,
        # hạn tự nhiên đã qua, hạn kéo dài ròng 180 ngày do bảo lưu,
        # cửa sổ hiện tại 90 ngày bao phủ hôm nay.
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=100)).isoformat())
        natural_end = date.fromisoformat(sub_a["end_date"])
        extended_end = natural_end + timedelta(days=180)
        window_from = TODAY - timedelta(days=50)
        window_until = TODAY + timedelta(days=39)
        self.conn.execute(
            "UPDATE subscriptions SET end_date=?, frozen_from=?,"
            " frozen_until=? WHERE id=?",
            (extended_end.isoformat(), window_from.isoformat(),
             window_until.isoformat(), sub_a["id"]))
        self.conn.execute(
            "INSERT INTO subscription_freezes(subscription_id, member_id,"
            " frozen_from, frozen_until) VALUES (?,?,?,?)",
            (sub_a["id"], member["id"], window_from.isoformat(),
             window_until.isoformat()))
        self.conn.commit()
        sub_b = self.started_subscription(
            member["id"], plan_b["id"],
            start=(extended_end + timedelta(days=1)).isoformat())
        services.cancel_subscription(
            self.conn, sub_a["id"], {"reason": "huy K5"}, user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], TODAY.isoformat())
        self.assertGreater(
            date.fromisoformat(after["end_date"]), TODAY)

    def test_resume_still_returns_chain_and_plain_cancel_keeps_it(self):
        # K4d (khóa hành vi): mở bảo lưu sớm vẫn kéo chuỗi về gốc;
        # hủy gói không bảo lưu, chuỗi chưa từng dời thì không đổi.
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=20)).isoformat())
        sub_b = self.started_subscription(member["id"], plan_b["id"])
        orig_start = sub_b["start_date"]
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": 14}, user_id=1)
        services.resume_subscription(self.conn, sub_a["id"], user_id=1)
        after_resume = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after_resume["start_date"], orig_start)
        services.cancel_subscription(
            self.conn, sub_a["id"], {"reason": "huy K4d"}, user_id=1)
        after_cancel = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after_cancel["start_date"], orig_start)


class TransferFrozenChainTest(_Base):
    """K1 ở đường chuyển nhượng: chuỗi của người bán về vị trí gốc."""

    def test_transfer_frozen_plan_returns_seller_chain(self):
        seller = self.member()
        buyer = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            seller["id"], plan_a["id"],
            start=(TODAY - timedelta(days=20)).isoformat())
        sub_b = self.started_subscription(seller["id"], plan_b["id"])
        orig_start = sub_b["start_date"]
        services.freeze_subscription(
            self.conn, sub_a["id"], {"days": 14}, user_id=1)
        self.shift_window_back(sub_a["id"], 10, 14)
        services.transfer_subscription(
            self.conn, sub_a["id"], {"to_member_id": buyer["id"]},
            user_id=1)
        after = services.get_subscription(self.conn, sub_b["id"])
        self.assertEqual(after["start_date"], orig_start)
        self.assertEqual(after["queue_shift_days"], 0)


class ChangedChainCheckinTest(_Base):
    """K2: lượt mở trong phòng theo chuỗi đổi gói khi hủy/chuyển."""

    def _checked_in_after_change(self):
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=5)).isoformat())
        services.check_in(self.conn, {"member_id": member["id"]}, user_id=1)
        new_sub = services.change_subscription(
            self.conn, sub_a["id"], {"plan_id": plan_b["id"]}, user_id=1)
        return member, new_sub

    def test_cancel_changed_plan_closes_checkin_from_old_plan(self):
        member, new_sub = self._checked_in_after_change()
        self.assertEqual(
            len(services._due_open_checkins(self.conn, member["id"])), 1)
        services.cancel_subscription(
            self.conn, new_sub["id"], {"reason": "huy K2"}, user_id=1)
        self.assertEqual(
            services._due_open_checkins(self.conn, member["id"]), [])

    def test_transfer_changed_plan_blocked_while_inside(self):
        member, new_sub = self._checked_in_after_change()
        buyer = self.member()
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, new_sub["id"], {"to_member_id": buyer["id"]},
                user_id=1)
        self.assertEqual(
            len(services._due_open_checkins(self.conn, member["id"])), 1)

    def test_cancel_separate_queued_plan_keeps_open_checkin(self):
        # K2d (khóa hành vi): hủy gói xếp hàng mua riêng khi đang
        # trong phòng dưới gói hiện tại thì lượt mở còn nguyên.
        member = self.member()
        plan_a = self.plan(1)
        plan_b = self.plan(2)
        sub_a = self.started_subscription(
            member["id"], plan_a["id"],
            start=(TODAY - timedelta(days=5)).isoformat())
        queued = self.started_subscription(member["id"], plan_b["id"])
        services.check_in(self.conn, {"member_id": member["id"]}, user_id=1)
        services.cancel_subscription(
            self.conn, queued["id"], {"reason": "huy goi xep hang"},
            user_id=1)
        self.assertEqual(
            len(services._due_open_checkins(self.conn, member["id"])), 1)


if __name__ == "__main__":
    unittest.main()
