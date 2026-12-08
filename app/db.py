from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "qlgym.db"


def normalize_phone(phone: str) -> str:
    """Chuẩn hóa SĐT về dạng 0xxxxxxxxx: bỏ khoảng trắng/dấu chấm/gạch, +84 thành 0."""
    digits = "".join(ch for ch in str(phone or "") if ch in "0123456789")
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
    return digits


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), 120_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$", 2)
    except ValueError:
        return False
    return secrets.compare_digest(hash_password(password, salt), stored)


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    full_name TEXT NOT NULL DEFAULT '',
    role TEXT NOT NULL CHECK (role IN ('admin', 'staff', 'trainer')) DEFAULT 'staff',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    gender TEXT NOT NULL DEFAULT '',
    birth_date TEXT,
    address TEXT NOT NULL DEFAULT '',
    avatar_path TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    is_locked INTEGER NOT NULL DEFAULT 0,
    trial_until TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_members_phone_active
    ON members(phone) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_members_name ON members(full_name);

CREATE TABLE IF NOT EXISTS plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    price_vnd INTEGER NOT NULL CHECK (price_vnd >= 0),
    duration_months INTEGER NOT NULL CHECK (duration_months > 0),
    session_limit INTEGER CHECK (session_limit IS NULL OR session_limit > 0),
    description TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS promotions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    plan_id INTEGER REFERENCES plans(id),
    benefit_type TEXT NOT NULL CHECK (benefit_type IN ('discount_percent', 'discount_fixed', 'bonus_days')),
    discount_value INTEGER NOT NULL DEFAULT 0,
    bonus_days INTEGER NOT NULL DEFAULT 0,
    applies_to TEXT NOT NULL DEFAULT 'all' CHECK (applies_to IN ('all', 'new_member', 'renewal')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    plan_id INTEGER NOT NULL REFERENCES plans(id),
    promotion_id INTEGER REFERENCES promotions(id),
    bonus_from_subscription_id INTEGER REFERENCES subscriptions(id),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    sessions_total INTEGER,
    sessions_used INTEGER NOT NULL DEFAULT 0,
    bonus_days_applied INTEGER NOT NULL DEFAULT 0,
    frozen_until TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'expired', 'changed', 'cancelled')) DEFAULT 'active',
    renewed_from_id INTEGER REFERENCES subscriptions(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_subscriptions_member ON subscriptions(member_id, status, end_date);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    subscription_id INTEGER REFERENCES subscriptions(id),
    promotion_id INTEGER REFERENCES promotions(id),
    total_vnd INTEGER NOT NULL CHECK (total_vnd >= 0),
    discount_vnd INTEGER NOT NULL DEFAULT 0 CHECK (discount_vnd >= 0),
    paid_vnd INTEGER NOT NULL DEFAULT 0 CHECK (paid_vnd >= 0),
    status TEXT NOT NULL CHECK (status IN ('unpaid', 'partial', 'paid', 'cancelled')) DEFAULT 'unpaid',
    issued_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_invoices_member ON invoices(member_id, status);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd > 0),
    method TEXT NOT NULL CHECK (method IN ('cash', 'transfer')) DEFAULT 'cash',
    received_by INTEGER REFERENCES users(id),
    paid_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_payments_paid_at ON payments(paid_at);

