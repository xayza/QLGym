from __future__ import annotations

import base64
import contextlib
import hashlib
import html
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import sys
import threading
import unicodedata
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "qlgym.db"


def app_data_dir() -> Path:
    """Thư mục dữ liệu người dùng: bản đóng gói để DB ở
    %APPDATA%/QLGym tách khỏi thư mục cài (cập nhật không mất dữ
    liệu); chạy dev python run.py vẫn data/ như cũ. QLGYM_DATA_DIR
    ghi đè được khi cần."""
    override = os.environ.get("QLGYM_DATA_DIR", "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        appdata = os.environ.get("APPDATA", "").strip()
        return (Path(appdata) / "QLGym") if appdata else Path.home() / ".qlgym"
    return BASE_DIR / "data"


def default_db_path() -> Path:
    if not getattr(sys, "frozen", False) and not os.environ.get(
            "QLGYM_DATA_DIR", "").strip():
        return DEFAULT_DB_PATH
    target = app_data_dir() / "qlgym.db"
    if getattr(sys, "frozen", False) and not target.exists():
        # Tự chuyển DB cũ data/qlgym.db cạnh file exe/thư mục cài sang
        # thư mục dữ liệu người dùng một lần, không ghi đè bản mới.
        for legacy in (Path(sys.executable).resolve().parent / "data" / "qlgym.db",
                       DEFAULT_DB_PATH):
            if legacy.exists() and legacy.resolve() != target.resolve():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy, target)
                for suffix in ("-wal", "-shm"):
                    side = Path(str(legacy) + suffix)
                    if side.exists():
                        shutil.copy2(side, Path(str(target) + suffix))
                break
    return target


def app_data_dir() -> Path:
    """Thư mục dữ liệu người dùng: bản đóng gói để DB ở
    %APPDATA%/QLGym tách khỏi thư mục cài (cập nhật không mất dữ
    liệu); chạy dev python run.py vẫn data/ như cũ. QLGYM_DATA_DIR
    ghi đè được khi cần."""
    override = os.environ.get("QLGYM_DATA_DIR", "").strip()
    if override:
        return Path(override)
    if getattr(sys, "frozen", False):
        appdata = os.environ.get("APPDATA", "").strip()
        return (Path(appdata) / "QLGym") if appdata else Path.home() / ".qlgym"
    return BASE_DIR / "data"


def default_db_path() -> Path:
    if not getattr(sys, "frozen", False) and not os.environ.get(
            "QLGYM_DATA_DIR", "").strip():
        return DEFAULT_DB_PATH
    target = app_data_dir() / "qlgym.db"
    if getattr(sys, "frozen", False) and not target.exists():
        # Tự chuyển DB cũ data/qlgym.db cạnh file exe/thư mục cài sang
        # thư mục dữ liệu người dùng một lần, không ghi đè bản mới.
        for legacy in (Path(sys.executable).resolve().parent / "data" / "qlgym.db",
                       DEFAULT_DB_PATH):
            if legacy.exists() and legacy.resolve() != target.resolve():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(legacy, target)
                for suffix in ("-wal", "-shm"):
                    side = Path(str(legacy) + suffix)
                    if side.exists():
                        shutil.copy2(side, Path(str(target) + suffix))
                break
    return target


def normalize_phone(phone: str) -> str:
    """Chuẩn hóa SĐT về dạng 0xxxxxxxxx: bỏ khoảng trắng/dấu chấm/gạch, +84 thành 0."""
    # Chữ số toàn giác (０９０...) gõ từ bàn phím lạ cũng là cùng số.
    if isinstance(phone, (bytes, bytearray)):
        phone = bytes(phone).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(phone or "")).strip()
    # Chữ số thập phân Unicode khác (Ả Rập ٠٩٠..., Devanagari...) là
    # cùng dãy số: NFKC không đổi chúng, lọc [0-9] nguyên văn thì SĐT
    # lưu/gõ dạng này thành rỗng, tìm không ra và hiện sai số.
    text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in text)
    # SĐT lưu dạng số thực (TEXT affinity thành "901234567.0") là cùng
    # số với 0901234567: giữ đuôi .0 thì dãy số thừa một số 0 cuối,
    # tìm/hiện/xuất đều sai số.
    float_text = re.fullmatch(r"\+?([0-9]+)[.,]0+", text)
    if float_text:
        text = float_text.group(1)
    digits = "".join(ch for ch in text if ch in "0123456789")
    # +84 kèm số 0 đầu (+84 0901234567) và dạng quốc tế 0084... là cùng
    # một số với 0901234567: không xử lý thì một người thành hai hồ sơ,
    # dạng đã lưu sai 00901234567 cũng phải về đúng số khi mở DB.
    if digits.startswith("0084"):
        digits = digits[2:]
    if digits.startswith("84") and len(digits) >= 11:
        digits = "0" + digits[2:]
        if digits.startswith("00") and len(digits) in (11, 12):
            digits = digits[1:]
    elif digits.startswith("00") and len(digits) in (11, 12) and digits[2] in "2356789":
        digits = digits[1:]
    elif len(digits) == 9 and digits[0] in "35789":
        # Di động Việt thiếu số 0 đầu (901234567) là cùng số với
        # 0901234567: không chuẩn hóa thì một người thành hai hồ sơ,
        # quét bằng SĐT nhận lệch người.
        digits = "0" + digits
    return digits


def hash_password(password: str, salt: str | None = None) -> str:
    # Mật khẩu tiếng Việt dạng tổ hợp (NFC) và dạng rời (NFD) nhìn giống
    # hệt nhưng khác byte: chuẩn hóa NFC khi băm để gõ bằng bộ gõ nào
    # cũng vào được như tên đăng nhập.
    salt = (salt or secrets.token_hex(16)).lower()
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        unicodedata.normalize("NFC", password).encode("utf-8"),
        bytes.fromhex(salt), 120_000)
    return f"pbkdf2_sha256${salt}${digest.hex()}"


def verify_password(password: str, stored: object) -> bool:
    # Hash trong DB hỏng (salt không phải hex, dài bất thường) thì coi như
    # sai mật khẩu, không vỡ ValueError thành lỗi 500 lúc đăng nhập.
    # Hash đời cũ dạng BLOB/toàn giác/hoa/thừa khoảng trắng vẫn là cùng
    # hash; hash cũ băm nguyên dạng NFD cũng nhận mật khẩu gõ NFC.
    if not isinstance(password, str):
        return False
    if isinstance(stored, (bytes, bytearray)):
        stored = bytes(stored).decode("utf-8", errors="ignore")
    if not isinstance(stored, str):
        return False
    text = unicodedata.normalize("NFKC", stored).strip()
    try:
        scheme, salt, digest = text.split("$", 2)
    except ValueError:
        return False
    scheme = scheme.strip().lower()
    salt = salt.strip().lower()
    digest = digest.strip().lower()
    if scheme != "pbkdf2_sha256" or not (16 <= len(salt) <= 64) or len(digest) != 64:
        return False
    try:
        salt_bytes = bytes.fromhex(salt)
        bytes.fromhex(digest)
    except ValueError:
        return False
    candidates = {
        password,
        unicodedata.normalize("NFC", password),
        unicodedata.normalize("NFD", password),
    }
    return any(
        secrets.compare_digest(
            hashlib.pbkdf2_hmac(
                "sha256", candidate.encode("utf-8"),
                salt_bytes, 120_000).hex(),
            digest)
        for candidate in candidates)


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
    member_kind TEXT NOT NULL DEFAULT 'member',
    lead_status TEXT NOT NULL DEFAULT '',
    converted_at TEXT,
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
    promotion_name_snapshot TEXT NOT NULL DEFAULT '',
    plan_name_snapshot TEXT NOT NULL DEFAULT '',
    missed_promotions_snapshot TEXT,
    bonus_from_subscription_id INTEGER REFERENCES subscriptions(id),
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    sessions_total INTEGER,
    sessions_used INTEGER NOT NULL DEFAULT 0,
    bonus_days_applied INTEGER NOT NULL DEFAULT 0,
    manual_bonus_days INTEGER NOT NULL DEFAULT 0,
    queue_shift_days INTEGER NOT NULL DEFAULT 0,
    frozen_until TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'expired', 'changed', 'cancelled')) DEFAULT 'active',
    renewed_from_id INTEGER REFERENCES subscriptions(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_subscriptions_member ON subscriptions(member_id, status, end_date);

CREATE TABLE IF NOT EXISTS subscription_freezes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
    member_id INTEGER NOT NULL REFERENCES members(id),
    frozen_from TEXT NOT NULL,
    frozen_until TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_subscription_freezes_member ON subscription_freezes(member_id, frozen_from);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    subscription_id INTEGER REFERENCES subscriptions(id),
    promotion_id INTEGER REFERENCES promotions(id),
    promotion_name_snapshot TEXT NOT NULL DEFAULT '',
    total_vnd INTEGER NOT NULL CHECK (total_vnd >= 0),
    discount_vnd INTEGER NOT NULL DEFAULT 0 CHECK (discount_vnd >= 0),
    credit_vnd INTEGER NOT NULL DEFAULT 0 CHECK (credit_vnd >= 0),
    cancel_wipe_vnd INTEGER NOT NULL DEFAULT 0 CHECK (cancel_wipe_vnd >= 0),
    paid_vnd INTEGER NOT NULL DEFAULT 0 CHECK (paid_vnd >= 0),
    status TEXT NOT NULL CHECK (status IN ('unpaid', 'partial', 'paid', 'cancelled')) DEFAULT 'unpaid',
    invoice_kind TEXT NOT NULL DEFAULT 'subscription',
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
    product_name_snapshot TEXT NOT NULL DEFAULT '',
    total_vnd INTEGER NOT NULL CHECK (total_vnd >= 0),
    method TEXT NOT NULL CHECK (method IN ('cash', 'transfer')) DEFAULT 'cash',
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS day_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    member_id INTEGER NOT NULL REFERENCES members(id),
    invoice_id INTEGER REFERENCES invoices(id),
    valid_date TEXT NOT NULL,
    price_vnd INTEGER NOT NULL DEFAULT 0 CHECK (price_vnd >= 0),
    member_name_snapshot TEXT NOT NULL DEFAULT '',
    member_phone_snapshot TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('valid', 'cancelled')) DEFAULT 'valid',
    sold_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    deleted_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_day_tickets_member_date ON day_tickets(member_id, valid_date);
CREATE INDEX IF NOT EXISTS idx_day_tickets_valid_date ON day_tickets(valid_date);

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


def _resolve_db_path(db_path: str | os.PathLike[str] | None = None) -> Path:
    # QLGYM_DB để trống/toàn khoảng trắng (file .env mẫu chưa điền)
    # là chưa cấu hình: dùng mặc định thay vì mở thư mục hiện tại
    # thành file DB và app không khởi động được.
    raw = db_path
    if raw is None or not str(raw).strip():
        raw = os.environ.get("QLGYM_DB", "")
    if not str(raw).strip():
        raw = default_db_path()
    return Path(raw)


def connect(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = _resolve_db_path(db_path)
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


def _face_ref_candidate(text: str) -> str:
    """Giai ma tham chieu anh dang bien the ma hoa ve dang thuong:
    /faces%2Fkeep.jpg, /faces&#47;keep.jpg, slash Unicode/fullwidth,
    fac\\u0065s/keep.jpg, ma hoa kep %252F. Chi giai ma dau gach
    cheo/ky tu dieu khien, giu nguyen %XX khac trong ten file
    (keep%20x.jpg van la ten ma hoa nhu cu)."""
    candidate = html.unescape(str(text or ""))
    candidate = unicodedata.normalize("NFKC", candidate)
    candidate = re.sub(
        r"\\u([0-9a-fA-F]{4})",
        lambda m: chr(int(m.group(1), 16)), candidate)
    candidate = candidate.translate(
        {0x2215: "/", 0x2044: "/", 0x29F8: "/", 0x29F5: "\\"})
    for _ in range(3):
        decoded = re.sub(r"(?i)%5c", lambda m: "\\", re.sub(r"(?i)%2f", "/", candidate))
        if decoded == candidate:
            break
        candidate = decoded
    return candidate


def persist_face_image(value: str, db_dir: Path | None) -> str:
    """Chuyển chuỗi Base64 data:image/... thành file ảnh nhẹ trong <db_dir>/faces/
    để tránh phình dữ liệu SQLite và giảm hàng trăm lần dung lượng JSON trên máy yếu.
    """
    text = str(value or "").strip()
    # Scheme/mime/marker base64 không phân biệt hoa thường theo chuẩn
    # data URI: máy quét gửi DATA:IMAGE/JPEG;BASE64, mà xét chính xác
    # chữ thường thì ảnh bị coi là rác và migration xóa mất avatar.
    data_match = re.match(r"data:image/[^;,]*(?:;[^;,]*)*;base64,", text, re.IGNORECASE)
    if data_match:
        b64_data = text[data_match.end():]
    elif len(text) > 100 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", text):
        # Base64 thô không tiền tố (avatar/payload đời cũ): vẫn phải qua
        # kiểm tra magic bytes ở dưới mới được nhận là ảnh.
        b64_data = text
    else:
        # Chỉ giữ đường dẫn ảnh nội bộ /faces/<tên file> và URL http(s)
        # sạch máy quét gửi kèm; scheme lạ (javascript:, data:text/html...),
        # đường dẫn leo thư mục (/faces/../), dấu ngoặc/khoảng trắng hay
        # chuỗi khổng lồ từ payload máy quét không được thành avatar_path.
        # Tham chiếu mã hóa dấu gạch (/faces%2Fkeep.jpg, entity,
        # slash Unicode/fullwidth, fac\u0065s/...) là cùng file
        # faces/keep.jpg: xét nguyên văn thì avatar bị xóa rồi
        # optimize dọn luôn file đang dùng (vòng 223). Giải mã
        # trước rồi mới xét, leo thư mục mã hóa vẫn bị chặn dưới.
        candidate = _face_ref_candidate(text)
        if len(candidate) <= 2048 and re.fullmatch(
            r"/faces/[^\s/\\\"'<>`][^\s/\\\"'<>`]*", candidate,
            re.IGNORECASE
        ) and ".." not in candidate and not any(
            unicodedata.category(ch) in {"Cf", "Cc", "Cs", "Zl", "Zp"}
            for ch in candidate):
            # /FACES/ hoa đời cũ là cùng thư mục faces: giữ nguyên
            # hoa thì route /faces/ không phục vụ, migration xóa mất
            # avatar dù file còn đó; chuẩn hóa tiền tố về /faces/.
            return "/faces/" + candidate[len("/faces/"):]
        if len(text) <= 2048 and text.lower().startswith(("http://", "https://")) and not re.search(
            r"[\s\"'<>\\`\u200b-\u200f\u202a-\u202e\u2060\ufeff]", text
        ):
            # URL không host hoặc chứa credential (user:pass@host):
            # avatar trả cho mọi vai trò, trình duyệt sẽ gửi credential
            # đó tới host lạ mỗi lần hiện hồ sơ.
            authority = re.split(r"[/?#]", text.split("://", 1)[1], 1)[0]
            if authority and "@" not in authority:
                return text
        return ""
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
        # File trùng tên hash nhưng rỗng/hỏng (ghi dở lần trước, đĩa lỗi)
        # không được tin luôn: ảnh sẽ vỡ vĩnh viễn. So nội dung, lệch thì
        # ghi lại đúng bytes theo hash.
        if not (target.is_file() and target.read_bytes() == raw_bytes):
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


def externalize_payload_images(payload, db_dir: Path | None):
    """Tách mọi trường ảnh Base64 trong payload máy quét ra file trên ổ cứng.

    Payload máy quét thật hay lồng ảnh trong data/person/... nên phải đi
    đệ quy cả dict/list con, không chỉ khóa ở tầng ngoài cùng — nếu không
    chuỗi Base64 hàng MB vẫn nằm trong raw_payload và bị trả về trình duyệt
    ở mỗi lượt poll.
    """
    if not isinstance(payload, (dict, list)) or db_dir is None:
        return payload
    # Khóa ảnh camelCase (faceImage/imageUrl/photoUrl/avatarPath) máy
    # quét/DAHAHI hay gửi: chuẩn hóa bỏ _/- và viết thường trước khi so,
    # không thì ảnh Base64 nằm nguyên trong raw_payload qua mọi lần poll.
    image_keys = {"attenimage", "image", "imageurl", "photo", "photourl",
                  "avatar", "avatarpath", "faceimage"}

    def walk(node, depth=0):
        # Payload lồng sâu hàng nghìn tầng (máy quét/DAHAHI gửi rác) không
        # được làm vỡ RecursionError: quá sâu thì giữ nguyên, khâu cắt
        # payload lúc lưu đã bỏ phần sâu hơn 6 tầng.
        if depth > 20:
            return node
        if isinstance(node, dict):
            changed = False
            cleaned = {}
            for key, val in node.items():
                if re.sub(r"[^a-z0-9]", "", unicodedata.normalize(
                        "NFKC", str(key)).lower()) in image_keys and isinstance(val, str) and (
                    val.lower().startswith("data:image/")
                    or (
                        len(val) > 100
                        and all(char.isalnum() or char in "+/= \t\r\n" for char in val[:200])
                    )
                ):
                    # Base64 thô không tiền tố cũng tách ra file, không nằm
                    # nguyên trong raw_payload rồi poll trả chuỗi khổng lồ.
                    image = val if val.lower().startswith("data:image/") else f"data:image/jpeg;base64,{val}"
                    new_val = persist_face_image(image, db_dir)
                    cleaned[key] = new_val
                    changed = changed or new_val != val
                else:
                    new_val = walk(val, depth + 1)
                    cleaned[key] = new_val
                    changed = changed or new_val is not val
            return cleaned if changed else node
        if isinstance(node, list):
            items = [walk(item, depth + 1) for item in node]
            return items if any(new is not old for new, old in zip(items, node)) else node
        return node

    return walk(payload)


def _migrate_inline_face_images(conn: sqlite3.Connection) -> int:
    db_dir = db_dir_for_conn(conn)
    if db_dir is None:
        return 0
    converted = 0
    # Avatar đời cũ có thể là data URI (LIKE của SQLite không phân biệt
    # hoa thường ASCII nên DATA:IMAGE cũng khớp) hoặc Base64 thô dài:
    # cả hai đều phải tách ra file, không nằm nguyên trong DB/API.
    avatar_generated = any(
        row[1] == "avatar_path" and row[6] in (2, 3)
        for row in conn.execute("PRAGMA table_xinfo(members)"))
    for row in conn.execute(
        "SELECT id, avatar_path FROM members"
        " WHERE avatar_path IS NOT NULL AND avatar_path != ''"
    ).fetchall() if not avatar_generated else []:
        # Avatar đời cũ scheme lạ/URL credential/đường /faces/ mất file
        # cũng phải dọn: để nguyên thì hồ sơ vỡ ảnh vĩnh viễn hoặc lộ
        # credential, ảnh quét mới không thay vào được.
        raw_avatar = row["avatar_path"]
        if isinstance(raw_avatar, (bytes, bytearray)):
            raw_avatar = bytes(raw_avatar)
            if raw_avatar.startswith(
                    (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM")) or (
                    raw_avatar[:4] == b"RIFF" and raw_avatar[8:12] == b"WEBP"):
                raw_avatar = ("data:image/jpeg;base64,"
                              + base64.b64encode(raw_avatar).decode())
            else:
                raw_avatar = raw_avatar.decode("utf-8", errors="ignore")
        new_url = persist_face_image(raw_avatar, db_dir)
        if new_url.startswith("/faces/"):
            # Avatar đời cũ URL-encoded/kèm query: file thật còn đó
            # thì chuẩn hóa về tên file thật, không xóa avatar rồi
            # optimize xóa luôn file đang được tham chiếu.
            face_name = urllib.parse.unquote(
                new_url.removeprefix("/faces/")
                .split("?", 1)[0].split("#", 1)[0])
            if face_name and "/" not in face_name \
                    and (db_dir / "faces" / face_name).is_file():
                new_url = f"/faces/{face_name}"
        if new_url.startswith("/faces/") and not (
                db_dir / "faces" / new_url.removeprefix("/faces/")
        ).is_file():
            # '/faces/keep.jpg.' đời cũ: file thật keep.jpg còn đó thì
            # chuẩn hóa đường dẫn, không xóa avatar rồi optimize xóa
            # luôn file ảnh đang được tham chiếu.
            stripped = new_url.rstrip(".")
            if stripped != new_url and (
                    db_dir / "faces" / stripped.removeprefix("/faces/")
            ).is_file():
                new_url = stripped
            else:
                new_url = ""
        if new_url != row["avatar_path"]:
            # Chỉ ghi đè đúng giá trị đã đọc: avatar mới hơn từ bản app
            # kia không bị ảnh cũ đã tách ghi đè ngược.
            cur = conn.execute(
                "UPDATE members SET avatar_path = ?"
                " WHERE id = ? AND avatar_path = ?",
                (new_url, row["id"], row["avatar_path"]))
            converted += cur.rowcount
    # Base64 thô không tiền tố data: trong payload cũng phải tách: chỉ
    # lọc LIKE data:image thì chuỗi ảnh hàng MB nằm mãi trong DB.
    for row in conn.execute(
        "SELECT id, raw_payload FROM face_events"
        " WHERE raw_payload LIKE '%data:image/%' OR LENGTH(raw_payload) > 150"
    ).fetchall():
        raw_payload = row["raw_payload"]
        if isinstance(raw_payload, (bytes, bytearray)):
            raw_payload = bytes(raw_payload).decode("utf-8", errors="ignore")
        try:
            parsed = json.loads(raw_payload or "{}")
            # Lồng quá sâu thì externalize dừng ở tầng 20, ảnh inline ở
            # tầng sâu hơn vẫn nằm nguyên: chuyển sang đường regex dưới.
            stack = [(parsed, 0)]
            while stack:
                node, depth = stack.pop()
                if depth > 20:
                    raise RecursionError("payload nested too deep")
                if isinstance(node, dict):
                    stack.extend((val, depth + 1) for val in node.values())
                elif isinstance(node, list):
                    stack.extend((val, depth + 1) for val in node)
            if isinstance(parsed, (dict, list)):
                cleaned = externalize_payload_images(parsed, db_dir)
                if cleaned is not parsed:
                    cur = conn.execute(
                        "UPDATE face_events SET raw_payload = ?"
                        " WHERE id = ? AND raw_payload = ?",
                        (json.dumps(cleaned, ensure_ascii=False),
                         row["id"], row["raw_payload"]),
                    )
                    converted += cur.rowcount
                continue
            if isinstance(parsed, str) and (
                "data:image/" in parsed.lower()
                or (len(parsed) > 100 and re.fullmatch(r"[A-Za-z0-9+/=\s]+", parsed))
            ):
                # Payload JSON dạng chuỗi đơn chứa nguyên data URI/Base64
                # thô cũng phải tách ảnh, không nằm hàng MB trong raw_payload.
                raise ValueError("scalar payload with inline image")
            continue
        except (ValueError, RecursionError):
            # JSON hỏng (cắt cụt) vẫn chứa Base64 hàng MB và bị trả nguyên
            # về trình duyệt mỗi lượt poll: thay chuỗi ảnh bằng đường dẫn
            # file (hoặc bỏ hẳn nếu ảnh hỏng) ngay trong chuỗi thô. Chỉ
            # khớp cụm Base64 đủ bộ bốn ký tự, không ăn khoảng trắng +
            # chữ thường phía sau ảnh như regex cũ.
            def _replace(match: re.Match) -> str:
                return persist_face_image(match.group(0), db_dir)

            cleaned_text = re.sub(
                r"data:image/[^;,\s\"']+(?:;[^;,\s\"']*)*;base64,"
                r"(?:[A-Za-z0-9+/]{4})*(?:[A-Za-z0-9+/]{2}==|[A-Za-z0-9+/]{3}=)?",
                _replace,
                raw_payload,
                flags=re.IGNORECASE,
            )
            if cleaned_text == raw_payload:
                # Chuỗi đơn Base64 thô (không tiền tố data:) bọc JSON.
                try:
                    scalar = json.loads(raw_payload or "")
                except ValueError:
                    scalar = None
                if isinstance(scalar, str) and len(scalar) > 100 and re.fullmatch(
                    r"[A-Za-z0-9+/=\s]+", scalar
                ):
                    image = persist_face_image(
                        f"data:image/jpeg;base64,{scalar}", db_dir)
                    cleaned_text = json.dumps(image, ensure_ascii=False)
            if cleaned_text != raw_payload or isinstance(
                    row["raw_payload"], (bytes, bytearray)):
                cur = conn.execute(
                    "UPDATE face_events SET raw_payload = ?"
                    " WHERE id = ? AND raw_payload = ?",
                    (cleaned_text, row["id"], row["raw_payload"]),
                )
                converted += cur.rowcount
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
              "created_at": _T, "updated_at": _T, "session_version": _I0,
              "version": _I0},
    "members": {"code": _T, "full_name": _T, "phone": _T, "email": _T, "gender": _T,
                "birth_date": _NT, "address": _T, "avatar_path": _T, "note": _T,
                "is_locked": _I0, "trial_until": _NT,
                "member_kind": ("TEXT NOT NULL DEFAULT 'member'", "'member'"),
                "lead_status": _T, "converted_at": _NT,
                "created_at": _T, "updated_at": _T,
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
                      "promotion_name_snapshot": _T, "plan_name_snapshot": _T,
                      "missed_promotions_snapshot": _NT,
                      "bonus_from_subscription_id": _NI, "start_date": _T, "end_date": _T,
                      "sessions_total": _NI, "sessions_used": _I0, "bonus_days_applied": _I0,
                      "manual_bonus_days": _I0,
                      "queue_shift_days": _I0, "frozen_from": _NT, "frozen_until": _NT,
                      "status": ("TEXT NOT NULL DEFAULT 'active'", "'active'"),
                      "renewed_from_id": _NI, "created_at": _T, "updated_at": _T},
    "subscription_freezes": {"subscription_id": _I0, "member_id": _I0,
                             "frozen_from": _T, "frozen_until": _T, "created_at": _T},
    "invoices": {"member_id": _I0, "subscription_id": _NI, "promotion_id": _NI,
                 "promotion_name_snapshot": _T,
                 "total_vnd": _I0, "discount_vnd": _I0, "credit_vnd": _I0,
                 "cancel_wipe_vnd": _I0, "paid_vnd": _I0,
                 "status": ("TEXT NOT NULL DEFAULT 'unpaid'", "'unpaid'"),
                 "invoice_kind": ("TEXT NOT NULL DEFAULT 'subscription'",
                                  "'subscription'"),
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
    "app_settings": {"key": _NT, "value": _T, "updated_at": _T},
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
                 "created_at": _T, "updated_at": _T, "deleted_at": _NT,
                 "version": _I0},
    "sales": {"product_id": _I0, "member_id": _NI, "quantity": _I0,
              "product_name_snapshot": _T, "total_vnd": _I0,
              "method": ("TEXT NOT NULL DEFAULT 'cash'", "'cash'"),
              "created_by": _NI, "created_at": _T},
    "day_tickets": {"member_id": _I0, "invoice_id": _NI, "valid_date": _T,
                    "price_vnd": _I0, "member_name_snapshot": _T,
                    "member_phone_snapshot": _T,
                    "status": ("TEXT NOT NULL DEFAULT 'valid'", "'valid'"),
                    "sold_by": _NI, "created_at": _T, "updated_at": _T,
                    "deleted_at": _NT},
    "member_measurements": {"member_id": _I0, "measured_on": _T, "weight_kg": _NR,
                            "height_cm": _NR, "body_fat_percent": _NR, "note": _T,
                            "created_at": _T},
}


