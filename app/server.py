from __future__ import annotations

import ipaddress
import json
import math
import mimetypes
import os
import socket
import sqlite3
import re
import secrets
import sys
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import lan_device, services, updater
from .db import DEFAULT_DB_PATH, auto_backup_db, database_health, db_session, default_db_path, hash_password, init_db, optimize_database
from .version import APP_VERSION

STATIC_DIR = Path(__file__).resolve().parent / "static"
# token -> {"user": ..., "created_at": epoch}. Token hết hạn sau 24h:
# token cũ rò rỉ không dùng được mãi.
TOKEN_TTL_SECONDS = 24 * 3600
TOKENS: dict[str, dict] = {}
_TOKENS_LOCK = threading.Lock()
# Đang đóng cửa: từ lúc bấm Đóng cửa tới lúc server tắt hẳn (1 giây chờ)
# không nhận ghi mới nữa, nếu không lượt quét lọt vào cửa sổ đó tạo lượt
# mở còn sót sau khi đã check-out hết. Dùng chung Event với services để
# thao tác ghi đang xếp hàng chờ khóa cũng bị chặn khi tới lượt.
_CLOSING = services.closing_event()


def _token_created_at(entry: object) -> float | None:
    if not isinstance(entry, dict):
        return None
    raw = entry.get("created_at")
    if isinstance(raw, bool):
        return None
    try:
        created = float(raw or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    # NaN làm cả hai phép so tuổi/tương lai đều False nên token không
    # bao giờ hết hạn; Infinity cũng không phải mốc tạo phiên thật.
    return created if math.isfinite(created) else None


def _pop_token(token: str, expected: dict | None = None) -> None:
    """Xóa token dưới cùng khóa với _prune_expired_tokens: pop không khóa
    giữa lúc prune duyệt dict làm RuntimeError dictionary changed size."""
    with _TOKENS_LOCK:
        if expected is None or TOKENS.get(token) is expected:
            TOKENS.pop(token, None)


def _prune_expired_tokens() -> None:
    now = time.time()
    with _TOKENS_LOCK:
        expired = [
            token for token, entry in TOKENS.items()
            if (created := _token_created_at(entry)) is None
            or now - created > TOKEN_TTL_SECONDS
            or created - now > 60
        ]
        for token in expired:
            TOKENS.pop(token, None)


_DENIED_AUDIT_AT: dict[tuple[int, str, str], float] = {}
_DENIED_AUDIT_LOCK = threading.Lock()


def _normalized_api_path(path: str) -> str:
    """Đường API biến thể (mã hóa %, gạch đôi, hoa thường, toàn giác,
    dấu tổ hợp, ;params, đoạn . / ..) về dạng chuẩn để xét trái quyền:
    so nguyên văn thì /api/invoices/ hay /api/%75sers trả 404 không
    dấu vết, trong khi đường chuẩn bị chặn và ghi nhật ký (vòng 207).
    Chỉ dùng để xét quyền/nhật ký, định tuyến vẫn theo đường gốc."""
    text = str(path or "")
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    segments: list[str] = []
    for segment in text.replace("\\", "/").split("/"):
        segment = segment.split(";")[0].strip().lower()
        segment = "".join(
            ch for ch in unicodedata.normalize("NFD", segment)
            if unicodedata.category(ch) not in {"Mn", "Me", "Cf"})
        segment = unicodedata.normalize("NFKC", segment)
        if segment in {"", "."}:
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    return "/" + "/".join(segments)


def _path_is(normalized: str, prefix: str) -> bool:
    return normalized == prefix or normalized.startswith(prefix + "/")


_KNOWN_API_RESOURCES = {
    "dashboard", "members", "plans", "promotions", "subscriptions",
    "invoices", "payments", "checkins", "face-events", "expenses",
    "trainers", "pt-sessions", "classes", "class-bookings", "products",
    "sales", "users", "audit-logs", "reports", "backup", "vietqr",
    "day-tickets",
    "settings", "data", "device-info", "dahahi", "shutdown",
    "notifications", "login", "logout", "webhooks", "lan-device",
    "setup", "update", "lan-device",
    "setup", "update",
}


def _denied_audit_bucket(path: str) -> str:
    """Gom đường trái quyền về nhóm cố định để đổi hậu tố tùy ý không
    lách được giới hạn một dòng/phút và không ghi URL khổng lồ vào DB.
    Mỗi tài nguyên đã biết một nhóm riêng: gộp mọi đường lạ vào
    /api/other thì PT thử members/plans/shutdown trong một phút chỉ
    còn một dòng, admin không thấy lần thử đóng cửa (vòng 207)."""
    normalized = _normalized_api_path(path)
    parts = normalized.split("/")
    if len(parts) >= 3 and parts[1] == "api":
        resource = parts[2]
        sub = parts[3] if len(parts) > 3 else ""
        if resource == "settings":
            return (f"/api/settings/{sub}" if sub in {"vietqr", "dahahi"}
                    else "/api/settings")
        if resource == "data":
            return (f"/api/data/{sub}" if sub in {"health", "optimize"}
                    else "/api/data")
        if resource == "reports":
            return "/api/reports/export" if sub == "export" else "/api/reports"
        if resource == "vietqr":
            return "/api/vietqr/status" if sub == "status" else "/api/vietqr"
        if resource == "dahahi":
            return (f"/api/dahahi/{sub}" if sub in {"sync", "import"}
                    else "/api/dahahi")
        if resource in _KNOWN_API_RESOURCES:
            return f"/api/{resource}"
    return "/api/other"


def _sensitive_denied(user: dict, normalized: str) -> bool:
    """Đường nhạy cảm với vai trò này (dù biến thể/404/405) phải có
    dấu vết như đường chuẩn bị chặn (vòng 207)."""
    role = user.get("role")
    if role == "trainer" and (
            any(_path_is(normalized, prefix) for prefix in (
                "/api/invoices", "/api/payments", "/api/reports",
                "/api/expenses", "/api/sales", "/api/products",
                "/api/backup", "/api/vietqr", "/api/device-info",
                "/api/day-tickets", "/api/lan-device", "/api/update",
                "/api/data/health", "/api/data/optimize"))
            or _path_is(normalized, "/api/users")
            or _path_is(normalized, "/api/audit-logs")):
        return True
    if role != "admin" and any(_path_is(normalized, prefix) for prefix in (
            "/api/users", "/api/audit-logs", "/api/expenses",
            "/api/backup", "/api/data/health", "/api/data/optimize",
            "/api/update")):
        return True
    return False


def _audit_access_denied(
        user: dict, path: str, conn=None,
        action: str = "access_denied") -> None:
    """Truy cập trái quyền vào đường nhạy cảm phải có dấu vết cho admin,
    nhưng bấm lặp lại không được spam nhật ký: mỗi tài khoản + nhóm
    đường chỉ ghi một dòng mỗi phút.

    Xét/ghi dưới khóa ghi như mọi đường ghi, trước khóa chống spam:
    lượt GET giữ khóa chống spam trong lúc ghi DB chờ khóa SQLite của
    route ghi, route ghi lại chờ khóa chống spam là kẹt tới
    busy_timeout và mất dòng audit GET. Đang đóng cửa/đã đóng cửa thì
    bỏ ghi phụ sau sao lưu đóng cửa và không tiêu dấu chống spam."""
    user_id = user.get("id")
    if user_id is None:
        return
    now = time.time()
    bucket = _denied_audit_bucket(path)
    key = (int(user_id), action, bucket)

    def write_denied(audit_conn) -> None:
        # Giữ khóa chống spam suốt lúc ghi: lượt song song chỉ bị chống
        # spam sau khi lượt đầu ghi thành công; lượt đầu lỗi thì lượt
        # sau ghi lại được, không bị nuốt khi chưa biết kết quả.
        with _DENIED_AUDIT_LOCK:
            last = _DENIED_AUDIT_AT.get(key, 0)
            if isinstance(last, (int, float)) and 0 <= now - last < 60:
                return
            if len(_DENIED_AUDIT_AT) > 1000:
                for stale in [k for k, stamp in _DENIED_AUDIT_AT.items()
                              if not isinstance(stamp, (int, float))
                              or not 0 <= now - stamp < 60]:
                    _DENIED_AUDIT_AT.pop(stale, None)
            username = services._variant_text(
                services._audit_text(user.get("username"), 128))
            role = services._canonical_role(
                user.get("role")) or services._audit_text(
                user.get("role"), 32)
            if action == "settings_change_denied":
                detail = f"Tài khoản {username} thử đổi cài đặt {bucket}"
            else:
                detail = (
                    f"Tài khoản {username} ({role}) bị chặn truy cập {bucket}")
            # Chống spam trong bộ nhớ chỉ đỡ một tiến trình: bản app
            # kia vừa ghi cùng dòng trong một phút thì nhật ký DB là
            # sổ chung, không ghi trùng (vòng 228).
            try:
                row = audit_conn.execute(
                    "SELECT created_at FROM audit_logs"
                    " WHERE user_id = ? AND action = ? AND detail = ?"
                    " ORDER BY id DESC LIMIT 1",
                    (int(user_id), action, detail)).fetchone()
            except Exception:
                row = None
            if row is not None:
                moment = services._stored_moment(row[0])
                if moment is not None:
                    age = now - moment.timestamp()
                    if 0 <= age < 60:
                        _DENIED_AUDIT_AT[key] = now - age
                        return
            _DENIED_AUDIT_AT[key] = now
            try:
                services.audit(audit_conn, int(user_id), action, detail)
                audit_conn.commit()
            except Exception:
                # Ghi nhật ký lỗi (DB bận) mà giữ dấu chống spam thì dấu
                # vết trái quyền mất hẳn và 60 giây sau vẫn bị nuốt: bỏ
                # dấu để lần trái quyền kế tiếp ghi lại được.
                if _DENIED_AUDIT_AT.get(key) == now:
                    _DENIED_AUDIT_AT.pop(key, None)

    def write_under_lock(audit_conn) -> None:
        # Xét đóng cửa + ghi audit nguyên tử dưới khóa ghi SQLite:
        # chỉ xét rồi ghi rời nhau thì bản app khác đóng cửa + sao
        # lưu chen giữa hai bước, audit vẫn ghi sau sao lưu (vòng
        # 228). Connection đã trong giao dịch của route ghi thì giao
        # dịch đó đã giữ khóa từ lúc xét quyền.
        began = False
        if not audit_conn.in_transaction:
            try:
                audit_conn.execute("BEGIN IMMEDIATE")
                began = True
            except Exception:
                return
        try:
            if services._shop_closed(audit_conn):
                return
            write_denied(audit_conn)
        finally:
            if began and audit_conn.in_transaction:
                audit_conn.rollback()

    with services.write_lock():
        if _CLOSING.is_set():
            return
        if conn is not None:
            write_under_lock(conn)
        else:
            with db_session() as audit_conn:
                write_under_lock(audit_conn)

def get_token_user(token: str, conn=None) -> dict | None:
    """Trả về user của token còn hạn; token hết hạn thì xóa và trả None.

    Vai trò/trạng thái tra cứu mới từ DB mỗi lần dùng: đổi quyền, khóa tài
    khoản hay đổi mật khẩu thì phiên cũ bị đá ra ngay, không chờ hết 24 giờ.
    """
    with _TOKENS_LOCK:
        entry = TOKENS.get(token)
    if entry is None or not isinstance(entry, dict) or "user_id" not in entry:
        _pop_token(token, entry if isinstance(entry, dict) else None)
        return None
    created_at = _token_created_at(entry)
    # Token ghi giờ tạo ở tương lai (đồng hồ máy lùi) không được sống
    # mãi vì tuổi token âm không bao giờ vượt hạn 24 giờ.
    if (
        created_at is None
        or time.time() - created_at > TOKEN_TTL_SECONDS
        or created_at - time.time() > 60
    ):
        _pop_token(token, entry)
        return None
    try:
        if conn is not None:
            # Đọc trên chính connection đang giữ BEGIN IMMEDIATE của route
            # ghi: hạ quyền chưa commit ở bản app kia phải chờ khóa này,
            # không xét quyền cũ rồi ghi sau khi hạ quyền đã commit.
            row = conn.execute(
                "SELECT * FROM users WHERE id = ?", (entry["user_id"],)).fetchone()
        else:
            with db_session() as read_conn:
                row = read_conn.execute(
                    "SELECT * FROM users WHERE id = ?", (entry["user_id"],)).fetchone()
    except Exception:
        return None
    # Role lạ/khóa tài khoản/session_version rác trong DB: phiên chết
    # ngay, không fail-open kiểu nhân viên và không vỡ 500 khi ép int.
    if (
        row is None
        or not services._user_is_active(row["is_active"])
        or not services._canonical_role(row["role"])
    ):
        _pop_token(token, entry)
        return None
    current_version = (
        services._safe_version(row["session_version"])
        if "session_version" in row.keys() else 0)
    if current_version < 0 or current_version != services._safe_version(
            entry.get("session_version")):
        _pop_token(token, entry)
        return None
    raw = dict(row)
    raw.pop("password_hash", None)
    raw.pop("session_version", None)
    user = services._public_user(raw)
    user["is_active"] = 1
    return user


def json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def local_ips() -> list[str]:
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip not in ips and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    if not ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("8.8.8.8", 80))
                ip = sock.getsockname()[0]
                if ip not in ips:
                    ips.append(ip)
        except OSError:
            pass
    return ips or ["127.0.0.1"]


