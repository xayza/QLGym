"""Vòng 22: tác dụng phụ R1–R4 (chuyển nhượng/tập thử/SePay unmatched)
+ tổ hợp mới (đổi gói/bảo lưu/gia hạn khi xếp hàng, xóa hội viên)."""
from __future__ import annotations

import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from app import services
from app.db import init_db


class Audit22Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = init_db(Path(self.tmp.name) / "test22.db")
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội Viên"):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": f"09010022{self._phone:02d}"}
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def pay_all(self, member_id):
        invoice = services.list_invoices(self.conn, member_id)[0]
        if invoice["debt_vnd"]:
            services.record_payment(
                self.conn,
                {"invoice_id": invoice["id"], "amount_vnd": invoice["debt_vnd"]},
            )
        return invoice

    def make_open_yesterday(self, member_id):
        checkin = services.check_in(self.conn, {"member_id": member_id})
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE checkins SET checkin_at = ? WHERE id = ?",
            (services._to_utc_text(yesterday + " 10:00:00"), checkin["id"]),
        )
        self.conn.commit()
        return checkin


class StaleOpenCheckinTest(Audit22Base):
    """Lượt quên check-out hôm trước (quá ân hạn) phải tự đóng, không chặn
    oan chuyển nhượng/bảo lưu/xóa như lượt đang trong phòng thật."""

    def test_transfer_with_stale_open_checkin(self):
        old = self.member()
        target = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"]}
        )
        self.make_open_yesterday(old["id"])
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]}
        )
        self.assertEqual(moved["member_id"], target["id"])
        row = self.conn.execute("SELECT checkout_at FROM checkins").fetchone()
        self.assertIsNotNone(row["checkout_at"])

    def test_freeze_with_stale_open_checkin(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.make_open_yesterday(member["id"])
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 5})
        self.assertIsNotNone(frozen["frozen_until"])

    def test_delete_with_stale_open_checkin(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.pay_all(member["id"])
        self.make_open_yesterday(member["id"])
        services.cancel_subscription(self.conn, sub["id"], {})
        # Hủy gói tự check-out lượt thuộc gói; dựng lại lượt mở hôm qua
        # không thuộc gói nào (tập thử) để xét riêng đường xóa.
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "INSERT INTO checkins(member_id, subscription_id, source, result, checkin_at)"
            " VALUES (?, NULL, 'manual', 'accepted', ?)",
            (member["id"], services._to_utc_text(yesterday + " 10:00:00")),
        )
        self.conn.commit()
        self.assertTrue(services.delete_member(self.conn, member["id"])["ok"])


class DeleteMemberWithFuturePlanTest(Audit22Base):
    def test_delete_blocked_with_queued_plan(self):
        member = self.member()
        plan = self.plan()
        start = (services.today() + timedelta(days=10)).isoformat()
        services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"], "start_date": start},
        )
        self.pay_all(member["id"])
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])

    def test_delete_blocked_with_frozen_plan(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        self.pay_all(member["id"])
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])