def _ensure_table_columns(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    """Thêm cột còn thiếu cho mọi bảng đã tồn tại + điền NULL sẵn có.

    Trả về tập (bảng, cột) vừa thêm. Bảng chưa có thì SCHEMA tạo sau.
    """
    existing_tables = {
        row[0].lower(): row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    added: set[tuple[str, str]] = set()
    for table, columns in _TABLE_COLUMNS.items():
        actual = existing_tables.get(table)
        if actual is None:
            continue
        # table_xinfo mới thấy cột generated: table_info ẩn cột generated
        # nên ALTER thêm trùng tên vỡ "duplicate column name" lúc mở.
        # Tên bảng/cột đời cũ khác hoa thường cũng là cùng bảng/cột với
        # SQLite: so chính xác chữ thường thì ALTER thêm trùng tên vỡ.
        xinfo = conn.execute(
            f"PRAGMA table_xinfo({_quote_ident(actual)})").fetchall()
        present = {row[1].lower() for row in xinfo}
        generated = {row[1].lower() for row in xinfo if row[6] != 0}
        for column, (definition, _backfill) in columns.items():
            if column not in present:
                conn.execute(
                    f"ALTER TABLE {_quote_ident(actual)}"
                    f" ADD COLUMN {column} {definition}")
                added.add((table, column))
        # NULL ở cột không-nullable (dữ liệu cũ) làm code hiện tại vỡ
        # (avatar_path None, is_locked None...): điền mặc định một lượt.
        # Cột generated không ghi trực tiếp được nên bỏ qua.
        fills = [
            (column, backfill)
            for column, (_definition, backfill) in columns.items()
            if backfill is not None and column in present
            and column not in generated
        ]
        if fills:
            assignments = ", ".join(f"{column} = COALESCE({column}, {backfill})" for column, backfill in fills)
            conditions = " OR ".join(f"{column} IS NULL" for column, _backfill in fills)
            conn.execute(f"UPDATE {table} SET {assignments} WHERE {conditions}")
    return added


def _quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


_INDEX_STATEMENTS = re.findall(r"CREATE (?:UNIQUE )?INDEX[^;]+;", SCHEMA) + [
    # DB cũ tạo bảng bằng tay có thể thiếu UNIQUE nội tuyến của mã hội
    # viên/tên đăng nhập: bổ sung chỉ mục duy nhất không phân biệt hoa
    # thường như logic kiểm tra trùng ở services.
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_members_code_unique ON members(code COLLATE NOCASE);",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_username_unique ON users(username COLLATE NOCASE);",
]
_SCHEMA_TABLES_ONLY = re.sub(r"CREATE (?:UNIQUE )?INDEX[^;]+;", "", SCHEMA)


def _normalize_index_sql(sql: str) -> str:
    text = re.sub(r"\s+", " ", str(sql or "")).strip().rstrip(";")
    text = re.sub(r"(?i)\bIF NOT EXISTS\b ?", "", text)
    text = re.sub(r"\s*([(),])\s*", r"\1", text)
    return text.upper()


def _create_indexes(conn: sqlite3.Connection) -> None:
    for statement in _INDEX_STATEMENTS:
        match = re.search(
            r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS (\w+)", statement, re.IGNORECASE
        )
        if match:
            # Tên chỉ mục đời cũ khác hoa thường (IDX_MEMBERS_NAME):
            # SQLite coi là cùng tên nên IF NOT EXISTS giữ nguyên định
            # nghĩa sai, tra cứu chính xác chữ thường lại không thấy.
            existing = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'index'"
                " AND lower(name) = lower(?)",
                (match.group(1),),
            ).fetchone()
            if existing and existing[1] and (
                _normalize_index_sql(existing[1]) != _normalize_index_sql(statement)
            ):
                # Chỉ mục trùng tên nhưng sai định nghĩa (vd không UNIQUE,
                # sai cột) được IF NOT EXISTS giữ nguyên thì ràng buộc
                # duy nhất không hề có hiệu lực: bỏ và tạo lại đúng.
                conn.execute(f"DROP INDEX IF EXISTS {_quote_ident(existing[0])}")
        try:
            conn.execute(statement)
        except sqlite3.IntegrityError:
            # Dữ liệu cũ trùng SĐT/mã hội viên/tên đăng nhập: giữ nguyên
            # dữ liệu, bỏ qua chỉ mục duy nhất lần này — app vẫn mở được
            # để nhân viên sửa trùng, lần mở sau chỉ mục tự được tạo lại.
            continue


def _extract_checks(sql: str) -> list[str]:
    """Mọi biểu thức CHECK(...) trong định nghĩa bảng, chuẩn hóa khoảng
    trắng/hoa thường để so với CHECK chuẩn của SCHEMA."""
    checks = []
    text = str(sql or "")
    for match in re.finditer(r"(?i)\bCHECK\s*\(", text):
        depth = 1
        pos = match.end()
        quote = ""
        while pos < len(text) and depth:
            char = text[pos]
            if quote:
                if char == quote:
                    if quote == "'" and text[pos + 1:pos + 2] == "'":
                        pos += 1
                    else:
                        quote = ""
            elif char in "'\"`":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
            pos += 1
        if depth == 0:
            expr = text[match.end():pos - 1]
            checks.append(re.sub(r"\s+", " ", expr).strip().upper())
    return checks


def _canonical_checks() -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for table in _TABLE_COLUMNS:
        match = re.search(
            rf"CREATE TABLE IF NOT EXISTS {table} \(", SCHEMA)
        if not match:
            result[table] = set()
            continue
        depth = 1
        pos = match.end()
        while pos < len(SCHEMA) and depth:
            if SCHEMA[pos] == "(":
                depth += 1
            elif SCHEMA[pos] == ")":
                depth -= 1
            pos += 1
        result[table] = set(_extract_checks(SCHEMA[match.start():pos]))
    return result


def _rebuild_broken_shape_tables(conn: sqlite3.Connection) -> None:
    """Bảng đời cũ hình dạng không tương thích code hiện tại: rebuild
    giữ nguyên dữ liệu/cột thừa, bỏ ràng buộc chặn nghiệp vụ.

    Các dạng đã gặp khi probe vòng 103: tên bảng/cột khác hoa thường,
    id thiếu/trùng/NULL/dạng chữ/khóa ghép/WITHOUT ROWID (kể cả
    app_settings), CHECK cũ (role 'Admin', status 'Active') vỡ khi
    chuẩn hóa giá trị, cột thừa NOT NULL không mặc định/UNIQUE/FK tới
    bảng không tồn tại làm thêm bản ghi vỡ, UNIQUE lạ trên cột thường
    (email...) chặn dữ liệu app cho phép trùng. Bảng chuẩn của app
    không khớp điều kiện nào nên không rebuild ở lần mở thường.
    """
    objects = {
        row[1].lower(): (row[0], row[1], row[2] or "")
        for row in conn.execute(
            "SELECT type, name, sql FROM sqlite_master"
            " WHERE name NOT LIKE 'sqlite_%'")
    }
    canonical_checks = _canonical_checks()
    allowed_unique = {
        ("members", ("code",)), ("users", ("username",)),
        ("app_settings", ("key",)),
    }
    targets = []
    for table, columns in _TABLE_COLUMNS.items():
        obj = objects.get(table)
        if obj is None or obj[0] != "table":
            continue
        _kind, actual, sql = obj
        # Bảng nghiệp vụ dạng virtual (FTS5...) không ALTER thêm cột
        # được và không có id thật: rebuild thành bảng thường giữ dữ
        # liệu cột nhìn thấy.
        is_virtual = bool(
            re.match(r"(?is)\s*CREATE\s+VIRTUAL\s+TABLE\b", sql))
        xinfo = conn.execute(
            f"PRAGMA table_xinfo({_quote_ident(actual)})").fetchall()
        if not xinfo:
            continue
        by_lower = {row[1].lower(): row for row in xinfo}
        known = set(columns) | {"id"}
        broken = actual != table or is_virtual
        broken = broken or any(
            row[1] != row[1].lower() and row[1].lower() in known
            for row in xinfo)
        # Cột nghiệp vụ GENERATED: app INSERT/UPDATE cột đó vỡ
        # "cannot INSERT into generated column" (thêm hội viên sập).
        broken = broken or any(
            row[6] != 0 and row[1].lower() in known for row in xinfo)
        # Cột chữ nghiệp vụ affinity số (code/phone INTEGER...):
        # SQLite tự ép giá trị khi ghi, mã hội viên mất số 0 đầu và
        # SĐT thành số nguyên dù code ghi chuỗi chuẩn. Cột số affinity
        # chữ/BLOB giữ nguyên dạng nhóm nghìn/BLOB để chuẩn hóa tiền
        # đời cũ đọc đúng giá trị, không rebuild (chép sang INTEGER
        # sẽ biến '300.000' thành 300).
        def _affinity(declared: object) -> str:
            text = str(declared or "").upper()
            if "INT" in text:
                return "INTEGER"
            if any(token in text for token in ("CHAR", "CLOB", "TEXT")):
                return "TEXT"
            if "BLOB" in text or not text:
                return "BLOB"
            if any(token in text for token in ("REAL", "FLOA", "DOUB")):
                return "REAL"
            return "NUMERIC"

        broken = broken or any(
            row[1].lower() in columns
            and columns[row[1].lower()][0].split()[0] == "TEXT"
            and _affinity(row[2]) in ("INTEGER", "NUMERIC", "REAL")
            for row in xinfo)
        broken = broken or bool(
            re.search(r"(?i)\bWITHOUT\s+ROWID\b", sql))
        pk_rows = sorted(
            (row for row in xinfo if row[5]), key=lambda row: row[5])
        if table == "app_settings":
            key_row = by_lower.get("key")
            broken = broken or key_row is None or len(pk_rows) != 1 \
                or pk_rows[0][1].lower() != "key" \
                or (key_row[2] or "").upper() != "TEXT"
        else:
            id_row = by_lower.get("id")
            broken = broken or id_row is None or len(pk_rows) != 1 \
                or pk_rows[0][1].lower() != "id" \
                or (id_row[2] or "").upper() != "INTEGER"
        for row in xinfo:
            if row[6] != 0:
                continue
            if row[1].lower() not in known and row[3] and row[4] is None:
                broken = True
        if set(_extract_checks(sql)) - canonical_checks.get(table, set()):
            broken = True
        for fk in conn.execute(
                f"PRAGMA foreign_key_list({_quote_ident(actual)})"):
            ref_table = str(fk[2] or "").lower()
            from_col = str(fk[3] or "").lower()
            to_col = str(fk[4] or "id").lower()
            if from_col not in known or ref_table not in _TABLE_COLUMNS \
                    or ref_table not in objects \
                    or to_col not in ("id", "key"):
                broken = True
        for index in conn.execute(
                f"PRAGMA index_list({_quote_ident(actual)})"):
            # index_list: seq, name, unique, origin, partial
            if not index[2]:
                continue
            cols = tuple(
                str(row[2] or "").lower()
                for row in conn.execute(
                    f"PRAGMA index_info({_quote_ident(index[1])})"))
            if (table, cols) in allowed_unique:
                continue
            if table == "members" and cols == ("phone",) and index[4]:
                continue
            if cols == ("id",) and index[3] == "pk":
                continue
            broken = True
        if broken:
            targets.append((table, actual, xinfo, sql))
    if not targets:
        return
    # PRAGMA foreign_keys là no-op trong transaction: commit trước.
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("PRAGMA legacy_alter_table = ON")
    # Giữ khóa ghi SQLite suốt rebuild: đọc hết dòng vào Python rồi
    # DROP bảng cũ mà không khóa thì bản app kia ghi vào bảng cũ giữa
    # chừng, dòng mới bị DROP mất trắng (vòng 108).
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for table, actual, xinfo, sql in targets:
            columns = _TABLE_COLUMNS[table]
            known = set(columns) | {"id"}
            kept = []
            seen = set()
            for row in xinfo:
                if row[1].lower() in seen:
                    continue
                if row[6] != 0 and row[1].lower() not in known:
                    continue
                seen.add(row[1].lower())
                canonical = row[1].lower() if row[1].lower() in known \
                    else row[1]
                kept.append((row, canonical))
            if table != "app_settings" and "id" not in seen:
                kept.insert(0, (None, "id"))
            if table == "app_settings" and "key" not in seen:
                kept.insert(0, (None, "key"))
            definitions = []
            for row, canonical in kept:
                if table != "app_settings" and canonical == "id":
                    definitions.append(
                        '"id" INTEGER PRIMARY KEY AUTOINCREMENT')
                elif table == "app_settings" and canonical == "key":
                    definitions.append('"key" TEXT PRIMARY KEY')
                elif canonical in columns:
                    col_type = columns[canonical][0].split()[0]
                    definition = f"{_quote_ident(canonical)} {col_type}"
                    if row is not None and row[4] is not None:
                        definition += f" DEFAULT ({row[4]})"
                    definitions.append(definition)
                else:
                    definition = (
                        f"{_quote_ident(canonical)} {row[2] or 'TEXT'}")
                    if row[4] is not None:
                        if row[3]:
                            definition += " NOT NULL"
                        definition += f" DEFAULT ({row[4]})"
                    definitions.append(definition)
            old_sequence = None
            if table != "app_settings":
                try:
                    seq_row = conn.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = ?",
                        (actual,)).fetchone()
                    if seq_row is not None:
                        old_sequence = int(seq_row[0])
                except (sqlite3.Error, TypeError, ValueError, OverflowError):
                    old_sequence = None
            extras = conn.execute(
                "SELECT type, name, sql FROM sqlite_master"
                " WHERE tbl_name = ? AND type IN ('index', 'trigger')"
                " AND sql IS NOT NULL", (actual,)).fetchall()
            unique_names = {
                str(row[1]).lower()
                for row in conn.execute(
                    f"PRAGMA index_list({_quote_ident(actual)})")
                if row[2]
            }
            source_cols = [row[1] for row, _c in kept if row is not None]
            # Bảng cũ thiếu cột id: rowid chính là danh tính mà bảng
            # khác đang tham chiếu (hóa đơn -> subscription_id...).
            # Đánh lại id 1..N thì mọi tham chiếu cũ thành mồ côi
            # (vòng 178). Giữ rowid làm id khi bảng còn rowid; bảng
            # WITHOUT ROWID không có rowid thì đánh lại như cũ.
            use_rowid = (
                table != "app_settings" and "id" not in seen
                and not re.search(r"(?i)\bWITHOUT\s+ROWID\b", sql))
            select_cols = source_cols + (["rowid"] if use_rowid else [])
            try:
                rows = conn.execute(
                    "SELECT " + ", ".join(
                        _quote_ident(name) for name in select_cols)
                    + f" FROM {_quote_ident(actual)} ORDER BY rowid"
                ).fetchall()
            except sqlite3.OperationalError:
                # rowid không đọc được (WITHOUT ROWID): đánh lại id
                # thay vì lấy raw[len(source_cols)] vỡ IndexError.
                use_rowid = False
                rows = conn.execute(
                    "SELECT " + ", ".join(
                        _quote_ident(name) for name in source_cols)
                    + f" FROM {_quote_ident(actual)}").fetchall()
            records = []
            for raw in rows:
                record = {}
                pos = 0
                for row, canonical in kept:
                    if row is None:
                        record[canonical] = (
                            raw[len(source_cols)] if use_rowid
                            and canonical == "id" else None)
                    else:
                        record[canonical] = raw[pos]
                        pos += 1
                records.append(record)
            if table == "app_settings":
                deduped: dict[str, dict] = {}
                for record in records:
                    key = record.get("key")
                    if isinstance(key, (bytes, bytearray)):
                        key = bytes(key).decode("utf-8", errors="ignore")
                    if key is None:
                        continue
                    record["key"] = str(key)
                    deduped[record["key"]] = record
                records = list(deduped.values())
            else:
                def valid_id(value):
                    if isinstance(value, bool):
                        return None
                    if isinstance(value, int):
                        return value if 0 < value <= 9223372036854775806 else None
                    if isinstance(value, float) and value.is_integer():
                        number = int(value)
                        return number if 0 < number <= 9223372036854775806 else None
                    if isinstance(value, (bytes, bytearray)):
                        value = bytes(value).decode(
                            "utf-8", errors="ignore")
                    if isinstance(value, str):
                        text = unicodedata.normalize(
                            "NFKC", value).strip()
                        if re.fullmatch(r"[0-9]+", text):
                            number = int(text)
                            return number if 0 < number <= 9223372036854775806 else None
                    return None

                used = set()
                for record in records:
                    number = valid_id(record.get("id"))
                    if number is not None and number not in used:
                        record["id"] = number
                        used.add(number)
                    else:
                        record["id"] = None
                next_id = (max(used) + 1) if used else 1
                for record in records:
                    if record["id"] is None:
                        if next_id > 9223372036854775806:
                            candidate = 1
                            while candidate in used:
                                candidate += 1
                            next_id = candidate
                        record["id"] = next_id
                        used.add(next_id)
                        next_id += 1
            # Bảng tạm sót __qlgym_new còn dữ liệu (rebuild lần trước
            # tắt giữa chừng, bảng chính trống/hỏng) không được bị
            # DROP làm staging cho rebuild này: dữ liệu thật nằm ở
            # đó, vòng khôi phục trong migrate chạy sau rebuild.
            # Staging dùng tên khác khi tên chuẩn đã bị chiếm.
            tmp_table = f"{table}__qlgym_new"
            if tmp_table in objects:
                tmp_table = f"{table}__qlgym_rebuild"
                counter = 2
                while tmp_table in objects:
                    tmp_table = f"{table}__qlgym_rebuild{counter}"
                    counter += 1
            conn.execute(f"DROP TABLE IF EXISTS {_quote_ident(tmp_table)}")
            conn.execute(
                f"CREATE TABLE {_quote_ident(tmp_table)}"
                f" ({', '.join(definitions)})")
            target_cols = [canonical for _row, canonical in kept]
            if records:
                conn.executemany(
                    f"INSERT INTO {_quote_ident(tmp_table)}"
                    f"({', '.join(_quote_ident(c) for c in target_cols)})"
                    f" VALUES ({', '.join('?' * len(target_cols))})",
                    [tuple(record[c] for c in target_cols)
                     for record in records],
                )
            conn.execute(f"DROP TABLE {_quote_ident(actual)}")
            conn.execute(
                f"ALTER TABLE {_quote_ident(tmp_table)}"
                f" RENAME TO {_quote_ident(table)}")
            if old_sequence is not None:
                # Rebuild không được hạ bộ đếm AUTOINCREMENT: id đã xóa
                # bị tái dùng sẽ va bản ghi mồ côi cũ còn tham chiếu id đó.
                try:
                    max_id = conn.execute(
                        f"SELECT COALESCE(MAX(id), 0)"
                        f" FROM {_quote_ident(table)}").fetchone()[0]
                    wanted_seq = min(
                        max(old_sequence, int(max_id)),
                        9223372036854775806)
                    conn.execute(
                        "DELETE FROM sqlite_sequence WHERE name IN (?, ?)",
                        (tmp_table, table))
                    conn.execute(
                        "INSERT INTO sqlite_sequence(name, seq)"
                        " VALUES (?, ?)", (table, wanted_seq))
                except sqlite3.Error:
                    pass
            for kind, name, extra_sql in extras:
                if kind == "index" and name.lower() in unique_names:
                    # Chỉ mục duy nhất chuẩn được _create_indexes tạo
                    # lại; chỉ mục duy nhất lạ là lý do rebuild nên
                    # không khôi phục.
                    continue
                try:
                    conn.execute(extra_sql)
                except sqlite3.Error:
                    continue
        conn.commit()
    finally:
        conn.commit()
        conn.execute("PRAGMA legacy_alter_table = OFF")
        conn.execute("PRAGMA foreign_keys = ON")


def _dedupe_invoice_codes(conn: sqlite3.Connection) -> None:
    """Mã hóa đơn phải duy nhất: webhook SePay tra hóa đơn theo mã, mã
    trùng sẵn trong dữ liệu cũ thì tiền ghi vào hóa đơn nào cũng được.
    Mã cũ dạng thường/khoảng trắng cũng chuẩn hóa về HDxxxxxx: SePay tra
    mã chính xác nên mã 'hd000777'/' HD000778 ' không bao giờ khớp."""
    rows = conn.execute("SELECT id, code FROM invoices ORDER BY id").fetchall()

    def valid_code(raw) -> str:
        # Mã biến thể toàn giác/BLOB/dấu phân cách/vô hình/chữ số thập
        # phân Unicode là cùng mã HD chuẩn như runtime/QR đã in: sinh
        # mã mới khi mở lại app là tiền chuyển theo mã cũ không khớp.
        # Mã sai thật (HD123/ABC/7 số 0 dẫn đầu) vẫn sinh lại ở dưới;
        # mã HD1000000 trở lên (7+ số, đầu khác 0) là mã thật của hóa
        # đơn id lớn, sinh lại là mã QR đã in không khớp nữa.
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8", errors="ignore")
        # Mã chèn dấu tổ hợp/HĐ là cùng mã HD như runtime vòng 218.
        text = unicodedata.normalize("NFKD", str(raw or ""))
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in text)
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch)
            not in {"Cf", "Cc", "Cs", "Mn", "Me"})
        text = text.replace("đ", "d").replace("Đ", "D")
        match = re.fullmatch(
            r"HD[\s\-._/:]*((?:[0-9][\s\-._/:]*){5}[0-9]"
            r"|[1-9](?:[\s\-._/:]*[0-9]){6,})",
            text.strip().upper())
        return "HD" + re.sub(r"[^0-9]", "", match.group(1)) if match else ""

    reserved = set()
    for row in rows:
        code = valid_code(row["code"])
        if code:
            reserved.add(code)
    seen: set[str] = set()
    for row in rows:
        code = valid_code(row["code"])
        if code and code not in seen:
            seen.add(code)
            if code != row["code"]:
                conn.execute("UPDATE invoices SET code = ? WHERE id = ?", (code, row["id"]))
            continue
        row_id = int(row["id"])
        # Mã sinh lại theo đúng id như lúc tạo hóa đơn (id từ
        # 1.000.000 cho mã 7 số HD1000000): modulo về 6 số là mã
        # sinh lại đâm vào dãy mã hóa đơn nhỏ và lệch mã theo id
        # runtime suy ra khi mã lưu sai dạng.
        number = row_id if row_id >= 1 else 1
        candidate = f"HD{number:06d}"
        attempts = 0
        while candidate in reserved or candidate in seen:
            number += 1
            attempts += 1
            candidate = f"HD{number:06d}"
            if attempts > 1000000:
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
        # queue_shift_days đời cũ có thể là chữ/số lẻ/âm/khổng lồ: int()
        # thẳng vỡ ValueError/OverflowError làm app không mở được. Chuẩn
        # hóa về số nguyên trong dải hợp lý và ghi lại một lần.
        # Nhóm nghìn/BLOB '1.000' là phần dời thật: int() nguyên văn
        # vỡ và ghi 0 trước khi chuẩn hóa đăng ký kịp giữ giá trị.
        shift_value = _legacy_money_value(row["queue_shift_days"])
        shift = shift_value if shift_value <= 36600 else 0
        if shift != row["queue_shift_days"] or not isinstance(
            row["queue_shift_days"], int
        ):
            conn.execute(
                "UPDATE subscriptions SET queue_shift_days = ? WHERE id = ?",
                (shift, row["id"]),
            )
        if shift > 0:
            try:
                original_end[row["id"]] = end - timedelta(days=shift)
            except OverflowError:
                original_end[row["id"]] = end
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
                try:
                    original_end[row["id"]] = end - timedelta(days=freeze_days)
                except OverflowError:
                    original_end[row["id"]] = end
                continue
        predecessor_end = original_end.get(row["renewed_from_id"])
        if (
            row["status"] == "active"
            and start > today
            and predecessor_end is not None
        ):
            inferred = (start - (predecessor_end + timedelta(days=1))).days
            if 0 < inferred <= 36600:
                conn.execute(
                    "UPDATE subscriptions SET queue_shift_days = ? WHERE id = ?",
                    (inferred, row["id"]),
                )
                original_end[row["id"]] = end - timedelta(days=inferred)
                continue
        original_end[row["id"]] = end


