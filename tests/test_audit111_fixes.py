"""Vòng rà soát 111 — gói/đăng ký sâu lần sáu.

DM1 gói đời cũ deleted_at vô hình/'false'/0 chèn lúc app đang chạy biến
    mất khỏi danh sách/API, tạo trùng được; tên/mô tả/số/version raw
    BLOB/toàn giác/vô hình trả nguyên văn hoặc vỡ JSON.
DM2 đăng ký đời cũ status/ngày/mã liên kết/buổi/bonus/queue/snapshot
    biến thể không hiện đúng gói hiện tại, API trả raw/BLOB.
DM3 thao tác vòng đời xét status/ngày/mã nguyên văn: gói đã hủy/đổi
    biến thể vẫn gia hạn/đổi/hủy tiếp, gói active biến thể không
    bảo lưu/gia hạn/đổi/hủy/chuyển đúng, đăng ký mới chồng gói cũ,
    xóa gói đang dùng và hủy chuỗi đổi gói nhận diện sai.
DM4 tên/mô tả gói nhập toàn giác lưu nguyên văn thay vì dạng chuẩn.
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


def legacy_day(offset: int) -> str:
    value = TODAY + timedelta(days=offset)
    return value.strftime("%d-%m-%Y")


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "audit111.db"
        self.conn = init_db(self.db_path)
        self.seq = 0

    def tearDown(self) -> None:
        self.conn.close()
        self.tmp.cleanup()

    def member(self, **kw):
        self.seq += 1
        payload = {
            "full_name": f"Member111 {self.seq}",
            "phone": f"09000111{self.seq:02d}",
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

    def make_variant_active(self, sub, member_id, plan_id, end_offset=30):
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            """
            UPDATE subscriptions
            SET member_id = ?, plan_id = ?, status = ' Ａｃｔｉｖｅ ',
                start_date = ?, end_date = ?
            WHERE id = ?
            """,
            (str(member_id).encode(), f"{plan_id:02d}".translate(
                str.maketrans("0123456789", "０１２３４５６７８９")),
             legacy_day(0), legacy_day(end_offset), sub["id"]),
        )
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")


class PlanLegacyVariantTest(_Base):
    def test_false_deleted_and_raw_plan_fields_are_normalized(self):
        plan = self.plan(sessions=10)
        self.conn.execute(
            """
            UPDATE plans
            SET name = ?, description = ?, price_vnd = ?,
                duration_months = ?, session_limit = ?, version = ?,
                deleted_at = 'false'
            WHERE id = ?
            """,
            ("\u200b", " Ｍｏ ｔａ ", b"300000", b"1", b"10", "３",
             plan["id"]),
        )
        self.conn.commit()

        for got in (
            services.get_plan(self.conn, plan["id"]),
            {item["id"]: item for item in services.list_plans(self.conn)}[plan["id"]],
        ):
            json.dumps(got)
            self.assertEqual(got["name"], "1 tháng")
            self.assertEqual(got["description"], "Mo ta")
            self.assertEqual(got["price_vnd"], 300000)
            self.assertEqual(got["duration_months"], 1)
            self.assertEqual(got["session_limit"], 10)
            self.assertEqual(got["version"], 3)
            self.assertIsNone(got["deleted_at"])

        with self.assertRaises(services.GymError):
            self.plan(sessions=10)

    def test_invisible_or_zero_deleted_plan_is_not_deleted(self):
        for deleted_at in ("\u200b", 0):
            with self.subTest(deleted_at=deleted_at):
                plan = self.plan(months=3 if deleted_at == 0 else 1)
                self.conn.execute(
                    "UPDATE plans SET deleted_at = ? WHERE id = ?",
                    (deleted_at, plan["id"]),
                )
                self.conn.commit()
                self.assertEqual(
                    services.get_plan(self.conn, plan["id"])["id"], plan["id"])
                self.assertIn(
                    plan["id"],
                    {item["id"] for item in services.list_plans(self.conn)})

    def test_fullwidth_plan_input_is_normalized(self):
        plan = services.create_plan(self.conn, {
            "name": " Ｇｏｉ ＶＩＰ ",
            "description": " Ｍｏ ｔａ ",
            "price_vnd": 300000,
            "duration_months": 1,
        })
        self.assertEqual(plan["name"], "Goi VIP")
        self.assertEqual(plan["description"], "Mo ta")


class SubscriptionLegacyVariantTest(_Base):
    def test_subscription_api_and_current_package_normalize_variants(self):
        member = self.member()
        plan = self.plan(sessions=10)
        sub = self.sub(member["id"], plan["id"])
        self.conn.execute(
            "UPDATE members SET full_name = ?, code = ?, avatar_path = ?"
            " WHERE id = ?",
            ("\u200b", " ＨＶ111 ", "javascript:alert(1)", member["id"]),
        )
        self.make_variant_active(sub, member["id"], plan["id"])
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute(
            """
            UPDATE subscriptions
            SET promotion_id = '０', sessions_total = ?, sessions_used = '３',
                bonus_days_applied = '７', queue_shift_days = ?,
                plan_name_snapshot = ?, promotion_name_snapshot = ?,
                frozen_from = ?, frozen_until = ?
            WHERE id = ?
            """,
            (b"10", b"2", "\u200b", "\u200b",
             legacy_day(-2), legacy_day(-1), sub["id"]),
        )
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")

        got = services.get_subscription(self.conn, sub["id"])
        listed = services.list_subscriptions(self.conn, member["id"])
        self.assertEqual([item["id"] for item in listed], [sub["id"]])
        for item in (got, listed[0]):
            json.dumps(item)
            self.assertEqual(item["member_id"], member["id"])
            self.assertEqual(item["plan_id"], plan["id"])
            self.assertIsNone(item["promotion_id"])
            self.assertEqual(item["status"], "active")
            self.assertEqual(item["start_date"], day(0))
            self.assertEqual(item["end_date"], day(30))
            self.assertEqual(item["sessions_total"], 10)
            self.assertEqual(item["sessions_used"], 3)
            self.assertEqual(item["sessions_remaining"], 7)
            self.assertEqual(item["bonus_days_applied"], 7)
            self.assertEqual(item["queue_shift_days"], 2)
            self.assertEqual(item["plan_name"], "1 tháng")
            self.assertFalse(item["promotion_name"])
            self.assertEqual(item["frozen_from"], day(-2))
            self.assertEqual(item["frozen_until"], day(-1))
            self.assertTrue(any(ch.isalnum() for ch in item["member_name"]))
            self.assertEqual(item["member_code"], "HV111")
            self.assertNotIn("javascript:", item["member_avatar"] or "")

        profile = services.get_member(self.conn, member["id"])
        self.assertEqual(profile["status"], "active")
        self.assertEqual(profile["current_subscription"]["id"], sub["id"])
        self.assertEqual(profile["current_subscription"]["plan_name"], "1 tháng")


class SubscriptionOperationVariantTest(_Base):
    def test_terminal_status_variants_cannot_continue_lifecycle(self):
        bigger = self.plan(months=3, price=800000)
        for status in (" Ｃａｎｃｅｌｌｅｄ ", " Ｃｈａｎｇｅｄ "):
            with self.subTest(status=status):
                member = self.member()
                plan = self.plan(months=1 if "Ｃａ" in status else 6)
                sub = self.sub(member["id"], plan["id"])
                self.conn.execute(
                    "PRAGMA ignore_check_constraints = ON")
                self.conn.execute(
                    "UPDATE subscriptions SET status = ? WHERE id = ?",
                    (status, sub["id"]),
                )
                self.conn.commit()
                with self.assertRaises(services.GymError):
                    services.renew_subscription(
                        self.conn, sub["id"], {"promotion_id": None})
                with self.assertRaises(services.GymError):
                    services.change_subscription(
                        self.conn, sub["id"],
                        {"plan_id": bigger["id"], "promotion_id": None})
                with self.assertRaises(services.GymError):
                    services.cancel_subscription(
                        self.conn, sub["id"], {})

    def test_active_variant_freeze_resume_and_renew(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.make_variant_active(sub, member["id"], plan["id"], end_offset=10)

        frozen = services.freeze_subscription(
            self.conn, sub["id"], {"days": 3})
        self.assertEqual(frozen["status"], "active")
        self.assertEqual(frozen["end_date"], day(13))
        resumed = services.resume_subscription(self.conn, sub["id"])
        self.assertEqual(resumed["end_date"], day(10))

        renewed = services.renew_subscription(
            self.conn, sub["id"], {"promotion_id": None})
        self.assertEqual(renewed["start_date"], day(11))

    def test_active_variant_change_cancel_transfer(self):
        bigger = self.plan(months=3, price=800000)

        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.make_variant_active(sub, member["id"], plan["id"])
        changed = services.change_subscription(
            self.conn, sub["id"],
            {"plan_id": bigger["id"], "promotion_id": None})
        self.assertEqual(changed["start_date"], day(0))
        self.assertEqual(
            services.get_subscription(self.conn, sub["id"])["status"],
            "changed")

        member = self.member()
        plan = self.plan(months=6)
        sub = self.sub(member["id"], plan["id"])
        self.pay_full(sub["id"])
        self.make_variant_active(sub, member["id"], plan["id"])
        cancelled = services.cancel_subscription(self.conn, sub["id"], {})
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertGreater(cancelled["refund_vnd"], 0)

        seller = self.member()
        buyer = self.member()
        plan = self.plan(months=12)
        sub = self.sub(seller["id"], plan["id"])
        self.make_variant_active(sub, seller["id"], plan["id"])
        moved = services.transfer_subscription(
            self.conn, sub["id"], {"to_member_id": buyer["id"]})
        self.assertEqual(moved["member_id"], buyer["id"])
        self.assertEqual(moved["status"], "active")

    def test_new_subscription_queues_after_variant_active(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.make_variant_active(sub, member["id"], plan["id"], end_offset=10)

        queued = self.sub(member["id"], plan["id"])

        self.assertEqual(queued["start_date"], day(11))

    def test_delete_plan_blocked_by_variant_active_subscription(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.make_variant_active(sub, member["id"], plan["id"])

        with self.assertRaises(services.GymError):
            services.delete_plan(self.conn, plan["id"])

    def test_delete_member_and_block_reason_variant_active(self):
        member = self.member()
        plan = self.plan()
        sub = self.sub(member["id"], plan["id"])
        self.pay_full(sub["id"])
        self.make_variant_active(sub, member["id"], plan["id"])
        with self.assertRaises(services.GymError):
            services.delete_member(self.conn, member["id"])

        self.conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (legacy_day(0), legacy_day(3), sub["id"]),
        )
        self.conn.commit()
        self.assertIn(
            f"bảo lưu đến {day(3)}",
            services.subscription_block_reason(self.conn, member["id"]))

    def test_cancel_change_chain_with_variant_links(self):
        member = self.member()
        plan = self.plan()
        bigger = self.plan(months=3, price=800000)
        old = self.sub(member["id"], plan["id"])
        self.pay_full(old["id"])
        current = services.change_subscription(
            self.conn, old["id"],
            {"plan_id": bigger["id"], "promotion_id": None})
        self.pay_full(current["id"])
        self.conn.execute("PRAGMA foreign_keys = OFF")
        self.conn.execute("PRAGMA ignore_check_constraints = ON")
        self.conn.execute(
            "UPDATE subscriptions SET status = ' Ｃｈａｎｇｅｄ '"
            " WHERE id = ?",
            (old["id"],),
        )
        self.conn.execute(
            "UPDATE subscriptions SET renewed_from_id = ? WHERE id = ?",
            (str(old["id"]).translate(
                str.maketrans("0123456789", "０１２３４５６７８９")),
             current["id"]),
        )
        self.conn.execute(
            "UPDATE invoices SET subscription_id = CAST(subscription_id AS BLOB)"
            " WHERE subscription_id IN (?, ?)",
            (old["id"], current["id"]),
        )
        self.conn.commit()
        self.conn.execute("PRAGMA foreign_keys = ON")

        cancelled = services.cancel_subscription(
            self.conn, current["id"], {})

        self.assertGreater(cancelled["refund_vnd"], 700000)
        old_invoice = next(
            item for item in services.list_invoices(self.conn, member["id"])
            if item["subscription_id"] == old["id"])
        self.assertEqual(old_invoice["status"], "cancelled")
        self.assertLess(old_invoice["paid_vnd"], 300000)


if __name__ == "__main__":
    unittest.main()
