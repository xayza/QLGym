"""Tạo dữ liệu test cho QLGym: gói tập, khuyến mại, hội viên, điểm danh, bán hàng.

Chạy:  python seed_test_members.py
Chạy lại lần nữa sẽ bỏ qua các hội viên đã có (theo SĐT) nên không trùng.
Xóa dữ liệu test: vào app xóa từng hội viên, hoặc xóa file data/qlgym.db rồi chạy lại app.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import services
from app.db import db_session

TODAY = date.today()


def main() -> None:
    with db_session() as conn:
        plans = {}
        for months, price in [(1, 300000), (3, 800000), (6, 1500000), (12, 2700000)]:
            try:
                plans[months] = services.create_plan(conn, {"price_vnd": price, "duration_months": months})
            except services.GymError:
                plans[months] = next(p for p in services.list_plans(conn) if p["duration_months"] == months)
        print("Gói tập:", [p["name"] for p in plans.values()])

        promos = [
            {"name": "Khai trương - Giảm 20% gói 6 tháng", "start_date": (TODAY - timedelta(days=5)).isoformat(),
             "end_date": (TODAY + timedelta(days=25)).isoformat(), "plan_id": plans[6]["id"],
             "benefit_type": "discount_percent", "discount_value": 20, "applies_to": "all"},
            {"name": "Tặng 7 ngày cho người mới", "start_date": TODAY.isoformat(),
             "end_date": (TODAY + timedelta(days=30)).isoformat(), "plan_id": None,
             "benefit_type": "bonus_days", "bonus_days": 7, "applies_to": "new_member"},
            {"name": "Gia hạn giảm 100k", "start_date": (TODAY - timedelta(days=10)).isoformat(),
             "end_date": (TODAY + timedelta(days=10)).isoformat(), "plan_id": None,
             "benefit_type": "discount_fixed", "discount_value": 100000, "applies_to": "renewal"},
        ]
        for promo in promos:
            if any(p["name"] == promo["name"] for p in services.list_promotions(conn)):
                print("Đã có khuyến mại:", promo["name"])
                continue
            try:
                services.create_promotion(conn, promo)
                print("Khuyến mại:", promo["name"])
            except services.GymError as exc:
                print("Bỏ qua khuyến mại:", promo["name"], "-", exc)

        promo_20 = next((p for p in services.list_promotions(conn) if p["benefit_type"] == "discount_percent"), None)
        promo_7d = next((p for p in services.list_promotions(conn) if p["benefit_type"] == "bonus_days"), None)
        members = [
            # (tên, sđt, gói tháng, trả đủ hay nợ, ngày bắt đầu lệch, khuyến mại)
            ("Nguyễn Văn An", "0901000001", 6, "paid", 0, promo_20),
            ("Trần Thị Bình", "0901000002", 3, "paid", -20, promo_7d),
            ("Lê Hoàng Nam", "0901000003", 1, "debt", 0, promo_7d),
            ("Phạm Minh Tuấn", "0901000004", 12, "paid", -60, None),
            ("Đỗ Thu Hà", "0901000005", 6, "paid", -170, None),
            ("Vũ Quốc Bảo", "0901000006", 3, "debt", -10, promo_7d),
            ("Hoàng Thị Lan", "0901000007", 1, "paid", -25, None),
            ("Bùi Văn Đức", "0901000008", 6, "paid", 0, promo_20),
        ]
        created = 0
        for name, phone, months, pay, start_offset, promo in members:
            existing = [m for m in services.list_members(conn) if m["phone"] == phone]
            if existing:
                print("Đã có:", name)
                continue
            member = services.create_member(conn, {"full_name": name, "phone": phone})
            start = TODAY + timedelta(days=start_offset)
            sub = services.create_subscription(conn, {
                "member_id": member["id"], "plan_id": plans[months]["id"],
                "start_date": start.isoformat(),
                "promotion_id": promo["id"] if promo else None,
            })
            invoice = services.list_invoices(conn, member["id"])[0]
            if pay == "paid":
                services.record_payment(conn, {"invoice_id": invoice["id"], "amount_vnd": invoice["debt_vnd"], "method": "transfer"})
            if name in ("Nguyễn Văn An", "Phạm Minh Tuấn", "Bùi Văn Đức"):
                services.check_in(conn, {"member_id": member["id"], "source": "face"})
            created += 1
            print("Đã tạo:", name, "-", plans[months]["name"], "-", "đã trả đủ" if pay == "paid" else "còn nợ")

        existing_product = next((p for p in services.list_products(conn) if p["name"] == "Nước suối 500ml"), None)
        if existing_product is not None:
            print("Đã có sản phẩm: Nước suối 500ml")
        else:
            try:
                product = services.create_product(conn, {"name": "Nước suối 500ml", "price_vnd": 10000, "stock": 50})
                services.create_sale(conn, {"product_id": product["id"], "quantity": 2, "method": "cash",
                                            "member_id": services.list_members(conn)[0]["id"]})
                print("Bán hàng test: Nước suối x2")
            except services.GymError as exc:
                print("Bỏ qua bán hàng test:", exc)
        print(f"Xong: {created} hội viên mới, {len(members) - created} đã có từ trước.")


if __name__ == "__main__":
    main()