def _ensure_app_settings(conn: sqlite3.Connection) -> None:
    """app_settings phải có key là khóa chính/duy nhất: set_setting dùng
    ON CONFLICT(key). Bảng cũ thiếu cột key hoặc trùng key không có
    UNIQUE thì đọc/ghi cài đặt vỡ OperationalError. Rebuild giữ dòng
    ghi sau cùng cho mỗi key."""
    # Lần rebuild trước tắt giữa chừng có thể để lại app_settings_new:
    # bảng chính trống mà bảng tạm có dữ liệu thì khôi phục bảng tạm,
    # còn lại bảng tạm sót bị bỏ ở đoạn rebuild dưới, không được làm
    # CREATE TABLE app_settings_new vỡ "already exists" chặn mở app.
    # Tên bảng/cột bảng tạm sót khác hoa thường (APP_SETTINGS_NEW,
    # KEY/VALUE) vẫn là cùng bảng với SQLite: tra chính xác chữ
    # thường thì cài đặt mồ côi, bảng chính trống (vòng 223).
    leftover = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND lower(name) = 'app_settings_new'"
    ).fetchone()
    if leftover:
        leftover_name = leftover[0]
        leftover_columns = {
            row[1].lower() for row in conn.execute(
                f"PRAGMA table_info({_quote_ident(leftover_name)})")
        }
        main_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND lower(name) = 'app_settings'"
        ).fetchone()
        main_exists = main_row is not None
        main_empty = (
            not main_exists
            or conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(main_row[0])}"
            ).fetchone()[0] == 0
        )
        if (
            main_empty
            and {"key", "value"} <= leftover_columns
            and conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(leftover_name)}"
            ).fetchone()[0] > 0
        ):
            if main_exists:
                conn.execute(f"DROP TABLE {_quote_ident(main_row[0])}")
            conn.execute(
                f"ALTER TABLE {_quote_ident(leftover_name)}"
                " RENAME TO app_settings")
            leftover = None
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'app_settings'"
    ).fetchone()
    if exists is None:
        conn.execute(
            """
            CREATE TABLE app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        return
    columns = {row[1].lower() for row in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
    has_unique_key = False
    if "key" in columns:
        for index in conn.execute("PRAGMA index_list(app_settings)").fetchall():
            # index_list: seq, name, unique, origin, partial. UNIQUE
            # từng phần (partial) không khớp ON CONFLICT(key) nên không
            # được coi là đủ, phải rebuild.
            if index[2] and not index[4]:
                index_columns = [
                    row[2] for row in conn.execute(f"PRAGMA index_info({index[1]})").fetchall()
                ]
                if [c.lower() for c in index_columns] == ["key"]:
                    has_unique_key = True
                    break
    if has_unique_key:
        return
    conn.execute("DROP TABLE IF EXISTS app_settings_new")
    conn.execute(
        """
        CREATE TABLE app_settings_new (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    if "key" in columns:
        conn.execute(
            """
            INSERT INTO app_settings_new(key, value, updated_at)
            SELECT key, COALESCE(value, ''), COALESCE(updated_at, CURRENT_TIMESTAMP)
            FROM app_settings
            WHERE key IS NOT NULL AND key != ''
            ORDER BY rowid
            ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                updated_at = excluded.updated_at
            """
        )
    conn.execute("DROP TABLE app_settings")
    conn.execute("ALTER TABLE app_settings_new RENAME TO app_settings")


def _normalize_legacy_users(conn: sqlite3.Connection) -> None:
    """Tài khoản DB cũ không có CHECK role/is_active chuẩn: role 'Admin'
    đăng nhập được nhưng không có quyền quản trị (so chuỗi chính xác),
    role lạ 'manager' lại fail-open kiểu nhân viên xem tài chính/ghi mọi
    đường trừ admin-only, is_active=2/'yes' không đăng nhập được vì lọc
    is_active = 1. Dạng toàn giác/vô hình/BLOB ('ａｄｍｉｎ',
    'admin\\u200b', b'1', session_version b'2') cũng vậy: hạ quyền/
    khóa oan và seed thêm admin mặc định thừa. Chuẩn hóa khi mở DB:
    username/họ tên/role về dạng nhìn thấy chuẩn (va chạm hai tài
    khoản thì giữ tên cũ, không tự hợp nhất), role lạ hạ xuống PT
    (quyền thấp nhất), is_active về 0/1, version về số nguyên."""
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'users'"
    ).fetchone():
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    if not {"id", "role", "is_active"} <= columns:
        return

    def clean(value: object) -> str:
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", errors="ignore")
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            and ord(ch) >= 32 and ord(ch) != 127)
        return " ".join(text.split())

    extra = [name for name in (
        "username", "full_name", "password_hash",
        "session_version", "version") if name in columns]
    select_cols = ", ".join(["id", "role", "is_active", *extra])
    rows = conn.execute(f"SELECT {select_cols} FROM users").fetchall()
    desired_usernames: dict[object, str] = {}
    username_counts: dict[str, int] = {}
    if "username" in columns:
        for row in rows:
            desired = clean(row["username"])
            desired_usernames[row["id"]] = desired
            key = desired.casefold()
            username_counts[key] = username_counts.get(key, 0) + 1
    for row in rows:
        # Vai trò dấu tổ hợp (ad\u0301min) là cùng vai trò như
        # services._canonical_role đã nhận: clean() giữ dấu nên
        # migration hạ admin/staff xuống PT, rồi seed thêm admin
        # mặc định admin123 vì tưởng chưa có quản trị viên (vòng 207).
        # Chỉ bỏ dấu tổ hợp ở vai trò, tên người vẫn giữ dấu tiếng Việt.
        role = "".join(
            ch for ch in unicodedata.normalize(
                "NFD", clean(row["role"]))
            if unicodedata.category(ch) not in {"Mn", "Me"}
        ).lower()
        if role not in {"admin", "staff", "trainer"}:
            role = "trainer"
        raw_active = row["is_active"]
        if raw_active is None:
            is_active = 1
        elif isinstance(raw_active, bool):
            is_active = 1 if raw_active else 0
        elif isinstance(raw_active, (int, float)):
            is_active = 1 if raw_active >= 1 else 0
        else:
            active_text = "".join(
                str(unicodedata.digit(ch))
                if unicodedata.category(ch) == "Nd" else ch
                for ch in clean(raw_active).lower())
            # is_active chữ '2'/'２'/BLOB/'1.0' là cùng giá trị số
            # đang dùng như gói/sản phẩm: chỉ nhận '1' là mở DB khóa
            # tài khoản oan lệch giao diện legacyBool.
            is_active = 1 if active_text in {
                "1", "true", "yes", "on", "enabled", "active"} or (
                re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", active_text)
                and float(active_text) >= 1) else 0
        updates: dict[str, object] = {}
        if role != row["role"]:
            updates["role"] = role
        if is_active != raw_active or not isinstance(raw_active, int):
            updates["is_active"] = is_active
        if "username" in columns:
            desired = desired_usernames.get(row["id"], "")
            # Hai tài khoản va chạm sau chuẩn hóa: giữ tên cũ cả hai,
            # đăng nhập khớp đúng dạng gõ; không hợp nhất/không sập UNIQUE.
            if (desired and username_counts.get(desired.casefold(), 0) == 1
                    and desired != row["username"]):
                updates["username"] = desired
        if "full_name" in columns:
            full_name = clean(row["full_name"])
            if not any(ch.isalnum() for ch in full_name):
                full_name = ""
            if full_name != row["full_name"]:
                updates["full_name"] = full_name
        if "password_hash" in columns:
            raw_hash = row["password_hash"]
            if isinstance(raw_hash, (bytes, bytearray)):
                raw_hash = bytes(raw_hash).decode("utf-8", errors="ignore")
            text = unicodedata.normalize("NFKC", str(raw_hash or "")).strip()
            parts = text.split("$", 2)
            if len(parts) == 3:
                scheme, salt, digest = (part.strip() for part in parts)
                if scheme.lower() == "pbkdf2_sha256":
                    text = f"pbkdf2_sha256${salt.lower()}${digest.lower()}"
            if text != row["password_hash"]:
                updates["password_hash"] = text
        for name in ("session_version", "version"):
            if name not in columns:
                continue
            raw_version = row[name]
            # Version/session_version âm/rác reset về 0 khi bản app
            # thứ hai mở DB làm token/form cũ ở bản đầu sống lại;
            # nhóm nghìn '1.000' reset về 0 mất khóa lạc quan. Dùng
            # cùng chuẩn version sản phẩm vòng 129: dạng số thật giữ
            # giá trị, không tin được ghi số mới ngẫu nhiên lớn.
            version = _legacy_version_value(raw_version)
            if version != raw_version or not isinstance(raw_version, int):
                updates[name] = version
        if updates:
            assignments = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(
                f"UPDATE users SET {assignments} WHERE id = ?",
                (*updates.values(), row["id"]),
            )


def _normalize_legacy_members(conn: sqlite3.Connection) -> None:
    """Hội viên DB cũ is_locked ngoài 0/1: 'false' truthy nên báo tạm
    khóa oan, 2 làm form sửa hồ sơ vỡ _bool_value, SQL lọc is_locked = 0
    lại loại khỏi nhắc hết hạn. Chuẩn hóa is_locked/version về số nguyên
    khi mở DB như tài khoản vòng 72."""
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'members'"
    ).fetchone():
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(members)").fetchall()}
    if "is_locked" not in columns:
        return
    extra = ["version"] if "version" in columns else []
    select_cols = ", ".join(["id", "is_locked", *extra])
    for row in conn.execute(f"SELECT {select_cols} FROM members").fetchall():
        raw_locked = row["is_locked"]
        if isinstance(raw_locked, (bytes, bytearray)):
            raw_locked = bytes(raw_locked).decode("utf-8", errors="ignore")
        if raw_locked is None:
            is_locked = 0
        elif isinstance(raw_locked, bool):
            is_locked = 1 if raw_locked else 0
        elif isinstance(raw_locked, (int, float)):
            is_locked = 1 if raw_locked >= 1 else 0
        else:
            locked_text = "".join(
                ch for ch in unicodedata.normalize(
                    "NFKC", str(raw_locked))
                if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"})
            locked_key = locked_text.strip().lower()
            # Dạng chữ số '2'/'２'/BLOB/'2.0' là cùng giá trị khóa với
            # số 2 như runtime/giao diện: chỉ nhận '1' thì mở lại DB
            # là hội viên đã khóa thành chưa khóa.
            is_locked = 1 if locked_key in {
                "1", "true", "yes", "on"} or (
                    re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", locked_key)
                    and float(locked_key) >= 1) else 0
        updates: dict[str, object] = {}
        if is_locked != raw_locked or not isinstance(raw_locked, int):
            updates["is_locked"] = is_locked
        for name in extra:
            raw_version = row[name]
            # Version nhóm nghìn/BLOB ('1.000.000'/b'1.000') runtime
            # đọc đúng giá trị thật nhưng int() nguyên văn ở migration
            # reset về 0, mở lại app là form cũ lọt khóa lạc quan.
            version = _legacy_version_value(raw_version)
            if version != raw_version or not isinstance(raw_version, int):
                updates[name] = version
        if updates:
            assignments = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(
                f"UPDATE members SET {assignments} WHERE id = ?",
                (*updates.values(), row["id"]),
            )


def _normalize_legacy_member_identity(conn: sqlite3.Connection) -> None:
    """Hồ sơ/mã nhận diện đời cũ toàn giác, thừa khoảng trắng, vô hình.

    Mã ' ＨＶ9001 '/mã mặt ' ＦＡＣＥ9 ' không bao giờ khớp lượt quét
    ASCII, tạo hội viên mới trùng đúng mã đó cũng lọt vì so chính xác;
    tên chỉ ký tự vô hình hiện dòng trống khắp danh sách/hồ sơ. Chuẩn
    hóa NFKC + bỏ Cf/Cc khi mở DB; mã chuẩn hóa va mã có sẵn thì giữ
    mã cũ (không sập mở app, services vẫn chặn tạo trùng theo khóa
    chuẩn hóa)."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def clean(value: object, *, collapse: bool = True,
              newline: bool = False) -> str:
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch) != "Cf"
            and ch not in {"\u115f", "\u1160", "\u3164", "\uffa0",
                           "\u2800"}
            and (ord(ch) >= 32 or (newline and ch in "\n\t"))
            and ord(ch) != 127)
        return " ".join(text.split()) if collapse else text.strip()

    if "members" in tables:
        columns = {
            row[1] for row in conn.execute("PRAGMA table_xinfo(members)")
            if row[6] not in (2, 3)}
        wanted = [name for name in (
            "code", "full_name", "email", "gender", "address", "note")
            if name in columns]
        if wanted:
            rows = conn.execute(
                f"SELECT id, {', '.join(wanted)} FROM members").fetchall()
            for row in rows:
                updates: dict[str, str] = {}
                code = clean(row["code"]) if "code" in wanted else ""
                if "code" in wanted:
                    code = code or f"HV{int(row['id']):04d}"
                    if code != row["code"]:
                        updates["code"] = code
                if "full_name" in wanted:
                    name = clean(row["full_name"])
                    # Tên chỉ ký hiệu (⭐) là tên thật như runtime 230.
                    if not any(
                            ch.isalnum()
                            or unicodedata.category(ch).startswith("S")
                            for ch in name):
                        name = f"Hội viên {code or int(row['id'])}"
                    if name != row["full_name"]:
                        updates["full_name"] = name
                for name in ("email", "gender", "address"):
                    if name in wanted:
                        value = clean(row[name])
                        if name == "email":
                            # Email dán mailto:/khoảng trắng/filler là
                            # cùng địa chỉ như runtime vòng 230.
                            value = "".join(value.split())
                            if value.lower().startswith("mailto:"):
                                value = value[len("mailto:"):]
                            value = value.strip("<>[]()\"'").rstrip(
                                ".,;:")
                        if value != row[name]:
                            updates[name] = value
                if "note" in wanted:
                    value = clean(row["note"], collapse=False, newline=True)
                    if value != row["note"]:
                        updates["note"] = value
                if not updates:
                    continue
                assignments = ", ".join(f"{name} = ?" for name in updates)
                conn.execute("SAVEPOINT member_identity")
                try:
                    conn.execute(
                        f"UPDATE members SET {assignments} WHERE id = ?",
                        (*updates.values(), row["id"]))
                    conn.execute("RELEASE member_identity")
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK TO member_identity")
                    conn.execute("RELEASE member_identity")
                    updates.pop("code", None)
                    if updates:
                        assignments = ", ".join(
                            f"{name} = ?" for name in updates)
                        conn.execute(
                            f"UPDATE members SET {assignments}"
                            " WHERE id = ?",
                            (*updates.values(), row["id"]))
    if "member_face_enrollments" in tables and not any(
            row[1] == "external_member_id" and row[6] in (2, 3)
            for row in conn.execute(
                "PRAGMA table_xinfo(member_face_enrollments)")):
        for row in conn.execute(
                "SELECT e.id, e.external_member_id, e.status,"
                " m.code AS member_code"
                " FROM member_face_enrollments e"
                " LEFT JOIN members m ON m.id = e.member_id").fetchall():
            external = clean(row["external_member_id"])
            if not external and str(row["status"] or "").strip().lower() \
                    == "enrolled":
                external = clean(row["member_code"])
            if external != row["external_member_id"]:
                conn.execute(
                    "UPDATE member_face_enrollments"
                    " SET external_member_id = ? WHERE id = ?",
                    (external, row["id"]))
    if "face_events" in tables and not any(
            row[1] == "external_member_id" and row[6] in (2, 3)
            for row in conn.execute("PRAGMA table_xinfo(face_events)")):
        for row in conn.execute(
                "SELECT id, external_member_id FROM face_events"
                " WHERE external_member_id != ''").fetchall():
            external = clean(row["external_member_id"])
            if external != row["external_member_id"]:
                conn.execute(
                    "UPDATE face_events SET external_member_id = ?"
                    " WHERE id = ?", (external, row["id"]))
    if "audit_logs" in tables and not any(
            row[1] == "action" and row[6] in (2, 3)
            for row in conn.execute("PRAGMA table_xinfo(audit_logs)")):
        conn.execute(
            "UPDATE audit_logs SET action = lower(trim(action))"
            " WHERE action != lower(trim(action))")


def _normalize_legacy_active_flags(conn: sqlite3.Connection) -> None:
    """is_active đời cũ của gói/khuyến mại/sản phẩm ngoài 0/1: chuỗi
    'false' truthy nên gói đã tắt vẫn bán, khuyến mại đã tắt vẫn tự áp
    dụng, sản phẩm đã tắt vẫn hiện đang bán; 2 làm form sửa vỡ. Chuẩn
    hóa về 0/1 và version rác về số nguyên khi mở DB."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    for table in ("plans", "promotions", "products"):
        if table not in tables:
            continue
        columns = {
            row[1] for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if "is_active" not in columns or "id" not in columns:
            continue
        extra = ["version"] if "version" in columns else []
        select_cols = ", ".join(["id", "is_active", *extra])
        for row in conn.execute(f"SELECT {select_cols} FROM {table}").fetchall():
            raw_active = row["is_active"]
            if isinstance(raw_active, (bytes, bytearray)):
                raw_active = bytes(raw_active).decode(
                    "utf-8", errors="ignore")
            if raw_active is None:
                is_active = 1
            elif isinstance(raw_active, bool):
                is_active = 1 if raw_active else 0
            elif isinstance(raw_active, (int, float)):
                is_active = 1 if raw_active >= 1 else 0
            else:
                active_text = "".join(
                    str(unicodedata.digit(ch))
                    if unicodedata.category(ch) == "Nd" else ch
                    for ch in "".join(
                        ch for ch in unicodedata.normalize(
                            "NFD", unicodedata.normalize(
                                "NFKC", str(raw_active)))
                        if unicodedata.category(ch)
                        not in {"Cf", "Zl", "Zp", "Mn", "Me"}
                    ).strip().lower())
                # is_active chữ '2'/'enabled'/'active'/chữ số Ả Rập là
                # cùng giá trị đang bán như runtime/JS: chỉ nhận '1'
                # là mở DB tắt gói/khuyến mại/sản phẩm oan. Chữ tiếng
                # Việt 'đang bán'/'mở bán'/'bật' cũng vậy (vòng 216).
                is_active = 1 if active_text in {
                    "1", "true", "yes", "on", "enabled", "active",
                    "bat", "mo", "đang bat", "dang bat",
                    "đang ban", "dang ban", "mo ban",
                    "đang mo ban", "dang mo ban",
                    "đang chay", "dang chay", "đang ap dung",
                    "dang ap dung", "đang dien ra", "dang dien ra",
                    "đang hoat đong", "dang hoat dong",
                    "con ban", "đang kinh doanh",
                    "dang kinh doanh",
                    # Nhãn mở bán mới như runtime vòng 231.
                    "đang mo", "dang mo", "con mo ban",
                    "hoat đong", "hoat dong",
                    # Khuyến mại còn hiệu lực/đang mở chương trình
                    # là đang chạy như runtime vòng 232.
                    "con hieu luc", "đang con hieu luc",
                    "dang con hieu luc", "đang mo chuong trinh",
                    "dang mo chuong trinh"} or (
                    re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", active_text)
                    and float(active_text) >= 1) else 0
            updates: dict[str, object] = {}
            if is_active != raw_active or not isinstance(raw_active, int):
                updates["is_active"] = is_active
            for name in extra:
                raw_version = row[name]
                # Version nhóm nghìn/toàn giác '1.000'/'１０００' là
                # version thật: int() nguyên văn vỡ/reset về 0 làm
                # khóa lạc quan mất tác dụng sau khi mở lại app.
                # Version sản phẩm/gói/khuyến mại âm/rác reset về 0/1
                # làm form cũ expected_version nhỏ lọt qua ghi đè:
                # ghi số mới ngẫu nhiên lớn (vòng 129/141).
                version = _legacy_version_value(raw_version)
                if version != raw_version or not isinstance(raw_version, int):
                    updates[name] = version
            if updates:
                assignments = ", ".join(f"{name} = ?" for name in updates)
                conn.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ?",
                    (*updates.values(), row["id"]),
                )


def _normalize_legacy_subscription_values(conn: sqlite3.Connection) -> None:
    """Buổi/queue_shift đời cũ rác: sessions_used âm cho thêm buổi,
    chữ rác làm bảo lưu/chuyển/hủy/đổi vỡ ValueError thô. Tổng buổi
    rác về NULL (không giới hạn), đã dùng rác/âm về 0, vượt tổng kẹp
    về tổng, queue_shift rác/âm về 0."""
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name = 'subscriptions'"
    ).fetchone():
        return
    columns = {
        row[1] for row in conn.execute("PRAGMA table_info(subscriptions)")
    }
    if not {"id", "sessions_total", "sessions_used",
            "queue_shift_days"} <= columns:
        return
    has_bonus = "bonus_days_applied" in columns
    select_cols = "id, sessions_total, sessions_used, queue_shift_days"
    if has_bonus:
        select_cols += ", bonus_days_applied"
    for row in conn.execute(
        f"SELECT {select_cols} FROM subscriptions"
    ).fetchall():
        # Số đời cũ lưu BLOB (b'10') không phải chữ: không giải mã thì
        # buổi/bonus bị coi rác và reset mất dữ liệu thật.
        row = {
            key: (bytes(row[key]).decode("utf-8", errors="ignore")
                  if isinstance(row[key], (bytes, bytearray)) else row[key])
            for key in row.keys()
        }
        # Số nhóm nghìn/toàn giác ('2.000') là giá trị thật như tiền
        # đời cũ: parse isdigit nguyên văn reset tổng buổi thành
        # không giới hạn, đã dùng/bonus/queue về 0 khi mở lại app.
        raw_total = row["sessions_total"]
        total_value = _legacy_money_value(raw_total)
        total = total_value if total_value > 0 else None
        raw_used = row["sessions_used"]
        used = _legacy_money_value(raw_used)
        if total is not None:
            used = min(used, total)
        raw_shift = row["queue_shift_days"]
        shift = min(_legacy_money_value(raw_shift), 36600)
        updates: dict[str, object] = {}
        if total != raw_total or (
                total is not None and not isinstance(raw_total, int)):
            updates["sessions_total"] = total
        if used != raw_used or not isinstance(raw_used, int):
            updates["sessions_used"] = used
        if shift != raw_shift or not isinstance(raw_shift, int):
            updates["queue_shift_days"] = shift
        if has_bonus:
            raw_bonus = row["bonus_days_applied"]
            bonus = min(_legacy_money_value(raw_bonus), 3650)
            if bonus != raw_bonus or not isinstance(raw_bonus, int):
                updates["bonus_days_applied"] = bonus
        if updates:
            assignments = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(
                f"UPDATE subscriptions SET {assignments} WHERE id = ?",
                (*updates.values(), row["id"]),
            )


