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
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "qlgym.db"


def normalize_phone(phone: str) -> str:
    """Chuẩn hóa SĐT về dạng 0xxxxxxxxx: bỏ khoảng trắng/dấu chấm/gạch, +84 thành 0."""
    # Chữ số toàn giác (０９０...) gõ từ bàn phím lạ cũng là cùng số.
    if isinstance(phone, (bytes, bytearray)):
        phone = bytes(phone).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(phone or "")).strip()
    # SĐT lưu dạng số thực (TEXT affinity thành "901234567.0") là cùng
    # số với 0901234567: giữ đuôi .0 thì dãy số thừa một số 0 cuối,
    # tìm/hiện/xuất đều sai số.
    float_text = re.fullmatch(r"\+?([0-9]+)\.0", text)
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
        if len(text) <= 2048 and re.fullmatch(
            r"/faces/[^\s/\\\"'<>`][^\s/\\\"'<>`]*", text
        ) and ".." not in text and not any(
            unicodedata.category(ch) in {"Cf", "Cc", "Cs", "Zl", "Zp"}
            for ch in text):
            return text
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
                      "promotion_name_snapshot": _T, "plan_name_snapshot": _T,
                      "missed_promotions_snapshot": _NT,
                      "bonus_from_subscription_id": _NI, "start_date": _T, "end_date": _T,
                      "sessions_total": _NI, "sessions_used": _I0, "bonus_days_applied": _I0,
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
            targets.append((table, actual, xinfo))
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
        for table, actual, xinfo in targets:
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
            try:
                rows = conn.execute(
                    "SELECT " + ", ".join(
                        _quote_ident(name) for name in source_cols)
                    + f" FROM {_quote_ident(actual)} ORDER BY rowid"
                ).fetchall()
            except sqlite3.OperationalError:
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
                        record[canonical] = None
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
            tmp_table = f"{table}__qlgym_new"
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
        code = str(raw or "").strip().upper()
        # Chỉ mã đúng dạng HD + 6 số mới khớp được nội dung chuyển khoản
        # SePay/VietQR: mã cũ HD123/ABC/có khoảng trắng giữa/7 số/chứa
        # ký tự vô hình giữ nguyên là tiền không bao giờ ghi được.
        return code if re.fullmatch(r"HD[0-9]{6}", code) else ""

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
        number = row_id if 1 <= row_id <= 999999 else (row_id % 999999) + 1
        candidate = f"HD{number:06d}"
        attempts = 0
        while candidate in reserved or candidate in seen:
            number = number + 1 if number < 999999 else 1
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
    leftover = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name = 'app_settings_new'"
    ).fetchone()
    if leftover:
        leftover_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(app_settings_new)")
        }
        main_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name = 'app_settings'"
        ).fetchone()
        main_empty = (
            main_exists is None
            or conn.execute("SELECT COUNT(*) FROM app_settings").fetchone()[0] == 0
        )
        if (
            main_empty
            and {"key", "value"} <= leftover_columns
            and conn.execute("SELECT COUNT(*) FROM app_settings_new").fetchone()[0] > 0
        ):
            if main_exists:
                conn.execute("DROP TABLE app_settings")
            conn.execute("ALTER TABLE app_settings_new RENAME TO app_settings")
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
    columns = {row[1] for row in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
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
                if index_columns == ["key"]:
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
        role = clean(row["role"]).lower()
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
            active_text = clean(raw_active).lower()
            # is_active chữ '2'/'２'/BLOB/'1.0' là cùng giá trị số
            # đang dùng như gói/sản phẩm: chỉ nhận '1' là mở DB khóa
            # tài khoản oan lệch giao diện legacyBool.
            is_active = 1 if active_text in {
                "1", "true", "yes", "on"} or (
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
            is_locked = 1 if locked_text.strip().lower() in {
                "1", "true", "yes", "on"} else 0
        updates: dict[str, object] = {}
        if is_locked != raw_locked or not isinstance(raw_locked, int):
            updates["is_locked"] = is_locked
        for name in extra:
            raw_version = row[name]
            if isinstance(raw_version, (bytes, bytearray)):
                raw_version = bytes(raw_version).decode(
                    "utf-8", errors="ignore")
            try:
                version = max(int(unicodedata.normalize(
                    "NFKC", str(raw_version)).strip()), 0)
            except (TypeError, ValueError):
                version = 0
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
                    if not any(ch.isalnum() for ch in name):
                        name = f"Hội viên {code or int(row['id'])}"
                    if name != row["full_name"]:
                        updates["full_name"] = name
                for name in ("email", "gender", "address"):
                    if name in wanted:
                        value = clean(row[name])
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
                    ch for ch in unicodedata.normalize(
                        "NFKC", str(raw_active))
                    if unicodedata.category(ch)
                    not in {"Cf", "Zl", "Zp"}).strip().lower()
                # is_active chữ '2' là cùng giá trị số 2 đang bán:
                # chỉ nhận '1' là mở DB tắt gói/khuyến mại/sản phẩm oan.
                is_active = 1 if active_text in {
                    "1", "true", "yes", "on"} or (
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
                # Version sản phẩm âm/rác reset về 0/1 làm form cũ
                # expected_version nhỏ lọt qua ghi đè tồn: ghi số
                # mới ngẫu nhiên lớn (vòng 129).
                version = (
                    _legacy_version_value(raw_version)
                    if table == "products"
                    else _legacy_money_value(raw_version))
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
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in {"Cf", "Cc", "Zl", "Zp"}
    ).strip()


def _legacy_date_value(raw: object) -> date | None:
    """Ngày thuần đời cũ dạng compact/slash/kèm giờ -> date thật.

    Ngày không tồn tại (2026-99-99, 30/02) trả None và giữ nguyên trong
    DB để quản trị viên thấy mà sửa, không tự đoán sang ngày khác.
    Đuôi sau ngày chỉ nhận giờ thật dạng số: '2026-12-09 garbage'
    không được cắt thành ngày hợp lệ rồi chuẩn hóa thành nửa đêm."""
    if isinstance(raw, float) and raw.is_integer():
        raw = int(raw)
    text = _clean_legacy_datetime_text(raw)
    suffix = (
        r"(?:(?:[T ]|,\s*)(?:"
        r"\d{1,2}:\d{1,2}(?::\d{1,2}(?:\.\d+)?)?"
        r"\s*(?:[AaPp][Mm])?"
        r"\s*(?:[Zz]|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)?"
        r"|\d{6}(?:\.\d+)?|\d{4}))?")
    for pattern, order in (
            (r"(\d{4})-(\d{1,2})-(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{4})(\d{2})(\d{2})" + suffix, (0, 1, 2)),
            (r"(\d{4})/(\d{1,2})/(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{1,2})/(\d{1,2})/(\d{4})" + suffix, (2, 1, 0)),
            (r"(\d{1,2})-(\d{1,2})-(\d{4})" + suffix, (2, 1, 0)),
            (r"(\d{4})\.(\d{1,2})\.(\d{1,2})" + suffix, (0, 1, 2)),
            (r"(\d{1,2})\.(\d{1,2})\.(\d{4})" + suffix, (2, 1, 0))):
        match = re.fullmatch(pattern, text)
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
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", raw)
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            and not ch.isspace())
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
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            and not ch.isspace())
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
    if key in {"cash", "tienmat", "cashpayment", "cod"}:
        return "cash"
    if key in {"transfer", "chuyenkhoan", "banktransfer",
               "vietqr", "qr", "qrcode", "sepay"}:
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

    match = re.fullmatch(
        r"(.+?)(?:(?:[ T]|,\s*)(\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2})(?:\.\d+)?)?"
        r"\s*([AaPp][Mm])?"
        r"\s*([Zz]|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)?)?",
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
                    digits = offset[1:].replace(":", "")
                    sign = 1 if offset[0] == "+" else -1
                    offset_hours = int(digits[:2])
                    offset_minutes = int(digits[2:4] or 0)
                    offset_seconds = int(digits[4:6] or 0)
                    if (offset_hours > 23 or offset_minutes >= 60
                            or offset_seconds >= 60):
                        return None
                    delta = timedelta(
                        hours=offset_hours, minutes=offset_minutes,
                        seconds=offset_seconds)
                    aware = moment.replace(
                        tzinfo=timezone(sign * delta))
                converted = (
                    aware.astimezone() if local_wall
                    else aware.astimezone(timezone.utc))
                return converted.strftime("%Y-%m-%d %H:%M:%S")
            if iso_day and match.group(2) is not None and not ampm:
                # ISO naive là UTC như CURRENT_TIMESTAMP; cột lịch
                # giữ nguyên giờ tường.
                moment = build_wall(day, hour, minute, second, None)
                if moment is None:
                    return None
                return moment.strftime("%Y-%m-%d %H:%M:%S")
            moment = build_wall(day, hour, minute, second, ampm)
            return finish_wall(moment) if moment is not None else None
        if match.group(2) is not None:
            return None

    offset_match = re.search(
        r"([+-]\d{2}(?::?\d{2})?(?::\d{2})?)$", text)
    if offset_match:
        digits = offset_match.group(1)[1:].replace(":", "")
        if (int(digits[:2]) > 23 or int(digits[2:4] or 0) >= 60
                or int(digits[4:6] or 0) >= 60):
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
                if method != row[method_col]:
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
        raw_status = str(row["status"] or "").strip().lower()
        if raw_status == "cancelled":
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
                elif isinstance(raw, str) and re.fullmatch(
                        r"[+-]?[0-9]+",
                        unicodedata.normalize("NFKC", raw).strip()):
                    parsed = int(
                        unicodedata.normalize("NFKC", raw).strip())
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
        "subscriptions": ("status", {"active", "expired", "changed",
                                     "cancelled"}),
        "checkins": ("result", {"accepted", "rejected"}),
        "member_face_enrollments": ("status", {"pending", "enrolled",
                                               "disabled"}),
        "pt_sessions": ("status", {"scheduled", "completed", "cancelled",
                                   "no_show"}),
        "class_bookings": ("status", {"booked", "waitlist", "cancelled",
                                      "attended", "no_show"}),
        "face_events": ("result", {"accepted", "rejected", "duplicate",
                                   "enrolled", "checkin", "checkout"}),
    }
    for table, (column, allowed) in status_columns.items():
        if column not in columns(table) or "id" not in columns(table):
            continue
        for row in conn.execute(
                f"SELECT id, {column} AS value FROM {table}").fetchall():
            canonical = "".join(
                ch for ch in unicodedata.normalize(
                    "NFKC", str(row["value"] or ""))
                if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            ).strip().lower()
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
        return text if any(ch.isalnum() for ch in text) else ""

    def recoverable_int(raw: object) -> int | None:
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
        text = unicodedata.normalize("NFKC", raw).strip()
        if re.fullmatch(r"[+-]?[0-9]+", text):
            value = int(text)
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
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
                    canonical = canonical.strip().lower()
                    if canonical in allowed and canonical != row[column]:
                        updates[column] = canonical
                for column in ("discount_value", "bonus_days",
                               "usage_limit"):
                    if column not in wanted:
                        continue
                    raw = row[column]
                    if raw is None or isinstance(raw, int) \
                            and not isinstance(raw, bool):
                        continue
                    parsed = recoverable_int(raw)
                    if parsed is not None:
                        updates[column] = parsed
                if "plan_id" in wanted:
                    raw = row["plan_id"]
                    if raw not in (None, ""):
                        parsed = recoverable_int(raw)
                        if parsed is not None and parsed > 0:
                            if not isinstance(raw, int):
                                updates["plan_id"] = parsed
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
    # Rebuild promotions tắt giữa chừng sau khi DROP bảng cũ: dữ liệu
    # nằm ở promotions_new còn promotions vừa được SCHEMA tạo trống.
    # Khôi phục bảng tạm thay vì để dữ liệu khuyến mại mồ côi.
    if conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name = 'promotions_new'"
    ).fetchone():
        new_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(promotions_new)")
        }
        main_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name = 'promotions'"
        ).fetchone()
        main_empty = (
            main_exists is None
            or conn.execute("SELECT COUNT(*) FROM promotions").fetchone()[0] == 0
        )
        if (
            main_empty
            and {"id", "name", "benefit_type"} <= new_columns
            and conn.execute("SELECT COUNT(*) FROM promotions_new").fetchone()[0] > 0
        ):
            conn.commit()
            conn.execute("PRAGMA foreign_keys = OFF")
            try:
                if main_exists:
                    conn.execute("DROP TABLE promotions")
                conn.execute("ALTER TABLE promotions_new RENAME TO promotions")
                conn.commit()
            finally:
                conn.commit()
                conn.execute("PRAGMA foreign_keys = ON")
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
def _init_file_lock(path: Path):
    """Khóa file xuyên tiến trình quanh mở/nâng cấp DB.

    _INIT_LOCK chỉ khóa luồng trong một bản app: hai bản QLGym cùng mở
    DB cũ lần đầu cùng ALTER TABLE một cột, một bên sập "duplicate
    column name" (kèm tạo trùng admin khi bảng users cũ chưa có UNIQUE).
    """
    with _file_lock(path.with_name(path.name + ".init.lock")):
        yield


