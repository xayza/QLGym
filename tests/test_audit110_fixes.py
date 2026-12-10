"""Vòng rà soát 110 — hội viên/hồ sơ sâu lần sáu.

DL1 deleted_at vô hình/'false'/0 và is_locked 'false' chèn lúc app đang
    chạy (hoặc còn sót sau migration) làm hội viên biến mất/khóa oan,
    SĐT được dùng lại cho người khác.
DL2 hồ sơ đời cũ raw (tên vô hình, mã/SĐT/email toàn giác, avatar
    javascript:, ngày sinh/tập thử dạng lạ, version toàn giác) trả
    nguyên văn qua list/get/detail; trial_until năm 2999 cho tập thử
    vô hạn dù app chỉ cấp tối đa 30 ngày.
DL3 chữ chứa surrogate lẻ vỡ UnicodeEncodeError thô thay vì lỗi thân
    thiện; mã hội viên/email toàn giác bị từ chối dù SĐT/mã mặt đã
    chuẩn hóa NFKC.
DL4 trạng thái đăng ký mặt/result lượt quét biến thể đời cũ: hồ sơ báo
    chờ quét mặt, mã mặt được gắn trùng cho người khác.
DL5 hồ sơ hiện lượt ra vào/quét mặt/thanh toán/mua hàng ghi ngày tương
    lai xa trong mục gần đây, đẩy lượt thật ra khỏi giới hạn hiển thị.
DL6 chỉ số cơ thể/đơn bán member_id toàn giác có số 0 đầu đời cũ không
    hiện trong hồ sơ.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import services
from app.db import init_db

TODAY = services.today()


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit110.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.seq += 1
        payload = {
            "full_name": f"Member110 {self.seq}",
            "phone": f"09000110{self.seq:02d}",
        }
        payload.update(kw)
        return services.create_member(self.conn, payload)

    def reopen(self):
        self.conn.close()
        self.conn = init_db(self.db_path)


class DeletedLockedVariantTest(_Base):
    def test_invisible_or_false_deleted_at_and_false_lock_are_not_deleted_or_locked(self):
        for deleted_at in ("\u200b", "false", 0):
            with self.subTest(deleted_at=deleted_at):
                member = self.member()
                self.conn.execute(
                    "UPDATE members SET deleted_at = ?, is_locked = 'false'"
                    " WHERE id = ?",
                    (deleted_at, member["id"]),
                )
                self.conn.commit()
                got = services.get_member(self.conn, member["id"])
                self.assertNotEqual(got["status"], "deleted")
                self.assertNotEqual(got["status"], "locked")
                self.assertEqual(got["is_locked"], 0)
                self.assertIsNone(got["deleted_at"])
                listed = {m["id"]: m for m in services.list_members(self.conn)}
                self.assertIn(member["id"], listed)
                self.assertEqual(listed[member["id"]]["status"], got["status"])
                with self.assertRaises(services.GymError):
                    services.create_member(self.conn, {
                        "full_name": "Trung So",
                        "phone": member["phone"],
                    })
                with self.assertRaises(services.GymError):
                    services.restore_member(self.conn, member["id"])

    def test_migration_clears_invisible_or_false_deleted_at(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET deleted_at = '\u200b' WHERE id = ?",
            (member["id"],),
        )
        self.conn.commit()
        self.reopen()
        row = self.conn.execute(
            "SELECT deleted_at FROM members WHERE id = ?",
            (member["id"],),
        ).fetchone()
        self.assertIsNone(row["deleted_at"])
        self.assertEqual(
            services.get_member(self.conn, member["id"])["id"], member["id"])


class RawProfileVariantTest(_Base):
    def test_enrich_normalizes_raw_legacy_profile_fields(self):
        member = self.member()
        self.conn.execute(
            """
            UPDATE members
            SET full_name = ?, code = ?, phone = ?, email = ?,
                gender = ?, address = ?, note = ?, avatar_path = ?,
                birth_date = ?, trial_until = ?, version = ?,
                is_locked = 'false'
            WHERE id = ?
            """,
            (
                "\u200b", " ＨＶ9001 ", "+84 900011001",
                "Ａ＠example.com", " Ｎａｍ ", " Ｈａ Ｎｏｉ ",
                "ghi\u200bchu", "javascript:alert(1)",
                "09/12/1990", "2999-01-01", "３", member["id"],
            ),
        )
        self.conn.commit()
        for got in (
            services.get_member(self.conn, member["id"]),
            {m["id"]: m for m in services.list_members(self.conn)}[member["id"]],
            services.member_detail(self.conn, member["id"])["member"],
        ):
            json.dumps(got)
            self.assertTrue(any(ch.isalnum() for ch in got["full_name"]))
            self.assertEqual(got["code"], "HV9001")
            self.assertEqual(got["phone"], "0900011001")
            self.assertEqual(got["email"], "A@example.com")
            self.assertEqual(got["gender"], "Nam")
            self.assertEqual(got["address"], "Ha Noi")
            self.assertNotIn("\u200b", got["note"])
            self.assertEqual(got["avatar_path"], "")
            self.assertEqual(got["birth_date"], "1990-12-09")
            self.assertNotEqual(got["status"], "trial")
            self.assertEqual(got["version"], 3)
            self.assertEqual(got["is_locked"], 0)

    def test_far_future_trial_until_does_not_block_real_trial(self):
        member = self.member()
        self.conn.execute(
            "UPDATE members SET trial_until = '2999-01-01' WHERE id = ?",
            (member["id"],),
        )
        self.conn.commit()
        self.assertNotEqual(
            services.get_member(self.conn, member["id"])["status"], "trial")
        started = services.start_trial(self.conn, member["id"], 1)
        self.assertEqual(started["status"], "trial")


class InputVariantTest(_Base):
    def test_surrogate_text_is_friendly_error(self):
        bad_payloads = [
            {"full_name": "A\ud800", "phone": "0901111101"},
            {"full_name": "A", "phone": "0901111102", "note": "x\ud800"},
            {"full_name": "A", "phone": "0901111103",
             "address": "x\ud800"},
            {"full_name": "A", "phone": "0901111104",
             "face_external_id": "FACE\ud800"},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(services.GymError):
                    services.create_member(self.conn, payload)
        member = self.member()
        with self.assertRaises(services.GymError):
            services.update_member(
                self.conn, member["id"], {"full_name": "B\ud800"})
        with self.assertRaises(services.GymError):
            services.add_measurement(
                self.conn, member["id"],
                {"weight_kg": 70, "note": "x\ud800"})

    def test_fullwidth_member_code_and_email_are_normalized(self):
        member = services.create_member(self.conn, {
            "full_name": "A",
            "phone": "0901111111",
            "code": "ＨＶ9001",
            "email": "ａ＠example.com",
        })
        self.assertEqual(member["code"], "HV9001")
        self.assertEqual(member["email"], "a@example.com")
        updated = services.update_member(self.conn, member["id"], {
            "email": "ｂ＠example.com",
        })
        self.assertEqual(updated["email"], "b@example.com")


class FaceVariantTest(_Base):
    def test_enrollment_status_and_face_result_variants(self):
        member = self.member(face_external_id="FACE110")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "UPDATE member_face_enrollments SET status = ' Ｅｎｒｏｌｌｅｄ '"
            " WHERE member_id = ?",
            (member["id"],),
        )
        self.conn.execute(
            "INSERT INTO face_events"
            "(member_id, external_member_id, result, occurred_at)"
            " VALUES (?, ?, ' Ｃｈｅｃｋｉｎ ', CURRENT_TIMESTAMP)",
            (member["id"], "FACE110"),
        )
        self.conn.commit()
        got = services.get_member(self.conn, member["id"])
        self.assertEqual(got["face_external_id"], "FACE110")
        self.assertTrue(got["face_seen"])
        listed = {m["id"]: m for m in services.list_members(self.conn)}
        self.assertEqual(listed[member["id"]]["face_external_id"], "FACE110")
        self.assertTrue(listed[member["id"]]["face_seen"])
        with self.assertRaises(services.GymError):
            self.member(face_external_id="FACE110")


class DetailFutureRecordTest(_Base):
    def test_future_records_do_not_displace_recent_profile_history(self):
        member = self.member()
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        future_utc = (
            datetime.now(timezone.utc) + timedelta(days=2)
        ).strftime("%Y-%m-%d %H:%M:%S")
        self.conn.execute(
            "INSERT INTO checkins"
            "(member_id, checkin_at, checkout_at, result, source)"
            " VALUES (?, ?, ?, 'accepted', 'manual')",
            (member["id"], now_utc, now_utc),
        )
        self.conn.execute(
            "INSERT INTO checkins"
            "(member_id, checkin_at, checkout_at, result, source)"
            " VALUES (?, ?, NULL, 'accepted', 'manual')",
            (member["id"], future_utc),
        )
        self.conn.execute(
            "INSERT INTO face_events"
            "(member_id, external_member_id, result, occurred_at)"
            " VALUES (?, ?, 'checkin', ?)",
            (member["id"], member["code"], now_utc),
        )
        self.conn.execute(
            "INSERT INTO face_events"
            "(member_id, external_member_id, result, occurred_at)"
            " VALUES (?, ?, 'rejected', ?)",
            (member["id"], member["code"], future_utc),
        )
        plan = services.create_plan(
            self.conn, {"price_vnd": 300000, "duration_months": 1})
        sub = services.create_subscription(self.conn, {
            "member_id": member["id"], "plan_id": plan["id"],
            "promotion_id": None,
        })
        invoice = services.list_invoices(self.conn, member["id"])[0]
        services.record_payment(self.conn, {
            "invoice_id": invoice["id"], "amount_vnd": 100000,
        })
        self.conn.execute(
            "INSERT INTO payments(invoice_id, amount_vnd, method, paid_at)"
            " VALUES (?, 200000, 'cash', ?)",
            (invoice["id"], future_utc),
        )
        product = services.create_product(self.conn, {
            "name": "Nuoc110", "price_vnd": 10000, "stock": 5,
        })
        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 1,
            "member_id": member["id"],
        })
        self.conn.execute(
            "INSERT INTO sales"
            "(product_id, member_id, quantity, product_name_snapshot,"
            " total_vnd, method, created_at)"
            " VALUES (?, ?, 1, 'Tuong lai', 10000, 'cash', ?)",
            (product["id"], member["id"], future_utc),
        )
        self.conn.commit()

        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(len(detail["checkins"]), 1)
        self.assertEqual(detail["checkins"][0]["result"], "accepted")
        self.assertEqual(len(detail["face_events"]), 1)
        self.assertEqual(detail["face_events"][0]["result"], "checkin")
        self.assertEqual(
            [p["amount_vnd"] for p in detail["payments"]], [100000])
        self.assertEqual([s["id"] for s in detail["sales"]], [sale["id"]])
        self.assertEqual(sub["member_id"], member["id"])


class LinkedIdVariantTest(_Base):
    def test_measurement_and_sale_fullwidth_leading_zero_member_id(self):
        member = self.member()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        variant_id = "０" + str(member["id"]).translate(
            str.maketrans("0123456789", "０１２３４５６７８９"))
        self.conn.execute(
            "INSERT INTO member_measurements"
            "(member_id, measured_on, weight_kg, height_cm,"
            " body_fat_percent, note) VALUES (?, ?, ?, ?, ?, ?)",
            (variant_id, b"2026-01-01", b"70,5", b"170", b"15",
             b"hello"),
        )
        product = services.create_product(self.conn, {
            "name": "Nuoc110b", "price_vnd": 10000, "stock": 5,
        })
        sale = services.create_sale(self.conn, {
            "product_id": product["id"], "quantity": 1,
            "member_id": member["id"],
        })
        self.conn.execute(
            "UPDATE sales SET member_id = ? WHERE id = ?",
            (variant_id, sale["id"]),
        )
        self.conn.commit()

        measurements = services.list_measurements(self.conn, member["id"])
        self.assertEqual(len(measurements), 1)
        self.assertEqual(measurements[0]["member_id"], member["id"])
        self.assertEqual(measurements[0]["weight_kg"], 70.5)
        self.assertEqual(measurements[0]["note"], "hello")
        detail = services.member_detail(self.conn, member["id"])
        self.assertEqual(len(detail["measurements"]), 1)
        self.assertEqual([s["id"] for s in detail["sales"]], [sale["id"]])
        self.assertEqual(detail["sales"][0]["member_id"], member["id"])


if __name__ == "__main__":
    unittest.main()