def _clean_legacy_datetime_text(raw: object) -> str:
    """Ngày/giờ đời cũ toàn giác/chèn ký tự vô hình là cùng một mốc,
    không thành ngày rác giữ nguyên trong DB."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(raw or ""))
    # Dấu tổ hợp/dấu ngăn gạch dài-chấm giữa trong ngày đời cũ là
    # cùng ngày như runtime vòng 216: giữ nguyên thì mở DB ngày hạn
    # gói thành ngày rác, gói mất hiệu lực sau restart.
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch)
        not in {"Cf", "Cc", "Zl", "Zp", "Mn", "Me"})
    text = re.sub(r"(?<=\d)[\u2013\u2014\u2212\u00b7\u2022](?=\d)",
                  "-", text)
    return text.strip()


def _split_offset_body(body: str) -> tuple[int, int, int] | None:
    """Giờ:phút:giây của offset không dấu ('7:30', '0730', '07:30:15').

    Offset giờ 1 chữ số kèm phút ('+7:30') từng bị cắt chuỗi số
    thành giờ 73 rồi loại ở mọi đường chuẩn hóa khi mở DB; tách
    theo dấu ':' thì giờ là phần trước dấu đầu tiên, còn dạng dính
    số thì độ dài lẻ là giờ 1 chữ số, độ dài chẵn là giờ 2 chữ số."""
    if not body:
        return None
    if ":" in body:
        parts = body.split(":")
        if len(parts) > 3 or not all(
                part.isdigit() and len(part) <= 2 for part in parts):
            return None
        values = [int(part) for part in parts]
        while len(values) < 3:
            values.append(0)
        hours, minutes, seconds = values
    else:
        if not body.isdigit() or len(body) > 6:
            return None
        hour_width = 1 if len(body) % 2 else 2
        hours = int(body[:hour_width])
        minutes = int(body[hour_width:hour_width + 2] or 0)
        seconds = int(body[hour_width + 2:hour_width + 4] or 0)
    if hours > 23 or minutes >= 60 or seconds >= 60:
        return None
    return hours, minutes, seconds


_LEGACY_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_LEGACY_MONTH_PATTERN = (
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t\.?|tember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)")

# Tên múi không mơ hồ như runtime/SePay (vòng 182/197/199); BST/IST
# mơ hồ nhiều nước nên không đoán.
# Offset tinh bang phut nhu runtime (NPT +05:45/ACST +09:30), gom
# ten mui con lai SePay da nhan vong 212.
_LEGACY_ZONE_NAME_OFFSETS = {
    "EST": -300, "EDT": -240, "CST": -360, "CDT": -300,
    "MST": -420, "MDT": -360, "PST": -480, "PDT": -420,
    "WIB": 420, "WITA": 480, "WIT": 540, "SGT": 480, "HKT": 480,
    "JST": 540, "KST": 540, "CET": 60, "CEST": 120,
    "EET": 120, "EEST": 180,
    "WET": 0, "WEST": 60, "SAST": 120, "MSK": 180, "TRT": 180,
    "EAT": 180, "PKT": 300, "NPT": 345, "AWST": 480, "ACST": 570,
    "AEST": 600, "AEDT": 660, "NZST": 720, "NZDT": 780,
    "AKST": -540, "AKDT": -480, "HST": -600,
}
_LEGACY_ZONE_NAME_PATTERN = (
    r"(?:CEST|CET|EEST|EET|EST|EDT|CST|CDT|MST|MDT|PST|PDT|"
    r"WITA|WIB|WIT|SGT|HKT|JST|KST|WEST|WET|SAST|MSK|TRT|EAT|"
    r"PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST)")


def _strip_weekday_prefix(text: str) -> str:
    """Tien to thu trong tuan nhu runtime: bo roi doc gio tuong,
    khong doc ISO kem thu thanh UTC lech voi luc app dang chay."""
    return re.sub(
        r"^(?:th[u\u1ee9]\s+(?:hai|ba|t[u\u01b0]|n[a\u0103]m|"
        r"s[a\u00e1]u|b[a\u1ea3]y)|ch[u\u1ee7]\s+nh[a\u1ead]t|"
        r"chu\s+nhat|(?:mon|tues?|wed(?:nes)?|thur?s?|fri|sat|sun)"
        r"(?:day)?\.?|t[2-7]|cn)\s*,?\s+",
        "", text, flags=re.IGNORECASE)


def _normalize_time_notation(text: str) -> str:
    """Giờ kiểu Việt '10h30'/'22h00'/'10h30p15' và 'a.m.'/'p.m.' về
    dạng hai chấm/AM-PM: dạng nhập tay/bảng tính VN phổ biến mà mọi
    đường ngày/giờ đều trả rác làm mất lượt quét/ngày hồ sơ. Giờ rác
    (25h00/10h99) giữ nguyên để đường parse từ chối như cũ."""
    def _h(match: re.Match) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        second = int(match.group(3) or 0)
        if minute > 59 or second > 59 or hour > 24 or (
                hour == 24 and (minute or second)):
            return match.group(0)
        return f"{hour:02d}:{minute:02d}:{second:02d}"

    # Gio Viet ruoi/kem (10 gio ruoi = 10:30, 11 gio kem 15 = 10:45,
    # 11 gio kem ruoi = 10:30) va 10h30phut la nhap tay VN pho bien
    # ma moi duong tra rac (vong 229). Kem phai truoc nhanh gio:
    # khong thi nhanh gio an "11 gio" de lai "kem 15". Gio rac
    # (25 gio ruoi/kem 60/0 gio kem) giu nguyen de parse tu choi.
    def _kem(match: re.Match) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2) or 30)
        if hour < 1 or hour > 24 or minute < 1 or minute > 59:
            return match.group(0)
        total = hour * 60 - minute
        return f"{total // 60:02d}:{total % 60:02d}:00"

    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})\s*(?:giờ|gio)?\s*(?:kém|kem)\s*"
        r"(?:(\d{1,2})(?:\s*(?:phút|phut))?|rưỡi|ruoi)"
        r"(?=$|\s|[+-]|[Zz](?:$|\s))",
        _kem, text, flags=re.IGNORECASE)

    def _ruoi(match: re.Match) -> str:
        hour = int(match.group(1))
        if hour > 23:
            return match.group(0)
        return f"{hour:02d}:30:00"

    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})\s*(?:giờ|gio)?\s*(?:rưỡi|ruoi)"
        r"(?=$|\s|[+-]|[Zz](?:$|\s))",
        _ruoi, text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})[hH](\d{1,2})\s*(?:phút|phut|ph)"
        r"(?:\s*(\d{1,2})\s*(?:giây|giay)?)?"
        r"(?=$|\s|[+-]|[Zz](?:$|\s))",
        _h, text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})[hH](?:(\d{1,2})(?:[pP](\d{1,2})?)?)?"
        r"(?=$|\s|[+-]|[Zz](?:$|\s))",
        _h, text)
    # "10 gio 30 phut 15 giay"/"10 gio 30"/"10 gio" (ca khong dau) va
    # "luc 10:30" la gio tuong Viet nhu 10h30: khong chuan hoa thi
    # moi duong tra rac. Gio rac (25 gio/10 gio 99) giu nguyen.
    def _gio(match: re.Match) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        second = int(match.group(3) or 0)
        if minute > 59 or second > 59 or hour > 24 or (
                hour == 24 and (minute or second)):
            return match.group(0)
        return f"{hour:02d}:{minute:02d}:{second:02d}"

    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})\s*(?:gi[o\u1edd]|gio)"
        r"(?!\s*(?:kém|kem|rưỡi|ruoi)\b)"
        r"(?:\s*(\d{1,2})\s*(?:ph[u\u00fa]t|phut)?"
        r"(?:\s*(\d{1,2})\s*(?:gi[a\u00e2]y|giay)?)?)?"
        r"(?=$|\s|[+-]|[Zz](?:$|\s))",
        _gio, text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?<=\s)(?:l[u\u00fa]c|luc)\s+(?=\d{1,2}[:hH])",
        "", text, flags=re.IGNORECASE)
    # Gio cham 10.30/10.30.15 (locale chau Au) va offset cham
    # +07.00/GMT+07.00: migration tung cat cut 10.30 thanh 10:00,
    # cac duong khac tra rac (vong 229). Ngay cham 09.12.2026 khong
    # bi an vi sau 09.12 con .2026 khong qua lookahead.
    def _dot(match: re.Match) -> str:
        hour = int(match.group(1))
        minute = int(match.group(2))
        second = int(match.group(3) or 0)
        if minute > 59 or second > 59 or hour > 24 or (
                hour == 24 and (minute or second)):
            return match.group(0)
        frac = f".{match.group(4)}" if match.group(4) else ""
        return f"{hour:02d}:{minute:02d}:{second:02d}{frac}"

    text = re.sub(
        r"(?<=[\sT,])(\d{1,2})\.(\d{2})(?:\.(\d{2})(?:\.(\d+))?)?"
        r"(?=$|\s|[+-]|[Zz](?:$|\s)|[AaPp][Mm](?:$|\s))",
        _dot, text)
    text = re.sub(
        r"([+-]\d{1,2})\.(\d{2})(?::(\d{2}))?(?=$|\s)",
        lambda m: f"{m.group(1)}:{m.group(2)}" + (
            f":{m.group(3)}" if m.group(3) else ""), text)
    # AM/PM dinh lien 10:00PM/10:00p.m/10:00 p.m: migration/SePay/JS
    # doc duoc, runtime event/stored tra rac (vong 229).
    text = re.sub(
        r"(?<=[\s\d])([AaPp])\.[Mm]\.?(?=$|\s|[+-])",
        lambda m: " " + m.group(1).upper() + "M", text)
    text = re.sub(
        r"([\s\d])([AaPp][Mm])\.?(?=$|\s|[+-]|[Zz](?:$|\s))",
        lambda m: m.group(1) + (
            "" if m.group(1).isspace() else " ") + m.group(2).upper(),
        text)
    return text


def _iso_week_date(text: str) -> date | None:
    """Ngày tuần ISO thuần '2026-W50-3'/'2026W503' -> ngày thật,
    khớp runtime: ngày thuần là nửa đêm địa phương, không phải nửa
    đêm UTC như fromisoformat từng cho."""
    match = re.fullmatch(r"(\d{4})-?[Ww](\d{2})(?:-?(\d))?", text)
    if not match:
        return None
    try:
        return date.fromisocalendar(
            int(match.group(1)), int(match.group(2)),
            int(match.group(3) or 1))
    except ValueError:
        return None


def _offset_delta(text: str) -> timedelta | None:
    """Offset cuối chuỗi -> timedelta; phút/giây >= 60 hoặc tổng
    >= 24 giờ là offset rác, fromisoformat vẫn lặng lẽ gập thành
    offset khác (+07:99 thành +08:39) làm instant lệch."""
    match = re.search(
        r"([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", text)
    if not match:
        return None
    raw = match.group(1)
    if raw in ("Z", "z"):
        return timedelta(0)
    parts = _split_offset_body(raw[1:])
    if parts is None:
        return None
    hours, minutes, seconds = parts
    delta = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    return delta if raw[0] == "+" else -delta


def _iso_ordinal_date(text: str) -> date | None:
    """Ngay ordinal ISO thuan '2026-343'/'2026343' -> ngay that nhu
    tuan ISO: ngay thu 366 chi nam nhuan moi co, khong tu lan sang
    nam sau (vong 229)."""
    match = re.fullmatch(r"(\d{4})-(\d{3})|(\d{4})(\d{3})", text)
    if not match:
        return None
    year = int(match.group(1) or match.group(3))
    day_of_year = int(match.group(2) or match.group(4))
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    if day_of_year < 1 or day_of_year > 365 + leap:
        return None
    try:
        return date(year, 1, 1) + timedelta(days=day_of_year - 1)
    except ValueError:
        return None


def _ordinal_prefix_iso(text: str) -> tuple[str, bool]:
    """Tien to ordinal kem gio ve ngay ISO; dang ordinal rac
    (2026-366 kem gio) bao invalid de khong roi xuong duong khac."""
    match = re.match(r"^(\d{4}-\d{3}|\d{7})(?=[ T])", text)
    if not match:
        return text, False
    day = _iso_ordinal_date(match.group(1))
    if day is None:
        return text, True
    return day.isoformat() + text[match.end():], False


def _epoch_date_value(value: object) -> date | None:
    """Ngay o cot ngay dang epoch giay/mili/micro: cot *_at epoch doc
    duoc ma cot ngay (valid_date ve ngay/start_date) tra rac thi ve
    mat hieu luc (vong 229). Compact 20261209 (8 so) duoi nguong
    epoch 2000 nen khong dung nhau."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
    elif isinstance(value, str):
        text = _clean_legacy_datetime_text(value)
        if not re.fullmatch(
                r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
            return None
        timestamp = float(text)
    else:
        return None
    if not math.isfinite(timestamp) or timestamp <= 0:
        return None
    while timestamp > 10_000_000_000:
        timestamp /= 1000
    if not (946_684_800 <= timestamp <= 4_102_444_800):
        return None
    return datetime.fromtimestamp(
        timestamp, tz=timezone.utc).astimezone().date()


# Hau to IANA (Asia/Bangkok, [Asia/Bangkok], (Asia/Bangkok), bracket
# fold America/New_York kem offset) moi duong tra rac (vong 229).
# Windows khong co tzdata thi zoneinfo khong doc duoc hau het ten
# mui: mui khong DST pho bien dung bang offset co dinh, bracket kem
# offset thi offset la chuan (phan biet fold), hau to DST khong
# offset chi doc khi may co tzdata.
_IANA_FIXED_OFFSETS = {
    "Asia/Bangkok": 420, "Asia/Ho_Chi_Minh": 420, "Asia/Saigon": 420,
    "Asia/Phnom_Penh": 420, "Asia/Vientiane": 420,
    "Asia/Jakarta": 420, "Asia/Makassar": 480, "Asia/Jayapura": 540,
    "Asia/Singapore": 480, "Asia/Kuala_Lumpur": 480,
    "Asia/Manila": 480, "Asia/Shanghai": 480, "Asia/Chongqing": 480,
    "Asia/Hong_Kong": 480, "Asia/Taipei": 480, "Asia/Tokyo": 540,
    "Asia/Seoul": 540, "Asia/Kolkata": 330, "Asia/Calcutta": 330,
    "Asia/Dhaka": 360, "Asia/Kathmandu": 345, "Asia/Katmandu": 345,
    "Asia/Yangon": 390, "Asia/Rangoon": 390, "Asia/Dubai": 240,
    "Asia/Karachi": 300, "Asia/Tashkent": 300, "Asia/Almaty": 300,
    "Asia/Novosibirsk": 420, "Europe/Moscow": 180,
    "Europe/Istanbul": 180, "Asia/Istanbul": 180,
    "Australia/Perth": 480, "Australia/Brisbane": 600,
    "UTC": 0, "Etc/UTC": 0, "Etc/GMT": 0,
}
_IANA_KNOWN_ZONES = set(_IANA_FIXED_OFFSETS) | {
    "America/New_York", "America/Chicago", "America/Denver",
    "America/Los_Angeles", "America/Toronto", "America/Vancouver",
    "America/Sao_Paulo", "America/Mexico_City", "Europe/London",
    "Europe/Paris", "Europe/Berlin", "Europe/Madrid", "Europe/Rome",
    "Australia/Sydney", "Australia/Melbourne", "Australia/Adelaide",
    "Pacific/Auckland", "Africa/Cairo", "Asia/Beirut",
    "Asia/Jerusalem", "Asia/Tehran", "Pacific/Fiji",
}
_IANA_ZONE_PATTERN = r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)+"


def _iana_zone_known(zone: str) -> bool:
    if zone in _IANA_KNOWN_ZONES:
        return True
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(zone)
        return True
    except Exception:
        return False


def _extract_iana_zone(text: str):
    """Hau to IANA -> (gio tuong khong offset, ten mui, offset|None);
    khong co dang IANA tra None, ten mui la/offset rac tra False."""
    match = (
        re.search(r"\[(" + _IANA_ZONE_PATTERN + r")\]\s*$", text)
        or re.search(r"\s*\((" + _IANA_ZONE_PATTERN + r")\)\s*$", text)
        or re.search(r"\s+(" + _IANA_ZONE_PATTERN + r")\s*$", text))
    if not match:
        return None
    zone = match.group(1)
    wall = _normalize_time_notation(text[:match.start()].strip())
    if not wall or not _iana_zone_known(zone):
        return False
    offset = None
    # Offset chi khi gio tuong co gio: khong an "-09" cua ngay ISO.
    if re.search(r"\d{1,2}:\d{2}|\d{6}(?:\.\d+)?$|[T ]\d{1,2}$",
                 wall):
        offset_match = re.search(
            r"([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", wall)
        if offset_match:
            offset = _offset_delta(wall)
            if offset is None:
                return False
            wall = wall[:offset_match.start()].strip()
    return wall, zone, offset


