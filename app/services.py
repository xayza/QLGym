from __future__ import annotations

import calendar
import sqlite3
from datetime import date, datetime, timedelta

from .db import verify_password


class GymError(ValueError):
    pass


def today() -> date:
    return date.today()


def parse_date(value: str | None, default: date | None = None) -> date:
    if not value:
        return default or today()
    return date.fromisoformat(value)


def add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def subscription_end(start: date, months: int) -> date:
    return add_months(start, months) - timedelta(days=1)


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict]:
    return [dict(row) for row in rows]


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict:
    user = conn.execute(
        "SELECT * FROM users WHERE username = ? AND is_active = 1", (username.strip(),)
    ).fetchone()
    if user is None or not verify_password(password, user["password_hash"]):
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    data = dict(user)
    data.pop("password_hash", None)
    return data


def next_member_code(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM members").fetchone()
    return f"HV{int(row['max_id']) + 1:04d}"


def member_status(conn: sqlite3.Connection, member: sqlite3.Row, on: date | None = None) -> str:
    if member["deleted_at"]:
        return "deleted"
    if member["is_locked"]:
        return "locked"
    active = active_subscription(conn, int(member["id"]), on)
    return "active" if active else "expired"


def enrich_member(conn: sqlite3.Connection, member: sqlite3.Row) -> dict:
    data = dict(member)
    data["status"] = member_status(conn, member)
    active = active_subscription(conn, int(member["id"]))
    data["active_subscription"] = active
    return data


def list_members(conn: sqlite3.Connection, query: str = "") -> list[dict]:
    q = f"%{query.strip()}%"
    rows = conn.execute(
        """
        SELECT * FROM members
        WHERE deleted_at IS NULL
          AND (? = '%%' OR full_name LIKE ? OR phone LIKE ? OR code LIKE ?)
        ORDER BY full_name COLLATE NOCASE
        """,
        (q, q, q, q),
    ).fetchall()
    return [enrich_member(conn, row) for row in rows]


def create_member(conn: sqlite3.Connection, payload: dict) -> dict:
    full_name = str(payload.get("full_name", "")).strip()
    phone = str(payload.get("phone", "")).strip()
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    code = str(payload.get("code", "")).strip() or next_member_code(conn)
    try:
        cur = conn.execute(
            """
            INSERT INTO members(code, full_name, phone, email, gender, birth_date, address, avatar_path, note, is_locked)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                full_name,
                phone,
                str(payload.get("email", "")).strip(),
                str(payload.get("gender", "")).strip(),
                payload.get("birth_date") or None,
                str(payload.get("address", "")).strip(),
                str(payload.get("avatar_path", "")).strip(),
                str(payload.get("note", "")).strip(),
                1 if payload.get("is_locked") else 0,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise GymError("Mã hội viên hoặc số điện thoại đã tồn tại") from exc
    return get_member(conn, int(cur.lastrowid))


def get_member(conn: sqlite3.Connection, member_id: int) -> dict:
    row = conn.execute("SELECT * FROM members WHERE id = ? AND deleted_at IS NULL", (member_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hội viên")
    return enrich_member(conn, row)


def update_member(conn: sqlite3.Connection, member_id: int, payload: dict) -> dict:
    current = get_member(conn, member_id)
    full_name = str(payload.get("full_name", current["full_name"])).strip()
    phone = str(payload.get("phone", current["phone"])).strip()
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    try:
        conn.execute(
            """
            UPDATE members
            SET full_name = ?, phone = ?, email = ?, gender = ?, birth_date = ?, address = ?,
                avatar_path = ?, note = ?, is_locked = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                full_name,
                phone,
                str(payload.get("email", current["email"])).strip(),
                str(payload.get("gender", current["gender"])).strip(),
                payload.get("birth_date", current["birth_date"]) or None,
                str(payload.get("address", current["address"])).strip(),
                str(payload.get("avatar_path", current["avatar_path"])).strip(),
                str(payload.get("note", current["note"])).strip(),
                1 if payload.get("is_locked", current["is_locked"]) else 0,
                member_id,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        raise GymError("Số điện thoại đã tồn tại") from exc
    return get_member(conn, member_id)


def delete_member(conn: sqlite3.Connection, member_id: int) -> dict:
    get_member(conn, member_id)
    conn.execute(
        "UPDATE members SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (member_id,),
    )
    conn.commit()
    return {"ok": True}


def list_plans(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM plans WHERE deleted_at IS NULL ORDER BY price_vnd, name"
    ).fetchall()
    return rows_to_dicts(rows)


def create_plan(conn: sqlite3.Connection, payload: dict) -> dict:
    name = str(payload.get("name", "")).strip()
    price = int(payload.get("price_vnd", 0))
    months = int(payload.get("duration_months", 0))
    sessions = payload.get("session_limit")
    sessions = int(sessions) if sessions not in (None, "") else None
    if not name or price < 0 or months <= 0:
        raise GymError("Gói tập cần tên, giá hợp lệ và thời hạn lớn hơn 0")
    cur = conn.execute(
        """
        INSERT INTO plans(name, price_vnd, duration_months, session_limit, description, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, price, months, sessions, str(payload.get("description", "")).strip(), 1 if payload.get("is_active", True) else 0),
    )
    conn.commit()
    return get_plan(conn, int(cur.lastrowid))


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict:
    row = conn.execute("SELECT * FROM plans WHERE id = ? AND deleted_at IS NULL", (plan_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy gói tập")
    return dict(row)


def update_plan(conn: sqlite3.Connection, plan_id: int, payload: dict) -> dict:
    current = get_plan(conn, plan_id)
    name = str(payload.get("name", current["name"])).strip()
    price = int(payload.get("price_vnd", current["price_vnd"]))
    months = int(payload.get("duration_months", current["duration_months"]))
    sessions = payload.get("session_limit", current["session_limit"])
    sessions = int(sessions) if sessions not in (None, "") else None
    if not name or price < 0 or months <= 0:
        raise GymError("Gói tập cần tên, giá hợp lệ và thời hạn lớn hơn 0")
    conn.execute(
        """
        UPDATE plans SET name = ?, price_vnd = ?, duration_months = ?, session_limit = ?,
            description = ?, is_active = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (name, price, months, sessions, str(payload.get("description", current["description"])).strip(), 1 if payload.get("is_active", current["is_active"]) else 0, plan_id),
    )
    conn.commit()
    return get_plan(conn, plan_id)


def delete_plan(conn: sqlite3.Connection, plan_id: int) -> dict:
    get_plan(conn, plan_id)
    conn.execute(
        "UPDATE plans SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (plan_id,),
    )
    conn.commit()
    return {"ok": True}


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return int(value)


def promotion_status(promotion: dict, on: date | None = None) -> str:
    day = on or today()
    if promotion.get("deleted_at"):
        return "deleted"
    if not promotion.get("is_active"):
        return "inactive"
    if day < parse_date(promotion["start_date"]):
        return "upcoming"
    if day > parse_date(promotion["end_date"]):
        return "expired"
    return "active"


def enrich_promotion(promotion: dict) -> dict:
    promotion["status"] = promotion_status(promotion)
    return promotion


def list_promotions(conn: sqlite3.Connection, active_only: bool = False, plan_id: int | None = None) -> list[dict]:
    rows = conn.execute(
        """
        SELECT pr.*, p.name AS plan_name, gp.name AS gift_plan_name
        FROM promotions pr
        LEFT JOIN plans p ON p.id = pr.plan_id
        LEFT JOIN plans gp ON gp.id = pr.gift_plan_id
        WHERE pr.deleted_at IS NULL
        ORDER BY pr.start_date DESC, pr.id DESC
        """
    ).fetchall()
    data = [enrich_promotion(dict(row)) for row in rows]
    if active_only:
        data = [item for item in data if item["status"] == "active"]
    if plan_id is not None:
        data = [item for item in data if item["plan_id"] is None or int(item["plan_id"]) == plan_id]
    return data


def get_promotion(conn: sqlite3.Connection, promotion_id: int) -> dict:
    row = conn.execute(
        """
        SELECT pr.*, p.name AS plan_name, gp.name AS gift_plan_name
        FROM promotions pr
        LEFT JOIN plans p ON p.id = pr.plan_id
        LEFT JOIN plans gp ON gp.id = pr.gift_plan_id
        WHERE pr.id = ? AND pr.deleted_at IS NULL
        """,
        (promotion_id,),
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy khuyến mại")
    return enrich_promotion(dict(row))


def validate_promotion_payload(conn: sqlite3.Connection, payload: dict, current: dict | None = None) -> dict:
    current = current or {}
    name = str(payload.get("name", current.get("name", ""))).strip()
    start = parse_date(payload.get("start_date", current.get("start_date")))
    end = parse_date(payload.get("end_date", current.get("end_date")))
    if not name:
        raise GymError("Khuyến mại cần tên chương trình")
    if end < start:
        raise GymError("Ngày kết thúc khuyến mại phải sau ngày bắt đầu")
    plan_id = _optional_int(payload.get("plan_id", current.get("plan_id")))
    if plan_id is not None:
        get_plan(conn, plan_id)
    benefit_type = str(payload.get("benefit_type", current.get("benefit_type", "discount_percent")))
    if benefit_type not in {"discount_percent", "discount_fixed", "gift_plan"}:
        raise GymError("Loại khuyến mại không hợp lệ")
    discount_value = int(payload.get("discount_value", current.get("discount_value", 0)) or 0)
    gift_plan_id = _optional_int(payload.get("gift_plan_id", current.get("gift_plan_id")))
    gift_start_mode = str(payload.get("gift_start_mode", current.get("gift_start_mode", "after_main")))
    if gift_start_mode not in {"after_main", "same_day"}:
        raise GymError("Cách bắt đầu gói tặng không hợp lệ")
    if benefit_type == "discount_percent":
        if discount_value < 1 or discount_value > 100:
            raise GymError("Giảm theo phần trăm phải từ 1 đến 100")
        gift_plan_id = None
    elif benefit_type == "discount_fixed":
        if discount_value <= 0:
            raise GymError("Số tiền giảm phải lớn hơn 0")
        gift_plan_id = None
    else:
        if gift_plan_id is None:
            raise GymError("Khuyến mại tặng gói cần chọn gói tặng")
        get_plan(conn, gift_plan_id)
        discount_value = 0
    return {
        "name": name,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "plan_id": plan_id,
        "benefit_type": benefit_type,
        "discount_value": discount_value,
        "gift_plan_id": gift_plan_id,
        "gift_start_mode": gift_start_mode,
        "is_active": 1 if payload.get("is_active", current.get("is_active", 1)) else 0,
    }


def create_promotion(conn: sqlite3.Connection, payload: dict) -> dict:
    data = validate_promotion_payload(conn, payload)
    cur = conn.execute(
        """
        INSERT INTO promotions(name, start_date, end_date, plan_id, benefit_type, discount_value, gift_plan_id, gift_start_mode, is_active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["gift_plan_id"], data["gift_start_mode"], data["is_active"]),
    )
    conn.commit()
    return get_promotion(conn, int(cur.lastrowid))


def update_promotion(conn: sqlite3.Connection, promotion_id: int, payload: dict) -> dict:
    current = get_promotion(conn, promotion_id)
    data = validate_promotion_payload(conn, payload, current)
    conn.execute(
        """
        UPDATE promotions SET name = ?, start_date = ?, end_date = ?, plan_id = ?, benefit_type = ?,
            discount_value = ?, gift_plan_id = ?, gift_start_mode = ?, is_active = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["gift_plan_id"], data["gift_start_mode"], data["is_active"], promotion_id),
    )
    conn.commit()
    return get_promotion(conn, promotion_id)


def delete_promotion(conn: sqlite3.Connection, promotion_id: int) -> dict:
    get_promotion(conn, promotion_id)
    conn.execute(
        "UPDATE promotions SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (promotion_id,),
    )
    conn.commit()
    return {"ok": True}


def promotion_discount(promotion: dict | None, price_vnd: int) -> int:
    if not promotion:
        return 0
    if promotion["benefit_type"] == "discount_percent":
        return round(price_vnd * int(promotion["discount_value"]) / 100)
    if promotion["benefit_type"] == "discount_fixed":
        return min(int(promotion["discount_value"]), price_vnd)
    return 0


def validate_promotion_for_subscription(conn: sqlite3.Connection, promotion_id: object, plan_id: int) -> dict | None:
    if promotion_id in (None, ""):
        return None
    promotion = get_promotion(conn, int(promotion_id))
    if promotion["status"] != "active":
        raise GymError("Khuyến mại không còn hiệu lực")
    if promotion["plan_id"] is not None and int(promotion["plan_id"]) != plan_id:
        raise GymError("Khuyến mại không áp dụng cho gói này")
    return promotion


def active_subscription(conn: sqlite3.Connection, member_id: int, on: date | None = None) -> dict | None:
    day = (on or today()).isoformat()
    row = conn.execute(
        """
        SELECT s.*, p.name AS plan_name, p.price_vnd AS plan_price_vnd
        FROM subscriptions s JOIN plans p ON p.id = s.plan_id
        WHERE s.member_id = ? AND s.status = 'active' AND s.start_date <= ? AND s.end_date >= ?
          AND (s.sessions_total IS NULL OR s.sessions_used < s.sessions_total)
        ORDER BY s.end_date DESC
        LIMIT 1
        """,
        (member_id, day, day),
    ).fetchone()
    return row_to_dict(row)


def get_subscription(conn: sqlite3.Connection, subscription_id: int) -> dict:
    row = conn.execute(
        """
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, p.name AS plan_name, pr.name AS promotion_name
        FROM subscriptions s
        JOIN members m ON m.id = s.member_id
        JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = s.promotion_id
        WHERE s.id = ?
        """,
        (subscription_id,),
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy đăng ký gói")
    return dict(row)


def list_subscriptions(conn: sqlite3.Connection, member_id: int | None = None) -> list[dict]:
    sql = """
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, p.name AS plan_name, pr.name AS promotion_name
        FROM subscriptions s
        JOIN members m ON m.id = s.member_id
        JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = s.promotion_id
    """
    params: tuple = ()
    if member_id:
        sql += " WHERE s.member_id = ?"
        params = (member_id,)
    sql += " ORDER BY s.created_at DESC, s.id DESC"
    return rows_to_dicts(conn.execute(sql, params).fetchall())


def create_subscription(conn: sqlite3.Connection, payload: dict, renewed_from_id: int | None = None) -> dict:
    member_id = int(payload.get("member_id", 0))
    plan_id = int(payload.get("plan_id", 0))
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    plan = get_plan(conn, plan_id)
    if not plan["is_active"]:
        raise GymError("Gói tập đang ngừng bán")
    promotion = validate_promotion_for_subscription(conn, payload.get("promotion_id"), plan_id)
    start = parse_date(payload.get("start_date"))
    end = subscription_end(start, int(plan["duration_months"]))
    cur = conn.execute(
        """
        INSERT INTO subscriptions(member_id, plan_id, promotion_id, start_date, end_date, sessions_total, renewed_from_id)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (member_id, plan_id, promotion["id"] if promotion else None, start.isoformat(), end.isoformat(), plan["session_limit"], renewed_from_id),
    )
    subscription_id = int(cur.lastrowid)
    discount = promotion_discount(promotion, int(plan["price_vnd"]))
    invoice_status = "paid" if int(plan["price_vnd"]) - discount <= 0 else "unpaid"
    conn.execute(
        """
        INSERT INTO invoices(member_id, subscription_id, promotion_id, total_vnd, discount_vnd, status, note)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (member_id, subscription_id, promotion["id"] if promotion else None, int(plan["price_vnd"]), discount, invoice_status, f"Khuyến mại: {promotion['name']}" if promotion else ""),
    )
    if promotion and promotion["benefit_type"] == "gift_plan":
        gift_plan = get_plan(conn, int(promotion["gift_plan_id"]))
        gift_start = end + timedelta(days=1) if promotion["gift_start_mode"] == "after_main" else start
        gift_end = subscription_end(gift_start, int(gift_plan["duration_months"]))
        gift_cur = conn.execute(
            """
            INSERT INTO subscriptions(member_id, plan_id, promotion_id, bonus_from_subscription_id, start_date, end_date, sessions_total)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, gift_plan["id"], promotion["id"], subscription_id, gift_start.isoformat(), gift_end.isoformat(), gift_plan["session_limit"]),
        )
        conn.execute(
            """
            INSERT INTO invoices(member_id, subscription_id, promotion_id, total_vnd, discount_vnd, paid_vnd, status, note)
            VALUES (?, ?, ?, 0, 0, 0, 'paid', ?)
            """,
            (member_id, int(gift_cur.lastrowid), promotion["id"], f"Gói tặng khuyến mại: {promotion['name']}"),
        )
    conn.commit()
    return get_subscription(conn, subscription_id)


def renew_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict) -> dict:
    old = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if old is None:
        raise GymError("Không tìm thấy đăng ký gói")
    old_end = parse_date(old["end_date"])
    start = max(today(), old_end + timedelta(days=1)) if old["status"] == "active" and old_end >= today() else today()
    return create_subscription(
        conn,
        {"member_id": old["member_id"], "plan_id": payload.get("plan_id", old["plan_id"]), "start_date": start.isoformat(), "promotion_id": payload.get("promotion_id")},
        renewed_from_id=subscription_id,
    )


def change_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict) -> dict:
    old = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if old is None:
        raise GymError("Không tìm thấy đăng ký gói")
    yesterday = (today() - timedelta(days=1)).isoformat()
    conn.execute(
        "UPDATE subscriptions SET status = 'changed', end_date = CASE WHEN end_date > ? THEN ? ELSE end_date END, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (yesterday, yesterday, subscription_id),
    )
    conn.commit()
    return create_subscription(
        conn,
        {"member_id": old["member_id"], "plan_id": payload.get("plan_id", old["plan_id"]), "start_date": today().isoformat(), "promotion_id": payload.get("promotion_id")},
        renewed_from_id=subscription_id,
    )


def invoice_debt(invoice: dict) -> int:
    return max(int(invoice["total_vnd"]) - int(invoice["discount_vnd"]) - int(invoice["paid_vnd"]), 0)


def list_invoices(conn: sqlite3.Connection, member_id: int | None = None) -> list[dict]:
    sql = """
        SELECT i.*, m.full_name AS member_name, m.code AS member_code, p.name AS plan_name, pr.name AS promotion_name
        FROM invoices i
        JOIN members m ON m.id = i.member_id
        LEFT JOIN subscriptions s ON s.id = i.subscription_id
        LEFT JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = i.promotion_id
    """
    params: tuple = ()
    if member_id:
        sql += " WHERE i.member_id = ?"
        params = (member_id,)
    sql += " ORDER BY i.issued_at DESC, i.id DESC"
    data = rows_to_dicts(conn.execute(sql, params).fetchall())
    for item in data:
        item["debt_vnd"] = invoice_debt(item)
    return data


def record_payment(conn: sqlite3.Connection, payload: dict, received_by: int | None = None) -> dict:
    invoice_id = int(payload.get("invoice_id", 0))
    amount = int(payload.get("amount_vnd", 0))
    method = str(payload.get("method", "cash"))
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán chỉ gồm tiền mặt hoặc chuyển khoản")
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise GymError("Không tìm thấy hóa đơn")
    debt = invoice_debt(dict(invoice))
    if amount <= 0 or amount > debt:
        raise GymError("Số tiền thanh toán phải lớn hơn 0 và không vượt quá công nợ")
    cur = conn.execute(
        "INSERT INTO payments(invoice_id, amount_vnd, method, received_by, note) VALUES (?, ?, ?, ?, ?)",
        (invoice_id, amount, method, received_by, str(payload.get("note", "")).strip()),
    )
    new_paid = int(invoice["paid_vnd"]) + amount
    new_debt = int(invoice["total_vnd"]) - int(invoice["discount_vnd"]) - new_paid
    status = "paid" if new_debt <= 0 else "partial"
    conn.execute("UPDATE invoices SET paid_vnd = ?, status = ? WHERE id = ?", (new_paid, status, invoice_id))
    conn.commit()
    row = conn.execute("SELECT * FROM payments WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return dict(row)


def list_payments(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT pay.*, i.member_id, m.full_name AS member_name, m.code AS member_code
        FROM payments pay
        JOIN invoices i ON i.id = pay.invoice_id
        JOIN members m ON m.id = i.member_id
        ORDER BY pay.paid_at DESC, pay.id DESC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def check_in(conn: sqlite3.Connection, payload: dict) -> dict:
    member_id = int(payload.get("member_id", 0))
    source = str(payload.get("source", "manual"))
    if source not in {"manual", "face"}:
        raise GymError("Nguồn điểm danh không hợp lệ")
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    open_row = conn.execute(
        "SELECT * FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' ORDER BY id DESC LIMIT 1",
        (member_id,),
    ).fetchone()
    if open_row is not None:
        raise GymError("Hội viên đang trong phòng tập, cần check-out trước")
    subscription = active_subscription(conn, member_id)
    if subscription is None:
        raise GymError("Hội viên không có gói tập hợp lệ")
    cur = conn.execute(
        """
        INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note)
        VALUES (?, ?, ?, ?, ?, 'accepted', ?)
        """,
        (member_id, subscription["id"], source, payload.get("device_id"), payload.get("match_score"), str(payload.get("note", "")).strip()),
    )
    if subscription["sessions_total"] is not None:
        conn.execute(
            "UPDATE subscriptions SET sessions_used = sessions_used + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (subscription["id"],),
        )
    conn.commit()
    return get_checkin(conn, int(cur.lastrowid))


def check_out(conn: sqlite3.Connection, checkin_id: int) -> dict:
    row = conn.execute("SELECT * FROM checkins WHERE id = ?", (checkin_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt điểm danh")
    if row["checkout_at"]:
        raise GymError("Lượt điểm danh đã check-out")
    conn.execute("UPDATE checkins SET checkout_at = CURRENT_TIMESTAMP WHERE id = ?", (checkin_id,))
    conn.commit()
    return get_checkin(conn, checkin_id)


def get_checkin(conn: sqlite3.Connection, checkin_id: int) -> dict:
    row = conn.execute(
        """
        SELECT c.*, m.full_name AS member_name, m.code AS member_code, p.name AS plan_name
        FROM checkins c
        JOIN members m ON m.id = c.member_id
        LEFT JOIN subscriptions s ON s.id = c.subscription_id
        LEFT JOIN plans p ON p.id = s.plan_id
        WHERE c.id = ?
        """,
        (checkin_id,),
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt điểm danh")
    return dict(row)


def list_checkins(conn: sqlite3.Connection, query: str = "", day: str = "") -> list[dict]:
    q = f"%{query.strip()}%"
    rows = conn.execute(
        """
        SELECT c.*, m.full_name AS member_name, m.code AS member_code, p.name AS plan_name
        FROM checkins c
        JOIN members m ON m.id = c.member_id
        LEFT JOIN subscriptions s ON s.id = c.subscription_id
        LEFT JOIN plans p ON p.id = s.plan_id
        WHERE (? = '%%' OR m.full_name LIKE ? OR m.phone LIKE ? OR m.code LIKE ?)
          AND (? = '' OR date(c.checkin_at) = ?)
        ORDER BY c.checkin_at DESC, c.id DESC
        LIMIT 300
        """,
        (q, q, q, q, day, day),
    ).fetchall()
    return rows_to_dicts(rows)


def dashboard(conn: sqlite3.Connection) -> dict:
    members = list_members(conn)
    day = today().isoformat()
    month_prefix = today().strftime("%Y-%m")
    year_prefix = today().strftime("%Y")
    revenue_today = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE date(paid_at) = ?", (day,)
    ).fetchone()["total"]
    revenue_month = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE strftime('%Y-%m', paid_at) = ?", (month_prefix,)
    ).fetchone()["total"]
    revenue_year = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE strftime('%Y', paid_at) = ?", (year_prefix,)
    ).fetchone()["total"]
    checkins_today = conn.execute(
        "SELECT COUNT(*) AS total FROM checkins WHERE date(checkin_at) = ? AND result = 'accepted'", (day,)
    ).fetchone()["total"]
    expiring = conn.execute(
        """
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, m.phone, p.name AS plan_name
        FROM subscriptions s
        JOIN members m ON m.id = s.member_id
        JOIN plans p ON p.id = s.plan_id
        WHERE s.status = 'active' AND s.end_date BETWEEN ? AND date(?, '+7 days')
        ORDER BY s.end_date
        """,
        (day, day),
    ).fetchall()
    popular_plans = conn.execute(
        """
        SELECT p.name, COUNT(s.id) AS total
        FROM plans p LEFT JOIN subscriptions s ON s.plan_id = p.id
        WHERE p.deleted_at IS NULL
        GROUP BY p.id ORDER BY total DESC, p.name LIMIT 5
        """
    ).fetchall()
    return {
        "total_members": len(members),
        "active_members": sum(1 for item in members if item["status"] == "active"),
        "expired_members": sum(1 for item in members if item["status"] == "expired"),
        "locked_members": sum(1 for item in members if item["status"] == "locked"),
        "new_members_month": sum(1 for item in members if str(item["created_at"])[:7] == month_prefix),
        "checkins_today": int(checkins_today),
        "revenue_today_vnd": int(revenue_today),
        "revenue_month_vnd": int(revenue_month),
        "revenue_year_vnd": int(revenue_year),
        "expiring_soon": rows_to_dicts(expiring),
        "active_promotions": list_promotions(conn, active_only=True),
        "popular_plans": rows_to_dicts(popular_plans),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
