"""Vòng rà soát 11: ngày test ghi cứng hỏng theo lịch + lỗi nửa đêm + các luồng còn sót.

G1 — lượt vào 23:58, quét ra 00:01 bị coi là "quên check-out hôm trước":
close_stale_open_checkin đóng lượt cũ rồi mở lượt mới thay vì check-out.
Sửa: chỉ tự đóng lượt cũ khi đã quá 30 phút (giờ ân hạn).
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import services
from app.db import init_db


class StaleCheckinGraceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _member_with_plan(self, phone: str) -> dict:
        member = services.create_member(self.conn, {"full_name": "Nửa Đêm", "phone": phone, "face_external_id": f"FACE-{phone}"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        return member

    def _backdate_checkin(self, checkin_id: int, minutes_ago: int) -> str:
        utc = (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute("UPDATE checkins SET checkin_at = ? WHERE id = ?", (utc, checkin_id))
        self.conn.commit()
        return utc

    def test_fresh_checkin_not_auto_closed_across_day_boundary(self) -> None:
        """Lượt vào mới 2 phút mà đã qua ngày: không được tự đóng."""
        member = self._member_with_plan("0900001101")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001101"})
        self.assertEqual(first["action"], "checkin")
        self._backdate_checkin(first["checkin"]["id"], 2)
        tomorrow = (services.today() + timedelta(days=1)).isoformat()
        services.close_stale_open_checkin(self.conn, member["id"], event_day=services.parse_date(tomorrow))
        row = self.conn.execute("SELECT checkout_at FROM checkins WHERE id = ?", (first["checkin"]["id"],)).fetchone()
        self.assertIsNone(row["checkout_at"], "Lượt mới 2 phút không được tự đóng dù đã qua ngày")

    def test_forgotten_checkin_still_auto_closes(self) -> None:
        """Lượt quên vài giờ trước vẫn tự đóng cuối ngày địa phương của lượt đó."""
        member = self._member_with_plan("0900001102")
        first = services.face_scan(self.conn, {"external_member_id": "FACE-0900001102"})
        self.assertEqual(first["action"], "checkin")
        utc = self._backdate_checkin(first["checkin"]["id"], 180)  # 3 giờ trước
        tomorrow = (services.today() + timedelta(days=1)).isoformat()
        services.close_stale_open_checkin(self.conn, member["id"], event_day=services.parse_date(tomorrow))
        row = self.conn.execute("SELECT checkout_at FROM checkins WHERE id = ?", (first["checkin"]["id"],)).fetchone()
        self.assertIsNotNone(row["checkout_at"], "Lượt quên 3 giờ trước phải tự đóng")
        local_day = services._local_date_of(utc)
        expected = services._to_utc_text(f"{local_day} 23:59:59")
        self.assertEqual(str(row["checkout_at"]), expected, "Giờ đóng phải là 23:59:59 giờ địa phương của ngày lượt vào")


if __name__ == "__main__":
    unittest.main()


# --- Vòng 11, mục 3/6/8/9: gia hạn 2 lần, quét mặt song song, SePay 2 tab, mã mặt trùng ---

import json
import threading
from unittest.mock import patch


class RenewTwiceChainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_renew_queued_subscription_twice_in_a_row(self) -> None:
        """Mua 2 kỳ liên tiếp có chủ đích: gia hạn gói cũ rồi gia hạn tiếp gói mới xếp hàng."""
        member = services.create_member(self.conn, {"full_name": "Gia Hạn Kép", "phone": "0900001104"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 1})
        sub1 = services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        sub2 = services.renew_subscription(self.conn, sub1["id"], {})
        self.assertEqual(sub2["start_date"], (services.parse_date(sub1["end_date"]) + timedelta(days=1)).isoformat())
        sub3 = services.renew_subscription(self.conn, sub2["id"], {})
        self.assertEqual(sub3["start_date"], (services.parse_date(sub2["end_date"]) + timedelta(days=1)).isoformat())
        self.assertEqual(sub3["renewed_from_id"], sub2["id"])
        with self.assertRaises(services.GymError):
            services.renew_subscription(self.conn, sub1["id"], {})


class ConcurrentScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _run_threads(self, fn, count=8):
        results, errors = [], []
        barrier = threading.Barrier(count)

        def worker():
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(fn(conn))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return results, errors

    def test_eight_simultaneous_face_scans_make_one_checkin(self) -> None:
        """Máy quét gửi dồn + nhân viên bấm tay cùng lúc: chỉ 1 lượt vào, không 2."""
        member = services.create_member(self.conn, {"full_name": "Quét Dồn", "phone": "0900001105", "face_external_id": "FACE-DON"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})

        def scan(conn):
            return services.face_scan(conn, {"external_member_id": "FACE-DON"})

        results, errors = self._run_threads(scan)
        self.assertEqual(errors, [])
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM checkins WHERE member_id = ?", (member["id"],)).fetchone()
        self.assertEqual(rows["n"], 1, f"8 lần quét cùng lúc phải tạo đúng 1 lượt vào, kết quả: {[r['action'] for r in results]}")
        actions = [r["action"] for r in results]
        self.assertEqual(actions.count("checkin"), 1)
        self.assertEqual(actions.count("rejected"), 0, f"Lượt quét thua race không được ghi 'rejected' oan: {actions}")

    def test_face_scan_and_manual_checkin_race_makes_one_checkin(self) -> None:
        """Quét mặt và điểm danh tay cùng lúc cho 1 người: chỉ 1 lượt vào."""
        member = services.create_member(self.conn, {"full_name": "Quét Tay", "phone": "0900001106", "face_external_id": "FACE-TAY"})
        plan = services.create_plan(self.conn, {"price_vnd": 300000, "duration_months": 12})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})

        def work(conn, i):
            if i % 2 == 0:
                return services.face_scan(conn, {"external_member_id": "FACE-TAY"})
            return services.check_in(conn, {"member_id": member["id"], "source": "manual"})

        results, errors = [], []
        barrier = threading.Barrier(8)

        def worker(i):
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(work(conn, i))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM checkins WHERE member_id = ?", (member["id"],)).fetchone()
        self.assertEqual(rows["n"], 1, f"Quét mặt + tay cùng lúc phải tạo đúng 1 lượt vào, lỗi: {errors}")


class SepayConcurrentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def _invoice(self, price=500000):
        member = services.create_member(self.conn, {"full_name": "SePay Đôi", "phone": "0900001107"})
        plan = services.create_plan(self.conn, {"price_vnd": price, "duration_months": 1})
        services.create_subscription(self.conn, {"member_id": member["id"], "plan_id": plan["id"], "promotion_id": None})
        return services.list_invoices(self.conn, member["id"])[0]

    def _run_threads(self, fn, count=8):
        results, errors = [], []
        barrier = threading.Barrier(count)

        def worker():
            try:
                conn = init_db(self.db_path)
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
                return
            try:
                barrier.wait(timeout=10)
                results.append(fn(conn))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker) for _ in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return results, errors

    def _fake_resp(self, body: bytes):
        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        return FakeResp()

    def test_two_tabs_polling_sepay_record_partial_payment_once(self) -> None:
        """2 tab cùng hỏi SePay 1 giao dịch 200k trên hóa đơn nợ 500k: chỉ ghi 1 lần."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "token-test")
        self.conn.commit()
        fake = {"data": [{"amount_in": 200000, "transaction_content": invoice["code"], "reference_number": "REF-DOI"}]}
        body = json.dumps(fake).encode()
        with patch("app.services.urllib.request.urlopen", return_value=self._fake_resp(body)):
            results, errors = self._run_threads(lambda conn: services.check_sepay_payment(conn, invoice["id"]))
        self.assertEqual(errors, [], f"Không tab nào được báo lỗi oan: {errors}")
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM payments WHERE invoice_id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(rows["n"], 1, f"1 giao dịch SePay chỉ được ghi 1 lần, đã ghi {rows['n']} lần")
        paid = self.conn.execute("SELECT paid_vnd FROM invoices WHERE id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(paid["paid_vnd"], 200000)

    def test_webhook_retried_twice_records_once(self) -> None:
        """SePay gửi webhook 2 lần cùng 1 giao dịch: chỉ ghi 1 lần."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        payload = {"content": f"Thanh toan {invoice['code']}", "transferAmount": 200000, "id": "REF-WEB"}
        results, errors = self._run_threads(lambda conn: services.apply_sepay_webhook(conn, payload, "webhook-secret"))
        self.assertEqual(errors, [])
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM payments WHERE invoice_id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(rows["n"], 1, f"Webhook gửi lại chỉ được ghi 1 lần, đã ghi {rows['n']} lần")
    def test_two_different_transfers_without_ref_both_recorded(self) -> None:
        """2 lần chuyển khác nhau, không có mã giao dịch: phải ghi cả 2, không tính trùng."""
        invoice = self._invoice()
        services.set_setting(self.conn, "vietqr_sepay_token", "webhook-secret")
        self.conn.commit()
        first = services.apply_sepay_webhook(
            self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 200000}, "webhook-secret"
        )
        second = services.apply_sepay_webhook(
            self.conn, {"content": f"Thanh toan {invoice['code']}", "transferAmount": 150000}, "webhook-secret"
        )
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"], "Lần chuyển thứ 2 khác số tiền, không có mã thì không được tính trùng")
        rows = self.conn.execute("SELECT COUNT(*) AS n FROM payments WHERE invoice_id = ?", (invoice["id"],)).fetchone()
        self.assertEqual(rows["n"], 2)



class FaceCodeRaceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.conn = init_db(self.db_path)

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def test_two_members_same_face_code_at_once(self) -> None:
        """2 người cùng gắn 1 mã mặt cho 2 hội viên khác nhau cùng lúc: chỉ 1 được."""
        a = services.create_member(self.conn, {"full_name": "Mặt A", "phone": "0900001108"})
        b = services.create_member(self.conn, {"full_name": "Mặt B", "phone": "0900001109"})
        results, errors = [], []
        barrier = threading.Barrier(2)

        def worker(member_id):
            conn = init_db(self.db_path)
            try:
                barrier.wait(timeout=10)
                results.append(services.update_member(conn, member_id, {"face_external_id": "FACE-TRUNG"}))
            except Exception as exc:  # noqa: BLE001
                errors.append(str(exc))
            finally:
                conn.close()

        threads = [threading.Thread(target=worker, args=(a["id"],)), threading.Thread(target=worker, args=(b["id"],))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        rows = self.conn.execute(
            "SELECT COUNT(*) AS n FROM member_face_enrollments WHERE external_member_id = 'FACE-TRUNG' AND status = 'enrolled'"
        ).fetchone()
        self.assertEqual(rows["n"], 1, f"1 mã mặt chỉ gắn được cho 1 hội viên, đã gắn {rows['n']} lần (lỗi: {errors})")
        self.assertEqual(len(errors), 1, "Người thua phải báo trùng mã mặt")