def _iana_instant(wall: datetime, zone: str,
                  offset: timedelta | None) -> datetime | None:
    """Instant UTC cua gio tuong trong mui IANA: bracket kem offset
    thi offset chuan (fold phan biet bang offset), offset lech mui
    co dinh la rac."""
    if offset is not None:
        fixed = _IANA_FIXED_OFFSETS.get(zone)
        if fixed is not None and offset != timedelta(minutes=fixed):
            return None
        return (wall - offset).replace(tzinfo=timezone.utc)
    fixed = _IANA_FIXED_OFFSETS.get(zone)
    if fixed is not None:
        return (wall - timedelta(minutes=fixed)).replace(
            tzinfo=timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return wall.replace(
            tzinfo=ZoneInfo(zone)).astimezone(timezone.utc)
    except Exception:
        return None


def _vietnamese_date_iso(text: str) -> str:
    """Ngày dạng Việt '09 tháng 12 năm 2026' (có/không dấu, có/không
    tiền tố 'ngày') về ISO, khớp runtime services._vietnamese_date_iso
    để mở lại DB không lệch giờ/ngày với lúc app đang chạy."""
    text = re.sub(r"^(?:ng[aà]y)\s+", "", text, flags=re.IGNORECASE)
    return re.sub(
        r"^(\d{1,2})\s+th[aá]ng\s+(\d{1,2})\s+n[aă]m\s+(\d{4})\b",
        lambda m: (
            f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-"
            f"{int(m.group(1)):02d}"),
        text, flags=re.IGNORECASE)


def _month_name_to_iso(text: str) -> str:
    """Tên tháng tiếng Anh ('09 Dec 2026', 'Dec 09, 2026', cả viết
    tắt 'Sept.'/'Sept') về ISO, khớp runtime. Ngày thứ tự ('9th Dec
    2026') và gạch nối/chéo/chấm ('09-Dec-2026') cũng vậy."""
    sep = r"[\s\-/.,]+"
    text = re.sub(
        rf"^(\d{{1,2}})(?:st|nd|rd|th)?{sep}{_LEGACY_MONTH_PATTERN}"
        rf"{sep}(\d{{4}})\b",
        lambda m: (
            f"{m.group(3)}-"
            f"{_LEGACY_MONTH_NAMES[m.group(2)[:3].lower()]:02d}-"
            f"{int(m.group(1)):02d}"),
        text, flags=re.IGNORECASE)
    text = re.sub(
        rf"^{_LEGACY_MONTH_PATTERN}{sep}(\d{{1,2}})(?:st|nd|rd|th)?"
        rf"{sep}(\d{{4}})\b",
        lambda m: (
            f"{m.group(3)}-"
            f"{_LEGACY_MONTH_NAMES[m.group(1)[:3].lower()]:02d}-"
            f"{int(m.group(2)):02d}"),
        text, flags=re.IGNORECASE)
    return re.sub(
        rf"^(\d{{4}}){sep}{_LEGACY_MONTH_PATTERN}{sep}"
        rf"(\d{{1,2}})(?:st|nd|rd|th)?\b",
        lambda m: (
            f"{m.group(1)}-"
            f"{_LEGACY_MONTH_NAMES[m.group(2)[:3].lower()]:02d}-"
            f"{int(m.group(3)):02d}"),
        text, flags=re.IGNORECASE)


def _legacy_date_value(raw: object) -> date | None:
    """Ngày thuần đời cũ dạng compact/slash/kèm giờ -> date thật.

    Ngày không tồn tại (2026-99-99, 30/02) trả None và giữ nguyên trong
    DB để quản trị viên thấy mà sửa, không tự đoán sang ngày khác.
    Đuôi sau ngày chỉ nhận giờ thật dạng số: '2026-12-09 garbage'
    không được cắt thành ngày hợp lệ rồi chuẩn hóa thành nửa đêm."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    epoch_day = _epoch_date_value(raw)
    if epoch_day is not None:
        return epoch_day
    text = _strip_weekday_prefix(_clean_legacy_datetime_text(raw))
    text = re.sub(
        r"\s*\((" + _IANA_ZONE_PATTERN + r")\)\s*$", r" \1", text)
    comment = re.search(r"\s*\(([^()]*)\)\s*$", text)
    if comment and not re.search(r"\d", comment.group(1)):
        text = text[:comment.start()].strip()
    week_day = _iso_week_date(text)
    if week_day is not None:
        return week_day
    ordinal_day = _iso_ordinal_date(text)
    if ordinal_day is not None:
        return ordinal_day
    week_prefix = re.match(r"^(\d{4}-?[Ww]\d{2}(?:-?\d)?)(?=[ T])", text)
    if week_prefix:
        week_day = _iso_week_date(week_prefix.group(1))
        if week_day is not None:
            text = week_day.isoformat() + text[week_prefix.end():]
    text, ordinal_invalid = _ordinal_prefix_iso(text)
    if ordinal_invalid:
        return None
    # Tên tháng đời cũ là cùng ngày với ISO như runtime vòng 142:
    # không chuẩn hóa khi mở DB thì ngày khuyến mại/hồ sơ dạng
    # '11 Dec 2026' giữ nguyên văn và bị coi rác. Giờ kiểu Việt
    # '10h30'/'p.m.' cũng vậy.
    text = _normalize_time_notation(
        _month_name_to_iso(_vietnamese_date_iso(text)))
    iana = _extract_iana_zone(text)
    if iana is False:
        return None
    if iana:
        wall, _zone, offset = iana
        if offset is not None:
            sign = "+" if offset >= timedelta(0) else "-"
            total = abs(int(offset.total_seconds()))
            wall = (f"{wall}{sign}{total // 3600:02d}:"
                    f"{(total % 3600) // 60:02d}")
        return _legacy_date_value(wall)
    # Đuôi giờ phải là giờ thật: 25:99:99/999999/13:00 PM/+07:99
    # không được cắt thành ngày hợp lệ rồi chuẩn hóa thành nửa đêm.
    tail = re.search(
        r"(?:[T ]|,\s*)(?:(\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2})(?:[.,]\d+)?)?|(\d{1,2}))"
        r"\s*([AaPp][Mm])?"
        r"\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?"
        r"|[Ii][Cc][Tt]|[Gg][Mm][Tt](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?"
        r"|[Uu][Tt](?:[Cc](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?"
        rf"|{_LEGACY_ZONE_NAME_PATTERN})?$",
        text, re.IGNORECASE)
    if tail:
        hour = int(tail.group(1) or tail.group(4))
        minute = int(tail.group(2) or 0)
        second = int(tail.group(3) or 0)
        ampm = tail.group(5)
        offset = tail.group(6) or ""
        if minute > 59 or second > 59:
            return None
        if ampm:
            if not 1 <= hour <= 12:
                return None
        elif hour > 24 or (hour == 24 and (minute or second)):
            return None
        if offset[:1] in ("+", "-"):
            if _split_offset_body(offset[1:]) is None:
                return None
        # Offset số sau tên múi (GMT+24:00/GMT+7:60) cũng phải hợp lệ.
        zone_offset = re.search(
            r"([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", offset)
        if zone_offset and _split_offset_body(
                zone_offset.group(1)[1:]) is None:
            return None
    compact_tail = re.search(
        r"(?:[T ]|,\s*)(\d{2})(\d{2})(\d{2})?(?:\.\d+)?"
        r"\s*(?:[AaPp][Mm])?\s*(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?"
        rf"(?::\d{{2}})?|{_LEGACY_ZONE_NAME_PATTERN})?$",
        text, re.IGNORECASE)
    if compact_tail and not tail:
        hour = int(compact_tail.group(1))
        minute = int(compact_tail.group(2))
        second = int(compact_tail.group(3) or 0)
        if (minute > 59 or second > 59 or hour > 24
                or (hour == 24 and (minute or second))):
            return None
    suffix = (
        r"(?:(?:[T ]|,\s*)(?:"
        r"(?:\d{1,2}:\d{1,2}(?::\d{1,2}(?:[.,]\d+)?)?|\d{1,2})"
        r"\s*(?:[AaPp][Mm])?"
        r"\s*(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?"
        r"|[Ii][Cc][Tt]|[Gg][Mm][Tt](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?"
        r"|[Uu][Tt](?:[Cc](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?"
        rf"|{_LEGACY_ZONE_NAME_PATTERN})?"
        r"|(?:\d{6}(?:\.\d+)?|\d{4})\s*(?:[AaPp][Mm])?"
        r"\s*(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?"
        rf"|{_LEGACY_ZONE_NAME_PATTERN})?))?")
    for pattern, order in (
            (r"(\d{4})-(\d{1,2})-(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{4})(\d{2})(\d{2})" + suffix, (0, 1, 2)),
            (r"(\d{4})/(\d{1,2})/(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{1,2})/(\d{1,2})/(\d{4})" + suffix, (2, 1, 0)),
            (r"(\d{1,2})-(\d{1,2})-(\d{4})" + suffix, (2, 1, 0)),
            (r"(\d{4})\.(\d{1,2})\.(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{1,2})\.(\d{1,2})\.(\d{4})" + suffix, (2, 1, 0))):
        match = re.fullmatch(pattern, text, re.IGNORECASE)
        if not match:
            continue
        parts = [int(match.group(index + 1)) for index in order]
        try:
            return date(parts[0], parts[1], parts[2])
        except ValueError:
            return None
    return None


def _normalize_legacy_date_columns(conn: sqlite3.Connection) -> None:
    """Chuẩn hóa mọi cột ngày thuần về ISO khi mở DB.

    Nghiệp vụ so ngày bằng chuỗi ISO: '20261209'/'09/12/2026' ở gói,
    khuyến mại, bảo lưu, tập thử, hạn thu từng bị coi là tương lai vô
    hạn hoặc biến mất khỏi báo cáo. Chỉ đổi dạng đọc được thành ngày
    thật; ngày rác giữ nguyên để lớp nghiệp vụ bỏ qua an toàn."""
    columns_by_table = {
        "members": ("birth_date", "trial_until"),
        "promotions": ("start_date", "end_date"),
        "subscriptions": ("start_date", "end_date", "frozen_from", "frozen_until"),
        "subscription_freezes": ("frozen_from", "frozen_until"),
        "invoices": ("due_date",),
        "expenses": ("spent_on",),
        "member_measurements": ("measured_on",),
        "day_tickets": ("valid_date",),
    }
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    for table, columns in columns_by_table.items():
        if table not in tables:
            continue
        present = {
            row[1] for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if "id" not in present:
            continue
        for column in columns:
            if column not in present:
                continue
            for row in conn.execute(
                    f"SELECT id, {column} AS value FROM {table}").fetchall():
                raw = str(row["value"] or "").strip()
                parsed = _legacy_date_value(row["value"])
                if parsed is not None and parsed.isoformat() != raw:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE id = ?",
                        (parsed.isoformat(), row["id"]),
                    )


def _legacy_money_value(raw: object) -> int:
    """Số tiền đời cũ -> số nguyên không âm trong trần parse của app.

    Chữ số nguyên ('300000') giữ nguyên giá trị; chữ rác/số thực lẻ/
    âm/vượt 10^15 về 0 như _safe_nonnegative_int ở services, nếu không
    công nợ SQL của hội viên (SUM trực tiếp) lệch công nợ hóa đơn
    (đã qua _safe_nonnegative_int) và doanh thu thành số âm/lẻ."""
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="ignore")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if not raw.is_integer():
            return 0
        value = int(raw)
    elif isinstance(raw, str):
        # Tiền nhập từ bảng tính kiểu VN '300.000'/'300,000', dính
        # zero-width/khoảng trắng trong lòng số hoặc thập phân toàn 0
        # ('100.000,00') là số nguyên thật, không phải rác: về 0 là
        # mất tiền và hóa đơn thành trả đủ.
        # Chữ số Ả Rập/Devanagari đã lưu là cùng số tiền như runtime
        # vòng 143: về 0 khi mở DB là mất tiền/công nợ.
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", raw)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        # Số đời cũ lưu kèm đơn vị (300k/3thang/12buoi) là cùng giá
        # trị như runtime vòng 231: về 0 khi mở DB là mất giá gói.
        folded = text.replace("đ", "d").replace("Đ", "D").lower()
        folded = "".join(
            ch for ch in unicodedata.normalize("NFD", folded)
            if unicodedata.category(ch) not in {"Mn", "Me"})
        factor = 1
        for unit, unit_factor in (
                ("trieu", 1000000), ("nghin", 1000), ("ngan", 1000),
                ("thang", 1), ("buoi", 1), ("ngay", 1), ("dong", 1),
                ("vnd", 1), ("tr", 1000000), ("k", 1000), ("₫", 1),
                ("d", 1)):
            if folded.endswith(unit):
                factor = unit_factor
                folded = folded[: -len(unit)]
                break
        text = folded
        if re.fullmatch(r"[+-]?[0-9]+", text):
            value = int(text) * factor
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text)) * factor
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            value = int(re.sub(r"[.,]", "", text.rsplit(
                "." if text.rfind(".") > text.rfind(",") else ",",
                1)[0])) * factor
        elif re.fullmatch(r"[+-]?[0-9]+[.,][0-9]+", text):
            scaled = float(text.replace(",", ".")) * factor
            if not scaled.is_integer():
                return 0
            value = int(scaled)
        else:
            return 0
    else:
        return 0
    return value if 0 <= value <= 10**15 else 0


def _legacy_version_value(raw: object) -> int:
    """Version đời cũ khi mở DB: dạng số thật (toàn giác, nhóm nghìn,
    thập phân .00) giữ giá trị; âm/rác/số lẻ/khổng lồ ghi số mới
    ngẫu nhiên lớn thay vì reset 0 làm token/form cũ lọt khóa lạc
    quan (sản phẩm vòng 129, tài khoản vòng 132)."""
    if isinstance(raw, bool) or raw is None:
        return (1 << 40) + secrets.randbits(40)
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="ignore")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, float):
        if not raw.is_integer():
            return (1 << 40) + secrets.randbits(40)
        value = int(raw)
    elif isinstance(raw, str):
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", raw)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        # Version v3/#3/version 3 là cùng version 3 như runtime
        # vòng 231: ghi số ngẫu nhiên lớn là khóa lạc quan nhảy số.
        text = re.sub(r"^(?:version|ver|v|#)", "", text,
                      flags=re.IGNORECASE)
        if re.fullmatch(r"[+-]?[0-9]+", text):
            value = int(text)
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            value = int(re.sub(r"[.,]", "", text.rsplit(
                "." if text.rfind(".") > text.rfind(",") else ",",
                1)[0]))
        elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", text):
            value = int(re.split(r"[.,]", text, maxsplit=1)[0])
        else:
            return (1 << 40) + secrets.randbits(40)
    else:
        return (1 << 40) + secrets.randbits(40)
    if not 0 <= value <= 10**15:
        return (1 << 40) + secrets.randbits(40)
    return value


def _legacy_method_value(raw: object) -> str:
    """Phương thức thu đời cũ: 'Cash'/' transfer ' về dạng chuẩn để
    báo cáo theo phương thức không tách dòng và giao diện không báo
    tiền mặt thành chuyển khoản; phương thức lạ giữ nguyên văn đã cắt
    khoảng trắng để hiện đúng, không tự đoán sang chuyển khoản."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="ignore")
    text = str(raw or "").strip()
    # Toàn giác/zero-width ('ＣＡＳＨ', 'cash\u200b') là cùng phương
    # thức: không chuẩn hóa thì báo cáo tách dòng, giao diện hiện
    # nguyên văn thay vì Tiền mặt/Chuyển khoản.
    cleaned = "".join(
        ch for ch in unicodedata.normalize("NFKC", text)
        if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"})
    lowered = cleaned.strip().lower()
    # Nhãn tiếng Việt/ngân hàng đời cũ ('Tiền mặt', 'chuyển khoản',
    # 'bank-transfer', 'VietQR') là cùng hai phương thức.
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", lowered)
        if unicodedata.category(ch) != "Mn").replace("đ", "d")
    key = re.sub(r"[^a-z0-9]", "", folded)
    if key in {"cash", "tienmat", "cashpayment", "cod",
               "cashondelivery", "thanhtoantienmat",
               "tienmattaiquay", "tratienmat",
               "noptienmat", "thutienmat", "tienmattaiphong",
               "trabangtienmat", "thanhtoanbangtienmat"}:
        return "cash"
    if key in {"transfer", "chuyenkhoan", "banktransfer",
               "vietqr", "qr", "qrcode", "sepay",
               "transferpayment", "paymenttransfer",
               "chuyenkhoanquetqr", "quetqr", "chuyenkhoannganhang",
               "ck", "thanhtoanchuyenkhoan",
               "chuyenkhoanquanganhang", "quetmaqr", "maqr",
               "chuyenkhoanqr", "thanhtoanqr", "internetbanking",
               "mobilebanking", "chuyentien", "trachuyenkhoan",
               "thanhtoanbangchuyenkhoan", "chuyenkhoanvietqr",
               "quetvietqr", "banking", "ebanking",
               "chuyenkhoanquaappnganhang"}:
        return "transfer"
    return text


def _legacy_epoch_moment(raw: object, text: str) -> datetime | None:
    """Epoch giây/mili/micro/nano đời cũ -> instant UTC.

    Chỉ nhận mốc trong 2000–2100 như giờ máy quét: số nhỏ không phải
    epoch, compact YYYYMMDDHHMMSS không bị chia thang thành epoch."""
    value: float | None = None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    elif re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        try:
            value = float(text)
        except ValueError:
            return None
    if value is None or value != value or value in (float("inf"), float("-inf")):
        return None
    scaled = value
    for _ in range(3):
        if scaled <= 4102444800:  # 2100-01-01 UTC
            break
        scaled /= 1000
    if not 946684800 <= scaled <= 4102444800:  # từ 2000-01-01 UTC
        return None
    try:
        return datetime.fromtimestamp(scaled, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _legacy_timestamp(raw: object, *, local_wall: bool) -> str | None:
    """Mốc giờ đời cũ -> canonical; local_wall giữ giờ tường lịch,
    còn lại đổi instant/giờ tường địa phương về UTC.

    Dạng ISO kèm T/Z/offset tôn trọng offset, ISO naive là UTC như
    CURRENT_TIMESTAMP. Dạng slash/dd-mm-yyyy/dấu chấm/compact/AM-PM
    là giờ tường địa phương (như nhập từ bảng tính/máy quét) nên cột
    UTC phải đổi, cột lịch giữ nguyên giờ tường. Epoch là instant.
    Giờ rác trả None và giữ nguyên trong DB để báo cáo tự loại."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    text = _clean_legacy_datetime_text(raw)
    if not text:
        return None
    iana = _extract_iana_zone(text)
    if iana is False:
        return None
    if iana:
        wall_text, zone, offset = iana
        wall_canonical = _legacy_timestamp(wall_text, local_wall=True)
        if wall_canonical is None:
            return None
        wall = datetime.strptime(wall_canonical, "%Y-%m-%d %H:%M:%S")
        instant = _iana_instant(wall, zone, offset)
        if instant is None:
            return None
        converted = (
            instant.astimezone() if local_wall
            else instant.astimezone(timezone.utc))
        return converted.strftime("%Y-%m-%d %H:%M:%S")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", text):
        try:
            datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
            return text
        except ValueError:
            if text[11:] != "24:00:00":
                return None
            try:
                day = date.fromisoformat(text[:10]) + timedelta(days=1)
            except (ValueError, OverflowError):
                return None
            return f"{day.isoformat()} 00:00:00"
    epoch = _legacy_epoch_moment(raw, text)
    if epoch is not None:
        moment = epoch.astimezone() if local_wall else epoch
        return moment.strftime("%Y-%m-%d %H:%M:%S")

    def finish_wall(moment: datetime) -> str:
        if local_wall:
            return moment.strftime("%Y-%m-%d %H:%M:%S")
        return moment.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S")

    def build_wall(day: date, hour: int, minute: int, second: int,
                   ampm: str | None) -> datetime | None:
        if ampm:
            if not 1 <= hour <= 12:
                return None
            if ampm.lower() == "am":
                hour = 0 if hour == 12 else hour
            else:
                hour = 12 if hour == 12 else hour + 12
        try:
            if hour == 24 and minute == 0 and second == 0 and not ampm:
                return datetime(day.year, day.month, day.day) + timedelta(
                    days=1)
            return datetime(day.year, day.month, day.day, hour, minute,
                            second)
        except (ValueError, OverflowError):
            return None

    # Tuần ISO thuần là ngày thuần: nửa đêm địa phương như runtime,
    # không phải nửa đêm UTC của fromisoformat. Tuần kèm giờ đổi
    # tiền tố về ngày ISO rồi đi đường ISO naive = UTC như runtime.
    week_day = _iso_week_date(text)
    if week_day is not None:
        return finish_wall(datetime(
            week_day.year, week_day.month, week_day.day))
    ordinal_day = _iso_ordinal_date(text)
    if ordinal_day is not None:
        return finish_wall(datetime(
            ordinal_day.year, ordinal_day.month, ordinal_day.day))
    week_prefix = re.match(r"^(\d{4}-?[Ww]\d{2}(?:-?\d)?)(?=[ T])", text)
    if week_prefix:
        week_day = _iso_week_date(week_prefix.group(1))
        if week_day is not None:
            text = week_day.isoformat() + text[week_prefix.end():]
    text, ordinal_invalid = _ordinal_prefix_iso(text)
    if ordinal_invalid:
        return None
    # Giờ kiểu Việt '10h30' là giờ tường: chuẩn hóa hai chấm nhưng
    # gắn cờ để nhánh ISO naive không coi thành UTC.
    h_wall = bool(re.search(
        r"(?<=[\sT,])\d{1,2}(?:[hH]|\s*(?:gi[o\u1edd]|gio)\b)"
        r"|(?<=\s)(?:l[u\u00fa]c|luc)\s+\d"
        r"|(?<=[\sT,])\d{1,2}\.\d{2}(?:\.\d{2})?(?=$|\s|[+-])"
        r"|rưỡi|ruoi|kém|kem",
        text, flags=re.IGNORECASE))
    text = _normalize_time_notation(text)
    # Thu trong tuan/chu thich cuoi khong so: runtime doc gio tuong,
    # migration bo tien to/chu thich roi doc ISO naive thanh UTC thi
    # mo lai app gio lech ca mui. Gan co gio tuong nhu ten thang.
    weekday_wall = _strip_weekday_prefix(text) != text
    text = _strip_weekday_prefix(text)

    # Tên tháng/hậu tố ICT-GMT-UTC đời cũ (09 Dec 2026 10:00 ICT)
    # máy quét/bảng tính ghi được nhưng chuẩn hóa bỏ qua thì báo cáo
    # mất lượt thật: đổi tên tháng về ISO và hậu tố về offset số,
    # giữ cờ giờ tường vì tên tháng naive là giờ địa phương.
    month_wall = False
    # Chú thích cuối RFC 2822 ("+0000 (UTC)") không mang giờ: bỏ
    # để offset trước nó đọc được; chú thích mang số ("(GMT+7)")
    # giữ nguyên để không cắt thành giờ thật.
    comment = re.search(r"\s*\(([^()]*)\)\s*$", text)
    comment_wall = bool(
        comment and not re.search(r"\d", comment.group(1)))
    if comment_wall:
        text = text[:comment.start()].strip()
    # Ngày Việt đổi về ISO vẫn là giờ tường địa phương như tên
    # tháng (month_wall): không gắn cờ thì nhánh ISO naive dưới
    # coi thành UTC, lệch 7 tiếng so với lúc app đang chạy.
    vietnamese_wall = bool(re.search(
        r"^(?:ng[aà]y\s+)?\d{1,2}\s+th[aá]ng\s+\d{1,2}\s+n[aă]m"
        r"\s+\d{4}\b",
        text, flags=re.IGNORECASE))
    text = _vietnamese_date_iso(text)
    replaced = _month_name_to_iso(text)
    if replaced != text:
        month_wall = True
        text = replaced
    # Offset kèm giây (GMT+7:30:15) và khoảng trắng giữa tên múi với
    # offset (GMT +7) cũng là cùng mốc như runtime: không nhận ở đây
    # thì migration giữ nguyên văn, mở lại app giờ lượt vào/tiền lệch
    # với lúc app đang chạy (runtime đã đọc được qua _parse_event_datetime).
    tz_suffix = re.search(
        r"\s+(ICT|GMT|UTC|UT|" + _LEGACY_ZONE_NAME_PATTERN[3:-1] + r")"
        r"\s*([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?$",
        text, re.IGNORECASE)
    if tz_suffix:
        suffix = tz_suffix.group(2)
        zone_name = tz_suffix.group(1).upper()
        if suffix and zone_name not in ("ICT", "GMT", "UTC", "UT"):
            return None
        if suffix:
            sign = suffix[0]
            parts = _split_offset_body(suffix[1:])
            if parts is None:
                return None
            offset_hours, offset_minutes, offset_seconds = parts
        elif zone_name == "ICT":
            sign, offset_hours, offset_minutes, offset_seconds = "+", 7, 0, 0
        elif zone_name in _LEGACY_ZONE_NAME_OFFSETS:
            zone_minutes = _LEGACY_ZONE_NAME_OFFSETS[zone_name]
            sign = "+" if zone_minutes >= 0 else "-"
            offset_hours = abs(zone_minutes) // 60
            offset_minutes = abs(zone_minutes) % 60
            offset_seconds = 0
        else:
            sign, offset_hours, offset_minutes, offset_seconds = "+", 0, 0, 0
        text = text[:tz_suffix.start()] + (
            f"{sign}{offset_hours:02d}:{offset_minutes:02d}"
            + (f":{offset_seconds:02d}" if offset_seconds else ""))

    # Chỉ-giờ rút gọn ('2026-12-09 22', '09 Dec 2026 22' đã đổi về
    # ISO kèm cờ month_wall, '2026-12-09 22-05:00' sau đổi tên múi):
    # pad về HH:00:00 để đường generic giữ đúng cờ giờ tường/UTC,
    # thay vì rơi xuống fromisoformat coi mọi dạng thành UTC.
    hour_only = re.fullmatch(
        r"(.+?)[ T](\d{1,2})(\s*[AaPp][Mm])?"
        r"(\s*(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?))?",
        text)
    if hour_only and _legacy_date_value(hour_only.group(1)) is not None:
        text = (
            f"{hour_only.group(1)} {int(hour_only.group(2)):02d}:00:00"
            f"{hour_only.group(3) or ''}{hour_only.group(4) or ''}")

    joined = re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?(?:\.\d+)?", text)
    if joined:
        try:
            day = date(int(joined.group(1)), int(joined.group(2)),
                       int(joined.group(3)))
        except ValueError:
            return None
        moment = build_wall(
            day, int(joined.group(4)), int(joined.group(5)),
            int(joined.group(6) or 0), None)
        return finish_wall(moment) if moment is not None else None
    compact = re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})"
        r"(?:(?:[ T]|,\s*)(?:(\d{2})(\d{2})(\d{2})?(?:\.\d+)?"
        r"|(\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2})(?:\.\d+)?)?\s*([AaPp][Mm])?))?",
        text)
    if compact:
        try:
            day = date(int(compact.group(1)), int(compact.group(2)),
                       int(compact.group(3)))
        except ValueError:
            return None
        if compact.group(4) is not None:
            hour, minute, second, ampm = (
                int(compact.group(4)), int(compact.group(5)),
                int(compact.group(6) or 0), None)
        elif compact.group(7) is not None:
            hour, minute, second, ampm = (
                int(compact.group(7)), int(compact.group(8)),
                int(compact.group(9) or 0), compact.group(10))
        else:
            hour = minute = second = 0
            ampm = None
        moment = build_wall(day, hour, minute, second, ampm)
        return finish_wall(moment) if moment is not None else None

    # Ngày + giờ compact (2026-12-09 100000): đường generic dưới
    # trích ngày rồi mặc định nửa đêm làm mất giờ thật, giờ compact
    # rác (999999) cũng thành nửa đêm thay vì giữ nguyên.
    date_compact = re.fullmatch(
        r"(.+?)(?:[ T]|,\s*)(\d{2})(\d{2})(\d{2})?(?:\.\d+)?"
        r"\s*([AaPp][Mm])?"
        r"\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?",
        text)
    if date_compact:
        day = _legacy_date_value(date_compact.group(1))
        if day is not None:
            moment = build_wall(
                day, int(date_compact.group(2)),
                int(date_compact.group(3)),
                int(date_compact.group(4) or 0),
                date_compact.group(5))
            if moment is None:
                return None
            offset = date_compact.group(6)
            if not offset:
                return finish_wall(moment)
            if offset in ("Z", "z"):
                aware = moment.replace(tzinfo=timezone.utc)
            else:
                sign = 1 if offset[0] == "+" else -1
                parts = _split_offset_body(offset[1:])
                if parts is None:
                    return None
                offset_hours, offset_minutes, offset_seconds = parts
                aware = moment.replace(tzinfo=timezone(sign * timedelta(
                    hours=offset_hours, minutes=offset_minutes,
                    seconds=offset_seconds)))
            converted = (
                aware.astimezone() if local_wall
                else aware.astimezone(timezone.utc))
            return converted.strftime("%Y-%m-%d %H:%M:%S")

    match = re.fullmatch(
        r"(.+?)(?:(?:[ T]|,\s*)(\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2})(?:[.,]\d+)?)?"
        r"\s*([AaPp][Mm])?"
        r"\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?",
        text)
    if match and (match.group(2) is not None or ":" not in text):
        day = _legacy_date_value(match.group(1))
        if day is not None:
            hour = int(match.group(2) or 0)
            minute = int(match.group(3) or 0)
            second = int(match.group(4) or 0)
            ampm = match.group(5)
            offset = match.group(6)
            iso_day = re.fullmatch(
                r"\d{4}-\d{1,2}-\d{1,2}", match.group(1).strip())
            if offset:
                moment = build_wall(day, hour, minute, second, ampm)
                if moment is None:
                    return None
                if offset in ("Z", "z"):
                    aware = moment.replace(tzinfo=timezone.utc)
                else:
                    sign = 1 if offset[0] == "+" else -1
                    parts = _split_offset_body(offset[1:])
                    if parts is None:
                        return None
                    offset_hours, offset_minutes, offset_seconds = parts
                    delta = timedelta(
                        hours=offset_hours, minutes=offset_minutes,
                        seconds=offset_seconds)
                    aware = moment.replace(
                        tzinfo=timezone(sign * delta))
                converted = (
                    aware.astimezone() if local_wall
                    else aware.astimezone(timezone.utc))
                return converted.strftime("%Y-%m-%d %H:%M:%S")
            if (iso_day and match.group(2) is not None and not ampm
                    and not month_wall and not vietnamese_wall
                    and not h_wall and not weekday_wall
                    and not comment_wall):
                # ISO naive là UTC như CURRENT_TIMESTAMP; cột lịch
                # giữ nguyên giờ tường. Tên tháng/ngày Việt đã đổi
                # về ISO ở trên vẫn là giờ tường địa phương.
                moment = build_wall(day, hour, minute, second, None)
                if moment is None:
                    return None
                return moment.strftime("%Y-%m-%d %H:%M:%S")
            moment = build_wall(day, hour, minute, second, ampm)
            return finish_wall(moment) if moment is not None else None
        if match.group(2) is not None:
            return None

    # Gio cham rac con lai sau chuan hoa (10.99/25.00): fromisoformat
    # doc thanh gio le thap phan 10:00:00.99 roi cat cut thanh 10:00
    # (vong 229). Gio cham hop le da thanh hai cham o tren.
    if re.search(r"(?<=[\sT,])\d{1,2}\.\d+(?=$|\s|[+-])", text):
        return None
    offset_match = re.search(
        r"([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", text)
    if offset_match:
        if _split_offset_body(offset_match.group(1)[1:]) is None:
            return None
    iso = re.sub(r"[Zz]$", "+00:00", text)
    iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
    iso = re.sub(r"([+-]\d{2})$", r"\1:00", iso)
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    converted = (
        moment.astimezone() if local_wall
        else moment.astimezone(timezone.utc))
    return converted.strftime("%Y-%m-%d %H:%M:%S")


def _legacy_money_timestamp(raw: object) -> str | None:
    return _legacy_timestamp(raw, local_wall=False)


def _legacy_local_timestamp(raw: object) -> str | None:
    return _legacy_timestamp(raw, local_wall=True)


def _normalize_legacy_timestamps(conn: sqlite3.Connection) -> None:
    """Mốc giờ đời cũ ngoài tiền (điểm danh, mặt, hội viên, gói,
    nhật ký...) dạng slash/T/offset/compact về canonical khi mở DB.

    Tiền đã chuẩn hóa từ vòng 83 nhưng checkin_at/occurred_at/
    created_at để nguyên thì MAX()/ORDER BY so chuỗi lệch ('T' > ' '
    cùng ngày), date(..., 'localtime') ra NULL với dạng slash nên
    lọc ngày/lần cuối/dashboard mất lượt thật. Mốc canonical
    'YYYY-MM-DD HH:MM:SS' giữ nguyên (không đoán lại giờ địa phương
    của dữ liệu DAHAHI trước vòng 7). Chỉ quét dòng không canonical
    hoặc canonical hình thức nhưng giờ/ngày không thật (24:00:00
    chuẩn hóa được, ngày rác giữ nguyên) để mở DB lớn không parse
    lại toàn bộ lịch sử."""
    canonical = (
        "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] "
        "[0-9][0-9]:[0-9][0-9]:[0-9][0-9]'")
    tables = [
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'")
    ]
    for table in tables:
        try:
            columns = conn.execute(
                f"PRAGMA table_xinfo({_quote_ident(table)})").fetchall()
        except sqlite3.Error:
            continue
        for column in columns:
            name = column[1]
            # Cột generated (hidden 2/3) không UPDATE được.
            if column[6] in (2, 3) or not str(name).endswith("_at"):
                continue
            local_wall = name in ("scheduled_at", "starts_at")
            parse = (
                _legacy_local_timestamp if local_wall
                else _legacy_money_timestamp)
            try:
                rows = conn.execute(
                    f"SELECT rowid AS _rowid, {_quote_ident(name)} AS value"
                    f" FROM {_quote_ident(table)}"
                    f" WHERE typeof({_quote_ident(name)})"
                    " IN ('text', 'blob', 'integer', 'real')"
                    f" AND (NOT (typeof({_quote_ident(name)}) = 'text'"
                    f" AND {_quote_ident(name)} GLOB {canonical})"
                    f" OR date(substr({_quote_ident(name)}, 1, 10))"
                    f" IS NULL"
                    f" OR date(substr({_quote_ident(name)}, 1, 10))"
                    f" <> substr({_quote_ident(name)}, 1, 10)"
                    f" OR substr({_quote_ident(name)}, 12, 2) > '23'"
                    f" OR substr({_quote_ident(name)}, 15, 2) > '59'"
                    f" OR substr({_quote_ident(name)}, 18, 2) > '59')"
                ).fetchall()
            except sqlite3.Error:
                continue
            for row in rows:
                moment = parse(row["value"])
                if moment is not None and moment != row["value"]:
                    try:
                        conn.execute(
                            f"UPDATE {_quote_ident(table)}"
                            f" SET {_quote_ident(name)} = ?"
                            " WHERE rowid = ?",
                            (moment, row["_rowid"]))
                    except sqlite3.Error:
                        pass


def _normalize_legacy_pos_values(conn: sqlite3.Connection) -> None:
    """Giá/tồn/số lượng bán đời cũ dạng chữ/số thực lẻ về số nguyên
    an toàn khi mở DB (như tiền vòng 83): để nguyên thì bán/hủy/sửa
    vỡ ValueError thô, tồn thành số lẻ, chuông sắp hết hàng so chuỗi
    không bao giờ báo. deleted_at rỗng/khoảng trắng là chưa xóa —
    để nguyên sản phẩm thành ma không hiện ở đâu mà vẫn giữ tên."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def columns(table: str) -> set[str]:
        if table not in tables:
            return set()
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

    for table, numeric_cols in (
            ("products", ("price_vnd", "stock")),
            ("sales", ("quantity",))):
        present = columns(table)
        cols = [c for c in numeric_cols if c in present]
        if "id" not in present or not cols:
            continue
        for row in conn.execute(
                f"SELECT id, {', '.join(cols)} FROM {table}").fetchall():
            updates = {}
            for col in cols:
                value = _legacy_money_value(row[col])
                if col == "quantity":
                    # CHECK quantity > 0: số lượng rác về 1 (đơn bán
                    # thật ít nhất 1), về 0 là app không mở được.
                    value = max(value, 1)
                if value != row[col] or not isinstance(row[col], int):
                    updates[col] = value
            if updates:
                assignments = ", ".join(f"{c} = ?" for c in updates)
                conn.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ?",
                    (*updates.values(), row["id"]),
                )
    if "deleted_at" in columns("products"):
        conn.execute(
            "UPDATE products SET deleted_at = NULL"
            " WHERE deleted_at IS NOT NULL AND TRIM(CAST(deleted_at AS TEXT)) = ''")


def _normalize_legacy_money(conn: sqlite3.Connection) -> None:
    """Chuẩn hóa tiền/hóa đơn đời cũ khi mở DB.

    Hóa đơn: số tiền chữ/số thực/âm/vượt trần về số nguyên an toàn,
    discount kẹp theo tổng, credit/cancel_wipe kẹp theo phần discount
    còn lại (biên nhận không cộng thừa), paid_vnd suy lại từ phiếu
    thu trừ hoàn tiền (hai nguồn lệch nhau thì công nợ một nơi,
    doanh thu một nẻo), trạng thái suy lại theo số tiền trừ khi đã
    hủy (' Cancelled ' vẫn là đã hủy, không thu/xóa phiếu được).
    Phiếu thu/hoàn/bán hàng/chi phí: số tiền rác/âm/lẻ về 0, phương
    thức và giờ tiền về dạng chuẩn để doanh thu đối chiếu được."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def columns(table: str) -> set[str]:
        if table not in tables:
            return set()
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

    paid_by_invoice: dict[object, int] = {}
    refund_by_invoice: dict[object, int] = {}
    # Khoản thu/hoàn ghi giờ tương lai xa chưa phải tiền đã nhận/chi:
    # doanh thu vòng 90 đã cắt ở hiện tại + ân hạn lệch đồng hồ 10
    # phút, công nợ suy lại cũng phải cắt cùng mốc, nếu không nợ mất
    # trước ngày tiền về và hủy gói hoàn tiền mặt chưa từng thu.
    money_cutoff = (
        datetime.now(timezone.utc) + timedelta(minutes=10)
    ).strftime("%Y-%m-%d %H:%M:%S")
    # (bảng, cột số tiền, cột phương thức, cột giờ, sổ cộng theo hóa đơn)
    money_rows = (
        ("payments", "amount_vnd", "method", "paid_at", paid_by_invoice),
        ("refunds", "amount_vnd", None, "created_at", refund_by_invoice),
        ("sales", "total_vnd", "method", "created_at", None),
        ("expenses", "amount_vnd", None, None, None),
    )
    for table, amount_col, method_col, time_col, ledger in money_rows:
        present = columns(table)
        if "id" not in present or amount_col not in present:
            continue
        select_cols = ["id", amount_col]
        if ledger is not None and "invoice_id" in present:
            select_cols.append("invoice_id")
        if method_col and method_col in present:
            select_cols.append(method_col)
        if time_col and time_col in present:
            select_cols.append(time_col)
        for row in conn.execute(
                f"SELECT {', '.join(select_cols)} FROM {table}").fetchall():
            amount = _legacy_money_value(row[amount_col])
            moment = (_legacy_money_timestamp(row[time_col])
                      if time_col and time_col in present else None)
            updates: dict[str, object] = {}
            if ledger is not None and "invoice_id" in present:
                # invoice_id đời cũ dạng chữ '1' (bảng TEXT affinity):
                # sổ cộng theo khóa chữ còn hóa đơn tra theo id số nên
                # paid_vnd suy lại thành 0, mất khoản đã thu.
                raw_invoice_id = row["invoice_id"]
                invoice_id = raw_invoice_id
                if isinstance(raw_invoice_id, float) and raw_invoice_id.is_integer():
                    invoice_id = int(raw_invoice_id)
                elif isinstance(raw_invoice_id, (str, bytes, bytearray)):
                    id_text = raw_invoice_id
                    if isinstance(id_text, (bytes, bytearray)):
                        id_text = bytes(id_text).decode(
                            "utf-8", errors="ignore")
                    id_text = "".join(
                        ch for ch in unicodedata.normalize("NFKC", id_text)
                        if unicodedata.category(ch)
                        not in {"Cf", "Zl", "Zp"} and not ch.isspace())
                    if re.fullmatch(r"[+-]?[0-9]+", id_text):
                        invoice_id = int(id_text)
                    elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", id_text):
                        invoice_id = int(
                            re.split(r"[.,]", id_text, maxsplit=1)[0])
                if moment is None or moment <= money_cutoff:
                    ledger[invoice_id] = ledger.get(invoice_id, 0) + amount
                if invoice_id != raw_invoice_id or not isinstance(
                        raw_invoice_id, int):
                    if isinstance(invoice_id, int):
                        updates["invoice_id"] = invoice_id
            if amount != row[amount_col] or not isinstance(
                    row[amount_col], int):
                updates[amount_col] = amount
            if method_col and method_col in present:
                method = _legacy_method_value(row[method_col])
                # Phương thức lạ ('momo', 'card') _legacy_method_value
                # chỉ cắt khoảng trắng rồi trả nguyên văn: đưa vào
                # UPDATE thì vỡ CHECK method IN ('cash','transfer')
                # rồi nhánh except IntegrityError xóa luôn cả dòng dù
                # số tiền thật (đơn bán/phiếu thu ' momo ' mất hẳn
                # khi mở lại app, vòng 159). Chỉ chuẩn hóa khi về
                # được một trong hai giá trị schema cho phép; phương
                # thức lạ giữ nguyên văn như dòng 'card' vốn đã sống
                # sót, runtime vẫn hiện đúng nhãn đó.
                if method != row[method_col] and method in {
                        "cash", "transfer"}:
                    updates[method_col] = method
            if time_col and time_col in present:
                if moment is not None and moment != row[time_col]:
                    updates[time_col] = moment
            if updates:
                assignments = ", ".join(
                    f"{name} = ?" for name in updates)
                try:
                    conn.execute(
                        f"UPDATE {table} SET {assignments} WHERE id = ?",
                        (*updates.values(), row["id"]),
                    )
                except sqlite3.IntegrityError:
                    # Bảng hiện tại có CHECK amount > 0: số tiền chữ
                    # 'abc' lọt qua CHECK (chữ > số trong SQLite) nhưng
                    # chuẩn hóa về 0 thì UPDATE vỡ, app không mở được.
                    # Khoản tiền rác không giữ được dưới schema hiện tại
                    # nên xóa dòng rác, giữ phần dữ liệu còn lại.
                    conn.execute(
                        f"DELETE FROM {table} WHERE id = ?", (row["id"],))

    present = columns("invoices")
    needed = {"id", "total_vnd", "discount_vnd", "paid_vnd", "status"}
    if not needed <= present:
        return
    optional = [name for name in ("credit_vnd", "cancel_wipe_vnd",
                                  "issued_at") if name in present]
    select_cols = ", ".join(["id", "total_vnd", "discount_vnd", "paid_vnd",
                             "status", *optional])
    for row in conn.execute(f"SELECT {select_cols} FROM invoices").fetchall():
        total = _legacy_money_value(row["total_vnd"])
        discount = min(_legacy_money_value(row["discount_vnd"]), total)
        credit = 0
        cancel_wipe = 0
        if "credit_vnd" in present:
            credit = min(_legacy_money_value(row["credit_vnd"]), discount)
        if "cancel_wipe_vnd" in present:
            cancel_wipe = min(
                _legacy_money_value(row["cancel_wipe_vnd"]),
                discount - credit)
        paid = max(
            paid_by_invoice.get(row["id"], 0)
            - refund_by_invoice.get(row["id"], 0), 0)
        # Status toàn giác/vô hình/'canceled' là đã hủy như runtime:
        # so nguyên văn thì mở lại DB ghi đè thành unpaid, hóa đơn
        # đã hủy sống lại thu tiếp được.
        # Status tiếng Việt như nhãn giao diện ('đã hủy') và chèn dấu
        # tổ hợp ('cancel\u0301led') là đã hủy như runtime vòng 218:
        # NFKC gộp dấu vào chữ nên tách NFD rồi bỏ Mn/Me trước khi so,
        # không thì mở lại DB hóa đơn đã hủy sống lại thành unpaid.
        raw_status = "".join(
            ch for ch in unicodedata.normalize(
                "NFD", unicodedata.normalize(
                    "NFKC", str(row["status"] or "")))
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
        ).strip().lower()
        raw_status = " ".join(raw_status.split())
        if raw_status in {"cancelled", "canceled", "đa huy", "da huy",
                          "void", "voided", "đa huy hoa đon",
                          "da huy hoa don", "huy roi"}:
            status = "cancelled"
        elif paid >= total - discount:
            status = "paid"
        elif paid > 0:
            status = "partial"
        else:
            status = "unpaid"
        updates = {}
        for name, value in (
                ("total_vnd", total), ("discount_vnd", discount),
                ("paid_vnd", paid), ("status", status)):
            if value != row[name] or not isinstance(row[name], type(value)):
                updates[name] = value
        if "credit_vnd" in present and (
                credit != row["credit_vnd"]
                or not isinstance(row["credit_vnd"], int)):
            updates["credit_vnd"] = credit
        if "cancel_wipe_vnd" in present and (
                cancel_wipe != row["cancel_wipe_vnd"]
                or not isinstance(row["cancel_wipe_vnd"], int)):
            updates["cancel_wipe_vnd"] = cancel_wipe
        if "issued_at" in present:
            moment = _legacy_money_timestamp(row["issued_at"])
            if moment is not None and moment != row["issued_at"]:
                updates["issued_at"] = moment
        if updates:
            assignments = ", ".join(f"{name} = ?" for name in updates)
            conn.execute(
                f"UPDATE invoices SET {assignments} WHERE id = ?",
                (*updates.values(), row["id"]),
            )


def _normalize_legacy_subscription_refs(conn: sqlite3.Connection) -> None:
    """Mã liên kết gói/hóa đơn đời cũ dạng BLOB/chữ số (b'1'/'1'):
    JOIN không khớp nên hội viên mất gói hiện tại, JSON API vỡ vì
    bytes, xóa gói/hủy gói không thấy bản ghi. Mã rác ở cột cho phép
    NULL (promotion/renewed_from/subscription hóa đơn) về NULL thay
    vì vỡ ValueError thô khi hủy/chuyển/đổi."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    refs = {
        "subscriptions": {
            "member_id": False, "plan_id": False,
            "promotion_id": True, "renewed_from_id": True,
            "bonus_from_subscription_id": True,
        },
        "invoices": {
            "member_id": False, "subscription_id": True,
            "promotion_id": True,
        },
        "subscription_freezes": {
            "subscription_id": False, "member_id": False,
        },
        # Phiếu thu/hoàn cùng dạng BLOB/toàn giác: không chuẩn hóa thì
        # paid_vnd suy lại thành 0, JSON vỡ bytes, doanh thu theo gói
        # thành "Không rõ gói" (vòng 98).
        "payments": {
            "invoice_id": False, "received_by": True,
        },
        "refunds": {
            "invoice_id": False, "member_id": False,
            "created_by": True,
        },
        # Đơn bán cùng dạng BLOB/toàn giác: không chuẩn hóa thì JOIN
        # mất sản phẩm/hội viên, JSON vỡ bytes, hủy đơn không hoàn
        # kho được (vòng 99).
        "sales": {
            "product_id": False, "member_id": True,
            "created_by": True,
        },
        # Quét mặt/điểm danh cùng dạng BLOB/toàn giác: JOIN mất hội
        # viên/gói, lượt mở không nhận diện nên quét trừ buổi lần hai,
        # JSON vỡ bytes (vòng 100).
        "checkins": {
            "member_id": False, "subscription_id": True,
            "device_id": True,
        },
        "member_face_enrollments": {
            "member_id": False, "device_id": True,
        },
        "face_events": {
            "member_id": True, "device_id": True,
        },
        # Nhật ký/PT/lớp/đo cùng dạng BLOB/toàn giác: nhật ký mất
        # người làm (hiện "Hệ thống"), hồ sơ PT mất tài khoản liên
        # kết, JSON vỡ bytes (vòng 102).
        "audit_logs": {
            "user_id": True,
        },
        "trainers": {
            "user_id": True,
        },
        "pt_sessions": {
            "trainer_id": False, "member_id": False,
        },
        "class_sessions": {
            "trainer_id": True,
        },
        "class_bookings": {
            "session_id": False, "member_id": False,
        },
        "member_measurements": {
            "member_id": False,
        },
    }
    device_ids = set()
    if "face_devices" in tables:
        device_ids = {
            row[0] for row in conn.execute("SELECT id FROM face_devices")}
    for table, columns in refs.items():
        if table not in tables:
            continue
        present = {
            row[1] for row in conn.execute(f"PRAGMA table_info({table})")
        }
        if "id" not in present:
            continue
        present_refs = {
            column: nullable for column, nullable in columns.items()
            if column in present}
        if not present_refs:
            continue
        select_cols = ", ".join(["id", *present_refs])
        for row in conn.execute(
                f"SELECT {select_cols} FROM {table}").fetchall():
            updates: dict[str, object] = {}
            for column, nullable in present_refs.items():
                raw = row[column]
                if raw is None or isinstance(raw, int):
                    continue
                was_blob = isinstance(raw, (bytes, bytearray))
                if was_blob:
                    raw = bytes(raw).decode("utf-8", errors="ignore")
                parsed = None
                if isinstance(raw, float) and raw.is_integer():
                    parsed = int(raw)
                elif isinstance(raw, str):
                    # Mã liên kết chèn dấu tổ hợp/chữ số Ả Rập là cùng
                    # mã như runtime _safe_id_or_none: giữ nguyên thì
                    # mở DB mã nullable về NULL, gói mất liên kết
                    # (vòng 216).
                    id_text = "".join(
                        str(unicodedata.digit(ch))
                        if unicodedata.category(ch) == "Nd" else ch
                        for ch in unicodedata.normalize("NFKC", raw)
                        if unicodedata.category(ch)
                        not in {"Cf", "Zl", "Zp", "Mn", "Me"}
                        and not ch.isspace())
                    if re.fullmatch(r"[+-]?[0-9]+", id_text):
                        parsed = int(id_text)
                    elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", id_text):
                        parsed = int(re.split(
                            r"[.,]", id_text, maxsplit=1)[0])
                if parsed is not None and abs(parsed) <= 10**15:
                    # device_id máy lạ không có trong face_devices:
                    # giữ số mồ côi vỡ FK lúc migration (enrollments/
                    # face_events) hoặc hiện thiết bị không tồn tại.
                    if column == "device_id" and parsed not in device_ids:
                        updates[column] = None
                    else:
                        updates[column] = parsed
                elif nullable:
                    updates[column] = None
                elif was_blob:
                    # Mã rác cột NOT NULL giữ dạng chữ đã giải mã:
                    # bytes còn lại làm JSON API vỡ dù bản ghi mồ côi.
                    updates[column] = str(raw)
            if updates:
                # Một UPDATE cho cả dòng: sửa từng cột thì FK của cột
                # blob còn lại vẫn chặn ngay cột đầu tiên.
                assignments = ", ".join(f"{name} = ?" for name in updates)
                conn.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ?",
                    (*updates.values(), row["id"]))
    _normalize_legacy_face_values(conn, tables)


