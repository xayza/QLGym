"""Vòng rà soát 201 — gói/đăng ký sâu lần mười bốn (68/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa (probe ~/workspace/qlgym-audit201/probe201.py):
- A1 Nhiều cửa sổ bảo lưu chồng nhau cùng phủ hôm nay: mở bảo lưu/đổi/
  hủy chỉ đóng một cửa sổ (max theo ngày bắt đầu) nên gói vẫn "đang bảo
  lưu" sau khi đã mở/đổi/hủy, mở tiếp trừ hạn lần hai.
- A2 Status đăng ký đời cũ 'canceled' (một chữ l) không được coi đã hủy
  như hóa đơn vòng 143: gia hạn/đổi gói đã hủy được, hủy lại hoàn tiền
  lần hai; migration mở DB cũng giữ nguyên.
- A3 Đổi gói hiện tại/gói xếp hàng khi đã có gói gia hạn/xếp hàng phía
  sau: guard gia hạn chỉ xét renewed_from của gói cũ nên gia hạn gói
  thay thế tạo thêm gói thứ ba chồng chuỗi, bấm nhầm không bị chặn.
- A4 Chuỗi xếp hàng bị dời (bảo lưu gói trước/đổi gói dài hơn/mở bảo
  lưu sớm/chuyển nhượng gói xếp hàng đã bị dời) nhưng cửa sổ bảo lưu
  tương lai của chính gói xếp hàng đứng yên, lệch khỏi kỳ gói.
- A5 Cột frozen_from dạng rác + frozen_until tương lai: check-in coi
  đang bảo lưu nhưng mở bảo lưu báo "không đang bảo lưu" và bảo lưu
  tiếp được, cộng hạn hai lần; hủy/đổi/chuyển không kéo chuỗi về.
"""
from __future__ import annotations

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from app import services
from app.db import init_db

TODAY = date.today()


def day(offset: int) -> date:
    return TODAY + timedelta(days=offset)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit201.db"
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

    def member(self):
        self.seq += 1
        return services.create_member(self.conn, {
            "full_name": f"Member201 {self.seq}",
            "phone": f"090000201{self.seq:02d}"})

    def plan(self, months=1, price=300000, sessions=None):
        self.seq += 1
        return services.create_plan(self.conn, {
            "name": f"Plan201 {self.seq} {months}m", "price_vnd": price,
            "duration_months": months, "session_limit": sessions,
            "description": "", "is_active": True})

    def sub(self, member_id, plan_id, start=None):
        payload = {"member_id": member_id, "plan_id": plan_id,
                   "promotion_id": None}
        if start is not None:
            payload["start_date"] = start.isoformat()
        return services.create_subscription(self.conn, payload)

    def raw(self, sql, args=()):
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(sql, args)
        self.conn.commit()
        self.conn.execute("PRAGMA ignore_check_constraints = OFF")

    def invoice(self, sub_id):
        rows = services._invoices_for_subscriptions(self.conn, [sub_id])
        return max(rows, key=lambda r: r["id"]) if rows else None

    def pay(self, invoice_id, amount):
        return services.record_payment(
            self.conn, {"invoice_id": invoice_id, "amount_vnd": amount,
                        "method": "cash"}, received_by=1)

    def get(self, sub_id):
        return services.get_subscription(self.conn, sub_id)

    def overlapping_freeze(self):
        """Gói đang bảo lưu với hai cửa sổ chồng nhau phủ hôm nay."""
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        s = self.sub(m["id"], p1["id"], day(-10))
        end0 = services.parse_date(s["end_date"])
        self.raw(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?,"
            " end_date = ? WHERE id = ?",
            (day(-5).isoformat(), day(9).isoformat(),
             (end0 + timedelta(days=15)).isoformat(), s["id"]))
        for start, end in ((day(-5), day(9)), (day(-2), day(4))):
            self.raw(
                "INSERT INTO subscription_freezes"
                "(subscription_id, member_id, frozen_from, frozen_until)"
                " VALUES (?, ?, ?, ?)",
                (s["id"], m["id"], start.isoformat(), end.isoformat()))
        return m, p1, p2, s, end0