CREATE TABLE IF NOT EXISTS checkins (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    subscription_id INTEGER REFERENCES subscriptions(id),
    checkin_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    checkout_at TEXT,
    source TEXT NOT NULL CHECK (source IN ('manual', 'face')) DEFAULT 'manual',
    device_id INTEGER,
    match_score REAL,
    result TEXT NOT NULL CHECK (result IN ('accepted', 'rejected')) DEFAULT 'accepted',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_checkins_member_time ON checkins(member_id, checkin_at);
CREATE INDEX IF NOT EXISTS idx_checkins_open ON checkins(member_id, checkout_at);

CREATE TABLE IF NOT EXISTS expenses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    spent_on TEXT NOT NULL,
    category TEXT NOT NULL,
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS face_devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    connection_type TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS member_face_enrollments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    device_id INTEGER REFERENCES face_devices(id),
    external_member_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending', 'enrolled', 'disabled')) DEFAULT 'pending',
    enrolled_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS face_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id INTEGER REFERENCES face_devices(id),
    member_id INTEGER REFERENCES members(id),
    external_member_id TEXT NOT NULL DEFAULT '',
    external_event_id TEXT NOT NULL DEFAULT '',
    match_score REAL,
    result TEXT NOT NULL DEFAULT '',
    occurred_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    raw_payload TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    amount_vnd INTEGER NOT NULL CHECK (amount_vnd > 0),
    reason TEXT NOT NULL DEFAULT '',
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS trainers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    full_name TEXT NOT NULL,
    phone TEXT NOT NULL DEFAULT '',
    specialty TEXT NOT NULL DEFAULT '',
    commission_percent INTEGER NOT NULL DEFAULT 0 CHECK (commission_percent >= 0 AND commission_percent <= 100),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS pt_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trainer_id INTEGER NOT NULL REFERENCES trainers(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    scheduled_at TEXT NOT NULL,
    price_vnd INTEGER NOT NULL DEFAULT 0 CHECK (price_vnd >= 0),
    commission_vnd INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('scheduled', 'completed', 'cancelled', 'no_show')) DEFAULT 'scheduled',
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_pt_sessions_time ON pt_sessions(scheduled_at);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id),
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS class_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    trainer_id INTEGER REFERENCES trainers(id),
    starts_at TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 20 CHECK (capacity > 0),
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS class_bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES class_sessions(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    status TEXT NOT NULL CHECK (status IN ('booked', 'waitlist', 'cancelled', 'attended', 'no_show')) DEFAULT 'booked',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_class_bookings_session ON class_bookings(session_id, status);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    price_vnd INTEGER NOT NULL CHECK (price_vnd >= 0),
    stock INTEGER NOT NULL DEFAULT 0 CHECK (stock >= 0),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);

CREATE TABLE IF NOT EXISTS sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    member_id INTEGER REFERENCES members(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    total_vnd INTEGER NOT NULL CHECK (total_vnd >= 0),
    method TEXT NOT NULL CHECK (method IN ('cash', 'transfer')) DEFAULT 'cash',
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS member_measurements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    measured_on TEXT NOT NULL,
    weight_kg REAL,
    height_cm REAL,
    body_fat_percent REAL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def connect(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH))
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, definition: str) -> bool:
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        return True
    return False


