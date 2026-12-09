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
from datetime import date, timedelta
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
    reason TEXT NOT NULL DEFAULT '',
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
    if not text.startswith("data:image/") or ";base64," not in text:
        # Chỉ giữ đường dẫn ảnh nội bộ /faces/ và URL http(s) máy quét gửi
        # kèm; scheme lạ (javascript:, data:text/html...) hay chuỗi khổng
        # lồ từ payload máy quét không được thành avatar_path.
        if len(text) <= 2048 and (
            text.startswith("/faces/") or text.startswith(("http://", "https://"))
        ):
            return text
        return ""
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
    tmp = faces_dir / f".{filename}.{secrets.token_hex(4)}.tmp"
    try:
        faces_dir.mkdir(parents=True, exist_ok=True)
        target = faces_dir / filename
        if not target.is_file():
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, target)
    except OSError:
        # Đĩa đầy/thiếu quyền/faces bị file khác chiếm chỗ: không được làm
        # sập lượt quét hay lúc mở app. Giữ nguyên ảnh inline, lần mở app
        # sau (đĩa đã sửa) migrate sẽ tách ra file lại.
        try:
            tmp.unlink()
        except OSError:
            pass
        return text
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


# Mọi cột code hiện tại dùng, theo từng bảng: (định nghĩa khi ALTER thêm cột,
# giá trị điền cho NULL sẵn có hoặc None nếu NULL là có nghĩa). DB cũ nhiều
# đời thiếu cột nào cũng phải mở được: trước đây SCHEMA tạo index trên cột
# chưa migrate (face_events.external_event_id, members.deleted_at...) nên
# DB cũ sập ngay lúc mở app, chưa kịp chạy migrate.
_T = ("TEXT NOT NULL DEFAULT ''", "''")
_I0 = ("INTEGER NOT NULL DEFAULT 0", "0")
_I1 = ("INTEGER NOT NULL DEFAULT 1", "1")
_NT = ("TEXT", None)
_NI = ("INTEGER", None)
_NR = ("REAL", None)
_TABLE_COLUMNS: dict[str, dict[str, tuple[str, str | None]]] = {
    "users": {"username": _T, "password_hash": _T, "full_name": _T,
              "role": ("TEXT NOT NULL DEFAULT 'staff'", "'staff'"), "is_active": _I1,
              "created_at": _T, "updated_at": _T, "session_version": _I0},
    "members": {"code": _T, "full_name": _T, "phone": _T, "email": _T, "gender": _T,
                "birth_date": _NT, "address": _T, "avatar_path": _T, "note": _T,
                "is_locked": _I0, "trial_until": _NT, "created_at": _T, "updated_at": _T,
                "deleted_at": _NT, "version": _I0},
    "plans": {"name": _T, "price_vnd": _I0,
              "duration_months": ("INTEGER NOT NULL DEFAULT 1", "1"),
              "session_limit": _NI, "description": _T, "is_active": _I1,
              "created_at": _T, "updated_at": _T, "deleted_at": _NT, "version": _I0},
    "promotions": {"name": _T, "start_date": _T, "end_date": _T, "plan_id": _NI,
                   "benefit_type": ("TEXT NOT NULL DEFAULT 'discount_percent'", "'discount_percent'"),
                   "discount_value": _I0, "bonus_days": _I0,
                   "applies_to": ("TEXT NOT NULL DEFAULT 'all'", "'all'"),
                   "usage_limit": _NI, "is_active": _I1, "created_at": _T,
                   "updated_at": _T, "deleted_at": _NT, "version": _I0},
    "subscriptions": {"member_id": _I0, "plan_id": _I0, "promotion_id": _NI,
                      "bonus_from_subscription_id": _NI, "start_date": _T, "end_date": _T,
                      "sessions_total": _NI, "sessions_used": _I0, "bonus_days_applied": _I0,
                      "queue_shift_days": _I0, "frozen_from": _NT, "frozen_until": _NT,
                      "status": ("TEXT NOT NULL DEFAULT 'active'", "'active'"),
                      "renewed_from_id": _NI, "created_at": _T, "updated_at": _T},
    "invoices": {"member_id": _I0, "subscription_id": _NI, "promotion_id": _NI,
                 "total_vnd": _I0, "discount_vnd": _I0, "paid_vnd": _I0,
                 "status": ("TEXT NOT NULL DEFAULT 'unpaid'", "'unpaid'"),
                 "issued_at": _T, "note": _T, "due_date": _NT, "code": _NT},
    "payments": {"invoice_id": _I0, "amount_vnd": _I0,
                 "method": ("TEXT NOT NULL DEFAULT 'cash'", "'cash'"),
                 "received_by": _NI, "paid_at": _T, "note": _T},
    "checkins": {"member_id": _I0, "subscription_id": _NI, "checkin_at": _T,
                 "checkout_at": _NT, "source": ("TEXT NOT NULL DEFAULT 'manual'", "'manual'"),
                 "device_id": _NI, "match_score": _NR,
                 "result": ("TEXT NOT NULL DEFAULT 'accepted'", "'accepted'"), "note": _T},
    "expenses": {"spent_on": _T, "category": _T, "amount_vnd": _I0, "note": _T, "created_at": _T},
    "face_devices": {"name": _T, "model": _T, "connection_type": _T, "address": _T,
                     "is_active": _I1, "created_at": _T},
    "member_face_enrollments": {"member_id": _I0, "device_id": _NI, "external_member_id": _T,
                                "status": ("TEXT NOT NULL DEFAULT 'pending'", "'pending'"),
                                "enrolled_at": _NT, "created_at": _T},
    "face_events": {"device_id": _NI, "member_id": _NI, "external_member_id": _T,
                    "external_event_id": _T, "match_score": _NR, "result": _T, "reason": _T,
                    "occurred_at": _T, "raw_payload": _T},
    "app_settings": {"value": _T, "updated_at": _T},
    "refunds": {"invoice_id": _I0, "member_id": _I0, "amount_vnd": _I0, "reason": _T,
                "created_by": _NI, "created_at": _T},
    "trainers": {"user_id": _NI, "full_name": _T, "phone": _T, "specialty": _T,
                 "commission_percent": _I0, "is_active": _I1, "created_at": _T,
                 "updated_at": _T, "deleted_at": _NT},
    "pt_sessions": {"trainer_id": _I0, "member_id": _I0, "scheduled_at": _T, "price_vnd": _I0,
                    "commission_vnd": _I0,
                    "status": ("TEXT NOT NULL DEFAULT 'scheduled'", "'scheduled'"),
                    "note": _T, "created_at": _T, "updated_at": _T},
    "audit_logs": {"user_id": _NI, "action": _T, "detail": _T, "created_at": _T},
    "class_sessions": {"title": _T, "trainer_id": _NI, "starts_at": _T,
                       "capacity": ("INTEGER NOT NULL DEFAULT 20", "20"),
                       "note": _T, "created_at": _T},
    "class_bookings": {"session_id": _I0, "member_id": _I0,
                       "status": ("TEXT NOT NULL DEFAULT 'booked'", "'booked'"),
                       "created_at": _T, "updated_at": _T},
    "products": {"name": _T, "price_vnd": _I0, "stock": _I0, "is_active": _I1,
                 "created_at": _T, "updated_at": _T, "deleted_at": _NT},
    "sales": {"product_id": _I0, "member_id": _NI, "quantity": _I0, "total_vnd": _I0,
              "method": ("TEXT NOT NULL DEFAULT 'cash'", "'cash'"),
              "created_by": _NI, "created_at": _T},
    "member_measurements": {"member_id": _I0, "measured_on": _T, "weight_kg": _NR,
                            "height_cm": _NR, "body_fat_percent": _NR, "note": _T,
                            "created_at": _T},
}