def _normalize_legacy_face_values(conn, tables) -> None:
    """match_score/mã sự kiện/ghi chú quét mặt đời cũ dạng BLOB, toàn
    giác, dấu phẩy thập phân, ký tự vô hình/bidi: JSON vỡ bytes,
    retry ASCII không chống trùng mã sự kiện toàn giác, lý do đảo
    chữ/chèn dòng giả (vòng 100)."""
    import math as _math
    invisible = {chr(c) for c in (
        list(range(0x200b, 0x2010)) + list(range(0x202a, 0x202f))
        + [0x2060, 0xfeff])}

    def clean_text(value, *, single_line=False):
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", errors="ignore")
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = "".join(
            ch for ch in text
            if ch not in invisible and (ord(ch) >= 32 or ch == "\n")
            and ord(ch) != 127)
        if single_line:
            text = " ".join(text.split())
        return text.strip() if single_line else text

    for table in ("checkins", "face_events"):
        if table not in tables:
            continue
        present = {row[1] for row in conn.execute(
            f"PRAGMA table_info({table})")}
        if "id" not in present:
            continue
        text_cols = [c for c in ("note", "reason", "external_event_id")
                     if c in present]
        cols = ["id"] + (["match_score"] if "match_score" in present else []) + text_cols
        for row in conn.execute(
                f"SELECT {', '.join(cols)} FROM {table}").fetchall():
            updates = {}
            if "match_score" in present:
                raw = row["match_score"]
                if raw is not None and not isinstance(raw, (int, float)):
                    text = clean_text(raw, single_line=True).replace(",", ".")
                    try:
                        score = float(text)
                    except ValueError:
                        score = None
                    updates["match_score"] = (
                        score if score is not None and _math.isfinite(score)
                        else None)
                elif isinstance(raw, float) and not _math.isfinite(raw):
                    updates["match_score"] = None
            for col in text_cols:
                raw = row[col]
                if raw is None:
                    continue
                cleaned = clean_text(raw, single_line=True)
                if cleaned != raw:
                    updates[col] = cleaned
            if updates:
                assignments = ", ".join(f"{n} = ?" for n in updates)
                conn.execute(
                    f"UPDATE {table} SET {assignments} WHERE id = ?",
                    (*updates.values(), row["id"]))


def _normalize_legacy_blob_text(conn: sqlite3.Connection) -> None:
    """Cột chữ đời cũ lưu BLOB (nhập từ nguồn khác): avatar_path bytes
    làm JSON API vỡ, app_settings value b'MB' thành chuỗi "b'MB'".
    Giải mã UTF-8; avatar là bytes ảnh thật thì đổi sang data URI để
    migration ảnh tách ra file như thường."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    for table, columns in _TABLE_COLUMNS.items():
        if table not in tables:
            continue
        xinfo = conn.execute(f"PRAGMA table_xinfo({table})").fetchall()
        present = {row[1] for row in xinfo if row[6] == 0}
        for column, (definition, _backfill) in columns.items():
            if column not in present or not definition.startswith("TEXT"):
                continue
            for row in conn.execute(
                    f"SELECT rowid AS _rowid, {column} AS value FROM {table}"
                    f" WHERE typeof({column}) = 'blob'").fetchall():
                raw = row["value"]
                if not isinstance(raw, (bytes, bytearray)):
                    continue
                raw = bytes(raw)
                if column == "avatar_path" and (
                        raw.startswith(
                            (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"BM"))
                        or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")):
                    text = ("data:image/jpeg;base64,"
                            + base64.b64encode(raw).decode())
                else:
                    text = raw.decode("utf-8", errors="ignore")
                conn.execute("SAVEPOINT blob_text")
                try:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                        (text, row["_rowid"]),
                    )
                    conn.execute("RELEASE blob_text")
                except sqlite3.IntegrityError:
                    conn.execute("ROLLBACK TO blob_text")
                    conn.execute("RELEASE blob_text")
                    # BLOB giải mã trùng khóa/mã text có sẵn không được
                    # chặn mở app: cài đặt giữ dòng mới hơn (rowid lớn
                    # thắng), mã hội viên/tên đăng nhập thêm hậu tố.
                    if table == "app_settings" and column == "key":
                        others = conn.execute(
                            "SELECT rowid FROM app_settings"
                            " WHERE key = ? AND rowid != ?",
                            (text, row["_rowid"])).fetchall()
                        if all(other[0] < row["_rowid"] for other in others):
                            conn.execute(
                                "DELETE FROM app_settings WHERE key = ?"
                                " AND rowid != ?", (text, row["_rowid"]))
                            conn.execute(
                                "UPDATE app_settings SET key = ?"
                                " WHERE rowid = ?", (text, row["_rowid"]))
                        else:
                            conn.execute(
                                "DELETE FROM app_settings WHERE rowid = ?",
                                (row["_rowid"],))
                    elif column in ("code", "username"):
                        suffix = 2
                        while True:
                            candidate = f"{text}-{suffix}"
                            conn.execute("SAVEPOINT blob_text_suffix")
                            try:
                                conn.execute(
                                    f"UPDATE {table} SET {column} = ?"
                                    " WHERE rowid = ?",
                                    (candidate, row["_rowid"]))
                                conn.execute("RELEASE blob_text_suffix")
                                break
                            except sqlite3.IntegrityError:
                                conn.execute(
                                    "ROLLBACK TO blob_text_suffix")
                                conn.execute("RELEASE blob_text_suffix")
                                suffix += 1
                    # Cột duy nhất khác: giữ BLOB gốc, app vẫn mở được.


def _normalize_legacy_soft_delete_status_plan(
        conn: sqlite3.Connection) -> None:
    """deleted_at rỗng, status viết hoa/thừa khoảng trắng, số gói dạng
    chữ đời cũ: bản ghi biến mất khỏi danh sách (deleted_at '' không
    phải NULL), gói ' Active ' bị coi hết hạn, giá gói '300.000'
    đăng ký không được."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def columns(table: str) -> set[str]:
        if table not in tables:
            return set()
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}

    for table in ("members", "plans", "promotions", "trainers", "products"):
        if "deleted_at" in columns(table) and "id" in columns(table):
            # deleted_at vô hình/'false'/0 đời cũ không phải đã xóa:
            # chỉ xét TRIM='' là hội viên/gói biến mất khỏi danh sách
            # và SĐT/mã được dùng lại cho người khác.
            for row_id, deleted_at in conn.execute(
                    f"SELECT id, deleted_at FROM {table}"
                    " WHERE deleted_at IS NOT NULL").fetchall():
                raw = deleted_at
                if isinstance(raw, (bytes, bytearray)):
                    raw = bytes(raw).decode("utf-8", errors="ignore")
                if isinstance(raw, bool):
                    is_deleted = raw
                elif isinstance(raw, (int, float)):
                    is_deleted = raw != 0
                else:
                    cleaned = "".join(
                        ch for ch in unicodedata.normalize(
                            "NFKC", str(raw))
                        if unicodedata.category(ch) not in {"Cf", "Cc", "Cs"}
                    ).strip().casefold()
                    is_deleted = cleaned not in {
                        "", "false", "0", "no", "off", "null", "none"}
                if not is_deleted:
                    conn.execute(
                        f"UPDATE {table} SET deleted_at = NULL"
                        " WHERE id = ?", (row_id,))
    status_columns = {
        # 'canceled' một chữ l của đăng ký là đã hủy như runtime
        # vòng 201/hóa đơn vòng 143: giữ nguyên thì mở lại DB gói đã
        # hủy gia hạn/đổi tiếp được.
        "subscriptions": ("status", {"active", "expired", "changed",
                                     "cancelled"},
                          {"canceled": "cancelled",
                           "đang tap": "active", "dang tap": "active",
                           "đang hoat đong": "active",
                           "dang hoat dong": "active",
                           "đa huy": "cancelled", "da huy": "cancelled",
                           "đa đoi": "changed", "da doi": "changed",
                           "đa đoi goi": "changed",
                           "da doi goi": "changed",
                           "het han": "expired",
                           # Nhãn mới như runtime vòng 231.
                           "con han": "active",
                           "chua het han": "active",
                           "đang con han": "active",
                           "dang con han": "active",
                           "con hieu luc": "active",
                           "đang hieu luc": "active",
                           "dang hieu luc": "active",
                           "đa het han": "expired",
                           "da het han": "expired",
                           "qua han": "expired",
                           "đa qua han": "expired",
                           "da qua han": "expired",
                           "đa huy goi": "cancelled",
                           "da huy goi": "cancelled",
                           "huy roi": "cancelled",
                           "đa huy roi": "cancelled",
                           "da huy roi": "cancelled",
                           "đa đoi roi": "changed",
                           "da doi roi": "changed"}),
        "checkins": ("result", {"accepted", "rejected"}, {}),
        "member_face_enrollments": ("status", {"pending", "enrolled",
                                               "disabled"}, {}),
        "pt_sessions": ("status", {"scheduled", "completed", "cancelled",
                                   "no_show"}, {}),
        "class_bookings": ("status", {"booked", "waitlist", "cancelled",
                                      "attended", "no_show"}, {}),
        "face_events": ("result", {"accepted", "rejected", "duplicate",
                                   "enrolled", "checkin", "checkout"}, {}),
    }
    for table, (column, allowed, aliases) in status_columns.items():
        if column not in columns(table) or "id" not in columns(table):
            continue
        for row in conn.execute(
                f"SELECT id, {column} AS value FROM {table}").fetchall():
            canonical = "".join(
                ch for ch in unicodedata.normalize(
                    "NFD", unicodedata.normalize(
                        "NFKC", str(row["value"] or "")))
                if unicodedata.category(ch)
                not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            ).strip().lower()
            canonical = aliases.get(canonical, canonical)
            if canonical in allowed and canonical != row["value"]:
                conn.execute(
                    f"UPDATE {table} SET {column} = ? WHERE id = ?",
                    (canonical, row["id"]))
    if "source" in columns("checkins") and "id" in columns("checkins"):
        for row in conn.execute(
                "SELECT id, source FROM checkins").fetchall():
            raw_source = row["source"]
            if isinstance(raw_source, (bytes, bytearray)):
                raw_source = bytes(raw_source).decode(
                    "utf-8", errors="ignore")
            canonical = "".join(
                ch for ch in unicodedata.normalize(
                    "NFKC", str(raw_source or ""))
                if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            ).strip().lower()
            # Nguồn dấu phân cách face-scan/manual_entry là cùng
            # nguồn face/manual như runtime vòng 145.
            compact = re.sub(r"[\s_\-./]+", "", canonical)
            if compact in {"face", "facescan", "scanface"}:
                canonical = "face"
            elif compact in {"manual", "manualentry"}:
                canonical = "manual"
            if canonical in {"manual", "face"} and canonical != row["source"]:
                conn.execute(
                    "UPDATE checkins SET source = ? WHERE id = ?",
                    (canonical, row["id"]))
    present = columns("plans")
    if {"id", "price_vnd", "duration_months"} <= present:
        select_cols = ["id", "price_vnd", "duration_months"]
        if "session_limit" in present:
            select_cols.append("session_limit")
        for row in conn.execute(
                f"SELECT {', '.join(select_cols)} FROM plans").fetchall():
            price = _legacy_money_value(row["price_vnd"])
            duration = _legacy_money_value(row["duration_months"]) or 1
            updates: dict[str, object] = {}
            if price != row["price_vnd"] or not isinstance(
                    row["price_vnd"], int):
                updates["price_vnd"] = price
            if duration != row["duration_months"] or not isinstance(
                    row["duration_months"], int):
                updates["duration_months"] = duration
            if "session_limit" in present:
                raw_limit = row["session_limit"]
                limit = _legacy_money_value(raw_limit) or None
                if limit != raw_limit or (
                        limit is not None and not isinstance(raw_limit, int)):
                    updates["session_limit"] = limit
            if updates:
                assignments = ", ".join(f"{name} = ?" for name in updates)
                conn.execute(
                    f"UPDATE plans SET {assignments} WHERE id = ?",
                    (*updates.values(), row["id"]))


def _normalize_legacy_promotions(conn: sqlite3.Connection) -> None:
    """Khuyến mại đời cũ còn cứu được: số BLOB/chữ nhóm nghìn/toàn giác,
    benefit_type/applies_to viết hoa thừa khoảng trắng, plan_id BLOB
    từng bị coi rác inactive vĩnh viễn dù giá trị rõ ràng; tên chỉ ký
    tự vô hình hiện dòng trống khắp bảng/hồ sơ. Chỉ đổi dạng lưu giữ
    nguyên giá trị số (giảm 150%/tặng 99999 ngày vẫn inactive như vòng
    82), số rác thật giữ nguyên để chương trình không tự bật lại."""
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")
    }

    def columns(table: str) -> set[str]:
        if table not in tables:
            return set()
        return {row[1] for row in conn.execute(
            f"PRAGMA table_xinfo({table})") if row[6] not in (2, 3)}

    def clean_label(value: object) -> str:
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = "".join(
            ch if ord(ch) >= 32 and ord(ch) != 127
            and unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            else " " for ch in text)
        text = " ".join(text.split())
        # Tên/snapshot chỉ ký hiệu (⭐) là nhãn thật như runtime
        # vòng 217: đòi chữ/số thì mở lại DB tên thành
        # "Khuyến mại không tên", snapshot về rỗng.
        return text if any(
            ch.isalnum() or unicodedata.category(ch).startswith("S")
            for ch in text) else ""

    def recoverable_int(
            raw: object,
            units: tuple[tuple[str, int], ...] = ()) -> int | None:
        if isinstance(raw, bool) or raw is None:
            return None
        if isinstance(raw, int):
            return raw
        if isinstance(raw, float):
            return int(raw) if raw.is_integer() else None
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8", errors="ignore")
        if not isinstance(raw, str):
            return None
        # Dạng bảng tính còn cứu được như runtime vòng 157: nhóm nghìn
        # kèm thập phân toàn 0, thập phân toàn 0, nhóm số bằng khoảng
        # trắng, chữ số thập phân Unicode — cùng một số nguyên, không
        # phải rác; số lẻ thật vẫn không cứu được.
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", raw)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        # Số đời cũ lưu kèm đơn vị đúng cột (giảm 100k/10%, tặng
        # 2 tuần, 50 suất) là cùng giá trị như runtime vòng 232:
        # giữ nguyên thì mở DB chương trình vẫn inactive.
        factor = 1
        lowered = text.lower()
        for suffix, unit_factor in units:
            if lowered.endswith(suffix) and len(text) > len(suffix):
                factor = unit_factor
                text = text[: -len(suffix)]
                break
        if re.fullmatch(r"[+-]?[0-9]+", text):
            value = int(text) * factor
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text)) * factor
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            head = re.split(r"[.,]0+$", text)[0]
            value = int(re.sub(r"[.,]", "", head)) * factor
        elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", text):
            value = int(re.split(r"[.,]", text, maxsplit=1)[0]) * factor
        elif re.fullmatch(r"[+-]?[0-9]+[.,][0-9]+", text):
            scaled = float(text.replace(",", ".")) * factor
            if not scaled.is_integer():
                return None
            value = int(scaled)
        else:
            return None
        return value if abs(value) <= 10**15 else None

    present = columns("promotions")
    if "id" in present:
        wanted = [name for name in (
            "name", "plan_id", "benefit_type", "discount_value",
            "bonus_days", "applies_to", "usage_limit", "is_active")
            if name in present]
        if wanted:
            rows = conn.execute(
                f"SELECT id, {', '.join(wanted)} FROM promotions"
            ).fetchall()
            for row in rows:
                updates: dict[str, object] = {}
                if "name" in wanted:
                    name = clean_label(row["name"]) or "Khuyến mại không tên"
                    if name != row["name"]:
                        updates["name"] = name
                for column, allowed in (
                        ("benefit_type", {"discount_percent",
                                          "discount_fixed", "bonus_days"}),
                        ("applies_to", {"all", "new_member", "renewal"})):
                    if column not in wanted:
                        continue
                    raw = row[column]
                    if isinstance(raw, (bytes, bytearray)):
                        raw = bytes(raw).decode("utf-8", errors="ignore")
                    canonical = unicodedata.normalize(
                        "NFKC", str(raw or ""))
                    canonical = "".join(
                        ch for ch in canonical
                        if unicodedata.category(ch)
                        not in {"Cf", "Zl", "Zp"})
                    canonical = canonical.strip()
                    # Dấu phân cách/camelCase (discount-fixed,
                    # newMember) là cùng enum với snake_case chuẩn
                    # như runtime vòng 142. Dấu tổ hợp/nhãn tiếng
                    # Việt ('giảm phần trăm', 'gia hạn') cũng vậy
                    # như runtime vòng 217: bỏ dấu thanh rồi tra
                    # bảng nhãn, không thì mở lại DB vẫn inactive.
                    canonical = re.sub(
                        r"(?<=[a-z0-9])(?=[A-Z])", "_", canonical)
                    canonical = "".join(
                        ch for ch in unicodedata.normalize(
                            "NFD", canonical)
                        if unicodedata.category(ch)
                        not in {"Mn", "Me"})
                    canonical = canonical.replace(
                        "đ", "d").replace("Đ", "D")
                    canonical = re.sub(
                        r"[^A-Za-z0-9]+", "_", canonical)
                    canonical = canonical.strip("_").lower()
                    canonical = {
                        "giam_phan_tram": "discount_percent",
                        "giam_theo_phan_tram": "discount_percent",
                        "giam_theo": "discount_percent",
                        "phan_tram": "discount_percent",
                        "giam_tien_co_dinh": "discount_fixed",
                        "giam_tien": "discount_fixed",
                        "giam_co_dinh": "discount_fixed",
                        "tang_ngay": "bonus_days",
                        "tang_them_ngay": "bonus_days",
                        "tang_ngay_tap": "bonus_days",
                        "tang_them_ngay_tap": "bonus_days",
                        "cong_ngay": "bonus_days",
                        "tat_ca": "all", "moi_dang_ky": "all",
                        "tat_ca_dang_ky": "all",
                        "moi_thanh_vien": "all",
                        "tat_ca_thanh_vien": "all",
                        "hoi_vien_moi": "new_member",
                        "thanh_vien_moi": "new_member",
                        "nguoi_moi": "new_member",
                        "khach_moi": "new_member",
                        "chi_thanh_vien_moi": "new_member",
                        "thanh_vien_moi_dang_ky_lan_dau": "new_member",
                        "chi_thanh_vien_moi_dang_ky_lan_dau":
                            "new_member",
                        "dang_ky_lan_dau": "new_member",
                        "gia_han": "renewal", "chi_gia_han": "renewal",
                        "thanh_vien_gia_han": "renewal",
                        "chi_thanh_vien_gia_han": "renewal",
                        "hoi_vien_gia_han": "renewal",
                        "dang_ky_gia_han": "renewal",
                        # Nhãn mới vòng 232 như runtime.
                        "giam_gia_phan_tram": "discount_percent",
                        "phan_tram_giam": "discount_percent",
                        "giam_truc_tiep": "discount_fixed",
                        "giam_tien_truc_tiep": "discount_fixed",
                        "so_tien_giam": "discount_fixed",
                        "cong_them_ngay": "bonus_days",
                        "them_ngay_tap": "bonus_days",
                        "khach_hang_moi": "new_member",
                        "chi_khach_moi": "new_member",
                        "khach_dang_ky_moi": "new_member",
                        "hoi_vien_cu": "renewal",
                        "thanh_vien_cu": "renewal",
                        "khach_cu": "renewal",
                        "gia_han_goi": "renewal",
                        "chi_gia_han_goi": "renewal",
                        "moi_nguoi": "all",
                        "tat_ca_khach_hang": "all",
                        "tat_ca_khach": "all",
                    }.get(canonical, canonical)
                    if canonical in allowed and canonical != row[column]:
                        updates[column] = canonical
                column_units = {
                    "discount_value": (
                        ("phantram", 1), ("trieu", 1000000),
                        ("nghin", 1000), ("dong", 1), ("vnd", 1),
                        ("tr", 1000000), ("k", 1000), ("%", 1),
                        ("đ", 1), ("d", 1)),
                    "bonus_days": (
                        ("ngay", 1), ("tuan", 7), ("days", 1),
                        ("day", 1), ("weeks", 7), ("week", 7)),
                    "usage_limit": (("suat", 1), ("luot", 1)),
                }
                for column in ("discount_value", "bonus_days",
                               "usage_limit"):
                    if column not in wanted:
                        continue
                    raw = row[column]
                    if raw is None or isinstance(raw, int) \
                            and not isinstance(raw, bool):
                        continue
                    if column == "usage_limit" and isinstance(
                            raw, (str, bytes, bytearray)):
                        folded = "".join(
                            ch for ch in unicodedata.normalize(
                                "NFD", unicodedata.normalize(
                                    "NFKC", raw.decode(
                                        "utf-8", errors="ignore")
                                    if isinstance(
                                        raw, (bytes, bytearray))
                                    else raw))
                            if unicodedata.category(ch)
                            not in {"Mn", "Me"})
                        folded = " ".join(folded.replace(
                            "đ", "d").replace("Đ", "D").lower().split())
                        if folded in {"khong gioi han",
                                      "khong han che", "vo han",
                                      "unlimited", "∞"}:
                            updates[column] = None
                            continue
                    parsed = recoverable_int(
                        raw, column_units[column])
                    if parsed is not None:
                        updates[column] = parsed
                if "plan_id" in wanted:
                    raw = row["plan_id"]
                    if raw == "":
                        # plan_id rỗng là "mọi gói" như runtime, nhưng
                        # để nguyên chuỗi rỗng thì vỡ khóa ngoại tới
                        # plans(id): bản sao lưu chứa nó không được
                        # _backup_file_ok tin, health báo 0 bản khôi
                        # phục (vòng 208). Hạ về NULL, giữ is_active.
                        updates["plan_id"] = None
                    elif raw is not None:
                        parsed = recoverable_int(raw)
                        if parsed is not None and parsed > 0:
                            if not isinstance(raw, int):
                                updates["plan_id"] = parsed
                        elif parsed == 0:
                            # plan_id = 0 đời cũ là "mọi gói" như
                            # payload vòng 172 và luật vòng 187: hạ về
                            # NULL như guard sửa từng phần, KHÔNG tắt
                            # chương trình (chỉ rác/âm mới tắt).
                            if not (isinstance(raw, int) and raw == 0):
                                updates["plan_id"] = None
                        else:
                            # Gói áp dụng rác ghi lại nguyên văn vỡ FK,
                            # hạ NULL kèm tắt như sửa từng phần vòng 82
                            # thay vì lặng lẽ thành mọi gói đang chạy.
                            updates["plan_id"] = None
                            if "is_active" in wanted:
                                updates["is_active"] = 0
                if updates:
                    assignments = ", ".join(
                        f"{name} = ?" for name in updates)
                    conn.execute(
                        f"UPDATE promotions SET {assignments} WHERE id = ?",
                        (*updates.values(), row["id"]))
    # Snapshot tên chỉ vô hình: về rỗng để hồ sơ/hóa đơn hiện tên hiện
    # tại của chương trình thay vì dòng trống.
    for table in ("subscriptions", "invoices"):
        if "promotion_name_snapshot" not in columns(table) \
                or "id" not in columns(table):
            continue
        rows = conn.execute(
            f"SELECT id, promotion_name_snapshot AS value FROM {table}"
            " WHERE promotion_name_snapshot IS NOT NULL"
            " AND promotion_name_snapshot != ''").fetchall()
        for row in rows:
            cleaned = clean_label(row["value"])
            if cleaned != row["value"]:
                conn.execute(
                    f"UPDATE {table} SET promotion_name_snapshot = ?"
                    " WHERE id = ?", (cleaned, row["id"]))