class OverlappingFreezeWindowsTest(_Base):
    def test_resume_closes_all_and_subtracts_once(self):
        m, _p1, _p2, s, end0 = self.overlapping_freeze()
        got = services.resume_subscription(self.conn, s["id"], user_id=1)
        # Còn 10 ngày bảo lưu (hôm nay..+9): trừ đúng 10, không trừ hai lần.
        self.assertEqual(services.parse_date(got["end_date"]),
                         end0 + timedelta(days=5))
        self.assertIsNone(
            services._current_freeze_until(self.get(s["id"]), self.conn))
        self.assertIsNotNone(services.active_subscription(self.conn, m["id"]))
        with self.assertRaises(services.GymError):
            services.resume_subscription(self.conn, s["id"], user_id=1)

    def test_change_closes_all_windows(self):
        _m, _p1, p2, s, _end0 = self.overlapping_freeze()
        services.change_subscription(
            self.conn, s["id"], {"plan_id": p2["id"]}, user_id=1)
        old = self.get(s["id"])
        self.assertEqual(old["status"], "changed")
        self.assertIsNone(
            services._current_freeze_until(old, self.conn))

    def test_cancel_closes_all_windows(self):
        _m, _p1, _p2, s, _end0 = self.overlapping_freeze()
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "x"}, user_id=1)
        self.assertEqual(got["status"], "cancelled")
        self.assertIsNone(
            services._current_freeze_until(self.get(s["id"]), self.conn))


class CanceledStatusTest(_Base):
    def canceled_sub(self, pay=False):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        s = self.sub(m["id"], p1["id"], day(-5))
        if pay:
            self.pay(self.invoice(s["id"])["id"], 300000)
        self.raw("UPDATE subscriptions SET status = 'canceled' WHERE id = ?",
                 (s["id"],))
        return m, p1, p2, s

    def test_status_normalized_and_listed_cancelled(self):
        m, _p1, _p2, s = self.canceled_sub()
        self.assertEqual(self.get(s["id"])["status"], "cancelled")
        listed = services.list_subscriptions(self.conn, m["id"])
        self.assertEqual(listed[0]["status"], "cancelled")
        self.assertIsNone(services.active_subscription(self.conn, m["id"]))

    def test_renew_and_change_blocked(self):
        _m, _p1, p2, s = self.canceled_sub()
        with self.assertRaises(services.GymError):
            services.renew_subscription(self.conn, s["id"], {}, user_id=1)
        with self.assertRaises(services.GymError):
            services.change_subscription(
                self.conn, s["id"], {"plan_id": p2["id"]}, user_id=1)

    def test_cancel_again_no_second_refund(self):
        _m, _p1, _p2, s = self.canceled_sub(pay=True)
        with self.assertRaises(services.GymError):
            services.cancel_subscription(
                self.conn, s["id"], {"reason": "x"}, user_id=1)
        refunds = self.conn.execute(
            "SELECT COUNT(*) AS n FROM refunds").fetchone()["n"]
        self.assertEqual(refunds, 0)

    def test_canceled_survives_reopen_as_cancelled(self):
        _m, _p1, _p2, s = self.canceled_sub()
        self.conn.close()
        self.conn = init_db(self.db_path)
        raw_status = self.conn.execute(
            "SELECT status FROM subscriptions WHERE id = ?",
            (s["id"],)).fetchone()["status"]
        self.assertEqual(raw_status, "cancelled")
        self.assertEqual(self.get(s["id"])["status"], "cancelled")


