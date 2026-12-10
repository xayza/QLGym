"""Vòng 21: tổ hợp nghiệp vụ chồng nhau (tặng ngày/bảo lưu/đổi gói, chuyển
nhượng, hủy xếp hàng + usage_limit, direction + buổi giới hạn, tập thử +
đăng ký, SePay lúc hóa đơn hủy, điểm danh tay + quét mặt song song,
sao lưu/xuất CSV phân quyền, admin tự hạ quyền)."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from app import services
from app.db import init_db

APP_DIR = Path(__file__).resolve().parent.parent


class Audit21Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test21.db"
        self.conn = init_db(self.db_path)
        self._phone = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, name="Hội Viên"):
        self._phone += 1
        return services.create_member(
            self.conn, {"full_name": name, "phone": f"09010021{self._phone:02d}"}
        )

    def plan(self, price=300000, months=1, sessions=None):
        payload = {"price_vnd": price, "duration_months": months}
        if sessions:
            payload["session_limit"] = sessions
        return services.create_plan(self.conn, payload)

    def invoice_of(self, member_id):
        return services.list_invoices(self.conn, member_id)[0]

    def pay(self, member_id, amount=None):
        invoice = self.invoice_of(member_id)
        return services.record_payment(
            self.conn,
            {"invoice_id": invoice["id"], "amount_vnd": amount or invoice["debt_vnd"]},
        )

    def bonus_promo(self, days=10):
        return services.create_promotion(
            self.conn,
            {"name": f"Tặng {days} ngày", "start_date": "2020-01-01",
             "end_date": "2999-12-31", "benefit_type": "bonus_days",
             "bonus_days": days, "applies_to": "new_member"},
        )


class BonusFreezeChangeTest(Audit21Base):
    def test_bonus_freeze_change_credit_counts_remaining_once(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(price=600000, months=3)
        self.bonus_promo(10)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.assertEqual(sub["bonus_days_applied"], 10)
        self.pay(member["id"])
        frozen = services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        start = services.parse_date(frozen["start_date"])
        end = services.parse_date(frozen["end_date"])
        total_days = (end - start).days + 1
        remaining = (end - services.today()).days + 1
        expected_credit = round(300000 * remaining / total_days)

        new = services.change_subscription(
            self.conn, sub["id"], {"plan_id": bigger["id"]}
        )
        invoice = self.invoice_of(member["id"])
        self.assertEqual(invoice["subscription_id"], new["id"])
        self.assertEqual(invoice["discount_vnd"], expected_credit)
        self.assertEqual(invoice["debt_vnd"], 600000 - expected_credit)
        # Đổi gói xong là hết bảo lưu của gói cũ, vào tập bằng gói mới được.
        self.assertEqual(services.get_member(self.conn, member["id"])["status"], "active")
        self.assertIsNotNone(services.check_in(self.conn, {"member_id": member["id"]})["id"])

    def test_cancel_bonus_plan_refund_by_remaining_share(self):
        member = self.member()
        plan = self.plan()
        self.bonus_promo(10)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.pay(member["id"])
        total_days = (
            services.parse_date(sub["end_date"]) - services.parse_date(sub["start_date"])
        ).days + 1
        expected_refund = 300000 - round(300000 * 1 / total_days)
        result = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(result["refund_vnd"], expected_refund)


class TransferComboTest(Audit21Base):
    def test_transfer_debt_sessions_and_old_member_scan(self):
        old = self.member("Người Cũ")
        target = self.member("Người Nhận")
        plan = self.plan(sessions=10)
        # Người nhận có hóa đơn cũ còn nợ (gói đã hết hạn hôm qua).
        old_sub = services.create_subscription(
            self.conn, {"member_id": target["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        yesterday = (services.today() - timedelta(days=1)).isoformat()
        self.conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ? WHERE id = ?",
            ((services.today() - timedelta(days=40)).isoformat(), yesterday, old_sub["id"]),
        )
        self.conn.commit()

        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        self.pay(old["id"], 100000)  # còn nợ 200k đi theo gói
        checkin = services.check_in(self.conn, {"member_id": old["id"]})
        services.check_out(self.conn, checkin["id"])

        services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": target["id"]}
        )
        self.assertEqual(services.get_member(self.conn, old["id"])["debt_vnd"], 0)
        # Nợ cũ 300k của người nhận + nợ 200k của gói chuyển nhượng.
        self.assertEqual(services.get_member(self.conn, target["id"])["debt_vnd"], 500000)
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 1)
        scan_old = services.face_scan(self.conn, {"external_member_id": old["code"]})
        self.assertEqual(scan_old["action"], "rejected")
        scan_new = services.face_scan(self.conn, {"external_member_id": target["code"]})
        self.assertEqual(scan_new["action"], "checkin")
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 2)

    def test_transfer_blocked_while_old_member_inside(self):
        old = self.member("Đang Trong Phòng")
        target = self.member("Người Nhận")
        plan = self.plan(sessions=10)
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        services.check_in(self.conn, {"member_id": old["id"]})
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub["id"], {"to_member_id": target["id"]}
            )
        # Gói vẫn của người cũ, chỉ 1 lượt mở.
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["member_id"], old["id"])
        open_count = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE checkout_at IS NULL"
        ).fetchone()[0]
        self.assertEqual(open_count, 1)

    def test_transfer_queued_future_non_overlapping_allowed(self):
        old = self.member("Chuyển Xếp Hàng")
        target = self.member("Đang Có Gói")
        plan = self.plan()
        queued = services.create_subscription(
            self.conn,
            {"member_id": old["id"], "plan_id": plan["id"], "promotion_id": None,
             "start_date": (services.today() + timedelta(days=40)).isoformat()},
        )
        services.create_subscription(
            self.conn, {"member_id": target["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        moved = services.transfer_subscription(
            self.conn, queued["id"], {"to_member_id": target["id"]}
        )
        self.assertEqual(moved["member_id"], target["id"])

    def test_transfer_current_overlapping_recipient_queued_blocked(self):
        old = self.member("Chuyển Gói Hiện Tại")
        target = self.member("Có Gói Xếp Hàng")
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": old["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        services.create_subscription(
            self.conn,
            {"member_id": target["id"], "plan_id": plan["id"], "promotion_id": None,
             "start_date": (services.today() + timedelta(days=10)).isoformat()},
        )
        with self.assertRaises(services.GymError):
            services.transfer_subscription(
                self.conn, sub["id"], {"to_member_id": target["id"]}
            )


class CancelQueuedPromoTest(Audit21Base):
    def test_cancel_queued_frees_usage_limit_for_renew_again(self):
        member = self.member()
        plan = self.plan()
        promo = services.create_promotion(
            self.conn,
            {"name": "Chỉ 1 suất", "start_date": "2020-01-01",
             "end_date": "2999-12-31", "benefit_type": "discount_percent",
             "discount_value": 10, "applies_to": "all", "usage_limit": 1},
        )
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        queued = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": promo["id"]}
        )
        services.cancel_subscription(self.conn, queued["id"], {})
        renewed = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": promo["id"]}
        )
        self.assertEqual(renewed["promotion_id"], promo["id"])
        self.assertEqual(self.invoice_of(member["id"])["discount_vnd"], 30000)


class DirectionSessionsTest(Audit21Base):
    def test_direction_checkout_does_not_consume_session(self):
        member = self.member()
        plan = self.plan(sessions=1)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        scan_in = services.face_scan(
            self.conn, {"external_member_id": member["code"], "direction": "checkin"}
        )
        self.assertEqual(scan_in["action"], "checkin")
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 1)
        # Hết buổi nhưng đang trong phòng: checkin nữa là duplicate, checkout đóng được.
        again = services.face_scan(
            self.conn, {"external_member_id": member["code"], "direction": "checkin"}
        )
        self.assertEqual(again["action"], "duplicate")
        out = services.face_scan(
            self.conn, {"external_member_id": member["code"], "direction": "checkout"}
        )
        self.assertEqual(out["action"], "checkout")
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 1)
        exhausted = services.face_scan(
            self.conn, {"external_member_id": member["code"], "direction": "checkin"}
        )
        self.assertEqual(exhausted["action"], "rejected")


class TrialComboTest(Audit21Base):
    def test_trial_then_register_same_day_new_member_promo_and_streak(self):
        member = self.member()
        plan = self.plan()
        self.bonus_promo(5)
        services.start_trial(self.conn, member["id"], days=1)
        trial_checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, trial_checkin["id"])
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"]}
        )
        self.assertEqual(sub["bonus_days_applied"], 5)
        sub_checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.check_out(self.conn, sub_checkin["id"])
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(detail["attendance"]["total_days"], 1)
        self.assertEqual(detail["attendance"]["total_visits"], 2)
        self.assertEqual(detail["attendance"]["current_streak_days"], 1)

    def test_trial_does_not_bypass_freeze(self):
        member = self.member()
        plan = self.plan()
        services.start_trial(self.conn, member["id"], days=30)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        services.freeze_subscription(self.conn, sub["id"], {"days": 10})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})
        scan = services.face_scan(self.conn, {"external_member_id": member["code"]})
        self.assertEqual(scan["action"], "rejected")

    def test_trial_does_not_revive_after_subscription_cancelled(self):
        member = self.member()
        plan = self.plan()
        services.start_trial(self.conn, member["id"], days=30)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        self.pay(member["id"])
        services.cancel_subscription(self.conn, sub["id"], {})
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})


class SepayCancelledInvoiceTest(Audit21Base):
    def _cancelled_invoice(self):
        member = self.member()
        plan = self.plan()
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        invoice = self.invoice_of(member["id"])
        services.record_payment(
            self.conn, {"invoice_id": invoice["id"], "amount_vnd": 100000}
        )
        services.set_setting(self.conn, "vietqr_sepay_token", "tok21")
        self.conn.commit()
        services.cancel_subscription(self.conn, sub["id"], {})
        return invoice

    def _unmatched_audits(self):
        return [
            row for row in services.list_audit_logs(self.conn)
            if row["action"] == "sepay_unmatched"
        ]

    def test_webhook_money_to_cancelled_invoice_audited_not_recorded(self):
        invoice = self._cancelled_invoice()
        result = services.apply_sepay_webhook(
            self.conn,
            {"content": invoice["code"], "transferAmount": 200000, "id": "TX21"},
            "tok21",
        )
        self.assertFalse(result["ok"])
        payments = self.conn.execute(
            "SELECT COUNT(*) FROM payments WHERE invoice_id = ?", (invoice["id"],)
        ).fetchone()[0]
        self.assertEqual(payments, 1, "tiền QR không được ghi vào hóa đơn đã hủy")
        audits = self._unmatched_audits()
        self.assertEqual(len(audits), 1, "tiền về hóa đơn hủy phải có nhật ký để lễ tân hoàn lại")
        self.assertIn(invoice["code"], audits[0]["detail"])

    def test_poll_money_to_cancelled_invoice_audited_not_recorded(self):
        invoice = self._cancelled_invoice()
        body = json.dumps({"data": [{
            "amount_in": 200000, "transaction_content": invoice["code"],
            "reference_number": "REF21",
        }]}).encode()

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        with patch("app.services.urllib.request.urlopen", return_value=FakeResp()):
            result = services.check_sepay_payment(self.conn, invoice["id"])
        self.assertFalse(result["paid"])
        payments = self.conn.execute(
            "SELECT COUNT(*) FROM payments WHERE invoice_id = ?", (invoice["id"],)
        ).fetchone()[0]
        self.assertEqual(payments, 1)
        self.assertEqual(len(self._unmatched_audits()), 1)


class ParallelCheckinTest(Audit21Base):
    def test_manual_and_face_scan_parallel_one_open(self):
        member = self.member()
        plan = self.plan(sessions=10)
        sub = services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        barrier = threading.Barrier(2)
        outcomes = []

        def manual():
            conn = init_db(self.db_path)
            try:
                barrier.wait()
                outcomes.append(("manual", services.check_in(conn, {"member_id": member["id"]})["id"]))
            except services.GymError as exc:
                outcomes.append(("manual-error", str(exc)))
            finally:
                conn.close()

        def face():
            conn = init_db(self.db_path)
            try:
                barrier.wait()
                outcomes.append(("face", services.face_scan(
                    conn, {"external_member_id": member["code"]})["action"]))
            finally:
                conn.close()

        threads = [threading.Thread(target=manual), threading.Thread(target=face)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        open_count = self.conn.execute(
            "SELECT COUNT(*) FROM checkins WHERE member_id = ? AND checkout_at IS NULL",
            (member["id"],),
        ).fetchone()[0]
        self.assertEqual(open_count, 1, outcomes)
        self.assertEqual(services.get_subscription(self.conn, sub["id"])["sessions_used"], 1)


class AdminComboTest(Audit21Base):
    def test_admin_self_demote_with_other_admin_and_password_kick(self):
        admin = self.conn.execute(
            "SELECT id FROM users WHERE username = 'admin'"
        ).fetchone()["id"]
        other = services.create_user(
            self.conn,
            {"username": "admin21", "password": "matkhau123",
             "full_name": "Admin 21", "role": "admin"},
            user_id=admin,
        )
        before = self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?", (admin,)
        ).fetchone()["session_version"]
        services.update_user(
            self.conn, admin, {"role": "staff"}, user_id=admin
        )
        after = self.conn.execute(
            "SELECT session_version, role FROM users WHERE id = ?", (admin,)
        ).fetchone()
        self.assertEqual(after["role"], "staff")
        self.assertEqual(after["session_version"], before + 1)

        staff = services.create_user(
            self.conn,
            {"username": "nv21", "password": "matkhau123",
             "full_name": "NV 21", "role": "staff"},
            user_id=other["id"],
        )
        before = self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?", (staff["id"],)
        ).fetchone()["session_version"]
        services.update_user(
            self.conn, staff["id"], {"password": "matkhaumoi123"},
            user_id=other["id"],
        )
        after = self.conn.execute(
            "SELECT session_version FROM users WHERE id = ?", (staff["id"],)
        ).fetchone()["session_version"]
        self.assertEqual(after, before + 1)
        with self.assertRaises(services.GymError):
            services.update_user(
                self.conn, other["id"], {"is_active": 0}, user_id=other["id"]
            )

    def test_staff_edit_member_while_inside_then_lock(self):
        member = self.member()
        plan = self.plan()
        services.create_subscription(
            self.conn, {"member_id": member["id"], "plan_id": plan["id"],
                        "promotion_id": None}
        )
        checkin = services.check_in(self.conn, {"member_id": member["id"]})
        services.update_member(
            self.conn, member["id"],
            {"full_name": "Tên Mới", "is_locked": 1}, user_id=1,
        )
        # Đang trong phòng vẫn check-out được dù vừa bị tạm khóa.
        closed = services.check_out(self.conn, checkin["id"])
        self.assertIsNotNone(closed["checkout_at"])
        with self.assertRaises(services.GymError):
            services.check_in(self.conn, {"member_id": member["id"]})


class BackupExportPermissionHttpTest(unittest.TestCase):
    PORT = 8771

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmp.name) / "http21.db"
        env = dict(os.environ)
        env["QLGYM_DB"] = str(cls.db_path)
        cls.proc = subprocess.Popen(
            [sys.executable, "run.py", "--port", str(cls.PORT), "--no-browser"],
            cwd=str(APP_DIR), env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.PORT}/", timeout=1)
                break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError("không khởi động được server test vòng 21")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def _request(self, method, path, token=None, body=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.PORT}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {token}"} if token else {})},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def _login(self, username, password):
        status, _h, data = self._request(
            "POST", "/api/login", body={"username": username, "password": password}
        )
        self.assertEqual(status, 200)
        return json.loads(data)["token"]

    def test_backup_admin_only_export_staff_ok_trainer_blocked(self):
        admin = self._login("admin", "admin123")
        for username, role in (("nv21http", "staff"), ("pt21http", "trainer")):
            status, _h, _d = self._request(
                "POST", "/api/users", token=admin,
                body={"username": username, "password": "matkhau123",
                      "full_name": username, "role": role},
            )
            self.assertEqual(status, 200)
        staff = self._login("nv21http", "matkhau123")
        trainer = self._login("pt21http", "matkhau123")

        self.assertEqual(self._request("GET", "/api/backup", token=staff)[0], 401)
        self.assertEqual(self._request("GET", "/api/backup", token=trainer)[0], 401)
        status, _h, body = self._request("GET", "/api/backup", token=admin)
        self.assertEqual(status, 200)
        backup_path = Path(self.tmp.name) / "downloaded.db"
        backup_path.write_bytes(body)
        check = sqlite3.connect(backup_path)
        try:
            self.assertEqual(
                check.execute("PRAGMA integrity_check").fetchone()[0], "ok"
            )
        finally:
            check.close()

        self.assertEqual(
            self._request("GET", "/api/reports/export?kind=members", token=staff)[0],
            200,
        )
        self.assertEqual(
            self._request("GET", "/api/reports/export?kind=members", token=trainer)[0],
            401,
        )


if __name__ == "__main__":
    unittest.main()