def _rename_schema_collisions(conn: sqlite3.Connection) -> None:
    """View trùng tên bảng nghiệp vụ / bảng trùng tên chỉ mục đời cũ
    chặn mở app (foreign key mismatch, already a table named idx_...).
    Đổi tên đối tượng lạ sang hậu tố __legacy để giữ nguyên dữ liệu/
    định nghĩa, app tạo bảng/chỉ mục đúng của mình."""
    objects = conn.execute(
        "SELECT type, name, sql FROM sqlite_master"
        " WHERE name NOT LIKE 'sqlite_%'").fetchall()
    taken = {row[1].lower() for row in objects}
    index_names = set()
    for statement in _INDEX_STATEMENTS:
        match = re.search(
            r"CREATE (?:UNIQUE )?INDEX IF NOT EXISTS (\w+)",
            statement, re.IGNORECASE)
        if match:
            index_names.add(match.group(1).lower())
    reserved_tmp = {"promotions_new", "app_settings_new"} | {
        f"{table}__qlgym_new" for table in _TABLE_COLUMNS}
    for kind, name, sql in objects:
        # Tên đối tượng khác hoa thường (view Members) vẫn va chạm với
        # bảng nghiệp vụ members của SQLite.
        if kind == "view" and name.lower() in _TABLE_COLUMNS:
            suffix = "__legacy_view"
        elif kind in ("table", "view") and name.lower() in index_names:
            suffix = "__legacy_table" if kind == "table" else "__legacy_view"
        elif kind == "index" and name.lower() in _TABLE_COLUMNS:
            # Chỉ mục trùng tên bảng nghiệp vụ (index 'members' trên
            # bảng khác) làm CREATE TABLE vỡ "there is already an
            # index named ..." và app không mở được (vòng 178): đổi
            # tên chỉ mục lạ, bảng thật được tạo sau đó. Trigger cùng
            # tên thì CREATE TABLE vẫn mở được nên không đụng tới.
            suffix = "__legacy_index"
        elif kind in ("view", "index", "trigger") \
                and name.lower() in reserved_tmp:
            # View/index/trigger trùng tên bảng tạm rebuild:
            # DROP TABLE IF EXISTS <tên tạm> vỡ "use DROP VIEW/INDEX"
            # chặn mở app. Bảng thật trùng tên tạm giữ nguyên (đường
            # khôi phục promotions_new/app_settings_new dùng nó).
            suffix = f"__legacy_{kind}"
        else:
            continue
        candidate = f"{name}{suffix}"
        counter = 2
        while candidate.lower() in taken:
            candidate = f"{name}{suffix}{counter}"
            counter += 1
        if kind in ("view", "index", "trigger"):
            # SQLite không ALTER VIEW/INDEX/TRIGGER được: tạo lại dưới
            # tên mới từ định nghĩa gốc rồi xóa đối tượng cũ.
            definition = re.sub(
                r"(?is)^(\s*CREATE\s+(?:UNIQUE\s+)?(?:VIEW|INDEX|TRIGGER)"
                r"\s+(?:IF\s+NOT\s+EXISTS\s+)?)"
                r"(?:\"[^\"]+\"|`[^`]+`|\[[^\]]+\]|\S+)",
                lambda m: m.group(1) + _quote_ident(candidate),
                sql or "", count=1)
            if definition and definition != sql:
                conn.execute(definition)
                conn.execute(
                    f"DROP {kind.upper()} {_quote_ident(name)}")
        else:
            conn.execute(
                f"ALTER TABLE {_quote_ident(name)}"
                f" RENAME TO {_quote_ident(candidate)}")
        taken.add(candidate.lower())