def init_db(db_path: str | os.PathLike[str] | None = None) -> sqlite3.Connection:
    path = Path(db_path or os.environ.get("QLGYM_DB", DEFAULT_DB_PATH)).resolve()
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
                return "".join(
                    ch for ch in text
                    if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
                ).strip().casefold()

            has_admin = any(
                _seed_key(user["role"]) == "admin"
                or _seed_key(user["username"]) == "admin"
                for user in existing_users
            )
            if not has_admin:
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
    # as_uri() thoát ký tự ?/# trong tên thư mục: nối chuỗi file:{path}
    # thẳng thì SQLite hiểu phần sau ? là tham số URI và mở nhầm file
    # khác/rỗng, kiểm tra sao lưu cho kết quả sai. immutable=1: bản sao
    # lưu là snapshot một file, mở thường để lại -wal/-shm cạnh nó và
    # file phụ cũ còn sót sau khi thay bản mới có thể bị áp vào bản mới.
    try:
        if not path.is_file() or path.stat().st_size == 0:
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
            # Thiếu bảng lõi gói/hóa đơn/thanh toán/ra vào thì khôi
            # phục vào là mất lịch sử tiền/tập: bản nông chỉ có
            # users+members không được tin là bản sao lưu hôm nay.
            if not {"users", "members", "plans", "subscriptions",
                    "invoices", "payments", "checkins"} <= tables:
                return False
            for table, core in (
                    ("users", {"username", "password_hash"}),
                    ("members", {"code", "full_name", "phone"}),
                    ("plans", {"name", "duration_months", "price_vnd"}),
                    ("subscriptions", {"member_id", "plan_id",
                                       "start_date", "end_date"}),
                    ("invoices", {"member_id", "total_vnd"}),
                    ("payments", {"invoice_id", "amount_vnd"}),
                    ("checkins", {"member_id", "checkin_at"})):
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
        check = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True, timeout=5.0)
        try:
            tables = {
                str(row[0]).lower(): row[0]
                for row in check.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            for table in ("members", "subscriptions", "invoices", "payments",
                          "checkins", "sales", "expenses"):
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
        # Bản khôi phục được luôn giữ đủ suất keep_days: file rác đúng
        # tên ngày (ghi dở, chép hỏng) chiếm suất thì prune xóa mất
        # bản tốt cũ trong khi bản rác ở lại. File rác chỉ được ở lại
        # khi còn trong cửa sổ keep_days ngày mới nhất (có thể đang
        # được chép tay vào), ngoài cửa sổ thì dọn.
        newest_names = {p.name for p in existing[:keep]}
        valid = []
        for candidate in existing:
            if _backup_file_ok(candidate) or _backup_has_data(candidate):
                valid.append(candidate)
            elif candidate.name not in newest_names:
                try:
                    candidate.unlink()
                except OSError:
                    pass
        for old_file in valid[keep:]:
            try:
                old_file.unlink()
            except OSError:
                pass
        # File tạm sao lưu ghi dở (app tắt giữa chừng) quá 1 giờ thì dọn;
        # file tạm mới có thể đang được tiến trình khác ghi, giữ nguyên.
        import time as _time

        try:
            tmp_files = list(backups_dir.glob(".qlgym-*.tmp"))
        except OSError:
            tmp_files = []
        for tmp_file in tmp_files:
            try:
                if tmp_file.is_file() and tmp_file.stat().st_mtime < _time.time() - 3600:
                    tmp_file.unlink()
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
    backups = [p for p in backups if _backup_file_ok(p)]
    counts = {}
    for table in ("members", "subscriptions", "invoices", "payments", "checkins", "face_events"):
        counts[table] = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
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
                " WHERE id < COALESCE("
                "   (SELECT MAX(id) - 200 FROM face_events), 0)"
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
            # Ảnh còn được tham chiếu ở avatar_path hoặc bất cứ đâu trong
            # raw_payload (kể cả payload cắt cụt không phải JSON chuẩn): bắt
            # tên file bằng regex, cách tách chuỗi cũ xóa nhầm ảnh đang dùng
            # khi payload dạng {"avatar":(/faces/x.jpg)}.
            referenced: set[str] = set()
            face_ref = re.compile(r"/faces/([^\s/\\\"'<>`]+)")
            def _add_refs(text):
                for name in face_ref.findall(text):
                    referenced.add(name)
                    # Payload cắt cụt {"avatar":(/faces/keep.jpg)}:
                    # dấu đóng ngoặc dính vào tên file không phải
                    # một phần tên thật.
                    referenced.add(name.rstrip(".)}];,"))

            for (ap,) in conn.execute("SELECT avatar_path FROM members WHERE avatar_path LIKE '%/faces/%'").fetchall():
                _add_refs(str(ap or ""))
            for (rp,) in conn.execute("SELECT raw_payload FROM face_events WHERE raw_payload LIKE '%/faces/%'").fetchall():
                _add_refs(str(rp or ""))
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
