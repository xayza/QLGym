"""Vòng rà soát 186 — gói/đăng ký sâu lần mười hai (53/100 chuỗi 134–233).

Lỗi tái hiện trước khi sửa:
- D1 Hủy gói có ngày bắt đầu/kết thúc dạng rác đời cũ ("32/12/2026",
  "99/99/9999") báo lỗi "Ngày tháng không hợp lệ" thay vì hủy được:
  `_subscription_value_parts` (`app/services.py`) dùng `_safe_parse_date`
  rồi raise khi start/end là None. Gói kẹt vĩnh viễn: không hủy/đổi/
  chuyển được (chuyển cũng parse ngày), chỉ còn sửa tay DB. Nay ngày
  không đọc được coi như đã hết hạn như delete_plan vòng 81 (CJ5):
  hủy được, hoàn 0đ; đổi gói credit 0đ. Đổi gói ngày rác vẫn báo lỗi
  rõ ở bước tính ngày (cancel là lối thoát), khóa bằng guard.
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
        self.db_path = Path(self.tmp.name) / "audit186.db"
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
            "full_name": f"Member186 {self.seq}",
            "phone": f"090000186{self.seq:02d}"})

    def plan(self, months=1, price=300000, sessions=None, **kw):
        payload = {"name": f"{months} thang {self.seq}",
                   "price_vnd": price, "duration_months": months,
                   "session_limit": sessions, "description": "",
                   "is_active": True}
        payload.update(kw)
        self.seq += 1
        return services.create_plan(self.conn, payload)

    def sub(self, member_id, plan_id, start=None, **kw):
        payload = {"member_id": member_id, "plan_id": plan_id}
        if start is not None:
            payload["start_date"] = start
        payload.update(kw)
        return services.create_subscription(self.conn, payload)

    def invoice(self, sub_id):
        rows = services._invoices_for_subscriptions(self.conn, [sub_id])
        return max(rows, key=lambda r: r["id"]) if rows else None

    def pay(self, invoice_id, amount):
        return services.record_payment(
            self.conn, {"invoice_id": invoice_id,
                        "amount_vnd": amount, "method": "cash"},
            received_by=1)

    def garbage_dates(self, sub_id):
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?"
            " WHERE id = ?", ("32/12/2026", "99/99/9999", sub_id))
        self.conn.commit()


class GarbageDatesTest(_Base):
    """D1: hủy gói ngày rác đời cũ không kẹt, hoàn 0đ."""

    def test_cancel_garbage_dates_succeeds_no_refund(self):
        m = self.member()
        p = self.plan()
        s = self.sub(m["id"], p["id"])
        self.pay(self.invoice(s["id"])["id"], 300000)
        self.garbage_dates(s["id"])
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "test"}, user_id=1)
        self.assertEqual(got["status"], "cancelled")
        self.assertEqual(got["refund_vnd"], 0)

    def test_cancel_garbage_dates_unpaid_succeeds(self):
        m = self.member()
        p = self.plan()
        s = self.sub(m["id"], p["id"])
        self.garbage_dates(s["id"])
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "test"}, user_id=1)
        self.assertEqual(got["status"], "cancelled")
        self.assertEqual(got["refund_vnd"], 0)

    def test_change_garbage_dates_still_errors_cancel_is_escape(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        s = self.sub(m["id"], p1["id"])
        self.garbage_dates(s["id"])
        with self.assertRaises(services.GymError):
            services.change_subscription(
                self.conn, s["id"], {"plan_id": p2["id"]}, user_id=1)
        # Lối thoát là hủy (đã sửa ở D1), rồi đăng ký mới.
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "test"}, user_id=1)
        self.assertEqual(got["status"], "cancelled")


class CancelRefundTest(_Base):
    """Nhóm 4: hủy gói — hoàn phần chưa dùng, giữ nợ phần đã dùng."""

    def test_cancel_queued_full_refund(self):
        m = self.member()
        p = self.plan()
        s = self.sub(m["id"], p["id"],
                     start=(TODAY + timedelta(days=1)).isoformat())
        self.pay(self.invoice(s["id"])["id"], 300000)
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "test"}, user_id=1)
        self.assertEqual(got["refund_vnd"], 300000)

    def test_cancel_partial_payment_keeps_used_debt(self):
        m = self.member()
        p = self.plan()
        start = TODAY - timedelta(days=10)
        s = self.sub(m["id"], p["id"], start=start.isoformat())
        inv = self.invoice(s["id"])
        self.pay(inv["id"], 100000)
        used = services.subscription_used_value(
            self.conn, services.get_subscription(self.conn, s["id"]))
        unused = 300000 - used
        got = services.cancel_subscription(
            self.conn, s["id"], {"reason": "test"}, user_id=1)
        self.assertEqual(got["refund_vnd"], max(unused - 200000, 0))
        inv_after = services.get_invoice(self.conn, inv["id"])
        self.assertEqual(services.invoice_debt(inv_after),
                         max(200000 - unused, 0))

    def test_cancel_no_invoice(self):
        m = self.member()
        p = self.plan()
        self.conn.execute(
            "INSERT INTO subscriptions(member_id, plan_id, start_date,"
            " end_date, status) VALUES (?, ?, ?, ?, 'active')",
            (m["id"], p["id"], TODAY.isoformat(),
             (TODAY + timedelta(days=30)).isoformat()))
        self.conn.commit()
        sub_id = self.conn.execute(
            "SELECT id FROM subscriptions WHERE member_id = ?",
            (m["id"],)).fetchone()["id"]
        got = services.cancel_subscription(
            self.conn, sub_id, {"reason": "test"}, user_id=1)
        self.assertEqual(got["refund_vnd"], 0)
        self.assertEqual(got["status"], "cancelled")


class RenewChangeChainTest(_Base):
    """Nhóm 2: gia hạn/đổi gói xét đúng chuỗi xếp hàng."""

    def test_renew_after_queued_package(self):
        m = self.member()
        p1 = self.plan(months=1)
        p2 = self.plan(months=2)
        a = self.sub(m["id"], p1["id"],
                     start=(TODAY - timedelta(days=10)).isoformat())
        q = self.sub(m["id"], p2["id"])
        r = services.renew_subscription(self.conn, a["id"], {}, user_id=1)
        q_end = services.parse_date(services.get_subscription(
            self.conn, q["id"])["end_date"])
        self.assertEqual(services.parse_date(r["start_date"]),
                         q_end + timedelta(days=1))

    def test_change_queued_shorter_pulls_chain_no_gap(self):
        m = self.member()
        p1 = self.plan(months=1)
        p3 = self.plan(months=3)
        p6 = self.plan(months=6)
        a = self.sub(m["id"], p1["id"],
                     start=(TODAY - timedelta(days=10)).isoformat())
        q1 = self.sub(m["id"], p3["id"])
        q2 = self.sub(m["id"], p6["id"])
        new_q1 = services.change_subscription(
            self.conn, q1["id"], {"plan_id": p1["id"]}, user_id=1)
        q2_now = services.get_subscription(self.conn, q2["id"])
        new_end = services.parse_date(new_q1["end_date"])
        self.assertEqual(services.parse_date(q2_now["start_date"]),
                         new_end + timedelta(days=1))

    def test_change_started_longer_shifts_queued(self):
        m = self.member()
        p1 = self.plan(months=1)
        p3 = self.plan(months=3)
        a = self.sub(m["id"], p1["id"],
                     start=(TODAY - timedelta(days=10)).isoformat())
        q = self.sub(m["id"], p1["id"])
        new_a = services.change_subscription(
            self.conn, a["id"], {"plan_id": p3["id"]}, user_id=1)
        q_now = services.get_subscription(self.conn, q["id"])
        new_end = services.parse_date(new_a["end_date"])
        self.assertEqual(services.parse_date(q_now["start_date"]),
                         new_end + timedelta(days=1))

    def test_change_sessions_credit(self):
        m = self.member()
        p = self.plan(months=1, price=300000, sessions=10)
        p2 = self.plan(months=2, price=500000)
        s = self.sub(m["id"], p["id"])
        self.conn.execute(
            "UPDATE subscriptions SET sessions_used = 4 WHERE id = ?",
            (s["id"],))
        self.conn.commit()
        new = services.change_subscription(
            self.conn, s["id"], {"plan_id": p2["id"]}, user_id=1)
        self.assertEqual(self.invoice(new["id"])["credit_vnd"], 180000)

    def test_renew_limited_promo_still_blocked(self):
        # Guard chờ Sếp quyết (vòng 172): gia hạn dùng lại khuyến mại
        # giới hạn suất của gói cũ vẫn bị chặn theo luật đếm suất.
        m = self.member()
        p = self.plan(months=1)
        promo = services.create_promotion(self.conn, {
            "name": "KM1", "benefit_type": "bonus_days",
            "applies_to": "new_member", "bonus_days": 7,
            "usage_limit": 1,
            "start_date": (TODAY - timedelta(days=1)).isoformat(),
            "end_date": (TODAY + timedelta(days=30)).isoformat(),
            "is_active": True}, user_id=1)
        s = self.sub(m["id"], p["id"], promotion_id=promo["id"])
        self.assertEqual(s["promotion_id"], promo["id"])
        with self.assertRaises(services.GymError):
            services.renew_subscription(
                self.conn, s["id"], {"promotion_id": promo["id"]},
                user_id=1)


class FreezeVariantTest(_Base):
    """Nhóm 3: số ngày bảo lưu dạng biến thể."""

    def test_freeze_days_variants(self):
        m = self.member()
        p = self.plan(months=1)
        s = self.sub(m["id"], p["id"],
                     start=(TODAY - timedelta(days=5)).isoformat())
        got = services.freeze_subscription(
            self.conn, s["id"], {"days": "7"}, user_id=1)
        self.assertEqual(services.parse_date(got["frozen_until"]),
                         TODAY + timedelta(days=6))
        services.resume_subscription(self.conn, s["id"], user_id=1)
        got2 = services.freeze_subscription(
            self.conn, s["id"], {"days": 7.0}, user_id=1)
        self.assertIsNotNone(got2["frozen_until"])
        services.resume_subscription(self.conn, s["id"], user_id=1)
        for bad in ("7.5", True, "７", 0, "0", -3):
            with self.assertRaises(services.GymError, msg=f"days={bad!r}"):
                services.freeze_subscription(
                    self.conn, s["id"], {"days": bad}, user_id=1)


class TransferFreezeTest(_Base):
    """Nhóm 5: chuyển nhượng giữ cửa sổ bảo lưu dạng biến thể."""

    def _frozen_sub(self, member_id, plan_id):
        s = self.sub(member_id, plan_id,
                     start=(TODAY - timedelta(days=5)).isoformat())
        services.freeze_subscription(self.conn, s["id"], {"days": 7},
                                     user_id=1)
        return s

    def test_transfer_frozen_vietnamese_columns(self):
        seller = self.member()
        buyer = self.member()
        p = self.plan(months=1)
        s = self._frozen_sub(seller["id"], p["id"])
        day_from = TODAY
        day_until = TODAY + timedelta(days=6)
        vn_from = (f"{day_from.day:02d} tháng {day_from.month:02d} "
                   f"năm {day_from.year}")
        vn_until = (f"{day_until.day:02d} tháng {day_until.month:02d} "
                    f"năm {day_until.year}")
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?", (vn_from, vn_until, s["id"]))
        self.conn.execute(
            "UPDATE subscription_freezes SET frozen_from = ?,"
            " frozen_until = ? WHERE subscription_id = ?",
            (vn_from, vn_until, s["id"]))
        self.conn.commit()
        services.transfer_subscription(
            self.conn, s["id"], {"to_member_id": buyer["id"]}, user_id=1)
        until = services._current_freeze_until(
            services.get_subscription(self.conn, s["id"]), self.conn)
        self.assertEqual(until, day_until)

    def test_transfer_freeze_history_only(self):
        seller = self.member()
        buyer = self.member()
        p = self.plan(months=1)
        s = self._frozen_sub(seller["id"], p["id"])
        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = NULL,"
            " frozen_until = NULL WHERE id = ?", (s["id"],))
        self.conn.commit()
        services.transfer_subscription(
            self.conn, s["id"], {"to_member_id": buyer["id"]}, user_id=1)
        until = services._current_freeze_until(
            services.get_subscription(self.conn, s["id"]), self.conn)
        self.assertEqual(until, TODAY + timedelta(days=6))


class PlanVariantTest(_Base):
    """Nhóm 1: tên/mô tả đo sau chuẩn hóa, version lạc quan."""

    def test_name_desc_measured_after_nfkc(self):
        p = self.plan(months=1, name="ﬁ" * 50)  # nở thành 100 ký tự
        self.assertEqual(len(p["name"]), 100)
        with self.assertRaises(services.GymError):
            self.plan(months=2, name="ﬁ" * 51)
        p2 = self.plan(months=3, description="ﬁ" * 500)
        self.assertEqual(len(p2["description"]), 1000)
        with self.assertRaises(services.GymError):
            self.plan(months=4, description="ﬁ" * 501)

    def test_update_version_decimal_string(self):
        p = self.plan(months=1)
        got = services.update_plan(
            self.conn, p["id"],
            {"price_vnd": 310000,
             "expected_version": f"{p['version']}.0"}, user_id=1)
        self.assertEqual(got["price_vnd"], 310000)
        with self.assertRaises(services.GymError):
            services.update_plan(
                self.conn, p["id"],
                {"price_vnd": 320000, "expected_version": "２"}, user_id=1)


class StartDateVariantTest(_Base):
    """Nhóm 6: ngày bắt đầu dạng tên tháng/Việt kèm giờ GMT+7."""

    def test_start_date_month_name_and_vietnamese_gmt(self):
        day = TODAY - timedelta(days=5)
        m = self.member()
        p = self.plan(months=1)
        s = self.sub(m["id"], p["id"],
                     start=day.strftime("%d %b %Y") + " 10:00 GMT+7")
        self.assertEqual(services.parse_date(s["start_date"]), day)
        m2 = self.member()
        p2 = self.plan(months=2)
        s2 = self.sub(m2["id"], p2["id"],
                      start=f"{day.day:02d} tháng {day.month:02d} năm "
                      f"{day.year} 10:00 GMT+7")
        self.assertEqual(services.parse_date(s2["start_date"]), day)
        with self.assertRaises(services.GymError):
            self.sub(self.member()["id"], self.plan(months=3)["id"],
                     start="10 Dec 2026 10:00 GMT+24:00")


if __name__ == "__main__":
    unittest.main()