def migrate(conn: sqlite3.Connection, added_columns: set[tuple[str, str]] | None = None) -> None:
    _rename_schema_collisions(conn)
    _rebuild_broken_shape_tables(conn)
    _recovered_needs_rebuild = False
    # Rebuild promotions tắt giữa chừng sau khi DROP bảng cũ: dữ liệu
    # nằm ở promotions_new còn promotions vừa được SCHEMA tạo trống.
    # Khôi phục bảng tạm thay vì để dữ liệu khuyến mại mồ côi.
    _promo_tmp = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND lower(name) = 'promotions_new'"
    ).fetchone()
    if _promo_tmp:
        _promo_tmp_name = _promo_tmp[0]
        new_columns = {
            row[1].lower() for row in conn.execute(
                f"PRAGMA table_info({_quote_ident(_promo_tmp_name)})")
        }
        _promo_main = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND lower(name) = 'promotions'"
        ).fetchone()
        main_exists = _promo_main is not None
        main_empty = (
            not main_exists
            or conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(_promo_main[0])}"
            ).fetchone()[0] == 0
        )
        if (
            main_empty
            and {"name", "benefit_type"} <= new_columns
            and conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(_promo_tmp_name)}"
            ).fetchone()[0] > 0
        ):
            conn.commit()
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                if main_exists:
                    conn.execute(f"DROP TABLE {_quote_ident(_promo_main[0])}")
                conn.execute(
                    f"ALTER TABLE {_quote_ident(_promo_tmp_name)}"
                    " RENAME TO promotions")
                conn.commit()
                # Bảng tạm đời cũ thiếu cột id: rowid là danh tính cũ,
                # rebuild sau vòng khôi phục đánh id theo rowid thay
                # vì để bảng chính thiếu id làm mọi truy vấn vỡ.
                if "id" not in new_columns:
                    _recovered_needs_rebuild = True
            finally:
                conn.commit()
                conn.execute("PRAGMA foreign_keys = ON")
    # Bảng tạm rebuild sót của mọi bảng còn lại: rebuild tắt giữa chừng
    # sau khi DROP bảng cũ mà chưa kịp RENAME thì dữ liệu nằm ở
    # <bảng>__qlgym_new còn bảng chính vừa được SCHEMA tạo trống.
    # Chỉ promotions_new/app_settings_new từng có đường khôi phục
    # riêng; các bảng khác thì dữ liệu mồ côi trong bảng tạm, mở lại
    # app là mất hẳn (vòng 178). Chỉ khôi phục khi bảng chính trống
    # (tắt sau DROP) và bảng tạm có dòng: tắt trước DROP thì bảng
    # chính vẫn giữ dữ liệu thật, bảng tạm chỉ là bản sao.
    # app_settings cũng rebuild qua app_settings__qlgym_new như mọi
    # bảng (app_settings_new là bảng tạm của _ensure_app_settings,
    # không phải của rebuild): bỏ qua nó là cài đặt VietQR/DAHAHI
    # mồ côi trong bảng tạm (vòng 208). Bảng tạm thiếu cột id nhưng
    # còn cột nghiệp vụ vẫn khôi phục rồi rebuild theo rowid.
    for _table in _TABLE_COLUMNS:
      for _tmp_name in [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")
            if re.fullmatch(
                rf"{re.escape(_table)}__qlgym_(?:new|rebuild[0-9]*)",
                row[0], re.IGNORECASE)
      ]:
        _tmp_columns = {
            row[1].lower() for row in conn.execute(
                f"PRAGMA table_info({_quote_ident(_tmp_name)})")
        }
        _main_row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND lower(name) = ?", (_table,)
        ).fetchone()
        _main_exists = _main_row is not None
        _main_empty = (
            not _main_exists
            or conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(_main_row[0])}"
            ).fetchone()[0] == 0
        )
        if not _main_empty and _table == "users" and _main_exists:
            # Bản app cũ mở trước đã seed admin mặc định vào bảng
            # chính trống sau crash: bảng chính chỉ còn đúng tài
            # khoản seed đó thì dữ liệu thật vẫn nằm ở bảng tạm,
            # không khôi phục là mất mọi tài khoản thật (vòng 208).
            _main_columns = {
                row[1].lower()
                for row in conn.execute("PRAGMA table_info(users)")}
            if {"username", "password_hash", "role",
                    "is_active"} <= _main_columns:
                _seed_rows = conn.execute(
                    "SELECT username, password_hash, role, is_active"
                    " FROM users").fetchall()
                if len(_seed_rows) == 1:
                    _seed = _seed_rows[0]
                    _main_empty = (
                        _seed[0] == "admin" and _seed[2] == "admin"
                        and _seed[3] == 1
                        and verify_password("admin123", _seed[1]))
        _identity = "key" if _table == "app_settings" else "id"
        _tmp_usable = _identity in _tmp_columns or (
            _table != "app_settings"
            and bool(_tmp_columns & set(_TABLE_COLUMNS[_table])))
        if (
            _main_empty
            and _tmp_usable
            and conn.execute(
                f"SELECT COUNT(*) FROM {_quote_ident(_tmp_name)}"
            ).fetchone()[0] > 0
        ):
            conn.commit()
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                if _main_exists:
                    conn.execute(f"DROP TABLE {_quote_ident(_main_row[0])}")
                conn.execute(
                    f"ALTER TABLE {_quote_ident(_tmp_name)}"
                    f" RENAME TO {_quote_ident(_table)}")
                conn.commit()
                if _identity not in _tmp_columns:
                    _recovered_needs_rebuild = True
            finally:
                conn.commit()
                conn.execute("PRAGMA foreign_keys = ON")
    if _recovered_needs_rebuild:
        _rebuild_broken_shape_tables(conn)
    # Thêm mọi cột còn thiếu trước, backfill sau: câu UPDATE backfill dùng
    # cả promotions.bonus_days lẫn subscriptions.promotion_id, DB cũ thiếu
    # cột nào cũng sập ngay lúc nâng cấp nếu chạy backfill trước.
    added = _ensure_table_columns(conn) | (added_columns or set())
    # Lịch sử cửa sổ bảo lưu: subscriptions chỉ giữ cửa sổ mới nhất nên
    # bảo lưu lần hai ghi đè lần một, streak/at-risk mất ngày nghỉ có
    # phép cũ. Bảng riêng giữ mọi cửa sổ; dữ liệu cũ backfill từ cột
    # frozen_from/frozen_until hiện có (chỉ còn cửa sổ mới nhất).
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subscription_freezes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subscription_id INTEGER NOT NULL REFERENCES subscriptions(id),
            member_id INTEGER NOT NULL REFERENCES members(id),
            frozen_from TEXT NOT NULL,
            frozen_until TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    added |= _ensure_table_columns(conn)
    # Chuẩn hóa đọc-rồi-ghi phải nằm trong khóa ghi SQLite: thường giao
    # dịch ngầm của backfill _ensure_table_columns đã giữ khóa, nhưng
    # DB hình dạng lạ không có backfill nào chạy thì chuẩn hóa đọc bản
    # cũ rồi ghi đè thay đổi bản app kia vừa commit (vòng 108).
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    _normalize_legacy_blob_text(conn)
    _normalize_legacy_subscription_refs(conn)
    _normalize_legacy_date_columns(conn)
    _normalize_legacy_timestamps(conn)
    # Tiền đời cũ chuẩn hóa trước backfill credit/cancel_wipe: backfill
    # ép int(discount_vnd) thẳng, discount dạng chữ kèm ghi chú credit
    # là app không mở được.
    _normalize_legacy_money(conn)
    _normalize_legacy_pos_values(conn)
    _normalize_legacy_soft_delete_status_plan(conn)
    _normalize_legacy_promotions(conn)
    if conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type = 'table'"
        " AND name IN ('subscriptions', 'members')"
    ).fetchone()[0] == 2:
        conn.execute(
            """
            INSERT INTO subscription_freezes(subscription_id, member_id, frozen_from, frozen_until)
            SELECT s.id, s.member_id, s.frozen_from, s.frozen_until FROM subscriptions s
            WHERE s.frozen_from IS NOT NULL AND s.frozen_until IS NOT NULL
              AND EXISTS (SELECT 1 FROM members m WHERE m.id = s.member_id)
              AND NOT EXISTS (
                  SELECT 1 FROM subscription_freezes f
                  WHERE f.subscription_id = s.id AND f.frozen_from = s.frozen_from
                    AND f.frozen_until = s.frozen_until
              )
            """
        )
    if ("promotions", "applies_to") in added:
        # Khuyến mại tặng ngày cũ chỉ dành cho người mới đăng ký.
        conn.execute("UPDATE promotions SET applies_to = 'new_member' WHERE benefit_type = 'bonus_days'")
    _backfill_queue_shift_days(conn)
    # Chỉ backfill khi cột vừa được thêm (DB đời cũ): chạy lại mỗi lần mở
    # app thì sửa khuyến mại giảm % thành tặng ngày sẽ làm gói cũ tự hiện
    # "+N ngày" dù ngày hết hạn không hề đổi.
    if ("subscriptions", "bonus_days_applied") in added:
        conn.execute(
            """
            UPDATE subscriptions SET bonus_days_applied = COALESCE(
                (SELECT bonus_days FROM promotions WHERE promotions.id = subscriptions.promotion_id AND promotions.benefit_type = 'bonus_days'), 0)
            WHERE bonus_days_applied = 0
            """
        )
    # Tên khuyến mại tại thời điểm áp dụng: sửa/đổi tên chương trình sau
    # này không được làm hồ sơ/hóa đơn cũ hiện tên mới. DB cũ chưa có
    # snapshot thì điền từ tên hiện tại một lần.
    for _table in ("subscriptions", "invoices"):
        if (_table, "promotion_name_snapshot") in added and conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (_table,)
        ).fetchone():
            conn.execute(
                f"""
                UPDATE {_table} SET promotion_name_snapshot = COALESCE(
                    (SELECT name FROM promotions WHERE promotions.id = {_table}.promotion_id), '')
                WHERE promotion_id IS NOT NULL
                  AND (promotion_name_snapshot IS NULL OR promotion_name_snapshot = '')
                """
            )
    # Tên sản phẩm tại thời điểm bán: đổi tên sản phẩm sau này không được
    # viết lại lịch sử bán hàng. DB cũ điền từ tên hiện tại một lần.
    if ("sales", "product_name_snapshot") in added and conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'sales'"
    ).fetchone():
        conn.execute(
            """
            UPDATE sales SET product_name_snapshot = COALESCE(
                (SELECT name FROM products WHERE products.id = sales.product_id), '')
            WHERE product_name_snapshot IS NULL OR product_name_snapshot = ''
            """
        )
    # Tên gói tại thời điểm đăng ký: sửa thời hạn gói sau này (1 tháng
    # thành 12 tháng) không được viết lại tên gói của đăng ký cũ ở báo
    # cáo/tổng quan/chuông/hồ sơ. DB cũ điền từ tên hiện tại một lần.
    if ("subscriptions", "plan_name_snapshot") in added and conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'subscriptions'"
    ).fetchone():
        conn.execute(
            """
            UPDATE subscriptions SET plan_name_snapshot = COALESCE(
                (SELECT name FROM plans WHERE plans.id = subscriptions.plan_id), '')
            WHERE plan_name_snapshot IS NULL OR plan_name_snapshot = ''
            """
        )
    # Credit đổi gói nằm trong discount_vnd: DB cũ chưa có cột credit_vnd
    # thì suy từ ghi chú hóa đơn một lần (credit bị kẹp theo giá gói mới
    # nên không vượt discount_vnd). Không tách được credit thì đổi gói
    # lần hai trừ thiếu và hủy sau đổi mất phần credit đã trả.
    if ("invoices", "credit_vnd") in added and conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'invoices'"
    ).fetchone():
        for row in conn.execute(
            "SELECT id, discount_vnd, note FROM invoices WHERE note LIKE '%Trừ giá trị gói cũ còn lại:%'"
        ).fetchall():
            match = re.search(r"Trừ giá trị gói cũ còn lại: ([0-9][0-9.]*)đ", row["note"] or "")
            if not match:
                continue
            credit = min(int(match.group(1).replace(".", "")), int(row["discount_vnd"] or 0))
            if credit > 0:
                conn.execute(
                    "UPDATE invoices SET credit_vnd = ? WHERE id = ?", (credit, row["id"])
                )
    # Phần giảm công nợ khi hủy gói nằm trong discount_vnd: DB cũ chưa
    # có cột cancel_wipe_vnd thì suy từ ghi chú hóa đơn một lần, nếu
    # không biên nhận/bảng hóa đơn báo phần giảm nợ là giảm giá khuyến
    # mại. Kẹp theo phần discount còn lại sau credit.
    if ("invoices", "cancel_wipe_vnd") in added and conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'invoices'"
    ).fetchone():
        for row in conn.execute(
            "SELECT id, discount_vnd, credit_vnd, note FROM invoices"
            " WHERE note LIKE '%Hủy gói: giảm công nợ %'"
        ).fetchall():
            match = re.search(
                r"Hủy gói: giảm công nợ ([0-9][0-9.]*)đ", row["note"] or "")
            if not match:
                continue
            room = int(row["discount_vnd"] or 0) - int(row["credit_vnd"] or 0)
            wipe = min(int(match.group(1).replace(".", "")), max(room, 0))
            if wipe > 0:
                conn.execute(
                    "UPDATE invoices SET cancel_wipe_vnd = ? WHERE id = ?",
                    (wipe, row["id"]),
                )
    _normalize_legacy_active_flags(conn)
    _normalize_legacy_subscription_values(conn)
    _normalize_legacy_users(conn)
    _normalize_legacy_members(conn)
    _normalize_legacy_member_identity(conn)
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
    _ensure_app_settings(conn)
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
        # PRAGMA foreign_keys là no-op trong transaction: phải commit
        # trước, nếu không DROP TABLE promotions vỡ FOREIGN KEY khi có
        # gói đăng ký đang tham chiếu khuyến mại và app không mở được
        # dữ liệu cũ.
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            # BEGIN IMMEDIATE trong script: chép dữ liệu rồi DROP bảng
            # cũ mà không khóa ghi thì khuyến mại bản app kia vừa tạo
            # giữa chừng bị DROP mất (vòng 108).
            conn.executescript(
            f"""
            BEGIN IMMEDIATE;
            DROP TABLE IF EXISTS promotions_new;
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
        finally:
            conn.commit()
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


@contextlib.contextmanager
def _file_lock(lock_path: Path):
    """Khóa file xuyên tiến trình (flock Linux, msvcrt Windows).

    Không tạo được file khóa thì vẫn chạy như cũ: khóa là lớp bảo vệ
    thêm, không được làm app không mở được vì thư mục chỉ đọc."""
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+b")
    except OSError:
        yield
        return
    locked = False
    try:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            locked = True
        except ImportError:
            import msvcrt
            import time as _time

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    _time.sleep(0.1)
        yield
    finally:
        if locked:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except ImportError:
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()


@contextlib.contextmanager
def cross_process_lock(lock_path: Path, timeout: float = 0.0):
    """Giữ khóa file xuyên tiến trình tối đa `timeout` giây.

    flock/msvcrt không có thời hạn chờ: thử khóa không chặn rồi ngủ
    ngắn tới hết hạn, yield True nếu giữ được, False nếu hết giờ.
    Không tạo được file khóa thì yield True để app vẫn chạy như cũ
    (khóa là lớp bảo vệ thêm, như _file_lock)."""
    import time as _time

    try:
        import fcntl as _fcntl
    except ImportError:  # Windows
        _fcntl = None
    handle = None
    locked = False
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+b")
    except OSError:
        yield True
        return
    deadline = _time.monotonic() + max(float(timeout or 0.0), 0.0)
    try:
        while True:
            if _fcntl is not None:
                try:
                    _fcntl.flock(
                        handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                    locked = True
                    break
                except OSError:
                    pass
            else:
                import msvcrt

                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    pass
            if _time.monotonic() >= deadline:
                break
            _time.sleep(0.05)
        yield locked
    finally:
        if locked:
            try:
                if _fcntl is not None:
                    _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)
                else:
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        handle.close()


@contextlib.contextmanager
def _init_file_lock(path: Path):
    """Khóa file xuyên tiến trình quanh mở/nâng cấp DB.

    _INIT_LOCK chỉ khóa luồng trong một bản app: hai bản QLGym cùng mở
    DB cũ lần đầu cùng ALTER TABLE một cột, một bên sập "duplicate
    column name" (kèm tạo trùng admin khi bảng users cũ chưa có UNIQUE).
    """
    with _file_lock(path.with_name(path.name + ".init.lock")):
        yield


def init_db(db_path: str | os.PathLike[str] | None = None,
            create_default_admin: bool | None = None) -> sqlite3.Connection:
    path = _resolve_db_path(db_path).resolve()
    # Khóa toàn bộ quá trình mở/nâng cấp: nhiều luồng cùng mở DB lần đầu
    # (máy quét + trình duyệt dồn lúc khởi động) trước đây cùng ALTER TABLE
    # một cột và sập "duplicate column name". Khóa file lo phần hai tiến
    # trình cùng mở một DB.
    with _INIT_LOCK, _init_file_lock(path):
        conn = connect(path)
        try:
            _rename_schema_collisions(conn)
            # Bảng cũ thiếu cột id phải rebuild trước khi SCHEMA tạo bảng
            # khác tham chiếu id của nó, nếu không vỡ foreign key mismatch.
            _rebuild_broken_shape_tables(conn)
            # Bổ sung cột cho bảng cũ TRƯỚC khi tạo index: SCHEMA tạo index
            # trên cột đời sau (external_event_id, deleted_at...) nên chạy
            # nguyên SCHEMA trên DB cũ là sập trước khi migrate kịp chạy.
            added_columns = _ensure_table_columns(conn)
            conn.executescript(_SCHEMA_TABLES_ONLY)
            migrate(conn, added_columns)
            # Xét seed admin trong khóa ghi: migrate vừa commit ở đoạn
            # rebuild khuyến mại thì bản app kia tạo admin đầu tiên
            # giữa chừng, xét theo bản đọc cũ sẽ seed thêm admin mặc
            # định thừa (vòng 108).
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            # Chỉ seed admin mặc định khi chưa có quản trị viên nào và
            # chưa ai giữ tên admin (kể cả biến thể hoa/thường): DB cũ có
            # 'boss' role Admin hay tài khoản 'Admin' mà seed thêm
            # admin/admin123 là mở một cửa đăng nhập mặc định thừa.
            existing_users = conn.execute(
                "SELECT username, role FROM users").fetchall()
            def _seed_key(value: object) -> str:
                if isinstance(value, (bytes, bytearray)):
                    value = bytes(value).decode("utf-8", errors="ignore")
                text = unicodedata.normalize("NFKC", str(value or ""))
                # Tên/vai trò dấu tổ hợp (ad\u0301min) là cùng
                # admin như services đã canonical: không bỏ dấu thì
                # seed thêm admin/admin123 thừa (vòng 207).
                text = "".join(
                    ch for ch in unicodedata.normalize("NFD", text)
                    if unicodedata.category(ch) not in {"Mn", "Me"})
                return "".join(
                    ch for ch in text
                    if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
                ).strip().casefold()

            has_admin = any(
                _seed_key(user["role"]) == "admin"
                or _seed_key(user["username"]) == "admin"
                for user in existing_users
            )
            # Lần đầu mở bản giao khách: server gọi với
            # create_default_admin=False và đặt cờ first_run_pending,
            # khách tự tạo mật khẩu quản trị, không có admin/admin123
            # mặc định. DB cũ đã có tài khoản không bị đụng. Test nội
            # bộ gọi init_db() như cũ vẫn seed admin trong DB tạm.
            if create_default_admin is None:
                try:
                    row = conn.execute(
                        "SELECT value FROM app_settings"
                        " WHERE key = 'first_run_pending'").fetchone()
                    create_default_admin = not (
                        row and str(row[0]) == "1")
                except sqlite3.Error:
                    create_default_admin = True
            if not has_admin and create_default_admin:
                conn.execute(
                    "INSERT INTO users(username, password_hash, full_name, role, is_active) "
                    "VALUES (?, ?, ?, 'admin', 1)",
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
    path = _resolve_db_path(db_path).resolve()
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
    # as_uri() thoát ký tự ?/# trong tên thư mục: nối chuỗi file:{path}
    # thẳng thì SQLite hiểu phần sau ? là tham số URI và mở nhầm file
    # khác/rỗng, kiểm tra sao lưu cho kết quả sai. immutable=1: bản sao
    # lưu là snapshot một file, mở thường để lại -wal/-shm cạnh nó và
    # file phụ cũ còn sót sau khi thay bản mới có thể bị áp vào bản mới.
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return False
        # File phụ -wal/-journal còn dữ liệu thì bản sao lưu một file
        # không tự khôi phục được (immutable bỏ qua WAL): tin nó là
        # health báo có đường khôi phục giả.
        for suffix in ("-wal", "-journal"):
            sidecar = Path(f"{path}{suffix}")
            if sidecar.is_file() and sidecar.stat().st_size > 0:
                return False
        check = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=5.0)
        try:
            if str(check.execute("PRAGMA quick_check").fetchone()[0]) != "ok":
                return False
            # SQLite hợp lệ nhưng schema rỗng/bảng lạ không phải bản sao
            # lưu QLGym khôi phục được: tin nó thì auto_backup không tạo
            # lại bản hôm nay và health báo có đường khôi phục giả.
            # Bảng users/members chỉ có cột id (schema nông) cũng vậy,
            # và bản hỏng khóa ngoại khôi phục vào là dữ liệu mồ côi.
            tables = {
                row[0].lower() for row in check.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            # Thiếu bất kỳ bảng nghiệp vụ nào thì khôi phục vào là
            # mất hẳn miền dữ liệu đó: bản nông đủ bảng lõi nhưng
            # thiếu expenses/products/sales/refunds/promotions/
            # app_settings... vẫn được tin là bản hôm nay nên
            # auto_backup không tạo lại bản đầy đủ, chi phí/bán
            # hàng/cài đặt không có đường khôi phục (vòng 208).
            # Thiếu cột đời cũ vẫn tin: migration tự bổ sung cột.
            if not set(_TABLE_COLUMNS) <= tables:
                return False
            for table, core in (
                    ("users", {"username", "password_hash"}),
                    ("members", {"code", "full_name", "phone"}),
                    ("plans", {"name", "duration_months", "price_vnd"}),
                    ("subscriptions", {"member_id", "plan_id",
                                       "start_date", "end_date"}),
                    ("invoices", {"member_id", "total_vnd"}),
                    ("payments", {"invoice_id", "amount_vnd"}),
                    ("checkins", {"member_id", "checkin_at"}),
                    # Bảng phụ chỉ còn cột id (schema nông) cũng là
                    # bản sao lưu mất miền dữ liệu đó: đủ tên bảng
                    # (vòng 208) nhưng chi phí/cài đặt/khuyến mại/
                    # sản phẩm/bán hàng/hoàn tiền không khôi phục
                    # được mà vẫn được tin là bản hôm nay (vòng 223).
                    ("promotions", {"name", "benefit_type"}),
                    ("subscription_freezes",
                     {"subscription_id", "member_id",
                      "frozen_from", "frozen_until"}),
                    ("expenses", {"spent_on", "amount_vnd"}),
                    ("face_devices", {"name"}),
                    ("member_face_enrollments",
                     {"member_id", "external_member_id"}),
                    ("face_events",
                     {"external_member_id", "result", "occurred_at"}),
                    ("app_settings", {"key", "value"}),
                    ("refunds", {"invoice_id", "amount_vnd"}),
                    ("trainers", {"full_name"}),
                    ("pt_sessions",
                     {"trainer_id", "member_id", "scheduled_at",
                      "price_vnd"}),
                    ("audit_logs", {"action", "created_at"}),
                    ("class_sessions", {"title", "starts_at"}),
                    ("class_bookings", {"session_id", "member_id"}),
                    ("products", {"name", "price_vnd", "stock"}),
                    ("sales", {"product_id", "total_vnd"}),
                    ("day_tickets",
                     {"member_id", "valid_date", "price_vnd"}),
                    ("member_measurements",
                     {"member_id", "measured_on"})):
                cols = {
                    row[1].lower()
                    for row in check.execute(
                        f"PRAGMA table_info({_quote_ident(table)})")
                }
                if not core <= cols:
                    return False
            return not check.execute(
                "PRAGMA foreign_key_check").fetchone()
        finally:
            check.close()
    except (OSError, sqlite3.Error):
        return False


def _backup_has_data(path: Path) -> bool:
    """Bản sao lưu có dữ liệu nghiệp vụ thật không (hội viên/hóa đơn/...)."""
    try:
        # Dữ liệu còn nằm trong WAL cạnh bản sao lưu cũng là dữ liệu
        # thật: coi rỗng thì prune/sao lưu force đè mất.
        for suffix in ("-wal", "-journal"):
            sidecar = Path(f"{path}{suffix}")
            if sidecar.is_file() and sidecar.stat().st_size > 0:
                return True
        check = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=5.0)
        try:
            tables = {
                str(row[0]).lower(): row[0]
                for row in check.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            # Gói/khuyến mại/sản phẩm/cài đặt VietQR-DAHAHI cũng là dữ
            # liệu thật: bản sao lưu chỉ có chúng mà coi rỗng thì sao
            # lưu force từ DB trống đè mất. Chỉ loại users (admin seed
            # mặc định ở DB trống cũng có) khỏi phép xét.
            for table in _TABLE_COLUMNS:
                if table == "users":
                    continue
                actual = tables.get(table)
                if actual is not None and check.execute(
                    f"SELECT EXISTS(SELECT 1 FROM {_quote_ident(actual)})"
                ).fetchone()[0]:
                    return True
            return False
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
    """Sao lưu dưới khóa file xuyên tiến trình: bản snapshot cũ bắt đầu
    trước nhưng ghi đè sau không được đè mất bản mới hơn của bản app
    kia; xoay vòng prune cũng không chạy xen nhau."""
    src_path = _resolve_db_path(db_path).resolve()
    if not src_path.is_file():
        return None
    backups_dir = src_path.parent / "backups"
    try:
        backups_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    if not backups_dir.is_dir():
        return None
    with _file_lock(backups_dir / ".backup.lock"):
        return _auto_backup_db_once(db_path, keep_days=keep_days, force=force)


def _auto_backup_db_once(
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
    except (TypeError, ValueError, OverflowError):
        keep = 10
    src_path = _resolve_db_path(db_path).resolve()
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
        def _remove_backup_file(path: Path) -> None:
            # Xóa cả file phụ -wal/-shm/-journal cạnh bản sao lưu: chỉ
            # xóa file .db thì file phụ ở lại, tích rác trong thư mục
            # backups và bản cùng tên sau này có thể bị áp WAL cũ.
            for candidate in (
                    path,
                    Path(f"{path}-wal"),
                    Path(f"{path}-shm"),
                    Path(f"{path}-journal")):
                try:
                    candidate.unlink()
                except OSError:
                    pass

        try:
            existing = sorted(
                (p for p in backups_dir.glob("qlgym-*.db") if _is_real_backup_file(p)),
                key=lambda p: p.name,
                reverse=True,
            )
        except OSError:
            return
        # Bản khôi phục được luôn giữ đủ suất keep_days: file rác đúng
        # tên ngày (ghi dở, chép hỏng) chiếm suất thì prune xóa mất
        # bản tốt cũ trong khi bản rác ở lại. File rác chỉ được ở lại
        # khi còn trong cửa sổ keep_days ngày mới nhất (có thể đang
        # được chép tay vào), ngoài cửa sổ thì dọn.
        newest_names = {p.name for p in existing[:keep]}
        valid = []
        for candidate in existing:
            if _backup_file_ok(candidate):
                valid.append(candidate)
            elif _backup_has_data(candidate):
                # Có dữ liệu nhưng không khôi phục được (thiếu bảng
                # lõi, lỗi khóa ngoại...): giữ như file rác trong cửa
                # sổ mới nhất (có thể đang được chép tay vào), nhưng
                # KHÔNG chiếm suất keep_days của bản khôi phục được —
                # trước đây nó đẩy bản tốt cũ ra khỏi vòng giữ.
                if candidate.name not in newest_names:
                    _remove_backup_file(candidate)
            elif candidate.name not in newest_names:
                _remove_backup_file(candidate)
        for old_file in valid[keep:]:
            _remove_backup_file(old_file)
        # File tạm sao lưu ghi dở (app tắt giữa chừng) quá 1 giờ thì dọn;
        # file tạm mới có thể đang được tiến trình khác ghi, giữ nguyên.
        import time as _time

        try:
            tmp_files = list(backups_dir.glob(".qlgym-*.tmp")) + list(
                backups_dir.glob("qlgym-*.tmp"))
        except OSError:
            tmp_files = []
        for tmp_file in tmp_files:
            try:
                if tmp_file.is_file() and tmp_file.stat().st_mtime < _time.time() - 3600:
                    tmp_file.unlink()
            except OSError:
                pass
        # File phụ mồ côi (file .db đã bị xóa tay/mất, chỉ còn
        # -wal/-shm/-journal) không thuộc bản sao lưu nào nên prune
        # theo bản .db không bao giờ dọn, tích rác mãi trong backups
        # (vòng 208). Chỉ dọn bản cũ hơn 1 giờ: file phụ mới có thể
        # đang được chép tay vào trước file .db.
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                sidecars = list(backups_dir.glob(f"qlgym-*.db{suffix}"))
            except OSError:
                sidecars = []
            for sidecar in sidecars:
                base_name = sidecar.name[:-len(suffix)]
                if not re.fullmatch(
                        r"qlgym-\d{4}-\d{2}-\d{2}\.db", base_name):
                    continue
                # Ngày không thật (qlgym-2020-13-01.db-wal) cũng là
                # file phụ mồ côi của không gian tên app: bỏ qua thì
                # nằm mãi trong backups (vòng 223). File .db cùng
                # tên còn đó thì vẫn giữ ở kiểm tra exists dưới.
                if (backups_dir / base_name).exists():
                    continue
                try:
                    if sidecar.is_file() and sidecar.stat().st_mtime \
                            < _time.time() - 3600:
                        sidecar.unlink()
                except OSError:
                    pass

    if dest.is_file() and not force and _backup_file_ok(dest):
        # Vẫn xoay vòng: bản hôm nay đã có mà không dọn thì file cũ nằm mãi
        # tới ngày mai mới được xóa (keep_days giảm cũng không có tác dụng).
        # Bản hôm nay rỗng/hỏng thì không tin: tạo lại ở dưới, tránh prune
        # xóa bản cũ tốt trong khi bản hôm nay không khôi phục được.
        # Bản hôm nay hợp lệ nhưng rỗng trong khi DB đã có dữ liệu thật
        # (sao lưu lúc khởi động khi DB còn trống, rồi thêm hội viên
        # trong ngày) cũng không tin là đã có đường khôi phục: tạo lại
        # ở dưới thay vì trả bản rỗng. Bản tốt có dữ liệu thì giữ.
        if _backup_has_data(dest) or not _backup_has_data(src_path):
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
        if dest.is_file() and (
            (_backup_file_ok(dest) and not _backup_file_ok(tmp_dest))
            or (_backup_has_data(dest) and not _backup_has_data(tmp_dest))
        ):
            # Không đè bản sao lưu tốt hôm nay bằng bản hỏng/rỗng: file
            # dữ liệu bị cắt về 0 thì app tạo schema trống, đóng cửa sao
            # lưu force mà đè luôn là mất đường khôi phục duy nhất.
            tmp_dest.unlink(missing_ok=True)
            prune()
            return dest
        os.replace(tmp_dest, dest)
        # File phụ của bản cũ cùng tên (kiểm tra/mở bản cũ để lại)
        # không được ở lại cạnh bản mới: lần mở sau SQLite có thể áp
        # WAL cũ vào file sao lưu mới.
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                Path(f"{dest}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass
    except (OSError, sqlite3.Error):
        try:
            tmp_dest.unlink()
        except OSError:
            pass
        return None
    prune()
    return dest


def _variant_key_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    return "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if unicodedata.category(ch) not in {"Cf", "Cc", "Cs", "Zl", "Zp"}
    ).strip().casefold()


def _legacy_ref_id(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    text = _variant_key_text(value).replace(".", "").replace(",", "")
    if re.fullmatch(r"[0-9]+", text):
        try:
            return int(text)
        except ValueError:
            return None
    return None


def _orphan_rejected_event_ids(conn: sqlite3.Connection) -> list:
    member_ids = {
        _legacy_ref_id(row[0])
        for row in conn.execute("SELECT id FROM members")}
    result = []
    for row in conn.execute(
            "SELECT id, member_id, result FROM face_events"):
        if _variant_key_text(row[2]) != "rejected":
            continue
        member_id = _legacy_ref_id(row[1])
        if member_id is None or member_id not in member_ids:
            result.append(row[0])
    return result


def _unknown_face_event_ids(conn: sqlite3.Connection) -> list:
    """Mặt lạ chờ gắn: rejected mồ côi + mã nhận diện nhìn thấy được,
    kể cả biến thể toàn giác/vô hình như chuông/danh sách chờ gắn."""
    orphan = set(_orphan_rejected_event_ids(conn))
    return [
        row[0] for row in conn.execute(
            "SELECT id, external_member_id FROM face_events")
        if row[0] in orphan and _variant_key_text(row[1])
    ]


def database_health(conn: sqlite3.Connection) -> dict:
    # Đếm nhiều bảng + mặt lạ + toàn vẹn phải cùng một snapshot WAL:
    # bản app kia commit chen giữa làm các số đếm thuộc hai thời điểm.
    if conn.in_transaction:
        return _database_health_body(conn)
    conn.execute("BEGIN")
    try:
        return _database_health_body(conn)
    finally:
        if conn.in_transaction:
            conn.rollback()


def _database_health_body(conn: sqlite3.Connection) -> dict:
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
                and f.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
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
    # Chỉ đếm bản sao lưu khôi phục được: file hỏng/rỗng đúng tên ngày
    # mà vẫn báo "có N bản, mới nhất hôm nay" thì quản trị viên tưởng
    # đã có đường khôi phục trong khi không có.
    # Bản sao lưu rỗng chỉ là ảnh đúng của DB khi DB cũng trống: DB đã
    # có dữ liệu thật (hội viên/hóa đơn/lượt vào...) mà bản sao lưu
    # không có gì thì đó là đường khôi phục giả (cùng gốc KG1: bản
    # rỗng tạo lúc khởi động khi DB còn trống).
    counts = {}
    for table in ("members", "subscriptions", "invoices", "payments", "checkins", "face_events", "day_tickets"):
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
    # Dữ liệu nghiệp vụ không chỉ ở 6 bảng đếm hiển thị: DB chỉ có
    # chi phí/sản phẩm/bán hàng/cài đặt VietQR mà bản sao lưu rỗng
    # vẫn được đếm là có đường khôi phục, trái _backup_has_data đã
    # xét mọi bảng trừ users seed (vòng 208).
    existing_tables = {
        row[0].lower() for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    has_business = any(counts.values()) or any(
        table in existing_tables
        and conn.execute(
            f"SELECT EXISTS(SELECT 1 FROM {_quote_ident(table)})"
        ).fetchone()[0]
        for table in _TABLE_COLUMNS if table != "users")
    backups = [
        p for p in backups
        if _backup_file_ok(p)
        and (not has_business or _backup_has_data(p))
    ]
    unknown_faces = len(_unknown_face_event_ids(conn))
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


def optimize_database(conn: sqlite3.Connection, still_authorized=None) -> dict:
    """Dọn nhẹ dữ liệu: tách ảnh Base64 còn sót, dọn lượt mặt lạ rác cũ > 7 ngày,
    cắt bớt raw_payload cũ ngoài 200 lượt gần nhất, gộp WAL, tối ưu index và sao lưu.
    """
    # Tối ưu chạy nhiều đoạn, mỗi đoạn commit riêng: admin bị hạ quyền/
    # khóa hoặc bản app kia đóng cửa giữa các đoạn thì đoạn sau (xóa file
    # ảnh, sao lưu) không được chạy tiếp theo quyền cũ.
    def _assert_still_authorized() -> None:
        if still_authorized is not None and not still_authorized():
            raise PermissionError("Chưa đăng nhập")

    _assert_still_authorized()
    # Đoạn đầu cũng giữ khóa ghi SQLite xuyên tiến trình như đoạn dọn
    # ảnh mồ côi phía dưới: không khóa thì lượt quét/sửa hồ sơ của bản
    # app kia chen vào giữa lúc đọc avatar cũ và ghi bản đã tách.
    began_first = False
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
        began_first = True
    try:
        if began_first:
            # Đóng cửa/hạ quyền có thể đã commit trong lúc chờ khóa ghi
            # SQLite: xét lại ngay trong khóa trước khi dọn dữ liệu.
            _assert_still_authorized()
        converted = _migrate_inline_face_images(conn)
        # Mặt lạ biến thể/giờ dd-mm-yyyy: SQL nguyên văn đếm/xóa lệch
        # (lượt mới hôm qua bị coi cũ >7 ngày mà xóa mất).
        cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime(
            "%Y-%m-%d %H:%M:%S")
        orphan_ids = set(_orphan_rejected_event_ids(conn))
        stale_ids = []
        for event_id, occurred_at in conn.execute(
                "SELECT id, occurred_at FROM face_events").fetchall():
            if event_id not in orphan_ids:
                continue
            canonical = _legacy_timestamp(occurred_at, local_wall=False)
            if canonical is not None and canonical < cutoff:
                stale_ids.append(event_id)
        deleted_stale_unknown = 0
        for event_id in stale_ids:
            deleted_stale_unknown += conn.execute(
                "DELETE FROM face_events WHERE id = ?",
                (event_id,)).rowcount
        # Không cắt payload mặt lạ chưa gắn: ảnh trong payload là thứ duy
        # nhất để gắn mặt/lấy avatar sau này, cắt rồi đoạn dọn mồ côi phía
        # dưới xóa luôn file ảnh của lượt đó.
        protected_ids = set(_unknown_face_event_ids(conn))
        trimmed_payloads = 0
        for (event_id,) in conn.execute(
                "SELECT id FROM face_events"
                " WHERE id NOT IN ("
                "   SELECT id FROM face_events ORDER BY id DESC LIMIT 200)"
                " AND raw_payload != '{}' AND raw_payload != ''").fetchall():
            if event_id in protected_ids:
                continue
            trimmed_payloads += conn.execute(
                "UPDATE face_events SET raw_payload = '{}' WHERE id = ?",
                (event_id,)).rowcount
        conn.commit()
    except BaseException:
        if began_first and conn.in_transaction:
            conn.rollback()
        raise
    _assert_still_authorized()
    db_dir = db_dir_for_conn(conn)
    removed_orphan_files = 0
    if db_dir is not None and (db_dir / "faces").is_dir():
        # Giữ khóa ghi SQLite suốt đoạn đọc tham chiếu + xóa file: lượt
        # quét của bản app khác ghi file ảnh trong giao dịch ghi của nó
        # (tham chiếu chưa commit), không khóa xuyên tiến trình thì đoạn
        # này thấy file chưa ai tham chiếu và xóa mất ảnh đang đăng ký.
        began = False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            began = True
        try:
            if began:
                _assert_still_authorized()
            # Ảnh còn được tham chiếu ở avatar_path hoặc bất cứ đâu trong
            # raw_payload (kể cả payload cắt cụt không phải JSON chuẩn): bắt
            # tên file bằng regex, cách tách chuỗi cũ xóa nhầm ảnh đang dùng
            # khi payload dạng {"avatar":(/faces/x.jpg)}.
            referenced: set[str] = set()
            face_ref = re.compile(r"(?i)faces/([^\"'<>`]+)")

            def _ref_key(name: str) -> str:
                # Tên file trên đĩa dạng NFD (chép từ macOS) và tham
                # chiếu NFC là cùng một file; hoa/thường cũng vậy
                # trên Windows: so nguyên văn thì optimize xóa mất
                # ảnh đang được tham chiếu (vòng 208).
                return unicodedata.normalize(
                    "NFC", urllib.parse.unquote(name)).casefold()

            def _add_refs(text):
                # Tham chiếu đời cũ dạng URL-encoded, kèm query/fragment
                # hoặc gạch chéo escape trong JSON vẫn là file đang
                # dùng: bắt nguyên văn thì optimize xóa mất ảnh.
                # Biến thể /FACES/, faces\..., faces/... tương đối,
                # \u002ffaces\u002f... và tên file có khoảng trắng
                # cũng là tham chiếu thật trong payload lịch sử
                # (vòng 208).
                if isinstance(text, (bytes, bytearray)):
                    text = bytes(text).decode("utf-8", errors="ignore")
                # Mã hóa dấu gạch/entity/slash Unicode/\\uXXXX và
                # mã hóa kep %252F đều là tham chiếu thật (vòng 223).
                decoded = _face_ref_candidate(text)
                variants = {decoded, urllib.parse.unquote(decoded)}
                variants.add(urllib.parse.unquote(
                    urllib.parse.unquote(decoded)))
                for variant in variants | {
                        v.replace("\\/", "/").replace("\\", "/")
                        for v in variants}:
                    for name in face_ref.findall(variant):
                        clean = name.lstrip("/").split("?", 1)[0] \
                            .split("#", 1)[0].strip()
                        # Payload cắt cụt {"avatar":(/faces/keep.jpg)}:
                        # dấu đóng ngoặc dính vào tên file không phải
                        # một phần tên thật.
                        candidates = {
                            clean.rstrip(".)}];,"),
                            re.split(r"[\s,;}\]\)]", clean)[0]
                            .rstrip(".)}];,"),
                        }
                        for candidate in candidates:
                            if candidate:
                                referenced.add(_ref_key(candidate))

            # LIKE trên BLOB không khớp chuỗi: payload/avatar dạng
            # BLOB chứa /faces/keep.jpg bị coi không ai tham chiếu
            # rồi file bị xóa (vòng 223).
            for (ap,) in conn.execute(
                    "SELECT avatar_path FROM members"
                    " WHERE avatar_path LIKE '%fac%'"
                    " OR avatar_path LIKE '%ces%'"
                    " OR typeof(avatar_path) = 'blob'").fetchall():
                _add_refs(ap or "")
            for (rp,) in conn.execute(
                    "SELECT raw_payload FROM face_events"
                    " WHERE raw_payload LIKE '%fac%'"
                    " OR raw_payload LIKE '%ces%'"
                    " OR typeof(raw_payload) = 'blob'").fetchall():
                _add_refs(rp or "")
            import time as _time

            try:
                entries = list((db_dir / "faces").iterdir())
            except OSError:
                entries = []
            for f in entries:
                if not f.is_file():
                    continue
                # File tạm ghi dở đã cũ (>1 giờ, chắc chắn không còn luồng
                # nào đang ghi) thì dọn dù tên có bắt đầu bằng dấu chấm
                # hay không; file tạm mới giữ nguyên (vòng 178: "stale.tmp"
                # cũ nằm lại mãi vì chỉ xét file dot-prefixed).
                try:
                    stale_tmp = f.name.endswith(".tmp") and f.stat().st_mtime < _time.time() - 3600
                except OSError:
                    stale_tmp = False
                if f.name.startswith("."):
                    if not stale_tmp:
                        continue
                elif _ref_key(f.name) in referenced:
                    continue
                elif stale_tmp:
                    pass
                elif f.suffix.lower() not in {
                    "", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"
                }:
                    # Chỉ dọn ảnh mồ côi (kể cả file ảnh không đuôi): file
                    # khác người dùng để trong faces/ (ghi chú, bản chép
                    # tay) không phải rác của app.
                    continue
                try:
                    f.unlink()
                    removed_orphan_files += 1
                except OSError:
                    pass
        finally:
            if began and conn.in_transaction:
                conn.commit()
    _assert_still_authorized()
    conn.execute("PRAGMA optimize")
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        pass
    db_file = db_file_for_conn(conn)
    _assert_still_authorized()
    backup_path = auto_backup_db(db_file, force=True) if db_file else None
    _assert_still_authorized()
    health = database_health(conn)
    return {
        "converted_images": converted,
        "deleted_stale_unknown": max(deleted_stale_unknown, 0),
        "trimmed_payloads": max(trimmed_payloads, 0),
        "removed_orphan_files": removed_orphan_files,
        "backup_file": backup_path.name if backup_path else "",
        "health": health,
    }