class FreezeQueuedRenewalTest(Audit22Base):
    def test_freeze_shifts_queued_renewal_no_overlap(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        renewal = services.renew_subscription(self.conn, sub["id"], {})
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        shifted = services.get_subscription(self.conn, renewal["id"])
        self.assertGreater(shifted["start_date"], frozen["end_date"])
        # Thời lượng gói gia hạn giữ nguyên khi dời.
        self.assertEqual(
            (services.parse_date(shifted["end_date"]) - services.parse_date(shifted["start_date"])).days,
            (services.parse_date(renewal["end_date"]) - services.parse_date(renewal["start_date"])).days,
        )

    def test_resume_after_renew_while_frozen_no_gap(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        renewal = services.renew_subscription(self.conn, sub["id"], {})
        resumed = services.resume_subscription(self.conn, sub["id"])
        shifted = services.get_subscription(self.conn, renewal["id"])
        expected_start = (services.parse_date(resumed["end_date"]) + timedelta(days=1)).isoformat()
        self.assertEqual(shifted["start_date"], expected_start)

    def test_freeze_does_not_shift_distant_future_plan(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        start = (services.parse_date(sub["end_date"]) + timedelta(days=20)).isoformat()
        future = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "start_date": start, "promotion_id": None},
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        self.assertEqual(
            services.get_subscription(self.conn, future["id"])["start_date"], start
        )


class DashboardTrialConsistencyTest(Audit22Base):
    def test_dashboard_trials_only_when_status_trial(self):
        member = self.member()
        services.start_trial(self.conn, member["id"], 30)
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "frozen")
        self.assertEqual(services.list_members(self.conn)[0]["status"], "frozen")
        self.assertEqual(services.dashboard(self.conn)["trials"], [])
        kinds = [item["kind"] for item in services.get_notifications(self.conn)]
        self.assertNotIn("trial", kinds)

    def test_trial_queued_plan_starts_today_status_consistent(self):
        member = self.member()
        services.start_trial(self.conn, member["id"], 30)
        plan = self.plan()
        start = (services.today() + timedelta(days=5)).isoformat()
        sub = services.create_subscription(
            self.conn,
            {"member_id": member["id"], "plan_id": plan["id"],
             "start_date": start, "promotion_id": None},
        )
        # Trước ngày bắt đầu: tập thử còn hiệu lực ở cả 2 đường đọc.
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "trial")
        self.assertEqual(services.list_members(self.conn)[0]["status"], "trial")
        # Tới ngày bắt đầu: tập thử tắt, gói chạy.
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ? WHERE id = ?",
            (services.today().isoformat(), sub["id"]),
        )
        self.conn.commit()
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "active")
        self.assertEqual(services.list_members(self.conn)[0]["status"], "active")
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        self.assertEqual(checkin["subscription_id"], sub["id"])

    def test_restored_member_cannot_trial_again(self):
        member = self.member()
        services.start_trial(self.conn, member["id"], 1)
        self.conn.execute(
            "UPDATE members SET trial_until = ? WHERE id = ?",
            ((services.today() - timedelta(days=1)).isoformat(), member["id"]),
        )
        self.conn.commit()
        services.delete_member(self.conn, member["id"])
        services.restore_member(self.conn, member["id"])
        with self.assertRaises(services.GymError):
            services.start_trial(self.conn, member["id"], 1)


class TransferBoundaryTest(Audit22Base):
    def _transfer_with_recipient_window(self, rec_start_off, rec_end_off):
        old = self.member()
        target = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"]}
        )
        today = services.today()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            (today.isoformat(), (today + timedelta(days=30)).isoformat(), sub["id"]),
        )
        rec = services.create_subscription(
            self.conn,
            {"member_id": target["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            (
                (today + timedelta(days=rec_start_off)).isoformat(),
                (today + timedelta(days=rec_end_off)).isoformat(),
                rec["id"],
            ),
        )
        self.conn.commit()
        return services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]}
        )

    def test_recipient_plan_ends_day_before_ok(self):
        self.assertIsNotNone(self._transfer_with_recipient_window(-40, -1))

    def test_recipient_plan_ends_on_start_day_blocked(self):
        with self.assertRaises(services.GymError):
            self._transfer_with_recipient_window(-40, 0)

    def test_recipient_plan_starts_on_end_day_blocked(self):
        with self.assertRaises(services.GymError):
            self._transfer_with_recipient_window(30, 60)

    def test_recipient_plan_starts_day_after_end_ok(self):
        self.assertIsNotNone(self._transfer_with_recipient_window(31, 60))

    def test_cancelled_recipient_plan_not_overlap(self):
        old = self.member()
        target = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"]}
        )
        rec = services.create_subscription(
            self.conn,
            {"member_id": target["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        services.cancel_subscription(self.conn, rec["id"], {})
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]}
        )
        self.assertEqual(moved["member_id"], target["id"])

    def test_transfer_queued_future_plan(self):
        old = self.member()
        target = self.member()
        plan = self.plan()
        start = (services.today() + timedelta(days=10)).isoformat()
        sub = services.create_subscription(
            self.conn,
            {"member_id": old["id"], "plan_id": plan["id"], "start_date": start},
        )
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]}
        )
        self.assertEqual(moved["start_date"], start)

    def test_transfer_to_locked_or_deleted_blocked(self):
        old = self.member()
        locked = self.member()
        deleted = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"]}
        )
        services.update_member(self.conn, locked["id"], {"is_locked": 1})
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub["id"], {"to_member_id": locked["id"]}
            )
        services.delete_member(self.conn, deleted["id"])
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub["id"], {"to_member_id": deleted["id"]}
            )

    def test_promotion_after_transfer_counts_recipient_package(self):
        old = self.member()
        target = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn,
            {"member_id": old["id"], "plan_id": plan["id"], "promotion_id": None},
        )
        services.transfer_subscription(self.conn, sub["id"], {"to_member_id": target["id"]})
        services.create_promotion(
            self.conn,
            {"name": "Gia hạn -10%", "start_date": "2020-01-01",
             "end_date": "2999-12-31", "benefit_type": "discount_percent",
             "discount_value": 10, "applies_to": "renewal"},
        )
        best = services.best_promotion(self.conn, plan["id"], target["id"])
        self.assertIsNotNone(best)
        self.assertEqual(best["name"], "Gia hạn -10%")