def _ensure_table_columns(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Thêm cột còn thiếu cho mọi bảng đã tồn tại + điền NULL sẵn có.

    Trả về tập (bảng, cột) vừa thêm. Bảng chưa có thì SCHEMA tạo sau.
    """
    existing_tables = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    added: set[tuple[str, str]] = set()
    for table, columns in _TABLE_COLUMNS.items():
        if table not in existing_tables:
            continue
        present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for column, (definition, _backfill) in columns.items():
            if column not in present:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                added.add((table, column))
        # NULL ở cột không-nullable (dữ liệu cũ) làm code hiện tại vỡ
        # (avatar_path None, is_locked None...): điền mặc định một lượt.
        fills = [
            (column, backfill)
            for column, (_definition, backfill) in columns.items()
            if backfill is not None and column in present
        ]
        if fills:
            assignments = ", ".join(f"{column} = COALESCE({column}, {backfill})" for column, backfill in fills)
            conditions = " OR ".join(f"{column} IS NULL" for column, _backfill in fills)
            conn.execute(f"UPDATE {table} SET {assignments} WHERE {conditions}")
    return added


_INDEX_STATEMENTS = re.findall(r"CREATE (?:UNIQUE )?INDEX[^;]+;", SCHEMA)
_SCHEMA_TABLES_ONLY = re.sub(r"CREATE (?:UNIQUE )?INDEX[^;]+;", "", SCHEMA)


def _create_indexes(conn: sqlite3.Connection) -> None:
    for statement in _INDEX_STATEMENTS:
        try:
            conn.execute(statement)
        except sqlite3.IntegrityError:
            # Dữ liệu cũ trùng SĐT hội viên đang hoạt động: giữ nguyên dữ
            # liệu, bỏ qua chỉ mục duy nhất lần này — app vẫn mở được để
            # nhân viên sửa trùng, lần mở sau chỉ mục tự được tạo lại.
            continue


def _dedupe_invoice_codes(conn: sqlite3.Connection) -> None:
    """Mã hóa đơn phải duy nhất: webhook SePay tra hóa đơn theo mã, mã
    trùng sẵn trong dữ liệu cũ thì tiền ghi vào hóa đơn nào cũng được."""
    rows = conn.execute("SELECT id, code FROM invoices ORDER BY id").fetchall()
    reserved = set()
    for row in rows:
        code = str(row["code"] or "").strip()
        if code and code not in reserved:
            reserved.add(code)
    seen: set[str] = set()
    for row in rows:
        code = str(row["code"] or "").strip()
        if code and code not in seen:
            seen.add(code)
            continue
        number = int(row["id"])
        candidate = f"HD{number:06d}"
        attempts = 0
        while candidate in reserved or candidate in seen:
            number += 1
            attempts += 1
            if number > 999999:
                number = 900000 + int(row["id"])
            candidate = f"HD{number:06d}"
            if attempts > 200000:  # hết dải mã 6 số: mã kèm id vẫn duy nhất
                candidate = f"HD{int(row['id']):06d}-{attempts}"
                break
        conn.execute("UPDATE invoices SET code = ? WHERE id = ?", (candidate, row["id"]))
        seen.add(candidate)


def _backfill_queue_shift_days(conn: sqlite3.Connection) -> None:
    """Dữ liệu cũ trước vòng 23: gói xếp hàng đã bị bảo lưu dời (vòng 22)
    nhưng queue_shift_days = 0 vì cột chưa tồn tại — mở bảo lưu sẽ dời
    ngược đủ remaining, kéo gói sớm hơn ngày gốc (nhất là chuỗi có gói
    đã hủy ở giữa, gói sau chỉ bị dời một phần). Suy phần đã dời từ
    chuỗi gia hạn: ngày bắt đầu gốc của gói xếp hàng là ngày sau ngày
    kết thúc gốc của gói trước (gói trước đang bảo lưu thì trừ cửa sổ
    bảo lưu khỏi ngày kết thúc). Chỉ điền khi suy ra được phần dời > 0
    cho gói tương lai chưa ghi nhận; gói mua lúc đang bảo lưu suy ra
    bằng đúng độ dài bảo lưu nên mở bảo lưu vẫn dời ngược như cũ."""
    today = date.today()
    original_end: dict[int, date] = {}
    rows = conn.execute(
        "SELECT id, start_date, end_date, status, renewed_from_id,"
        " queue_shift_days, frozen_from, frozen_until"
        " FROM subscriptions ORDER BY id"
    ).fetchall()
    for row in rows:
        try:
            start = date.fromisoformat(row["start_date"])
            end = date.fromisoformat(row["end_date"])
        except (TypeError, ValueError):
            continue
        shift = int(row["queue_shift_days"] or 0)
        if shift > 0:
            original_end[row["id"]] = end - timedelta(days=shift)
            continue
        frozen_from, frozen_until = row["frozen_from"], row["frozen_until"]
        if frozen_from and frozen_until and frozen_until >= today.isoformat():
            try:
                freeze_days = (
                    date.fromisoformat(frozen_until) - date.fromisoformat(frozen_from)
                ).days + 1
            except ValueError:
                freeze_days = 0
            if freeze_days > 0:
                original_end[row["id"]] = end - timedelta(days=freeze_days)
                continue
        predecessor_end = original_end.get(row["renewed_from_id"])
        if (
            row["status"] == "active"
            and start > today
            and predecessor_end is not None
        ):
            inferred = (start - (predecessor_end + timedelta(days=1))).days
            if inferred > 0:
                conn.execute(
                    "UPDATE subscriptions SET queue_shift_days = ? WHERE id = ?",
                    (inferred, row["id"]),
                )
                original_end[row["id"]] = end - timedelta(days=inferred)
                continue
        original_end[row["id"]] = end


def migrate(conn: sqlite3.Connection) -> None:
    # Thêm mọi cột còn thiếu trước, backfill sau: câu UPDATE backfill dùng
    # cả promotions.bonus_days lẫn subscriptions.promotion_id, DB cũ thiếu
    # cột nào cũng sập ngay lúc nâng cấp nếu chạy backfill trước.
    added = _ensure_table_columns(conn)
    if ("promotions", "applies_to") in added:
        # Khuyến mại tặng ngày cũ chỉ dành cho người mới đăng ký.
        conn.execute("UPDATE promotions SET applies_to = 'new_member' WHERE benefit_type = 'bonus_days'")
    _backfill_queue_shift_days(conn)
    conn.execute(
        """
        UPDATE subscriptions SET bonus_days_applied = COALESCE(
            (SELECT bonus_days FROM promotions WHERE promotions.id = subscriptions.promotion_id AND promotions.benefit_type = 'bonus_days'), 0)
        WHERE bonus_days_applied = 0
        """
    )
    _dedupe_invoice_codes(conn)
    _create_indexes(conn)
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
                deleted_at TEXT,
                version INTEGER NOT NULL DEFAULT 0
            );
            INSERT INTO promotions_new(id, name, start_date, end_date, plan_id, benefit_type, discount_value, bonus_days, applies_to, usage_limit, is_active, created_at, updated_at, deleted_at, version)
            SELECT id, name, start_date, end_date, plan_id,
                   CASE WHEN benefit_type = 'gift_plan' THEN 'bonus_days'
                        WHEN benefit_type IN ('discount_percent', 'discount_fixed', 'bonus_days') THEN benefit_type
                        ELSE 'discount_percent' END,
                   CASE WHEN benefit_type = 'gift_plan' THEN 0 ELSE discount_value END,
                   {gift_days},
                   {applies_to}, {usage_limit},
                   is_active, created_at, updated_at, deleted_at, version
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
    # Khóa toàn bộ quá trình mở/nâng cấp: nhiều luồng cùng mở DB lần đầu
    # (máy quét + trình duyệt dồn lúc khởi động) trước đây cùng ALTER TABLE
    # một cột và sập "duplicate column name".
    with _INIT_LOCK:
        conn = connect(path)
        try:
            # Bổ sung cột cho bảng cũ TRƯỚC khi tạo index: SCHEMA tạo index
            # trên cột đời sau (external_event_id, deleted_at...) nên chạy
            # nguyên SCHEMA trên DB cũ là sập trước khi migrate kịp chạy.
            _ensure_table_columns(conn)
            conn.executescript(_SCHEMA_TABLES_ONLY)
            migrate(conn)
            row = conn.execute("SELECT id FROM users WHERE username = 'admin'").fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users(username, password_hash, full_name, role) VALUES (?, ?, ?, 'admin')",
                    ("admin", hash_password("admin123"), "Quản trị viên"),
                )
            conn.commit()
        except Exception:
            conn.close()
            raise
        sig = _db_signature(path)
        if sig is not None:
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


def _is_real_backup_file(p: Path) -> bool:
    """File sao lưu theo ngày do app tạo: tên qlgym-YYYY-MM-DD.db với ngày
    thật không ở tương lai, và là file thật (thư mục trùng tên không tính)."""
    if not p.is_file():
        return False
    match = re.fullmatch(r"qlgym-(\d{4}-\d{2}-\d{2})\.db", p.name)
    if not match:
        return False
    try:
        return date.fromisoformat(match.group(1)) <= date.today()
    except ValueError:
        return False


def _backup_file_ok(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        check = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            return str(check.execute("PRAGMA quick_check").fetchone()[0]) == "ok"
        finally:
            check.close()
    except (OSError, sqlite3.Error):
        return False


def auto_backup_db(
    db_path: str | os.PathLike[str] | None = None,
    *,
    keep_days: int = 10,
    force: bool = False,
) -> Path | None:
    """Tạo bản sao lưu tự động theo ngày tại <db_dir>/backups/qlgym-YYYY-MM-DD.db
    và xoay vòng giữ tối đa `keep_days` bản gần nhất để không đầy ổ cứng máy yếu.

    Sao lưu hỏng (đĩa đầy, thiếu quyền, backups bị file chiếm chỗ...) trả
    None thay vì ném lỗi: sao lưu là việc phụ, không được làm app không
    khởi động được hay sập nút tối ưu/đóng cửa.
    """
    try:
        keep = max(int(keep_days), 1)
    except (TypeError, ValueError):
        keep = 10
    src_path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve()
    if not src_path.is_file():
        return None
    backups_dir = src_path.parent / "backups"
    try:
        backups_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    if not backups_dir.is_dir():
        return None
    dest = backups_dir / f"qlgym-{date.today().isoformat()}.db"
    if dest.exists() and not dest.is_file():
        return None

    def prune() -> None:
        # Chỉ xoay vòng file sao lưu theo ngày do app tạo: file tên lạ trong
        # thư mục (bản chép tay qlgym-manual.db...) không bị xóa oan, và
        # cũng không chiếm suất keep_days đẩy bản hôm nay ra bị xóa.
        try:
            existing = sorted(
                (p for p in backups_dir.glob("qlgym-*.db") if _is_real_backup_file(p)),
                key=lambda p: p.name,
                reverse=True,
            )
        except OSError:
            return
        for old_file in existing[keep:]:
            try:
                old_file.unlink()
            except OSError:
                pass

    if dest.is_file() and not force and _backup_file_ok(dest):
        # Vẫn xoay vòng: bản hôm nay đã có mà không dọn thì file cũ nằm mãi
        # tới ngày mai mới được xóa (keep_days giảm cũng không có tác dụng).
        # Bản hôm nay rỗng/hỏng thì không tin: tạo lại ở dưới, tránh prune
        # xóa bản cũ tốt trong khi bản hôm nay không khôi phục được.
        prune()
        return dest
    tmp_dest = backups_dir / f".{dest.name}.{secrets.token_hex(4)}.tmp"
    try:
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
    except (OSError, sqlite3.Error):
        try:
            tmp_dest.unlink()
        except OSError:
            pass
        return None
    prune()
    return dest


def database_health(conn: sqlite3.Connection) -> dict:
    db_file = db_file_for_conn(conn)
    db_size = db_file.stat().st_size if db_file and db_file.is_file() else 0
    wal_file = Path(f"{db_file}-wal") if db_file else None
    wal_size = wal_file.stat().st_size if wal_file and wal_file.is_file() else 0
    db_dir = db_file.parent if db_file else None
    faces_dir = (db_dir / "faces") if db_dir else None
    face_files = []
    if faces_dir and faces_dir.is_dir():
        try:
            # Chỉ đếm file ảnh thật: thư mục trùng tên và file tạm đang ghi
            # không phải ảnh mặt.
            face_files = [
                f for f in faces_dir.iterdir()
                if f.is_file() and not f.name.startswith(".")
            ]
        except OSError:
            face_files = []
    faces_bytes = 0
    for f in face_files:
        try:
            faces_bytes += f.stat().st_size
        except OSError:
            pass
    backups_dir = (db_dir / "backups") if db_dir else None
    backups = (
        sorted((p for p in backups_dir.glob("qlgym-*.db") if _is_real_backup_file(p)), key=lambda p: p.name, reverse=True)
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
        # Ảnh còn được tham chiếu ở avatar_path hoặc bất cứ đâu trong
        # raw_payload (kể cả payload cắt cụt không phải JSON chuẩn): bắt
        # tên file bằng regex, cách tách chuỗi cũ xóa nhầm ảnh đang dùng
        # khi payload dạng {"avatar":(/faces/x.jpg)}.
        referenced: set[str] = set()
        face_ref = re.compile(r"/faces/([A-Za-z0-9][A-Za-z0-9._-]*)")
        for (ap,) in conn.execute("SELECT avatar_path FROM members WHERE avatar_path LIKE '%/faces/%'").fetchall():
            referenced.update(face_ref.findall(str(ap or "")))
        for (rp,) in conn.execute("SELECT raw_payload FROM face_events WHERE raw_payload LIKE '%/faces/%'").fetchall():
            referenced.update(face_ref.findall(str(rp or "")))
        import time as _time

        try:
            entries = list((db_dir / "faces").iterdir())
        except OSError:
            entries = []
        for f in entries:
            if not f.is_file():
                continue
            if f.name.startswith("."):
                # File tạm ghi dở đã cũ (>1 giờ, chắc chắn không còn luồng
                # nào đang ghi) thì dọn; file tạm mới giữ nguyên.
                try:
                    stale_tmp = f.name.endswith(".tmp") and f.stat().st_mtime < _time.time() - 3600
                except OSError:
                    stale_tmp = False
                if not stale_tmp:
                    continue
            elif f.name in referenced:
                continue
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