class RenewAfterChangeGuardTest(_Base):
    def test_renew_changed_current_blocked_by_queued_renewal(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        services.renew_subscription(self.conn, a["id"], {}, user_id=1)
        a2 = services.change_subscription(
            self.conn, a["id"], {"plan_id": p2["id"]}, user_id=1)
        with self.assertRaises(services.GymError):
            services.renew_subscription(self.conn, a2["id"], {}, user_id=1)

    def test_renew_queued_itself_still_allowed_after_change(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        b = services.renew_subscription(self.conn, a["id"], {}, user_id=1)
        services.change_subscription(
            self.conn, a["id"], {"plan_id": p2["id"]}, user_id=1)
        c = services.renew_subscription(self.conn, b["id"], {}, user_id=1)
        b_now = self.get(b["id"])
        self.assertEqual(
            services.parse_date(c["start_date"]),
            services.parse_date(b_now["end_date"]) + timedelta(days=1))

    def test_renew_changed_queued_blocked_by_next_queued(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        b = self.sub(m["id"], p1["id"])
        services.renew_subscription(self.conn, b["id"], {}, user_id=1)
        b2 = services.change_subscription(
            self.conn, b["id"], {"plan_id": p2["id"]}, user_id=1)
        with self.assertRaises(services.GymError):
            services.renew_subscription(self.conn, b2["id"], {}, user_id=1)

    def test_renew_changed_current_allowed_when_queued_cancelled(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        b = services.renew_subscription(self.conn, a["id"], {}, user_id=1)
        a2 = services.change_subscription(
            self.conn, a["id"], {"plan_id": p2["id"]}, user_id=1)
        services.cancel_subscription(
            self.conn, b["id"], {"reason": "x"}, user_id=1)
        c = services.renew_subscription(self.conn, a2["id"], {}, user_id=1)
        self.assertEqual(c["status"], "active")

    def test_renew_changed_current_allowed_when_queued_transferred(self):
        m = self.member()
        other = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        b = services.renew_subscription(self.conn, a["id"], {}, user_id=1)
        a2 = services.change_subscription(
            self.conn, a["id"], {"plan_id": p2["id"]}, user_id=1)
        services.transfer_subscription(
            self.conn, b["id"], {"to_member_id": other["id"]}, user_id=1)
        c = services.renew_subscription(self.conn, a2["id"], {}, user_id=1)
        self.assertEqual(c["status"], "active")


class QueuedFreezeWindowShiftTest(_Base):
    def queued_with_window(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"], day(-10))
        b = self.sub(m["id"], p1["id"])
        b_start = services.parse_date(b["start_date"])
        win = (b_start + timedelta(days=5), b_start + timedelta(days=11))
        self.raw(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (win[0].isoformat(), win[1].isoformat(), b["id"]))
        self.raw(
            "INSERT INTO subscription_freezes"
            "(subscription_id, member_id, frozen_from, frozen_until)"
            " VALUES (?, ?, ?, ?)",
            (b["id"], m["id"], win[0].isoformat(), win[1].isoformat()))
        return m, p1, p2, a, b, b_start, win

    def assert_window(self, sub_id, win):
        got = self.get(sub_id)
        self.assertEqual(got["frozen_from"], win[0].isoformat())
        self.assertEqual(got["frozen_until"], win[1].isoformat())
        history = services._freeze_windows_by_subscription(
            self.conn).get(sub_id, [])
        self.assertEqual(history, [win])

    def test_freeze_current_shifts_queued_window_then_resume_back(self):
        _m, _p1, _p2, a, b, b_start, win = self.queued_with_window()
        services.freeze_subscription(
            self.conn, a["id"], {"days": 10}, user_id=1)
        self.assertEqual(services.parse_date(self.get(b["id"])["start_date"]),
                         b_start + timedelta(days=10))
        self.assert_window(
            b["id"], (win[0] + timedelta(days=10),
                      win[1] + timedelta(days=10)))
        # Mở bảo lưu ngay hôm nay: chuỗi + cửa sổ về vị trí gốc.
        services.resume_subscription(self.conn, a["id"], user_id=1)
        self.assertEqual(services.parse_date(self.get(b["id"])["start_date"]),
                         b_start)
        self.assert_window(b["id"], win)

    def test_change_longer_shifts_queued_window(self):
        _m, _p1, p2, a, b, _b_start, win = self.queued_with_window()
        new_a = services.change_subscription(
            self.conn, a["id"], {"plan_id": p2["id"]}, user_id=1)
        b_now = self.get(b["id"])
        delta = (services.parse_date(b_now["start_date"])
                 - _b_start).days
        self.assertGreater(delta, 0)
        self.assertEqual(
            services.parse_date(b_now["start_date"]),
            services.parse_date(new_a["end_date"]) + timedelta(days=1))
        self.assert_window(
            b["id"], (win[0] + timedelta(days=delta),
                      win[1] + timedelta(days=delta)))

    def test_transfer_shifted_queued_restores_window(self):
        m, _p1, _p2, a, b, b_start, win = self.queued_with_window()
        other = self.member()
        services.freeze_subscription(
            self.conn, a["id"], {"days": 10}, user_id=1)
        moved = services.transfer_subscription(
            self.conn, b["id"], {"to_member_id": other["id"]}, user_id=1)
        self.assertEqual(services.parse_date(moved["start_date"]), b_start)
        self.assert_window(b["id"], win)


class GarbageFrozenFromTest(_Base):
    def garbage_frozen(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        s = self.sub(m["id"], p1["id"], day(-10))
        self.raw(
            "UPDATE subscriptions SET frozen_from = '32/12/2026',"
            " frozen_until = ? WHERE id = ?",
            (day(6).isoformat(), s["id"]))
        return m, p1, p2, s

    def test_recognized_as_frozen_everywhere(self):
        m, _p1, _p2, s = self.garbage_frozen()
        self.assertIsNone(services.active_subscription(self.conn, m["id"]))
        got = self.get(s["id"])
        self.assertEqual(got["frozen_from"], TODAY.isoformat())
        self.assertEqual(got["frozen_until"], day(6).isoformat())
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, s["id"], {"days": 5}, user_id=1)

    def test_resume_subtracts_remaining(self):
        _m, _p1, _p2, s = self.garbage_frozen()
        end0 = services.parse_date(s["end_date"])
        got = services.resume_subscription(self.conn, s["id"], user_id=1)
        self.assertEqual(services.parse_date(got["end_date"]),
                         end0 - timedelta(days=7))
        self.assertIsNone(
            services._current_freeze_until(self.get(s["id"]), self.conn))

    def test_cancel_pulls_queued_chain_back(self):
        m, p1, _p2, s = self.garbage_frozen()
        # Chuỗi xếp hàng đã bị bảo lưu dời ra sau hạn gói hiện tại.
        end0 = services.parse_date(s["end_date"])
        q = self.sub(m["id"], p1["id"], end0 + timedelta(days=8))
        self.raw(
            "UPDATE subscriptions SET queue_shift_days = 7 WHERE id = ?",
            (q["id"],))
        services.cancel_subscription(
            self.conn, s["id"], {"reason": "x"}, user_id=1)
        q_now = self.get(q["id"])
        self.assertEqual(services.parse_date(q_now["start_date"]),
                         end0 + timedelta(days=1))


class CalendarAndSessionsGuardTest(_Base):
    def test_month_end_calendar_rule(self):
        # Cộng tháng trừ 1 ngày, kẹp cuối tháng: 31/01 + 1 tháng -> 27/02
        # (năm thường), 31/12 + 1 tháng -> 30/01.
        self.assertEqual(
            services.subscription_end(date(2027, 1, 31), 1),
            date(2027, 2, 27))
        self.assertEqual(
            services.subscription_end(date(2026, 12, 31), 1),
            date(2027, 1, 30))
        self.assertEqual(
            services.subscription_end(date(2024, 2, 29), 12),
            date(2025, 2, 27))

    def test_sessions_exhausted_blocks_freeze_and_transfer(self):
        m = self.member()
        other = self.member()
        p = self.plan(months=1, sessions=10)
        s = self.sub(m["id"], p["id"], day(-5))
        self.raw("UPDATE subscriptions SET sessions_used = 10 WHERE id = ?",
                 (s["id"],))
        with self.assertRaises(services.GymError):
            services.freeze_subscription(
                self.conn, s["id"], {"days": 5}, user_id=1)
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, s["id"], {"to_member_id": other["id"]}, user_id=1)


if __name__ == "__main__":
    unittest.main()