def _bearer_token(header: str) -> str:
    """Scheme Authorization không phân biệt hoa thường theo HTTP;
    dấu ngăn scheme/token có thể là tab như khoảng trắng."""
    parts = str(header or "").strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1].strip()


def _cookie_tokens(header: str) -> list[str]:
    """Mọi cookie qlgym_token trình duyệt gửi (trùng tên do khác
    path): lấy cái cuối thì cookie hỏng che mất phiên còn tốt."""
    tokens = []
    for part in str(header or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "qlgym_token" and value.strip():
            tokens.append(value.strip())
    return tokens


def _host_allowed(host_header: str) -> bool:
    """App chỉ chạy local/LAN: Host tên miền công cộng là dấu hiệu DNS
    rebinding (web lạ trỏ tên miền về 127.0.0.1 rồi đọc ảnh mặt bằng
    cookie / POST giả lượt quét). Chỉ nhận localhost, tên máy trong LAN
    (một nhãn hoặc .local) và IP không phải IP công cộng."""
    host = str(host_header or "").strip().lower()
    if not host or any(ch.isspace() or ord(ch) < 32 for ch in host):
        return False
    if host.startswith("["):
        hostname = host[1:].partition("]")[0]
    else:
        hostname = host.rpartition(":")[0] if host.count(":") == 1 else host
    hostname = hostname.rstrip(".")
    if not hostname:
        return False
    try:
        return not ipaddress.ip_address(hostname).is_global
    except ValueError:
        pass
    if hostname == "localhost" or hostname.endswith(".local") or "." not in hostname:
        return bool(re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", hostname))
    return False


def _origin_allowed(origin_header: str, host_header: str) -> bool:
    """Trình duyệt luôn gửi Origin ở POST: Origin khác Host là web lạ
    đang POST chéo vào app (giả quét mặt, khóa đăng nhập admin). Máy
    quét/SePay gọi máy-máy không gửi Origin nên vẫn qua."""
    origin = str(origin_header or "").strip()
    if not origin:
        return True
    parsed = urlparse(origin)
    return (
        parsed.scheme in {"http", "https"}
        and bool(parsed.netloc)
        and parsed.netloc.lower() == str(host_header or "").strip().lower()
    )


def faces_dir() -> Path:
    """Thư mục ảnh mặt cạnh DB thật (QLGYM_DB/QLGYM_DATA_DIR/%APPDATA%),
    không phải data/ cạnh file cài: bản đóng gói lưu ảnh ở thư mục
    dữ liệu người dùng, lấy sai thư mục là hồ sơ vỡ ảnh."""
    db_path = Path(os.environ.get("QLGYM_DB", "").strip()
                   or default_db_path())
    return (db_path.resolve().parent / "faces").resolve()


class QLGymHandler(BaseHTTPRequestHandler):
    server_version = "QLGym/0.1"

    def log_message(self, format: str, *args: object) -> None:
        return

    def send_json(self, payload: object, status: int = 200, headers: dict | None = None) -> None:
        body = json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        # Phiên cũ chỉ có token trong localStorage: gắn cookie kèm theo để
        # <img src="/faces/..."> (không gửi được Authorization) vẫn xem được
        # ảnh mặt sau khi /faces bắt đăng nhập. Token sai thì get_token_user
        # ở đường /faces tự loại, cookie này không tự cấp quyền gì thêm.
        token = _bearer_token(self.headers.get("Authorization", ""))
        if not (headers or {}).get("Set-Cookie") and token:
            cookie_tokens = _cookie_tokens(self.headers.get("Cookie", ""))
            # Cookie cũ hỏng/khác phiên (máy dùng chung, phiên trước đã đăng
            # xuất) không được chặn gắn cookie của phiên hiện tại; ngược lại
            # Bearer hỏng cũng không được ghi đè cookie đang tốt.
            if token and token not in cookie_tokens and get_token_user(token) is not None:
                self.send_header(
                    "Set-Cookie",
                    f"qlgym_token={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL_SECONDS}",
                )
        self.end_headers()
        self.wfile.write(body)

    def send_jpeg(self, body: bytes) -> None:
        """Một khung hình trực tiếp từ máy quét: không cache, chỉ
        phiên đăng nhập (Bearer hoặc cookie cho thẻ <img>) xem được."""
        self.send_response(200)
        self.send_header("Content-Type",
                         "image/png" if body.startswith(b"\x89PNG")
                         else "image/jpeg")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_csv(self, filename: str, rows: list[dict], fieldnames: list[str] | None = None) -> None:
        import csv
        import io

        output = io.StringIO()
        # Chưa có dữ liệu vẫn phải có dòng tiêu đề cột: file chỉ có BOM
        # thì Excel mở ra trống trơn, không biết file xuất loại gì.
        columns = fieldnames or (list(rows[0].keys()) if rows else [])
        if columns:
            # Ô bắt đầu bằng =,+,-,@ mở bằng Excel sẽ chạy như công thức
            # (tên hội viên/ghi chú do người nhập): chèn dấu ' phía trước
            # để Excel hiểu là chữ. Số âm thật là kiểu số, không bị đụng.
            def _safe(value: object) -> object:
                # Dữ liệu đời cũ có thể là bytes/None/bool: xuất nguyên
                # văn thành b'...'/"" /True trong file, lễ tân đọc sai.
                if value is None:
                    return ""
                if isinstance(value, bool):
                    return 1 if value else 0
                # Kiểu đời cũ Decimal/date/datetime/memoryview xuất
                # nguyên văn thành 300000.00/<memory at ...>: Excel
                # đọc sai tiền hoặc mất nội dung ô.
                from datetime import date as _date, datetime as _datetime
                from decimal import Decimal as _Decimal

                if isinstance(value, _Decimal):
                    if not value.is_finite():
                        return ""
                    return int(value) if value == value.to_integral_value() else format(value.normalize(), "f")
                if isinstance(value, _datetime):
                    return value.strftime("%Y-%m-%d %H:%M:%S")
                if isinstance(value, _date):
                    return value.isoformat()
                if isinstance(value, memoryview):
                    value = value.tobytes()
                if isinstance(value, float):
                    # NaN/Infinity đời cũ xuất nguyên văn thành chữ nan/inf
                    # Excel đọc sai; số thực nguyên (300000.0) hiện thừa .0.
                    import math

                    if not math.isfinite(value):
                        return ""
                    if value.is_integer():
                        return int(value)
                if isinstance(value, (dict, list, tuple, set, frozenset)):
                    # Container đời cũ xuất repr Python ({'a': 1}) Excel
                    # đọc sai: xuất JSON như dữ liệu có cấu trúc thật.
                    # Khóa hỗn hợp số/chữ/tuple làm json sort_keys vỡ
                    # TypeError cả file xuất: khóa về chữ trước.
                    import json as _json

                    def _jsonable(item: object,
                                  _active: frozenset = frozenset()
                                  ) -> object:
                        # Container tự tham chiếu làm đệ quy vô hạn
                        # vỡ cả file xuất: vòng lặp về chuỗi rỗng.
                        if isinstance(item, (dict, list, tuple, set, frozenset)):
                            if id(item) in _active:
                                return ""
                            _active = _active | {id(item)}
                        if isinstance(item, dict):
                            return {str(k): _jsonable(v, _active)
                                    for k, v in item.items()}
                        if isinstance(item, (list, tuple)):
                            return [_jsonable(v, _active) for v in item]
                        if isinstance(item, (set, frozenset)):
                            return [_jsonable(v, _active) for v in
                                    sorted(item, key=repr)]
                        if isinstance(item, float):
                            import math as _math

                            if not _math.isfinite(item):
                                return ""
                            return int(item) if item.is_integer() else item
                        if isinstance(item, _Decimal):
                            # Decimal lồng nhau xuất chuỗi
                            # "300000.00" trong JSON như ô cấp trên
                            # đã về số nguyên: cùng một số tiền.
                            if not item.is_finite():
                                return ""
                            return (int(item)
                                    if item == item.to_integral_value()
                                    else float(item))
                        if isinstance(item, _datetime):
                            return item.strftime("%Y-%m-%d %H:%M:%S")
                        if isinstance(item, _date):
                            return item.isoformat()
                        if isinstance(item, memoryview):
                            item = item.tobytes()
                        if isinstance(item, (bytes, bytearray)):
                            return bytes(item).decode(
                                "utf-8", errors="ignore")
                        return item

                    value = _json.dumps(
                        _jsonable(value), ensure_ascii=False,
                        sort_keys=True, default=str)
                if isinstance(value, (bytes, bytearray)):
                    value = bytes(value).decode("utf-8", errors="ignore")
                if isinstance(value, str):
                    # NUL/surrogate lẻ trong dữ liệu cũ làm Excel cắt ô
                    # hoặc vỡ UnicodeEncodeError cả file xuất. Ký tự
                    # điều khiển/DEL và bidi đảo chữ giữa ô cũng phải
                    # bỏ (giữ tab/xuống dòng của ghi chú và ký tự định
                    # dạng vô hình khác như vòng 76 đã trung hòa).
                    import unicodedata as _ud

                    value = "".join(
                        ch for index, ch in enumerate(value)
                        if not 0xD800 <= ord(ch) <= 0xDFFF
                        and (ch in "\t\n\r"
                             or (_ud.category(ch) != "Cc"
                                 and (index == 0
                                      or (not "\u202a" <= ch <= "\u202e"
                                          and not "\u2066" <= ch <= "\u2069")))))
                    # Kể cả ký tự định dạng vô hình (zero-width, soft
                    # hyphen, word joiner, bidi, dấu kết hợp...) trước
                    # dấu công thức: Excel vẫn có thể hiểu ô là công thức.
                    # Dấu toàn giác (＝/＋/－/＠) và dấu trừ Unicode cũng
                    # phải trung hòa như dấu ASCII.
                    import unicodedata

                    stripped = value
                    while stripped and (
                        stripped[0].isspace()
                        or ord(stripped[0]) < 32
                        or ord(stripped[0]) == 127
                        # Ký tự filler/braille blank nhìn như khoảng
                        # trắng nhưng category Lo/So: Excel bỏ qua
                        # rồi vẫn hiểu phần sau là công thức.
                        or stripped[0] in "\u115f\u1160\u11a7\u2800\u3164\uffa0\ufffc"
                        or unicodedata.category(stripped[0])
                        in ("Cf", "Mn", "Me", "Zs", "Zl", "Zp", "Cn",
                            # Ký tự private-use không có glyph chuẩn,
                            # font thiếu hiện như khoảng trắng.
                            "Co")
                    ):
                        stripped = stripped[1:]
                    first = unicodedata.normalize("NFKC", stripped[:1])
                    if first in ("=", "+", "-", "@", "|", "%", "−"):
                        return "'" + value
                    # Excel locale dấu chấm phẩy/tab tách ô theo ;/tab:
                    # ghi chú "x;=cmd" thành ô thứ hai bắt đầu bằng
                    # công thức dù ô gốc không bắt đầu bằng dấu công
                    # thức (vòng 211).
                    # Xuống dòng/|/chấm phẩy toàn giác/phân đoạn
                    # Unicode trong ghi chú cũng tách đoạn như ;/tab
                    # ở công cụ đọc CSV khác (vòng 226).
                    for segment in re.split(
                            r"[;\t\r\n|\uff1b\u2028\u2029]", value)[1:]:
                        seg = segment
                        while seg and (
                            seg[0].isspace() or ord(seg[0]) < 32
                            or ord(seg[0]) == 127
                            or seg[0] in "\u115f\u1160\u11a7\u2800\u3164\uffa0\ufffc"
                            or unicodedata.category(seg[0])
                            in ("Cf", "Mn", "Me", "Zs", "Zl", "Zp",
                                "Cn", "Co")
                        ):
                            seg = seg[1:]
                        seg_first = unicodedata.normalize(
                            "NFKC", seg[:1])
                        if seg_first in ("=", "+", "-", "@", "|", "%",
                                         "−"):
                            return "'" + value
                return value

            # Tiêu đề cột cũng là ô Excel đọc: cột đời cũ tên "=cmd"
            # chạy như công thức như ô dữ liệu; dữ liệu vẫn theo cột
            # gốc, chỉ tên hiện trong file được trung hòa (vòng 211).
            safe_columns = [str(_safe(column)) for column in columns]
            # Hai cột trùng tên sau trung hòa ("=a" và "'=a") qua
            # DictWriter làm mất dữ liệu cột đầu (vòng 226): ghi
            # theo vị trí cột thay vì theo tên.
            writer = csv.writer(output)
            writer.writerow(safe_columns)
            writer.writerows(
                [_safe(row.get(column, "")) for column in columns]
                for row in rows)
        body = ("\ufeff" + output.getvalue()).encode(
            "utf-8", errors="ignore")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self, allow_list: bool = False) -> dict | list:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            raise services.GymError("Dữ liệu gửi lên không hợp lệ")
        if length <= 0:
            return {}
        if length > 5_000_000:
            raise services.GymError("Dữ liệu gửi lên quá lớn")
        raw = self.rfile.read(length)
        try:
            # json.loads(bytes) tự nhận BOM/UTF-16; webhook còn có thể
            # gửi JSON bọc trong chuỗi (double-encoded).
            data = json.loads(raw or b"{}")
            if allow_list and isinstance(data, str):
                data = json.loads(data.strip().lstrip("\ufeff"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise services.GymError("Dữ liệu gửi lên không hợp lệ")
        # JSON lồng hàng nghìn tầng qua được json.loads nhưng vỡ
        # RecursionError ở khâu xử lý/ghi payload phía sau (500): chặn
        # độ sâu ngay tại cửa, payload thật của app/máy quét nông hơn nhiều.
        stack = [(data, 0)]
        while stack:
            node, depth = stack.pop()
            if depth > 100:
                raise services.GymError("Dữ liệu gửi lên không hợp lệ")
            if isinstance(node, dict):
                stack.extend((value, depth + 1) for value in node.values())
            elif isinstance(node, list):
                stack.extend((value, depth + 1) for value in node)
        if isinstance(data, dict):
            return data
        # Webhook SePay có thể gửi 1 danh sách giao dịch: chỉ cho list qua
        # ở đường đó, các đường khác vẫn chỉ nhận object để khỏi vỡ 500.
        if allow_list and isinstance(data, list):
            return data
        return {}

    def current_user(self) -> dict | None:
        token = _bearer_token(self.headers.get("Authorization", ""))
        return get_token_user(token) if token else None

    def require_user(self) -> dict:
        user = self.current_user()
        if user is None:
            raise PermissionError("Chưa đăng nhập")
        return user

    def _request_allowed(self, allow_public_host: bool = False) -> bool:
        # Webhook SePay gọi từ internet qua tunnel/tên miền công cộng nên
        # Host của nó không phải Host LAN; đường đó đã có token xác thực
        # riêng và Origin chéo vẫn bị chặn ở handle_write.
        if allow_public_host:
            return True
        if not _host_allowed(self.headers.get("Host", "")):
            self.send_json({"error": "Host không hợp lệ"}, 403)
            return False
        return True

    def do_GET(self) -> None:
        if not self._request_allowed():
            return
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            if path.startswith("/api/"):
                self.handle_api_get(path, query)
            else:
                self.serve_static(path)
        except PermissionError as exc:
            self.send_json({"error": str(exc)}, 401)
        except services.GymError as exc:
            self.send_json({"error": str(exc)}, 400)
        except (ValueError, TypeError):
            # Dữ liệu sai kiểu (số thành chữ, null thay số...) báo 400 rõ ràng, không 500.
            self.send_json({"error": "Dữ liệu nhập không hợp lệ, kiểm tra lại số và ngày tháng"}, 400)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                self.send_json({"error": "Dữ liệu đang bận, thử lại sau"}, 503)
            else:
                print(f"Lỗi hệ thống: {exc!r}", file=sys.stderr); self.send_json({"error": "Lỗi hệ thống, thử lại sau"}, 500)
        except Exception as exc:  # pragma: no cover - server guard
            print(f"Lỗi hệ thống: {exc!r}", file=sys.stderr); self.send_json({"error": "Lỗi hệ thống, thử lại sau"}, 500)

    def do_POST(self) -> None:
        self.handle_write("POST")

    def do_PUT(self) -> None:
        self.handle_write("PUT")

    def do_DELETE(self) -> None:
        self.handle_write("DELETE")

    def _method_not_allowed(self) -> None:
        if self._request_allowed():
            # PATCH/HEAD vào đường nhạy cảm trái quyền cũng phải có
            # dấu vết như GET/POST bị chặn, không chỉ trả 405 lặng lẽ.
            # PATCH là ý định ghi: PT ghi mọi đường (trừ điểm danh vẫn
            # chỉ POST), nhân viên ghi cài đặt/xóa phiếu thu/đơn bán
            # đều trái quyền như PUT/DELETE chuẩn (vòng 222). HEAD/
            # OPTIONS chỉ xét đường nhạy cảm như cũ.
            user = self.current_user()
            path = urlparse(self.path).path
            normalized = _normalized_api_path(path)
            if user is not None:
                role = user.get("role")
                patch_denied = self.command == "PATCH" and (
                    (role == "trainer" and _path_is(normalized, "/api")
                     and not _path_is(normalized, "/api/login")
                     and not _path_is(normalized, "/api/logout"))
                    or (role != "admin" and (
                        _path_is(normalized, "/api/settings")
                        or re.fullmatch(
                            r"/api/(?:payments|sales)/\d+", normalized))))
                if patch_denied or _sensitive_denied(user, normalized):
                    _audit_access_denied(
                        user, path,
                        action=("settings_change_denied"
                                if _path_is(normalized, "/api/settings")
                                and role != "admin"
                                else "access_denied"))
            self.send_json({"error": "Phương thức không được hỗ trợ"}, 405)

    do_HEAD = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_OPTIONS = _method_not_allowed

    def handle_write(self, method: str) -> None:
        parsed = urlparse(self.path)
        if not self._request_allowed(
                allow_public_host=(method == "POST"
                                   and parsed.path == "/api/webhooks/sepay")):
            return
        if not _origin_allowed(self.headers.get("Origin", ""), self.headers.get("Host", "")):
            self.send_json({"error": "Nguồn gửi không hợp lệ"}, 403)
            return
        try:
            path = parsed.path
            payload = self.read_json(allow_list=(path == "/api/webhooks/sepay")) if method in {"POST", "PUT"} else {}
            if path == "/api/webhooks/sepay" and method == "POST":
                # SePay cấu hình xác thực webhook theo nhiều kiểu header:
                # X-Webhook-Token, X-Webhook-Secret, X-Secret-Token,
                # X-Api-Key, Authorization Apikey/Bearer/Token; mã cũng
                # có thể nằm trên query của URL webhook (?token=...).
                webhook_token = (self.headers.get("X-Webhook-Token")
                                 or self.headers.get("X-Webhook-Secret")
                                 or self.headers.get("X-Secret-Token")
                                 or self.headers.get("X-Api-Key") or "")
                if not webhook_token:
                    auth = self.headers.get("Authorization", "").strip()
                    scheme, _, credential = auth.partition(" ")
                    if scheme.lower() in {"apikey", "bearer", "token"} and credential.strip():
                        webhook_token = credential.strip()
                if not webhook_token:
                    query = parse_qs(parsed.query)
                    for key in ("token", "api_key", "apiKey"):
                        values = query.get(key) or []
                        if values and values[0].strip():
                            webhook_token = values[0].strip()
                            break
                with db_session() as conn:
                    result = services.apply_sepay_webhook(conn, payload, webhook_token)
                self.send_json(result)
                return
            if path == "/api/logout" and method == "POST":
                # Hủy cả token Bearer lẫn token cookie: chỉ gửi cookie mà
                # đăng xuất xong token cũ vẫn dùng được là phiên chưa chết.
                # Qua khóa ghi như mọi route ghi: đăng xuất không được chen
                # vào giữa lúc thao tác của chính phiên đó đang xếp hàng/
                # đang ghi, thứ tự phải rõ ràng một trong hai chạy trước.
                bearer = _bearer_token(self.headers.get("Authorization", ""))
                with services.write_lock():
                    logout_user = get_token_user(bearer) if bearer else None
                    _pop_token(bearer)
                    for cookie_token in _cookie_tokens(
                            self.headers.get("Cookie", "")):
                        if logout_user is None:
                            logout_user = get_token_user(cookie_token)
                        _pop_token(cookie_token)
                    if logout_user is not None and not _CLOSING.is_set():
                        try:
                            with db_session() as conn:
                                # Bản app khác đã đóng cửa/sao lưu:
                                # đăng xuất vẫn hủy phiên, không ghi
                                # audit sau sao lưu đóng cửa. Xét+ghi
                                # dưới BEGIN IMMEDIATE để đóng cửa
                                # không chen giữa hai bước (vòng 228).
                                conn.execute("BEGIN IMMEDIATE")
                                try:
                                    if not services._shop_closed(conn):
                                        services.audit(
                                            conn, int(logout_user["id"]), "logout",
                                            f"Đăng xuất: {logout_user.get('username')}")
                                        conn.commit()
                                    elif conn.in_transaction:
                                        conn.rollback()
                                except BaseException:
                                    if conn.in_transaction:
                                        conn.rollback()
                                    raise
                        except Exception:
                            pass
                self.send_json(
                    {"ok": True},
                    headers={"Set-Cookie": "qlgym_token=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"},
                )
                return
            if path == "/api/setup" and method == "POST":
                if _CLOSING.is_set():
                    raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
                password = payload.get("password", "")
                confirm = payload.get("confirm_password", "")
                if not isinstance(password, str) or len(password) < 8:
                    raise services.GymError(
                        "Mật khẩu quản trị cần ít nhất 8 ký tự")
                if password != confirm:
                    raise services.GymError("Mật khẩu nhập lại không khớp")
                with services.write_lock():
                    with db_session() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            if not _needs_first_setup(conn):
                                raise services.GymError(
                                    "App đã có tài khoản quản trị")
                            conn.execute(
                                "INSERT INTO users(username, password_hash,"
                                " full_name, role, is_active) VALUES"
                                " ('admin', ?, 'Quản trị viên', 'admin', 1)",
                                (hash_password(password),))
                            conn.execute(
                                "INSERT INTO app_settings(key, value)"
                                " VALUES('first_run_pending', '0')"
                                " ON CONFLICT(key) DO UPDATE SET"
                                " value = '0'")
                            services.audit(
                                conn, None, "first_setup",
                                "Tạo mật khẩu quản trị lần đầu")
                            conn.commit()
                        except BaseException:
                            if conn.in_transaction:
                                conn.rollback()
                            raise
                self.send_json({"ok": True})
                return
            if path == "/api/login" and method == "POST":
                if _CLOSING.is_set():
                    raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
                payload = services._canonical_payload(
                    payload, ("username", "password"))
                with db_session() as conn:
                    user = services.authenticate(conn, payload.get("username", ""), payload.get("password", ""))
                # Version tại thời điểm xác thực: đọc lại sau có thể vớ
                # version mới của mật khẩu vừa đổi, token cũ vẫn sống.
                session_version = int(user.pop("_session_version", 0) or 0)
                _prune_expired_tokens()
                token = secrets.token_urlsafe(32)
                # Cấp token nguyên tử với đóng cửa: route đóng cửa đặt cờ
                # trong write_lock, bản app kia đóng cửa phải chờ khóa
                # ghi SQLite ở đây, nên không cấp phiên sau khi đã đóng.
                with services.write_lock():
                    if _CLOSING.is_set():
                        raise services.GymError(
                            "Đang đóng cửa, không nhận thao tác mới")
                    with db_session() as conn:
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            if services._shop_closed(conn):
                                raise services.GymError(
                                    "Đang đóng cửa, không nhận thao tác mới")
                            with _TOKENS_LOCK:
                                TOKENS[token] = {
                                    "user_id": user["id"],
                                    "session_version": session_version,
                                    "created_at": time.time(),
                                }
                        finally:
                            if conn.in_transaction:
                                conn.rollback()
                self.send_json(
                    {"token": token, "user": user},
                    headers={
                        "Set-Cookie": f"qlgym_token={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={TOKEN_TTL_SECONDS}"
                    },
                )
                return
            device_token = os.environ.get("QLGYM_FACE_TOKEN", "")
            client_ip = self.client_address[0] if self.client_address else ""
            try:
                client_is_local = ipaddress.ip_address(client_ip).is_private or ipaddress.ip_address(client_ip).is_loopback
            except ValueError:
                client_is_local = False
            bearer = _bearer_token(self.headers.get("Authorization", ""))
            if path == "/api/face-events" and method == "POST" and (
                (device_token and services._token_equals(self.headers.get("X-Device-Token", ""), device_token))
                or (not device_token and client_is_local)
            ):
                user = {"id": None, "role": "device"}
            else:
                user = self.require_user()
            # Mọi thao tác ghi xét lại cờ đóng cửa + phiên/quyền ngay trong
            # khóa ghi và giữ khóa suốt route: request đã qua kiểm tra đầu
            # mà phải xếp hàng chờ khóa thì đóng cửa/hạ quyền/khóa tài
            # khoản chạy trước phải chặn được nó, không ghi theo quyền cũ.
            # Đồng bộ/nhập DAHAHI chạy lâu (tải mạng/lô nhiều lượt) nên chỉ
            # xét lại rồi nhả khóa; từng lượt nhập vẫn qua khóa ghi riêng
            # và xét lại đóng cửa/cài đặt/phiên trong khóa của lượt đó.
            if path in {"/api/dahahi/sync", "/api/dahahi/import",
                        "/api/lan-device/scan",
                        "/api/update/install"} and method == "POST":
                with services.write_lock():
                    if _CLOSING.is_set():
                        raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
                    fresh_user = get_token_user(bearer)
                    if fresh_user is None:
                        raise PermissionError("Chưa đăng nhập")
                    user = fresh_user
                with db_session() as conn:
                    result = self.route_write(
                        conn, method, path, payload, user, bearer=bearer,
                        client_ip=client_ip)
            else:
                with services.write_lock():
                    if _CLOSING.is_set() and path != "/api/shutdown":
                        raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
                    with db_session() as conn:
                        # BEGIN IMMEDIATE trước khi xét lại phiên/quyền:
                        # hạ quyền chưa commit ở bản app kia giữ khóa ghi
                        # SQLite, route này phải chờ rồi đọc quyền mới;
                        # xét quyền trên connection đọc riêng trước khi
                        # chờ khóa thì vẫn ghi theo quyền cũ sau khi hạ
                        # quyền đã commit.
                        try:
                            conn.execute("BEGIN IMMEDIATE")
                        except sqlite3.OperationalError as exc:
                            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                                raise services.GymError(
                                    "Dữ liệu đang bận (có thể một bản QLGym khác đang ghi), thử lại sau") from exc
                            raise
                        try:
                            if path != "/api/shutdown" and services._shop_closed(conn):
                                raise services.GymError(
                                    "Đang đóng cửa, không nhận thao tác mới")
                            if user.get("role") != "device":
                                fresh_user = get_token_user(bearer, conn=conn)
                                if fresh_user is None:
                                    raise PermissionError("Chưa đăng nhập")
                                user = fresh_user
                            result = self.route_write(
                                conn, method, path, payload, user,
                                bearer=bearer, client_ip=client_ip)
                        except PermissionError:
                            # Nhật ký truy cập trái quyền ghi trong route
                            # phải được giữ lại, không rollback mất dấu vết.
                            if conn.in_transaction:
                                conn.commit()
                            raise
                        except BaseException:
                            if conn.in_transaction:
                                conn.rollback()
                            raise
                        if conn.in_transaction:
                            conn.commit()
            self.send_json(result)
        except PermissionError as exc:
            self.send_json({"error": str(exc)}, 401)
        except services.GymError as exc:
            self.send_json({"error": str(exc)}, 400)
        except (ValueError, TypeError):
            # Dữ liệu sai kiểu (số thành chữ, null thay số...) báo 400 rõ ràng, không 500.
            self.send_json({"error": "Dữ liệu nhập không hợp lệ, kiểm tra lại số và ngày tháng"}, 400)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                self.send_json({"error": "Dữ liệu đang bận, thử lại sau"}, 503)
            else:
                print(f"Lỗi hệ thống: {exc!r}", file=sys.stderr); self.send_json({"error": "Lỗi hệ thống, thử lại sau"}, 500)
        except Exception as exc:  # pragma: no cover - server guard
            print(f"Lỗi hệ thống: {exc!r}", file=sys.stderr); self.send_json({"error": "Lỗi hệ thống, thử lại sau"}, 500)

    def _shutdown_soon(self) -> None:
        time.sleep(1)
        # Đóng nốt lượt nào lọt vào trước khi cờ đóng cửa bật, rồi mới tắt.
        try:
            with db_session() as conn:
                services.close_all_open_checkins(conn, respect_reopen=True)
        except Exception:
            pass
        self.server.shutdown()

    def handle_api_get(self, path: str, query: dict) -> None:
        if path == "/api/setup/status":
            with db_session() as conn:
                needs = _needs_first_setup(conn)
            self.send_json({"needs_setup": needs,
                            "app_version": APP_VERSION})
            return
        if path == "/api/lan-device/live-frame":
            # Hình trực tiếp từ máy quét: thẻ <img> không gửi được
            # Bearer nên nhận cả cookie đăng nhập như /faces; chưa
            # đăng nhập và PT đều bị chặn, xét lại phiên sau khi
            # lấy khung (khóa tài khoản giữa chừng không gửi hình).
            bearer = _bearer_token(self.headers.get("Authorization", ""))
            tokens = ([bearer] if bearer else []) + _cookie_tokens(
                self.headers.get("Cookie", ""))
            user = next((candidate for candidate in
                         (get_token_user(token) for token in tokens)
                         if candidate is not None), None)
            if user is None:
                raise PermissionError("Chưa đăng nhập")
            if user.get("role") == "trainer":
                _audit_access_denied(user, path)
                raise PermissionError("PT không có quyền xem hình máy quét")
            with db_session() as conn:
                frame = lan_device.fetch_live_frame(conn)
            fresh = next((candidate for candidate in
                          (get_token_user(token) for token in tokens)
                          if candidate is not None), None)
            if fresh is None or fresh.get("id") != user.get("id") \
                    or fresh.get("role") != user.get("role"):
                raise PermissionError("Chưa đăng nhập")
            if frame is None:
                self.send_json(
                    {"error": "Máy chưa cấp hình trực tiếp"}, 503)
                return
            self.send_jpeg(frame)
            return
        user = self.require_user()
        bearer = _bearer_token(self.headers.get("Authorization", ""))

        def assert_still_authorized(conn=None) -> None:
            # Đọc/generate dữ liệu có thể lâu (báo cáo, xuất CSV, sao lưu):
            # tài khoản bị khóa/hạ quyền/đổi mật khẩu giữa chừng thì không
            # gửi dữ liệu đã chuẩn bị theo quyền cũ. Vai trò đổi mà
            # session_version chưa tăng (dữ liệu cũ) cũng chặn, vì phần
            # lọc tài chính đã tính theo vai trò lúc đầu.
            fresh = get_token_user(bearer, conn=conn)
            if fresh is None or fresh.get("role") != user.get("role"):
                raise PermissionError("Chưa đăng nhập")

        def audit_sensitive_export(conn, action: str, detail: str) -> None:
            # Xuất CSV/tải sao lưu là ghi nhật ký + đưa dữ liệu ra
            # ngoài: phải qua khóa ghi và xét đóng cửa như mọi đường
            # ghi (vòng 108). Không khóa thì chen vào giữa lúc đóng
            # cửa đang check-out/sao lưu, hoặc bản app kia đóng cửa
            # xong vẫn xuất được dữ liệu theo phiên cũ.
            with services.write_lock():
                if _CLOSING.is_set():
                    raise services.GymError(
                        "Đang đóng cửa, không nhận thao tác mới")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if services._shop_closed(conn):
                        raise services.GymError(
                            "Đang đóng cửa, không nhận thao tác mới")
                    assert_still_authorized(conn)
                    services.audit(conn, int(user["id"]), action, detail)
                    conn.commit()
                except BaseException:
                    if conn.in_transaction:
                        conn.rollback()
                    raise
        normalized = _normalized_api_path(path)
        if user.get("role") == "trainer" and any(
                _path_is(normalized, prefix) for prefix in (
                    "/api/invoices", "/api/payments", "/api/reports",
                    "/api/expenses", "/api/sales", "/api/products",
                    "/api/backup", "/api/vietqr", "/api/day-tickets",
                    "/api/lan-device", "/api/update")):
            _audit_access_denied(user, path)
            raise PermissionError("PT không có quyền xem tài chính")
        if user.get("role") != "admin" and any(
                _path_is(normalized, prefix) for prefix in (
                    "/api/users", "/api/audit-logs", "/api/expenses",
                    "/api/backup", "/api/data/health",
                    "/api/data/optimize", "/api/update")):
            _audit_access_denied(user, path)
            raise PermissionError("Chỉ quản trị viên mới có quyền này")
        if user.get("role") == "trainer" and _path_is(
                normalized, "/api/device-info"):
            _audit_access_denied(user, path)
            raise PermissionError(
                "PT không có quyền xem thông tin kết nối máy quét")
        with db_session() as conn:
            if path == "/api/dashboard":
                result = services.strip_dashboard_financials(services.dashboard(conn), user.get("role", ""))
            elif path == "/api/members":
                result = services.list_members(conn, query.get("q", ""))
                result = services.strip_member_list_financials(result, user.get("role", ""))
            elif re.fullmatch(r"/api/members/\d+/detail", path):
                result = services.member_detail(conn, int(path.split("/")[3]))
                result = services.strip_member_detail_financials(result, user.get("role", ""))
            elif path == "/api/plans":
                result = services.list_plans(conn)
            elif path == "/api/promotions":
                result = services.list_promotions(conn)
            elif path == "/api/subscriptions":
                member_id = int(query["member_id"]) if query.get("member_id") else None
                result = services.list_subscriptions(conn, member_id)
            elif path == "/api/invoices":
                member_id = int(query["member_id"]) if query.get("member_id") else None
                result = services.list_invoices(conn, member_id)
            elif path == "/api/payments":
                result = services.list_payments(conn)
            elif path == "/api/day-tickets":
                result = services.list_day_tickets(conn, query.get("q", ""))
            elif path == "/api/checkins":
                result = services.list_checkins(conn, query.get("q", ""), query.get("date", ""))
            elif path == "/api/face-events":
                result = services.list_face_events(conn, since_id=query.get("since_id", 0))
            elif path == "/api/data/health":
                if user.get("role") != "admin":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("Chỉ quản trị viên mới xem chẩn đoán dữ liệu")
                result = database_health(conn)
            elif path == "/api/reports":
                result = services.report_summary(conn, query.get("from", ""), query.get("to", ""))
            elif path == "/api/expenses":
                result = services.list_expenses(
                    conn, query.get("from", ""), query.get("to", ""))
            elif path == "/api/trainers":
                result = services.strip_trainer_financials(services.list_trainers(conn), user.get("role", ""))
            elif path == "/api/pt-sessions":
                result = services.strip_pt_session_financials(services.list_pt_sessions(conn), user.get("role", ""))
            elif path == "/api/classes":
                result = services.list_class_sessions(conn)
            elif re.fullmatch(r"/api/classes/\d+", path):
                result = services.get_class_session(conn, int(path.split("/")[3]))
            elif path == "/api/products":
                result = services.list_products(conn)
            elif path == "/api/sales":
                result = services.list_sales(conn)
            elif path == "/api/backup":
                if user.get("role") != "admin":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("Chỉ quản trị viên mới tải bản sao lưu")
                import sqlite3
                import tempfile
                from datetime import datetime as _dt

                with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
                    tmp_path = tmp.name
                try:
                    target = sqlite3.connect(tmp_path)
                    try:
                        conn.backup(target)
                    finally:
                        target.close()
                    body = Path(tmp_path).read_bytes()
                finally:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                # Tải toàn bộ dữ liệu ra ngoài là thao tác nhạy cảm nhất:
                # xét lại quyền + đóng cửa trong khóa ghi rồi ghi nhật
                # ký kèm người tải trước khi gửi file.
                audit_sensitive_export(
                    conn, "download_backup", "Tải bản sao lưu dữ liệu")
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Disposition", f'attachment; filename="qlgym-backup-{_dt.now().strftime("%Y%m%d-%H%M%S")}.db"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif path == "/api/users":
                result = services.list_users(conn)
            elif path == "/api/audit-logs":
                result = services.list_audit_logs(conn, query.get("limit", 100))
            elif path == "/api/reports/export":
                # Loại xuất toàn giác/viết hoa/thừa khoảng trắng/chèn
                # ký tự vô hình/dấu ngăn (check-ins/check_ins) là cùng
                # loại với dạng thường như giao diện đã chuẩn hóa: gửi
                # thẳng API không bị từ chối oan, tên file theo loại chuẩn.
                import unicodedata as _ud_kind

                # Dấu tổ hợp (che\u0301ckins) cũng là cùng loại với
                # dạng thường: NFD tách dấu rồi bỏ mới nhận ra, vì
                # NFKC gộp dấu vào chữ đứng trước thành é rồi
                # [^a-z0-9] xóa luôn chữ đó thành "chckins".
                _kind_raw = "".join(
                    ch for ch in _ud_kind.normalize(
                        "NFD", str(query.get("kind", "members") or ""))
                    if _ud_kind.category(ch) not in ("Cf", "Cc", "Mn", "Me"))
                kind = re.sub(r"[^a-z0-9]", "", _ud_kind.normalize(
                    "NFKC", _kind_raw).strip().lower())
                # Cột xuất cố định từng loại (kể cả khi chưa có dòng nào):
                # không để cột nội bộ mới thêm vào DB lọt ra file, và file
                # rỗng vẫn có tiêu đề.
                export_columns = {
                    "members": ["code", "full_name", "phone", "email", "status", "debt_vnd"],
                    "payments": ["id", "invoice_id", "member_id", "member_name", "member_code",
                                 "amount_vnd", "method", "paid_at", "received_by", "note"],
                    "checkins": ["id", "member_id", "member_name", "member_code", "subscription_id",
                                 "plan_name", "checkin_at", "checkout_at", "source", "result", "note"],
                    "subscriptions": ["id", "member_id", "member_name", "member_code", "plan_id",
                                      "plan_name", "promotion_name", "start_date", "end_date",
                                      "sessions_total", "sessions_used", "bonus_days_applied",
                                      "status", "created_at"],
                    "sales": ["id", "product_id", "product_name", "member_id",
                              "member_name", "member_code", "quantity",
                              "total_vnd", "method",
                              "created_at", "created_by"],
                }
                if kind not in export_columns:
                    raise services.GymError("Loại xuất dữ liệu không hợp lệ")
                if kind == "members":
                    source_rows = services.list_members(conn)
                elif kind == "payments":
                    source_rows = services.list_payments(conn)
                elif kind == "checkins":
                    # Xuất đủ lịch sử, không dùng giới hạn hiển thị 300 dòng.
                    source_rows = services.list_checkins(conn, limit=None)
                elif kind == "sales":
                    source_rows = services.list_sales(conn, limit=None)
                else:
                    source_rows = services.list_subscriptions(conn)
                columns = export_columns[kind]
                rows = [{k: row.get(k, "") for k in columns} for row in source_rows]
                # paid_at/created_at lưu UTC (giao diện tự đổi khi hiện),
                # file CSV phải giờ địa phương như CSV ra vào: thanh toán
                # 00:30 giờ VN không được hiện 17:30 hôm trước trong file.
                export_time_keys = {
                    "payments": ("paid_at",),
                    "subscriptions": ("created_at",),
                    "sales": ("created_at",),
                }.get(kind, ())
                for row in rows:
                    services._localize_times(row, export_time_keys)
                from datetime import datetime as _dt

                # CSV hội viên/thanh toán ra khỏi app là dữ liệu nhạy cảm
                # như bản sao lưu: xét lại quyền + đóng cửa trong khóa
                # ghi rồi ghi người xuất + loại/số dòng trước khi gửi
                # file, không ghi nội dung dữ liệu vào nhật ký.
                audit_sensitive_export(
                    conn, "export_data",
                    f"Xuất CSV {kind}: {len(rows)} dòng")
                self.send_csv(f"qlgym-{kind}-{_dt.now().strftime('%Y%m%d')}.csv", rows, columns)
                return
            elif path == "/api/settings/dahahi":
                result = services.get_dahahi_settings(conn, for_role=user.get("role", ""))
            elif path == "/api/notifications":
                result = services.get_notifications(conn, user.get("role", ""))
            elif path == "/api/settings/vietqr":
                result = services.get_vietqr_settings(conn, for_role=user.get("role", ""))
            elif path == "/api/vietqr/status":
                def still_authorized() -> bool:
                    fresh = get_token_user(bearer)
                    return fresh is not None and fresh.get("role") != "trainer"

                result = services.check_sepay_payment(
                    conn, query.get("invoice_id", 0),
                    still_authorized=still_authorized)
            elif path == "/api/vietqr":
                invoice = services.get_invoice(conn, query.get("invoice_id", 0))
                # Số tiền QR kèm đơn vị (100k) để vietqr_url parse
                # như thu tiền, không vỡ int() thô (vòng 233).
                amount = query.get("amount") or services.invoice_debt(invoice)
                result = {"url": services.vietqr_url(conn, invoice, amount), "code": invoice["code"]}
            elif path == "/api/lan-device":
                if user.get("role") == "trainer":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("PT không có quyền xem kết nối máy quét")
                result = lan_device.device_status(
                    conn, port=self.server.server_address[1],
                    include_raw=user.get("role") == "admin")
            elif path == "/api/lan-device/live-view":
                if user.get("role") == "trainer":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError(
                        "PT không có quyền xem hình máy quét")
                result = lan_device.live_view_status(
                    conn,
                    force=str(query.get("refresh", "")).lower()
                    in ("1", "true", "yes"))
            elif path == "/api/lan-device/diagnostics":
                if user.get("role") == "trainer":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("PT không có quyền xuất chẩn đoán")
                result = {
                    "filename": "qlgym-chan-doan-lan.txt",
                    "content": lan_device.diagnostics_text(
                        conn, include_raw=user.get("role") == "admin"),
                }
            elif path == "/api/update/check":
                if user.get("role") != "admin":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("Chỉ quản trị viên mới cập nhật app")
                try:
                    result = updater.check_update()
                except Exception as exc:
                    raise services.GymError(
                        updater.friendly_update_error(exc)) from exc
            elif path == "/api/device-info":
                if user.get("role") == "trainer":
                    _audit_access_denied(user, path, conn)
                    raise PermissionError("PT không có quyền xem thông tin kết nối máy quét")
                port = self.server.server_address[1]
                result = {
                    "webhook_urls": [f"http://{ip}:{port}/api/face-events" for ip in local_ips()],
                    "token_required": bool(os.environ.get("QLGYM_FACE_TOKEN", "")),
                }
            else:
                # PT gọi GET vào đường ghi cấm (đóng cửa/đồng bộ/nhập
                # DAHAHI) cũng là thử trái quyền: 404 lặng lẽ thì admin
                # không thấy dấu vết như POST bị chặn (vòng 222).
                if user.get("role") == "trainer" and any(
                        _path_is(normalized, prefix) for prefix in (
                            "/api/shutdown", "/api/dahahi/sync",
                            "/api/dahahi/import")):
                    _audit_access_denied(user, path, conn)
                self.send_json({"error": "Không tìm thấy API"}, 404)
                return
        assert_still_authorized()
        self.send_json(result)

    def route_write(self, conn, method: str, path: str, payload: dict, user: dict, bearer: str = "", client_ip: str = "") -> object:
        member_match = re.fullmatch(r"/api/members/(\d+)", path)
        member_face_match = re.fullmatch(r"/api/members/(\d+)/face-code", path)
        plan_match = re.fullmatch(r"/api/plans/(\d+)", path)
        promotion_match = re.fullmatch(r"/api/promotions/(\d+)", path)
        renew_match = re.fullmatch(r"/api/subscriptions/(\d+)/renew", path)
        change_match = re.fullmatch(r"/api/subscriptions/(\d+)/change", path)
        freeze_match = re.fullmatch(r"/api/subscriptions/(\d+)/freeze", path)
        resume_match = re.fullmatch(r"/api/subscriptions/(\d+)/resume", path)
        cancel_match = re.fullmatch(r"/api/subscriptions/(\d+)/cancel", path)
        transfer_match = re.fullmatch(r"/api/subscriptions/(\d+)/transfer", path)
        checkout_match = re.fullmatch(r"/api/checkins/(\d+)/checkout", path)
        expense_match = re.fullmatch(r"/api/expenses/(\d+)", path)
        face_event_match = re.fullmatch(r"/api/face-events/(\d+)", path)
        restore_member_match = re.fullmatch(r"/api/members/(\d+)/restore", path)
        payment_match = re.fullmatch(r"/api/payments/(\d+)", path)
        sale_match = re.fullmatch(r"/api/sales/(\d+)", path)
        trainer_match = re.fullmatch(r"/api/trainers/(\d+)", path)
        pt_session_match = re.fullmatch(r"/api/pt-sessions/(\d+)", path)
        user_match = re.fullmatch(r"/api/users/(\d+)", path)
        member_trial_match = re.fullmatch(r"/api/members/(\d+)/trial", path)
        member_measurement_match = re.fullmatch(r"/api/members/(\d+)/measurements", path)
        class_book_match = re.fullmatch(r"/api/classes/(\d+)/book", path)
        class_booking_match = re.fullmatch(r"/api/class-bookings/(\d+)/cancel", path)
        product_match = re.fullmatch(r"/api/products/(\d+)", path)
        lead_status_match = re.fullmatch(
            r"/api/day-tickets/leads/(\d+)/status", path)
        day_ticket_cancel_match = re.fullmatch(
            r"/api/day-tickets/(\d+)/cancel", path)

        # PT chỉ được ghi điểm danh. Lịch PT/lớp học chỉ đọc với PT: tài khoản PT
        # không gắn với hồ sơ PT nào (form Thêm PT không có ô chọn tài khoản),
        # nên không biết "lịch của ai" để chặn PT tạo lịch cho PT khác với giá
        # tùy ý rồi tự chấm hoàn thành để ghi hoa hồng. Admin/nhân viên vẫn tạo
        # và chấm lịch PT bình thường.
        normalized = _normalized_api_path(path)
        if user.get("role") == "trainer" and not (
                path == "/api/checkins"
                or (checkout_match and method == "POST")):
            # Thử đổi cài đặt ghi cùng action như nhân viên để admin
            # lọc settings_change_denied thấy đủ mọi vai trò (vòng 222).
            _audit_access_denied(
                user, path, conn,
                action=("settings_change_denied"
                        if _path_is(normalized, "/api/settings")
                        else "access_denied"))
            raise PermissionError("PT chỉ thao tác được điểm danh")
        if (_path_is(normalized, "/api/users")
                or _path_is(normalized, "/api/expenses")) \
                and user.get("role") != "admin":
            _audit_access_denied(user, path, conn)
            raise PermissionError("Chỉ quản trị viên mới có quyền này")
        if _path_is(normalized, "/api/settings") \
                and method == "PUT" and user.get("role") != "admin":
            # Ghi lại cả lần thử đổi bị chặn: đổi tài khoản nhận tiền là thao
            # tác nhạy cảm, admin cần biết ai đã thử. Vẫn giới hạn một
            # dòng/phút như access_denied để bấm lặp/đổi hậu tố đường
            # không làm phình nhật ký và đẩy mất dòng thật.
            _audit_access_denied(
                user, path, conn, action="settings_change_denied")
            raise PermissionError("Chỉ quản trị viên mới được đổi cài đặt (tài khoản nhận tiền, kết nối máy quét)")

        if path == "/api/members" and method == "POST":
            return services.create_member(conn, payload, int(user["id"]) if user.get("id") is not None else None)
        if member_match and method == "PUT":
            return services.update_member(conn, int(member_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if member_match and method == "DELETE":
            return services.delete_member(conn, int(member_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if member_face_match and method == "POST":
            return services.set_member_face_code(conn, int(member_face_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/plans" and method == "POST":
            return services.create_plan(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if plan_match and method == "PUT":
            return services.update_plan(conn, int(plan_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if plan_match and method == "DELETE":
            return services.delete_plan(conn, int(plan_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/promotions" and method == "POST":
            return services.create_promotion(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if promotion_match and method == "PUT":
            return services.update_promotion(conn, int(promotion_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if promotion_match and method == "DELETE":
            return services.delete_promotion(conn, int(promotion_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/subscriptions" and method == "POST":
            # extra_discount_vnd là credit nội bộ của đổi gói và
            # registration_date chỉ dùng nội bộ/test: giao diện không gửi,
            # API nhận hai trường này thì nhân viên tự cho gói miễn phí
            # hoặc lùi ngày để hưởng khuyến mại đã hết.
            payload = {
                key: value
                for key, value in payload.items()
                if key not in {"extra_discount_vnd", "registration_date"}
            }
            return services.create_subscription(conn, payload, created_by=int(user["id"]) if user.get("id") is not None else None)
        if renew_match and method == "POST":
            return services.renew_subscription(conn, int(renew_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if change_match and method == "POST":
            return services.change_subscription(conn, int(change_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if freeze_match and method == "POST":
            return services.freeze_subscription(conn, int(freeze_match.group(1)), payload, int(user["id"]))
        if resume_match and method == "POST":
            return services.resume_subscription(conn, int(resume_match.group(1)), int(user["id"]))
        if cancel_match and method == "POST":
            return services.cancel_subscription(conn, int(cancel_match.group(1)), payload, int(user["id"]))
        if transfer_match and method == "POST":
            return services.transfer_subscription(conn, int(transfer_match.group(1)), payload, int(user["id"]))
        if path == "/api/expenses" and method == "POST":
            return services.create_expense(conn, payload, int(user["id"]))
        if expense_match and method == "PUT":
            return services.update_expense(conn, int(expense_match.group(1)), payload, int(user["id"]))
        if expense_match and method == "DELETE":
            return services.delete_expense(conn, int(expense_match.group(1)), int(user["id"]))
        if face_event_match and method == "DELETE":
            return services.delete_face_event(conn, int(face_event_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if restore_member_match and method == "POST":
            return services.restore_member(conn, int(restore_member_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if payment_match and method == "DELETE":
            # Xóa phiếu thu/hủy đơn bán là xóa dấu tiền đã thu (giao diện
            # không có nút này, xóa chi phí cũng chỉ admin): nhân viên thu
            # tiền mặt rồi xóa phiếu thì quỹ hụt mà không ai biết.
            if user.get("role") != "admin":
                _audit_access_denied(user, path, conn)
                raise PermissionError("Chỉ quản trị viên mới xóa được phiếu thu")
            return services.delete_payment(conn, int(payment_match.group(1)), int(user["id"]))
        if sale_match and method == "DELETE":
            if user.get("role") != "admin":
                _audit_access_denied(user, path, conn)
                raise PermissionError("Chỉ quản trị viên mới hủy được đơn bán hàng")
            return services.cancel_sale(conn, int(sale_match.group(1)), int(user["id"]))
        if path == "/api/trainers" and method == "POST":
            return services.create_trainer(conn, payload, int(user["id"]))
        if trainer_match and method == "DELETE":
            return services.delete_trainer(conn, int(trainer_match.group(1)), int(user["id"]))
        if path == "/api/pt-sessions" and method == "POST":
            return services.create_pt_session(conn, payload, int(user["id"]))
        if pt_session_match and method == "PUT":
            return services.update_pt_session_status(conn, int(pt_session_match.group(1)), payload, int(user["id"]))
        if path == "/api/users" and method == "POST":
            return services.create_user(conn, payload, int(user["id"]))
        if user_match and method == "PUT":
            return services.update_user(conn, int(user_match.group(1)), payload, int(user["id"]))
        if member_trial_match and method == "POST":
            # Khóa `days` tường minh thắng alias: gửi trial_days/trialDays
            # 7 ngày từng lặng lẽ thành 1 ngày vì chỉ đọc khóa `days`.
            trial_payload = services._canonical_payload(
                payload, ("days",), aliases={"trial_days": "days"})
            return services.start_trial(conn, int(member_trial_match.group(1)), trial_payload.get("days") if trial_payload.get("days") is not None else 1, user_id=int(user["id"]) if user.get("id") is not None else None)
        if member_measurement_match and method == "POST":
            return services.add_measurement(conn, int(member_measurement_match.group(1)), payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/classes" and method == "POST":
            return services.create_class_session(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if class_book_match and method == "POST":
            return services.book_class(conn, int(class_book_match.group(1)), payload.get("member_id"), user_id=int(user["id"]) if user.get("id") is not None else None)
        if class_booking_match and method == "POST":
            return services.cancel_class_booking(conn, int(class_booking_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/products" and method == "POST":
            return services.create_product(conn, payload, int(user["id"]))
        if product_match and method == "PUT":
            return services.update_product(conn, int(product_match.group(1)), payload, int(user["id"]))
        if product_match and method == "DELETE":
            return services.delete_product(conn, int(product_match.group(1)), int(user["id"]))
        if path == "/api/sales" and method == "POST":
            return services.create_sale(conn, payload, int(user["id"]))
        if path == "/api/day-tickets" and method == "POST":
            return services.sell_day_ticket(
                conn, payload,
                int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/day-tickets/price" and method == "PUT":
            return services.update_day_ticket_price(
                conn, payload,
                int(user["id"]) if user.get("id") is not None else None)
        if day_ticket_cancel_match and method == "POST":
            return services.cancel_day_ticket(
                conn, int(day_ticket_cancel_match.group(1)),
                int(user["id"]) if user.get("id") is not None else None)
        if lead_status_match and method == "POST":
            return services.update_lead_status(
                conn, int(lead_status_match.group(1)), payload,
                int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/payments" and method == "POST":
            return services.record_payment(conn, payload, int(user["id"]))
        if path == "/api/checkins" and method == "POST":
            # Điểm danh tay là đường ghi duy nhất PT được dùng: cảnh báo
            # công nợ trong kết quả chỉ trả cho vai trò được xem tài
            # chính, PT không được thấy số nợ (vòng 162). PT chỉ điểm
            # danh thủ công ngay lúc này: occurred_at lùi ngày,
            # source=face, device_id/match_score giả lập lượt quét mặt
            # trong quá khứ là ghi giả lịch sử ra vào (vòng 207);
            # nhân viên/admin vẫn ghi bù được như cũ.
            if user.get("role") == "trainer":
                clean = services._canonical_payload(
                    payload, ("member_id", "note"))
                payload = {
                    key: clean[key]
                    for key in ("member_id", "note") if key in clean}
                payload["source"] = "manual"
            return services.check_in(
                conn, payload,
                int(user["id"]) if user.get("id") is not None else None,
                for_role=user.get("role", ""))
        if path == "/api/data/optimize" and method == "POST":
            if user.get("role") != "admin":
                _audit_access_denied(user, path, conn)
                raise PermissionError("Chỉ quản trị viên mới có quyền tối ưu dữ liệu")
            # Khóa ghi: dọn file ảnh mồ côi không được chạy xen giữa lúc
            # lượt quét vừa ghi file ảnh mà chưa kịp ghi tham chiếu vào DB.
            if services._shop_closed(conn):
                raise services.GymError("Đang đóng cửa, không nhận thao tác mới")
            def still_admin() -> bool:
                fresh = get_token_user(bearer)
                return (
                    fresh is not None and fresh.get("role") == "admin"
                    and not _CLOSING.is_set()
                    and not services._shop_closed(conn))

            with services.write_lock():
                res = optimize_database(conn, still_authorized=still_admin)
                # Xét quyền/đóng cửa + ghi audit nguyên tử dưới khóa
                # ghi SQLite: optimize đã commit từng đoạn nên xét
                # rời rồi ghi thì bản app kia đóng cửa + sao lưu chen
                # giữa, audit ghi sau sao lưu (vòng 228).
                began = False
                if not conn.in_transaction:
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                    except sqlite3.OperationalError as exc:
                        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                            raise services.GymError(
                                "Dữ liệu đang bận (có thể một bản QLGym khác đang ghi), thử lại sau") from exc
                        raise
                    began = True
                try:
                    if not still_admin():
                        raise PermissionError("Chưa đăng nhập")
                    services.audit(conn, int(user["id"]), "optimize_database", f"Dọn nhẹ dữ liệu & tạo bản sao lưu {res.get('backup_file', '')}")
                    conn.commit()
                except BaseException:
                    if began and conn.in_transaction:
                        conn.rollback()
                    raise
            return res
        if path == "/api/shutdown" and method == "POST":
            if user.get("role") == "trainer":
                raise PermissionError("PT không được đóng cửa")
            _CLOSING.set()
            try:
                result = services.close_all_open_checkins(conn)
                services.audit(conn, int(user["id"]), "shutdown",
                               f"Đóng cửa, tự check-out {result.get('closed', 0)} hội viên")
                conn.commit()
            except Exception:
                # Đóng cửa lỗi giữa chừng mà cờ còn bật thì server còn
                # chạy nhưng mọi ghi/đăng nhập bị chặn tới khi khởi
                # động lại tay. Mở lại cờ trong tiến trình; cờ
                # shop_closed trong DB (nếu đã ghi) vẫn chặn bản app
                # khác như cũ.
                _CLOSING.clear()
                raise
            try:
                auto_backup_db(force=True)
            except Exception:
                pass
            threading.Thread(target=self._shutdown_soon, daemon=True).start()
            return result
        if checkout_match and method == "POST":
            return services.check_out(conn, int(checkout_match.group(1)), user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/lan-device/scan" and method == "POST":
            if user.get("role") == "trainer":
                _audit_access_denied(user, path, conn)
                raise PermissionError("PT không có quyền tìm máy quét")
            try:
                manual_ip = str(payload.get("ip", "") or "").strip()
                if not manual_ip:
                    devices = lan_device.scan_zk_and_save(conn)
                    if devices:
                        lan_device.sync_zk(
                            conn,
                            lambda records, device_id:
                            services.import_dahahi_records(
                                conn, records, device_id))
                        return lan_device.device_status(
                            conn, include_raw=user.get("role") == "admin")
                return lan_device.scan_and_save(conn, manual_ip)
            except ValueError as exc:
                raise services.GymError(str(exc)) from exc
        if path == "/api/lan-device/poll" and method == "POST":
            if user.get("role") == "trainer":
                _audit_access_denied(user, path, conn)
                raise PermissionError("PT không có quyền poll máy quét")
            settings = services.get_dahahi_settings(conn)
            return lan_device.poll_device(
                conn,
                lambda records: services.import_dahahi_records(
                    conn, records,
                    settings.get("device_code") or "lan-device"))
        if path in ("/api/lan-device/enroll",
                    "/api/lan-device/delete-user") and method == "POST":
            if user.get("role") == "trainer":
                _audit_access_denied(user, path, conn)
                raise PermissionError("PT không có quyền điều khiển máy quét")
            code = str(payload.get("code", "") or "").strip()[:64]
            if not code:
                raise services.GymError("Thiếu mã trên máy quét")
            if path.endswith("/enroll"):
                name = str(payload.get("name", "") or "").strip()[:80]
                result = lan_device.enroll_profile(conn, code, name)
                services.audit(
                    conn, int(user["id"]), "face_enroll_request",
                    f"Đăng ký mặt mã {code} ({name}): "
                    f"{result['message']}")
            else:
                result = lan_device.delete_profile(conn, code)
                services.audit(
                    conn, int(user["id"]), "face_delete_request",
                    f"Xóa mẫu mặt mã {code}: {result['message']}")
            conn.commit()
            return result
        if path == "/api/update/install" and method == "POST":
            if user.get("role") != "admin":
                _audit_access_denied(user, path, conn)
                raise PermissionError("Chỉ quản trị viên mới cập nhật app")
            try:
                info = updater.check_update()
                if not info["update_available"]:
                    return {"ok": False,
                            "message": "Chưa có bản cập nhật mới"}
                downloaded = updater.download_update(info)
                if info.get("kind") == "zip":
                    # Bản zip chạy luôn: tải về Downloads, khách đóng
                    # app rồi giải nén đè thư mục cũ (exe đang chạy bị
                    # khóa, không tự ghi đè được). Dữ liệu ở
                    # %APPDATA%/QLGym giữ nguyên.
                    try:
                        updater.open_download_location(downloaded)
                    except Exception:
                        pass  # mở thư mục lỗi không chặn hướng dẫn
                    services.audit(
                        conn, int(user["id"]), "update_install",
                        f"Tải bản zip {info['latest_version']}")
                    conn.commit()
                    return {"ok": True,
                            "message": updater.update_instructions(
                                downloaded)}
                updater.launch_installer(downloaded)
            except services.GymError:
                raise
            except Exception as exc:
                raise services.GymError(
                    updater.friendly_update_error(exc)) from exc
            services.audit(conn, int(user["id"]), "update_install",
                           f"Cập nhật lên {info['latest_version']}")
            conn.commit()
            threading.Timer(1.5, lambda: os._exit(0)).start()
            return {"ok": True,
                    "message": "Đang mở trình cài đặt bản mới, app sẽ tự đóng"}
        if path == "/api/face-events" and method == "POST":
            lan_device.log_raw_event(conn, client_ip, payload)
            result = services.face_scan(conn, payload, for_role=user.get("role", ""))
            if user.get("role") == "device" and isinstance(result.get("member"), dict):
                # Máy quét không cần hồ sơ đầy đủ (SĐT/địa chỉ/công nợ):
                # chỉ trả đủ để máy hiện tên người vừa quét.
                member = result["member"]
                result = {**result, "member": {
                    key: member.get(key)
                    for key in ("id", "code", "full_name", "avatar_path", "status")
                }}
            return result
        if path == "/api/settings/dahahi" and method == "PUT":
            return services.update_dahahi_settings(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/settings/vietqr" and method == "PUT":
            return services.update_vietqr_settings(conn, payload, user_id=int(user["id"]) if user.get("id") is not None else None)
        if path == "/api/dahahi/sync" and method == "POST":
            def still_authorized() -> bool:
                fresh = get_token_user(bearer)
                return fresh is not None and fresh.get("role") != "trainer"

            return services.sync_dahahi(
                conn,
                user_id=int(user["id"]) if user.get("id") is not None else None,
                still_authorized=still_authorized)
        if path == "/api/dahahi/import" and method == "POST":
            # Nhập tay nhận mọi khóa danh sách/envelope như đồng bộ:
            # chỉ đọc "records" thì attendanceList/data báo thành
            # công 0 lượt, envelope lỗi cũng lọt.
            records, junk = services._extract_dahahi_records_detailed(payload)
            if records is None:
                raise services.GymError(
                    "Dữ liệu DAHAHI không đúng dạng danh sách lượt quét")
            settings = services.get_dahahi_settings(conn, include_secret=True)

            def still_authorized() -> bool:
                fresh = get_token_user(bearer)
                return fresh is not None and fresh.get("role") != "trainer"

            result = services.import_dahahi_records(
                conn, records, settings["device_code"],
                user_id=int(user["id"]) if user.get("id") is not None else None,
                settings_snapshot=services._dahahi_snapshot(settings),
                still_authorized=still_authorized)
            if junk:
                result = {**result, "rejected": result["rejected"] + junk}
            return result
        # Đường ghi nhạy cảm biến thể/không có route (xóa phiếu thu
        # /api/payments/1/, tối ưu /api/data//optimize, POST
        # /api/backup...) trái quyền phải có dấu vết như đường chuẩn,
        # không trả 400 lặng lẽ (vòng 207).
        if user.get("role") != "admin" and (
                _sensitive_denied(user, normalized)
                or _path_is(normalized, "/api/settings")
                or (method == "DELETE" and re.fullmatch(
                    r"/api/(?:payments|sales)/\d+", normalized))):
            _audit_access_denied(
                user, path, conn,
                action=("settings_change_denied"
                        if _path_is(normalized, "/api/settings")
                        else "access_denied"))
            raise PermissionError("Chỉ quản trị viên mới có quyền này")
        raise services.GymError("Không tìm thấy API")

    def serve_static(self, path: str) -> None:
        if path.startswith("/faces/"):
            # Ảnh mặt là dữ liệu cá nhân: phải đăng nhập mới xem được (Bearer
            # hoặc cookie qlgym_token gắn lúc đăng nhập cho thẻ <img>).
            cookie_tokens = _cookie_tokens(self.headers.get("Cookie", ""))
            if self.current_user() is None and not any(
                    get_token_user(t) is not None for t in cookie_tokens):
                self.send_json({"error": "Chưa đăng nhập"}, 401)
                return
            faces_root = faces_dir()
            # Tên file Unicode trình duyệt gửi %XX: không giải mã thì
            # ảnh mặt tên tiếng Việt 404 dù file còn đó.
            file_path = (faces_root / unquote(
                path.removeprefix("/faces/")).lstrip("/")).resolve()
            if faces_root not in file_path.parents or not file_path.is_file():
                self.send_json({"error": "Không tìm thấy ảnh"}, 404)
                return
            body = file_path.read_bytes()
            # Phiên bị khóa/hạ quyền/đăng xuất trong lúc đọc file thì
            # không gửi ảnh mặt theo quyền cũ.
            if self.current_user() is None and not any(
                    get_token_user(t) is not None for t in cookie_tokens):
                self.send_json({"error": "Chưa đăng nhập"}, 401)
                return
            content_type = mimetypes.guess_type(file_path.name)[0] or "image/jpeg"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path in {"/", ""}:
            file_path = STATIC_DIR / "index.html"
        else:
            file_path = (STATIC_DIR / path.lstrip("/")).resolve()
            if STATIC_DIR.resolve() not in file_path.parents and file_path != STATIC_DIR.resolve():
                self.send_json({"error": "Không tìm thấy file"}, 404)
                return
        if not file_path.is_file():
            self.send_json({"error": "Không tìm thấy file"}, 404)
            return
        body = file_path.read_bytes()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        if file_path.suffix in {".html", ".css", ".js"}:
            content_type += "; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        if file_path.suffix in {".html", ".css", ".js"}:
            self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _needs_first_setup(conn) -> bool:
    try:
        row = conn.execute(
            "SELECT value FROM app_settings"
            " WHERE key = 'first_run_pending'").fetchone()
        if row and str(row[0]) == "1":
            return True
    except sqlite3.Error:
        pass
    return False


def lan_device_loop() -> None:
    """Tự dò máy quét khi khởi động và định kỳ (IP đổi tự dò lại),
    chạy nền không chặn app. Tắt bằng QLGYM_LAN_SCAN=0 khi test."""
    if os.environ.get("QLGYM_LAN_SCAN", "") == "0":
        return
    while True:
        try:
            if not _CLOSING.is_set():
                with db_session() as conn:
                    if not services._shop_closed(conn):
                        # Tự quét lại subnet hiện tại mỗi vòng: đổi
                        # mạng/phòng/máy đổi IP vẫn tự tìm lại.
                        devices = lan_device.scan_zk_and_save(conn)
                        if devices:
                            lan_device.sync_zk(
                                conn,
                                lambda records, device_id:
                                services.import_dahahi_records(
                                    conn, records, device_id))
                        else:
                            lan_device.scan_and_save(conn)
        except Exception:
            pass
        time.sleep(120)


def dahahi_poll_loop() -> None:
    while True:
        try:
            with db_session() as conn:
                settings = services.get_dahahi_settings(conn)
                if services.dahahi_sync_due(settings) and not _CLOSING.is_set():
                    services.sync_dahahi(conn)
        except Exception:
            pass
        time.sleep(30)


def run(host: str = "127.0.0.1", port: int = 8765) -> None:
    # Bind cổng TRƯỚC khi init_db/mở cửa lại/sao lưu khởi động: bản
    # app thứ hai bind hỏng (cổng đang có bản sắp đóng cửa) mà
    # migration/seed admin/xóa cờ shop_closed trước thì ghi vào DB
    # sau sao lưu đóng cửa và bản khác nhận ghi sau đóng cửa.
    try:
        server = ThreadingHTTPServer((host, port), QLGymHandler)
    except OSError as exc:
        print(f"Không mở được cổng {port}: đã có ứng dụng khác dùng rồi? ({exc})", file=sys.stderr)
        print("Tắt ứng dụng kia rồi mở lại QLGym, hoặc chạy với cổng khác: python run.py --port 8766", file=sys.stderr)
        raise SystemExit(1) from exc
    try:
        db_path = Path(os.environ.get("QLGYM_DB", "") or default_db_path())
        # DB mới giao khách (đóng gói hoặc chạy thường không chỉ định
        # QLGYM_DB): bắt tạo mật khẩu quản trị, không admin mặc định.
        # Test nội bộ chỉ định QLGYM_DB tạm vẫn seed admin như cũ;
        # QLGYM_FIRST_RUN=1 ép luồng lần đầu, QLGYM_ALLOW_DEFAULT_ADMIN=1
        # tắt hẳn khi cần.
        fresh_db = not db_path.exists() and (
            os.environ.get("QLGYM_FIRST_RUN", "") == "1"
            or getattr(sys, "frozen", False)
            or not os.environ.get("QLGYM_DB", "").strip()) and \
            os.environ.get("QLGYM_ALLOW_DEFAULT_ADMIN", "") != "1"
        conn = init_db(create_default_admin=False if fresh_db else None)
        if fresh_db:
            # DB mới giao khách: không admin/admin123 mặc định, lần
            # đầu mở app bắt tạo mật khẩu quản trị.
            conn.execute(
                "INSERT INTO app_settings(key, value)"
                " VALUES('first_run_pending', '1')"
                " ON CONFLICT(key) DO UPDATE SET value = '1'")
            conn.commit()
        conn.close()
    except sqlite3.OperationalError as exc:
        # OperationalError là con của DatabaseError nên phải bắt trước.
        if "locked" in str(exc):
            print("Cơ sở dữ liệu đang bị khóa: có thể QLGym đang chạy ở một cửa sổ khác.", file=sys.stderr)
            print("Tắt cửa sổ QLGym kia rồi mở lại app.", file=sys.stderr)
        else:
            print(f"Không mở được dữ liệu QLGym: {exc}", file=sys.stderr)
        server.server_close()
        raise SystemExit(1) from None
    except sqlite3.DatabaseError:
        print("Không mở được dữ liệu QLGym: file dữ liệu bị hỏng (không phải file SQLite).", file=sys.stderr)
        print("Khôi phục từ file sao lưu qlgym-backup-*.db: chép đè lên data/qlgym.db rồi mở lại app.", file=sys.stderr)
        server.server_close()
        raise SystemExit(1) from None
    except OSError as exc:
        server.server_close()
        print(f"Không mở được thư mục dữ liệu QLGym: {exc}", file=sys.stderr)
        print("Kiểm tra quyền ghi thư mục data/ (hoặc đường dẫn QLGYM_DB) rồi mở lại app.", file=sys.stderr)
        raise SystemExit(1) from None
    _CLOSING.clear()
    try:
        # Mở lại app là mở cửa lại: xóa cờ đóng cửa trong DB để bản app
        # này (và bản còn đang chạy) nhận thao tác như cũ.
        with db_session() as conn:
            services.clear_shop_closed(conn)
    except Exception as exc:
        server.server_close()
        print(f"Không mở được dữ liệu QLGym: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    try:
        if auto_backup_db() is None:
            print("Cảnh báo: không tạo được bản sao lưu tự động hôm nay (đĩa đầy/thiếu quyền thư mục backups). App vẫn chạy bình thường.", file=sys.stderr)
    except Exception as exc:  # sao lưu là việc phụ, không chặn khởi động
        print(f"Cảnh báo: sao lưu tự động lỗi ({exc}). App vẫn chạy bình thường.", file=sys.stderr)
    threading.Thread(target=dahahi_poll_loop, daemon=True).start()
    threading.Thread(target=lan_device_loop, daemon=True).start()
    print(f"QLGym đang chạy tại http://127.0.0.1:{port}")
    print(f"Máy quét mặt trong LAN gọi webhook tới http://<IP-may-tinh>:{port}/api/face-events")
    server.serve_forever()
