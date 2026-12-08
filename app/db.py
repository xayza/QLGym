from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
from datetime import date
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
    queue_shift_days INTEGER NOT NULL DEFAULT 0,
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
CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id, paid_at);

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
CREATE INDEX IF NOT EXISTS idx_face_enrollments_member ON member_face_enrollments(member_id, status, id DESC);
CREATE INDEX IF NOT EXISTS idx_face_enrollments_ext ON member_face_enrollments(external_member_id, status);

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
CREATE INDEX IF NOT EXISTS idx_face_events_member ON face_events(member_id, result, id DESC);
CREATE INDEX IF NOT EXISTS idx_face_events_occurred ON face_events(occurred_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_face_events_ext_event ON face_events(external_event_id);
CREATE INDEX IF NOT EXISTS idx_face_events_ext_member ON face_events(external_member_id, occurred_at);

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
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -8000")
    return conn


def db_file_for_conn(conn: sqlite3.Connection) -> Path | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main" and row[2]:
            return Path(row[2]).resolve()
    return None


def db_dir_for_conn(conn: sqlite3.Connection) -> Path | None:
    db_file = db_file_for_conn(conn)
    return db_file.parent if db_file is not None else None


def persist_face_image(value: str, db_dir: Path | None) -> str:
    """Chuyển chuỗi Base64 data:image/... thành file ảnh nhẹ trong <db_dir>/faces/
    để tránh phình dữ liệu SQLite và giảm hàng trăm lần dung lượng JSON trên máy yếu.
    """
    text = str(value or "").strip()
    if not text or not text.startswith("data:image/") or ";base64," not in text:
        return text
    _header, b64_data = text.split(";base64,", 1)
    try:
        raw_bytes = base64.b64decode("".join(b64_data.split()), validate=True)
    except Exception:
        # Base64 hỏng: bỏ ảnh, không lưu nguyên chuỗi rác (có thể dài hàng MB)
        # vào DB/JSON như trước.
        return ""
    if not raw_bytes or len(raw_bytes) > 5_000_000:
        return ""
    # Chỉ nhận ảnh thật theo magic bytes, không tin mime khai báo: nội dung
    # HTML/SVG đội lốt data:image/png mà lưu thành file .jpg rồi phục vụ
    # trên cùng origin là đường stored-XSS/sniffing. Đuôi file theo magic.
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    elif raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        ext = "webp"
    elif raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        ext = "gif"
    elif raw_bytes.startswith(b"BM"):
        ext = "bmp"
    else:
        return ""
    if db_dir is None:
        return text
    digest = hashlib.sha256(raw_bytes).hexdigest()[:20]
    filename = f"{digest}.{ext}"
    faces_dir = db_dir / "faces"
    faces_dir.mkdir(parents=True, exist_ok=True)
    target = faces_dir / filename
    if not target.exists():
        tmp = faces_dir / f".{filename}.{secrets.token_hex(4)}.tmp"
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, target)
    return f"/faces/{filename}"


def externalize_payload_images(payload: dict, db_dir: Path | None) -> dict:
    """Tách mọi trường ảnh Base64 trong payload máy quét ra file trên ổ cứng.

    Payload máy quét thật hay lồng ảnh trong data/person/... nên phải đi
    đệ quy cả dict/list con, không chỉ khóa ở tầng ngoài cùng — nếu không
    chuỗi Base64 hàng MB vẫn nằm trong raw_payload và bị trả về trình duyệt
    ở mỗi lượt poll.
    """
    if not isinstance(payload, dict) or db_dir is None:
        return payload
    image_keys = ("attenImage", "image", "image_url", "photo", "photo_url", "avatar", "avatar_path", "face_image")

    def walk(node):
        if isinstance(node, dict):
            changed = False
            cleaned = {}
            for key, val in node.items():
                if key in image_keys and isinstance(val, str) and val.startswith("data:image/"):
                    new_val = persist_face_image(val, db_dir)
                    cleaned[key] = new_val
                    changed = changed or new_val != val
                else:
                    new_val = walk(val)
                    cleaned[key] = new_val
                    changed = changed or new_val is not val
            return cleaned if changed else node
        if isinstance(node, list):
            items = [walk(item) for item in node]
            return items if any(new is not old for new, old in zip(items, node)) else node
        return node

    return walk(payload)