class SepayUnmatchedTest(Audit22Base):
    def _cancelled_invoice(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        invoice = services.list_invoices(self.conn, member["id"])[0]
        # Trả đủ rồi hủy: hóa đơn mới thật sự hủy (vòng 66: hủy gói chưa
        # trả đủ phần đã dùng thì hóa đơn còn nợ phần đã dùng, tiền vào
        # là thu nợ hợp lệ chứ không unmatched).
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": invoice["debt_vnd"]})
        services.cancel_subscription(self.conn, sub["id"], {})
        services.set_setting(self.conn, "vietqr_sepay_token", "tok")
        return invoice

    def test_poll_and_webhook_same_tx_one_audit(self):
        invoice = self._cancelled_invoice()

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps(
                    {"data": [{"id": 123, "amount_in": 50000,
                               "transaction_content": invoice["code"],
                               "transaction_date": "2026-12-08 10:00:00"}]}
                ).encode()

        with patch("app.services.urllib.request.urlopen", return_value=Resp()):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertEqual(result["paid"], False)
        self.assertTrue(result["cancelled"])
        services.apply_sepay_webhook(
            self.conn,
            {"content": invoice["code"], "transferAmount": 50000,
             "referenceCode": "123", "transactionDate": "2026-12-08 10:00:00"},
            "tok",
        )
        count = self.conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'sepay_unmatched'"
        ).fetchone()[0]
        self.assertEqual(count, 1)
        # Khoản unmatched không vào doanh thu báo cáo: doanh thu chỉ còn
        # phần đã dùng được giữ lại sau hủy gói.
        kept = services.list_invoices(self.conn, invoice["member_id"])[0]["paid_vnd"]
        self.assertEqual(services.report_summary(self.conn)["revenue_vnd"], kept)


class ChangeWhileInsideTest(Audit22Base):
    def test_change_plan_while_inside_checkout_then_checkin_new_plan(self):
        member = self.member()
        plan = self.plan(sessions=10)
        bigger = self.plan(price=600000, months=3, sessions=20)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.pay_all(member["id"])
        services.check_in(self.conn, {"member_id": member["id"]})
        new = services.change_subscription(
            self.conn, sub["id"], {"plan_id": bigger["id"]}
        )
        out = services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "direction": "checkout"},
        )
        self.assertEqual(out["action"], "checkout")
        self.assertEqual(services.get_subscription(self.conn, new["id"])["sessions_used"], 0)
        back = services.face_scan(
            self.conn,
            {"external_member_id": member["code"], "direction": "checkin"},
        )
        self.assertEqual(back["action"], "checkin")
        self.assertEqual(services.get_subscription(self.conn, new["id"])["sessions_used"], 1)


if __name__ == "__main__":
    unittest.main()