def migrate(conn: sqlite3.Connection) -> None:
    # Thêm cột trước, backfill sau: câu UPDATE backfill dùng cả
    # promotions.bonus_days lẫn subscriptions.promotion_id, DB cũ thiếu cột
    # nào cũng sập ngay lúc nâng cấp nếu chạy backfill trước.
    _add_column_if_missing(conn, "promotions", "bonus_days", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "subscriptions", "bonus_days_applied", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "invoices", "due_date", "TEXT")
    _add_column_if_missing(conn, "invoices", "code", "TEXT")
    _add_column_if_missing(conn, "members", "trial_until", "TEXT")
    _add_column_if_missing(conn, "subscriptions", "frozen_until", "TEXT")
    _add_column_if_missing(conn, "subscriptions", "frozen_from", "TEXT")
    _add_column_if_missing(conn, "promotions", "usage_limit", "INTEGER")
    _add_column_if_missing(conn, "subscriptions", "promotion_id", "INTEGER REFERENCES promotions(id)")
    _add_column_if_missing(conn, "subscriptions", "bonus_from_subscription_id", "INTEGER REFERENCES subscriptions(id)")
    _add_column_if_missing(conn, "invoices", "promotion_id", "INTEGER REFERENCES promotions(id)")
    if _add_column_if_missing(conn, "promotions", "applies_to", "TEXT NOT NULL DEFAULT 'all'"):
        # Khuyến mại tặng ngày cũ chỉ dành cho người mới đăng ký.
        conn.execute("UPDATE promotions SET applies_to = 'new_member' WHERE benefit_type = 'bonus_days'")
    _add_column_if_missing(conn, "face_events", "external_event_id", "TEXT NOT NULL DEFAULT ''")
    _add_column_if_missing(conn, "users", "session_version", "INTEGER NOT NULL DEFAULT 0")
    # Khóa lạc quan chống sửa trùng: hai người cùng mở một hội viên/gói/
    # khuyến mại rồi cùng Lưu — người sau phải báo đã có người sửa trước.
    _add_column_if_missing(conn, "members", "version", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "plans", "version", "INTEGER NOT NULL DEFAULT 0")
    _add_column_if_missing(conn, "promotions", "version", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        """
        UPDATE subscriptions SET bonus_days_applied = COALESCE(
            (SELECT bonus_days FROM promotions WHERE promotions.id = subscriptions.promotion_id AND promotions.benefit_type = 'bonus_days'), 0)
        WHERE bonus_days_applied = 0
        """
    )
    conn.execute("UPDATE invoices SET code = 'HD' || printf('%06d', id) WHERE code IS NULL OR code = ''")
    _normalize_stored_phones(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'promotions'").fetchone()
    table_sql = row[0] if row else ""
    if "'bonus_days'" not in table_sql:
        columns = {item[1] for item in conn.execute("PRAGMA table_info(promotions)").fetchall()}
        if "gift_plan_id" in columns:
            gift_days = "CASE WHEN benefit_type = 'gift_plan' THEN COALESCE((SELECT duration_months * 30 FROM plans WHERE plans.id = promotions.gift_plan_id), 0) ELSE bonus_days END"
        else:
            # DB cũ không có cột gift_plan_id: tặng gói cũ tính 0 ngày, không được sập.
            gift_days = "bonus_days"
        applies_to = "applies_to" if "applies_to" in columns else "'all'"
        usage_limit = "usage_limit" if "usage_limit" in columns else "NULL"
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(
            f"""
            CREATE TABLE promotions_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                plan_id INTEGER REFERENCES plans(id),
                benefit_type TEXT NOT NULL CHECK (benefit_type IN ('discount_percent', 'discount_fixed', 'bonus_days')),
                discount_value INTEGER NOT NULL DEFAULT 0,
                bonus_days INTEGER NOT NULL DEFAULT 0,
                applies_to TEXT NOT NULL DEFAULT 'all',
                usage_limit INTEGER,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                deleted_at TEXT
            );
            INSERT INTO promotions_new(id, name, start_date, end_date, plan_id, benefit_type, discount_value, bonus_days, applies_to, usage_limit, is_active, created_at, updated_at, deleted_at)
            SELECT id, name, start_date, end_date, plan_id,
                   CASE WHEN benefit_type = 'gift_plan' THEN 'bonus_days' ELSE benefit_type END,
                   CASE WHEN benefit_type = 'gift_plan' THEN 0 ELSE discount_value END,
                   {gift_days},
                   {applies_to}, {usage_limit},
                   is_active, created_at, updated_at, deleted_at
            FROM promotions;
            DROP TABLE promotions;
            ALTER TABLE promotions_new RENAME TO promotions;
            """
        )
        conn.execute("PRAGMA foreign_keys = ON")


def _normalize_stored_phones(conn: sqlite3.Connection) -> None:
    """Chuẩn hóa SĐT đã lưu từ trước (bỏ khoảng trắng/dấu chấm, +84 -> 0).

    Hàng nào sau khi chuẩn hóa trùng số với hội viên khác thì giữ nguyên để
    khỏi vỡ khóa duy nhất — nhân viên sửa tay sau.
    """
    has_table = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'members'"
    ).fetchone()
    if has_table is None:
        return
    for row in conn.execute("SELECT id, phone FROM members").fetchall():
        normalized = normalize_phone(row["phone"] or "")
        if not normalized or normalized == row["phone"]:
            continue
        try:
            conn.execute("SAVEPOINT phone_norm")
            conn.execute("UPDATE members SET phone = ? WHERE id = ?", (normalized, row["id"]))
            conn.execute("RELEASE phone_norm")
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK TO phone_norm")
            conn.execute("RELEASE phone_norm")


def init_db(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    conn = connect(db_path)
    conn.executescript(SCHEMA)
    migrate(conn)
    row = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role) VALUES (?, ?, ?, 'admin')",
            ("admin", hash_password("admin123"), "Quản trị viên"),
        )
    conn.commit()
    return conn