def _migrate_inline_face_images(conn: sqlite3.Connection) -> int:
    db_dir = db_dir_for_conn(conn)
    if db_dir is None:
        return 0
    converted = 0
    for row in conn.execute("SELECT id, avatar_path FROM members WHERE avatar_path LIKE 'data:image/%'").fetchall():
        new_url = persist_face_image(row["avatar_path"], db_dir)
        if new_url != row["avatar_path"]:
            conn.execute("UPDATE members SET avatar_path = ? WHERE id = ?", (new_url, row["id"]))
            converted += 1
    for row in conn.execute("SELECT id, raw_payload FROM face_events WHERE raw_payload LIKE '%data:image/%'").fetchall():
        try:
            parsed = json.loads(row["raw_payload"] or "{}")
        except ValueError:
            # JSON hỏng (cắt cụt) vẫn chứa Base64 hàng MB và bị trả nguyên
            # về trình duyệt mỗi lượt poll: thay chuỗi ảnh bằng đường dẫn
            # file (hoặc bỏ hẳn nếu ảnh hỏng) ngay trong chuỗi thô.
            def _replace(match: re.Match) -> str:
                return persist_face_image(match.group(0), db_dir)

            cleaned_text = re.sub(
                r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+",
                _replace,
                row["raw_payload"],
            )
            if cleaned_text != row["raw_payload"]:
                conn.execute(
                    "UPDATE face_events SET raw_payload = ? WHERE id = ?",
                    (cleaned_text, row["id"]),
                )
                converted += 1
            continue
        if isinstance(parsed, dict):
            cleaned = externalize_payload_images(parsed, db_dir)
            if cleaned is not parsed:
                conn.execute(
                    "UPDATE face_events SET raw_payload = ? WHERE id = ?",
                    (json.dumps(cleaned, ensure_ascii=False), row["id"]),
                )
                converted += 1
    return converted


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
    # Số ngày gói xếp hàng đã bị dời do bảo lưu gói trước: mở bảo lưu
    # sớm chỉ dời ngược đúng phần đã dời, không kéo gói sớm hơn ngày gốc.
    _add_column_if_missing(conn, "subscriptions", "queue_shift_days", "INTEGER NOT NULL DEFAULT 0")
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
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_payments_invoice ON payments(invoice_id, paid_at);
        CREATE INDEX IF NOT EXISTS idx_face_enrollments_member ON member_face_enrollments(member_id, status, id DESC);
        CREATE INDEX IF NOT EXISTS idx_face_enrollments_ext ON member_face_enrollments(external_member_id, status);
        CREATE INDEX IF NOT EXISTS idx_face_events_member ON face_events(member_id, result, id DESC);
        CREATE INDEX IF NOT EXISTS idx_face_events_occurred ON face_events(occurred_at DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_face_events_ext_event ON face_events(external_event_id);
        CREATE INDEX IF NOT EXISTS idx_face_events_ext_member ON face_events(external_member_id, occurred_at);
        """
    )
    _normalize_stored_phones(conn)
    _migrate_inline_face_images(conn)
    conn.execute(
        """
        UPDATE face_events
        SET result = 'enrolled'
        WHERE result = 'rejected'
          AND member_id IS NOT NULL
          AND occurred_at <= COALESCE((SELECT created_at FROM members WHERE members.id = face_events.member_id), '')
        """
    )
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


_INIT_LOCK = threading.RLock()
_INITIALIZED_DBS: dict[Path, tuple[int, int]] = {}


def _db_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (st.st_ctime_ns, st.st_ino)
    except OSError:
        return None


def init_db(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve()
    conn = connect(path)
    conn.executescript(SCHEMA)
    migrate(conn)
    row = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role) VALUES (?, ?, ?, 'admin')",
            ("admin", hash_password("admin123"), "Quản trị viên"),
        )
    conn.commit()
    sig = _db_signature(path)
    if sig is not None:
        with _INIT_LOCK:
            _INITIALIZED_DBS[path] = sig
    return conn


@contextlib.contextmanager
def db_session(db_path: str | os.PathLike[str] | None = None):
    """Mở kết nối SQLite cho một phiên làm việc, tự commit/rollback và LUÔN đóng kết nối.

    Khắc phục lỗi `with init_db() as conn:` trong sqlite3 không gọi `conn.close()`
    gây rò rỉ file handle trên Windows và chạy lại migrate() ở mọi request HTTP.
    """
    path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve()
    sig = _db_signature(path)
    with _INIT_LOCK:
        needs_init = sig is None or _INITIALIZED_DBS.get(path) != sig
    if needs_init:
        conn = init_db(path)
    else:
        conn = connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def auto_backup_db(
    db_path: str | os.PathLike[str] | None = None,
    *,
    keep_days: int = 10,
    force: bool = False,
) -> Path | None:
    """Tạo bản sao lưu tự động theo ngày tại <db_dir>/backups/qlgym-YYYY-MM-DD.db
    và xoay vòng giữ tối đa `keep_days` bản gần nhất để không đầy ổ cứng máy yếu.
    """
    src_path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve()
    if not src_path.is_file():
        return None
    backups_dir = src_path.parent / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    dest = backups_dir / f"qlgym-{date.today().isoformat()}.db"

    def prune() -> None:
        # Chỉ xoay vòng file sao lưu theo ngày do app tạo: file tên lạ trong
        # thư mục (bản chép tay qlgym-manual.db...) không bị xóa oan, và
        # cũng không chiếm suất keep_days đẩy bản hôm nay ra bị xóa. Tên
        # giống ngày nhưng ngày không thật (qlgym-2026-13-99.db) hoặc ngày
        # tương lai xa (qlgym-9999-12-31.db) xếp trên bản hôm nay theo tên
        # nên cũng phải loại khỏi suất xoay vòng, không đụng vào chúng.
        def is_real_backup(p: Path) -> bool:
            match = re.fullmatch(r"qlgym-(\d{4}-\d{2}-\d{2})\.db", p.name)
            if not match:
                return False
            try:
                return date.fromisoformat(match.group(1)) <= date.today()
            except ValueError:
                return False

        existing = sorted(
            (p for p in backups_dir.glob("qlgym-*.db") if is_real_backup(p)),
            key=lambda p: p.name,
            reverse=True,
        )
        for old_file in existing[max(keep_days, 1):]:
            try:
                old_file.unlink()
            except OSError:
                pass

    if dest.exists() and not force:
        # Vẫn xoay vòng: bản hôm nay đã có mà không dọn thì file cũ nằm mãi
        # tới ngày mai mới được xóa (keep_days giảm cũng không có tác dụng).
        prune()
        return dest
    tmp_dest = backups_dir / f".{dest.name}.{secrets.token_hex(4)}.tmp"
    src_conn = sqlite3.connect(src_path, timeout=10.0)
    try:
        dst_conn = sqlite3.connect(tmp_dest)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()
    os.replace(tmp_dest, dest)
    prune()
    return dest


def database_health(conn: sqlite3.Connection) -> dict:
    db_file = db_file_for_conn(conn)
    db_size = db_file.stat().st_size if db_file and db_file.is_file() else 0
    wal_file = Path(f"{db_file}-wal") if db_file else None
    wal_size = wal_file.stat().st_size if wal_file and wal_file.is_file() else 0
    db_dir = db_file.parent if db_file else None
    faces_dir = (db_dir / "faces") if db_dir else None
    face_files = list(faces_dir.glob("*.*")) if faces_dir and faces_dir.is_dir() else []
    faces_bytes = sum(f.stat().st_size for f in face_files if f.is_file())
    backups_dir = (db_dir / "backups") if db_dir else None
    def _is_real_backup(p: Path) -> bool:
        match = re.fullmatch(r"qlgym-(\d{4}-\d{2}-\d{2})\.db", p.name)
        if not match:
            return False
        try:
            return date.fromisoformat(match.group(1)) <= date.today()
        except ValueError:
            return False

    backups = (
        sorted((p for p in backups_dir.glob("qlgym-*.db") if _is_real_backup(p)), key=lambda p: p.name, reverse=True)
        if backups_dir and backups_dir.is_dir()
        else []
    )
    counts = {}
    for table in ("members", "subscriptions", "invoices", "payments", "checkins", "face_events"):
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    unknown_faces = int(
        conn.execute(
            "SELECT COUNT(*) FROM face_events WHERE result = 'rejected' AND member_id IS NULL AND external_member_id != ''"
        ).fetchone()[0]
    )
    integrity = str(conn.execute("PRAGMA quick_check").fetchone()[0])
    return {
        "db_size_kb": round((db_size + wal_size) / 1024, 1),
        "faces_count": len(face_files),
        "faces_size_kb": round(faces_bytes / 1024, 1),
        "backups_count": len(backups),
        "latest_backup": backups[0].name if backups else "",
        "counts": counts,
        "unknown_faces": unknown_faces,
        "integrity": integrity,
    }


def optimize_database(conn: sqlite3.Connection) -> dict:
    """Dọn nhẹ dữ liệu: tách ảnh Base64 còn sót, dọn lượt mặt lạ rác cũ > 7 ngày,
    cắt bớt raw_payload cũ ngoài 200 lượt gần nhất, gộp WAL, tối ưu index và sao lưu.
    """
    converted = _migrate_inline_face_images(conn)
    deleted_stale_unknown = conn.execute(
        """
        DELETE FROM face_events
        WHERE result = 'rejected' AND member_id IS NULL
          AND occurred_at < datetime('now', '-7 days')
        """
    ).rowcount
    trimmed_payloads = conn.execute(
        """
        UPDATE face_events
        SET raw_payload = '{}'
        WHERE id < COALESCE((SELECT MAX(id) - 200 FROM face_events), 0)
          AND raw_payload != '{}' AND raw_payload != ''
        """
    ).rowcount
    conn.commit()
    db_dir = db_dir_for_conn(conn)
    removed_orphan_files = 0
    if db_dir is not None and (db_dir / "faces").is_dir():
        referenced: set[str] = set()
        for (ap,) in conn.execute("SELECT avatar_path FROM members WHERE avatar_path LIKE '/faces/%'").fetchall():
            referenced.add(Path(ap).name)
        for (rp,) in conn.execute("SELECT raw_payload FROM face_events WHERE raw_payload LIKE '%/faces/%'").fetchall():
            for token in str(rp).split("/faces/")[1:]:
                fname = token.split('"')[0].split("'")[0].split()[0]
                if fname:
                    referenced.add(fname)
        for f in (db_dir / "faces").glob("*.*"):
            if f.name.startswith("."):
                continue
            if f.name not in referenced:
                try:
                    f.unlink()
                    removed_orphan_files += 1
                except OSError:
                    pass
    conn.execute("PRAGMA optimize")
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
    db_file = db_file_for_conn(conn)
    backup_path = auto_backup_db(db_file, force=True) if db_file else None
    health = database_health(conn)
    return {
        "converted_images": converted,
        "deleted_stale_unknown": max(deleted_stale_unknown, 0),
        "trimmed_payloads": max(trimmed_payloads, 0),
        "removed_orphan_files": removed_orphan_files,
        "backup_file": backup_path.name if backup_path else "",
        "health": health,
    }
