from __future__ import annotations

import calendar
import functools
import json
import math
import re
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from .db import db_dir_for_conn, externalize_payload_images, normalize_phone, persist_face_image, verify_password


class GymError(ValueError):
    pass


_WRITE_LOCK = threading.RLock()


def _serialized(fn):
    """Khóa ghi: hai quầy thu tiền/check-in cùng lúc không được đọc số liệu cũ rồi ghi đè nhau.

    Mọi đường ghi (hội viên/gói/khuyến mại/điểm danh/tiền/bán hàng/lớp/PT/
    tài khoản/cài đặt/đồng bộ DAHAHI) đều qua khóa này: kiểm tra-rồi-ghi
    của một luồng không xen kẽ với luồng khác (vòng 32). Khóa là RLock nên
    hàm đã khóa gọi hàm đã khóa khác (gia hạn -> đăng ký, đồng bộ -> check-in)
    không tự khóa chết. Chỉ đọc thì không khóa.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _WRITE_LOCK:
            return fn(*args, **kwargs)
    return wrapper


def write_lock() -> threading.RLock:
    """Khóa ghi dùng chung cho thao tác ghi ngoài services (tối ưu DB)."""
    return _WRITE_LOCK


def _strip_diacritics(text: str) -> str:
    """Bỏ dấu tiếng Việt để tìm 'nguyen' vẫn ra 'Nguyễn'."""
    import unicodedata

    decomposed = unicodedata.normalize("NFD", str(text or ""))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "d").lower()


def today() -> date:
    return date.today()


def _local_utc_offset() -> timedelta:
    """Chênh lệch giờ địa phương so với UTC (máy Sếp ở Bangkok là +7 giờ)."""
    return datetime.now().astimezone().utcoffset() or timedelta(0)


def _tz_modifier() -> str:
    """Modifier cho date()/strftime() của SQLite để đổi mốc UTC sang giờ địa phương.

    SQLite lưu CURRENT_TIMESTAMP theo giờ UTC, còn nghiệp vụ tính theo ngày
    địa phương; không đổi thì giao dịch 00:00-07:00 giờ Bangkok bị tính sang
    ngày hôm trước (doanh thu hôm nay thiếu, quét mặt buổi sáng không check-out được).
    """
    minutes = int(_local_utc_offset().total_seconds() // 60)
    sign = "+" if minutes >= 0 else "-"
    return f"{sign}{abs(minutes)} minutes"


def _local_date_of(timestamp: str) -> str:
    """Ngày địa phương của một mốc thời gian lưu theo giờ UTC."""
    try:
        moment = datetime.strptime(timestamp[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return timestamp[:10]
    return (moment + _local_utc_offset()).date().isoformat()


def _local_now_text() -> str:
    """Giờ hiện tại theo giờ địa phương, cùng định dạng với scheduled_at/starts_at."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_utc_text(value: str) -> str:
    """Chuyển mốc giờ địa phương (máy quét/lịch nhập tay gửi giờ địa phương)
    về UTC để lưu chung một chuẩn với CURRENT_TIMESTAMP.

    Không đổi thì các phép so sánh julianday('now') - checkin_at lệch 7 giờ:
    lượt vào ghi giờ địa phương bị tính là "trong tương lai", cửa sổ trùng
    30 giây của quét mặt luôn coi là trùng nên hội viên quét ra không được.
    """
    moment = _parse_event_datetime(value)
    if moment is None:
        return value
    return (moment - _local_utc_offset()).strftime("%Y-%m-%d %H:%M:%S")


def _to_local_text(value):
    """Đổi mốc giờ UTC đã lưu về giờ địa phương để hiện lên màn hình.

    Đi cùng _to_utc_text: lưu UTC + hiện giờ địa phương. Lượt vào 05:30 sáng
    giờ Bangkok lưu thành 22:30 UTC hôm trước; không đổi thì bảng Lịch sử
    hiện 22:30, ngày "Lần cuối" lệch sang hôm trước và lọc "hôm nay" trượt.
    """
    if not value:
        return value
    moment = _parse_event_datetime(str(value))
    if moment is None:
        return value
    return (moment + _local_utc_offset()).strftime("%Y-%m-%d %H:%M:%S")


def _localize_times(row, keys=("checkin_at", "checkout_at")):
    """Đổi các mốc giờ UTC trong một dòng trả về thành giờ địa phương."""
    for key in keys:
        if row.get(key):
            row[key] = _to_local_text(str(row[key]))
    return row


def parse_date(value: str | None, default: date | None = None) -> date:
    if not value:
        return default or today()
    if not isinstance(value, str):
        raise GymError("Ngày tháng không hợp lệ")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise GymError("Ngày tháng không hợp lệ") from exc


def _parse_int(value: object, message: str = "Số nhập không hợp lệ") -> int:
    if isinstance(value, bool):
        raise GymError(message)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        raise GymError(message)
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError as exc:
            raise GymError(message) from exc
    else:
        raise GymError(message)
    # Số khổng lồ (10**30) qua được int() nhưng vỡ OverflowError khi ghi
    # SQLite INTEGER; chặn ở đây cho mọi đường nhập số.
    if abs(value) > 10**15:
        raise GymError(message)
    return value


def _bool_value(value: object, message: str = "Giá trị đúng/sai không hợp lệ") -> int:
    """Checkbox giao diện gửi bool thật; API có thể gửi "true"/"false"/"on".
    Chuỗi "false" trước đây truthy nên khóa/bật oan."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "on", "1", "yes"}:
            return 1
        if lowered in {"false", "off", "0", "no", ""}:
            return 0
    raise GymError(message)


def _text_value(value: object, label: str) -> str:
    """Trường chữ chỉ nhận chữ (số nguyên thì đổi thành chữ như SĐT);
    list/dict/bool trước đây thành chuỗi "['X']" lưu vào DB."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    raise GymError(f"{label} không hợp lệ")


def add_months(start: date, months: int) -> date:
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def subscription_end(start: date, months: int) -> date:
    return add_months(start, months) - timedelta(days=1)


def _subscription_end_or_error(start: date, months: int, bonus_days: int = 0) -> date:
    try:
        end = subscription_end(start, months)
        if bonus_days:
            end += timedelta(days=bonus_days)
        return end
    except (ValueError, OverflowError) as exc:
        raise GymError("Thời hạn gói tập không hợp lệ") from exc


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row is not None else None


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict]:
    return [dict(row) for row in rows]


_login_failures: dict[str, list[float]] = {}
_login_lockout_reported: set[str] = set()
# Đếm lần sai là đọc-sửa-ghi trên dict dùng chung: 16 lượt sai song song
# trước đây cùng đọc danh sách rỗng rồi ghi đè nhau, chỉ còn 1 lần đếm
# nên khóa tạm không bao giờ kích hoạt. Khóa riêng cho phần sổ sách;
# kiểm tra mật khẩu (PBKDF2 chậm) vẫn chạy ngoài khóa.
_LOGIN_LOCK = threading.Lock()


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict:
    import time as _time

    # Tên đăng nhập không phân biệt hoa thường: "Admin" vào được tài khoản
    # "admin". Trước đây tra cứu phân biệt hoa thường nhưng khóa đăng nhập
    # lại tính theo tên viết thường nên 5 lần sai với "ADMIN" khóa luôn
    # "admin" — hai chỗ không nhất quán.
    # Tên/mật khẩu khổng lồ (payload tới 5MB) không được ghi nguyên văn
    # vào nhật ký hay bảng đếm lần sai: trả lỗi chung như sai mật khẩu.
    if len(username) > 128 or len(password) > 1024:
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    key = username.strip().lower()
    now = _time.time()
    with _LOGIN_LOCK:
        if len(_login_failures) > 5000:
            # Tên bịa xoay vòng làm bảng phình vô hạn: dọn mục đã hết hạn.
            for stale in [k for k, stamps in _login_failures.items()
                          if not any(now - stamp < 300 for stamp in stamps)]:
                _login_failures.pop(stale, None)
                _login_lockout_reported.discard(stale)
        failures = [stamp for stamp in _login_failures.get(key, []) if now - stamp < 300]
        was_locked = key in _login_lockout_reported
        if not failures:
            # Hết 5 phút thì khóa tự mở: xóa cờ đã-báo-khóa để lần khóa sau
            # vẫn ghi nhật ký (trước đây cờ còn đọng nên lần khóa sau im lặng).
            _login_lockout_reported.discard(key)
        locked = len(failures) >= 5
        report_lock = locked and key not in _login_lockout_reported
        if report_lock:
            _login_lockout_reported.add(key)
    if locked:
        if report_lock:
            audit(conn, None, "login_locked", f"Tài khoản {username.strip()[:64]} bị khóa tạm 5 phút do đăng nhập sai nhiều lần")
            conn.commit()
        raise GymError("Đăng nhập sai quá nhiều lần, thử lại sau 5 phút")
    users = conn.execute(
        "SELECT * FROM users WHERE LOWER(username) = ? AND is_active = 1", (key,)
    ).fetchall()
    if len(users) > 1:
        raise GymError("Tên đăng nhập trùng lặp, liên hệ quản trị viên")
    user = users[0] if users else None
    if user is None or not verify_password(password, user["password_hash"]):
        with _LOGIN_LOCK:
            # Đọc lại danh sách hiện tại rồi cộng thêm: các lượt sai song
            # song đã ghi trong lúc kiểm tra mật khẩu không bị ghi đè mất.
            current = [stamp for stamp in _login_failures.get(key, []) if now - stamp < 300]
            current.append(now)
            _login_failures[key] = current
        audit(conn, None, "login_failed", f"Đăng nhập sai: {username.strip()[:64]}")
        conn.commit()
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    with _LOGIN_LOCK:
        _login_failures.pop(key, None)
        _login_lockout_reported.discard(key)
    if was_locked:
        audit(conn, None, "login_unlocked", f"Tài khoản {username.strip()[:64]} mở khóa sau khi bị khóa tạm")
        conn.commit()
    data = dict(user)
    data.pop("password_hash", None)
    return data


def next_member_code(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM members").fetchone()
    return f"HV{int(row['max_id']) + 1:04d}"


def _trial_active(conn: sqlite3.Connection, member_id: int, trial_until: object, day_text: str) -> bool:
    """Tập thử chỉ còn hiệu lực khi chưa từng bắt đầu gói nào: đã đăng ký
    gói (dù đang bảo lưu, hết buổi hay đã hủy) thì tập thử bị thay thế,
    không được hồi sinh để vào tập miễn phí qua mặt gói. Gói xếp hàng
    chưa bắt đầu thì tập thử vẫn dùng được tới ngày gói bắt đầu."""
    if not trial_until or str(trial_until) < day_text:
        return False
    started = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND start_date <= ? LIMIT 1",
        (member_id, day_text),
    ).fetchone()
    return started is None


def member_status(conn: sqlite3.Connection, member: sqlite3.Row, on: date | None = None) -> str:
    if member["deleted_at"]:
        return "deleted"
    if member["is_locked"]:
        return "locked"
    day_text = (on or today()).isoformat()
    frozen = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND status = 'active' AND frozen_until IS NOT NULL AND frozen_until >= ? LIMIT 1",
        (int(member["id"]), day_text),
    ).fetchone()
    if frozen:
        return "frozen"
    active = active_subscription(conn, int(member["id"]), on)
    if active:
        return "active"
    trial_until = member["trial_until"] if "trial_until" in member.keys() else None
    if _trial_active(conn, int(member["id"]), trial_until, day_text):
        return "trial"
    day = (on or today()).isoformat()
    upcoming = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND status = 'active' AND start_date > ? LIMIT 1",
        (int(member["id"]), day),
    ).fetchone()
    return "pending" if upcoming else "expired"


def get_face_external_id(conn: sqlite3.Connection, member_id: int) -> str:
    row = conn.execute(
        """
        SELECT external_member_id FROM member_face_enrollments
        WHERE member_id = ? AND status = 'enrolled'
        ORDER BY id DESC LIMIT 1
        """,
        (member_id,),
    ).fetchone()
    return str(row["external_member_id"]) if row else ""


def upsert_face_enrollment(conn: sqlite3.Connection, member_id: int, external_id: object, *, commit: bool = True) -> None:
    external = str(external_id or "").strip()
    if not external:
        conn.execute(
            "UPDATE member_face_enrollments SET status = 'disabled' WHERE member_id = ? AND status = 'enrolled'",
            (member_id,),
        )
        if commit:
            conn.commit()
        return
    duplicate = _face_external_in_use(conn, external, member_id)
    if duplicate:
        raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
    row = conn.execute(
        "SELECT id FROM member_face_enrollments WHERE member_id = ? ORDER BY id DESC LIMIT 1", (member_id,)
    ).fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO member_face_enrollments(member_id, external_member_id, status, enrolled_at)
            VALUES (?, ?, 'enrolled', CURRENT_TIMESTAMP)
            """,
            (member_id, external),
        )
    else:
        conn.execute(
            """
            UPDATE member_face_enrollments
            SET external_member_id = ?, status = 'enrolled', enrolled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (external, int(row["id"])),
        )
    if commit:
        conn.commit()


def enrich_member(conn: sqlite3.Connection, member: sqlite3.Row) -> dict:
    data = dict(member)
    data["status"] = member_status(conn, member)
    active = active_subscription(conn, int(member["id"]))
    if active:
        start_day = parse_date(active["start_date"])
        end_day = parse_date(active["end_date"])
        active["total_days"] = max((end_day - start_day).days + 1, 0)
        active["days_remaining"] = max((end_day - today()).days + 1, 0)
        if active.get("sessions_total") is not None:
            active["sessions_remaining"] = max(int(active["sessions_total"]) - int(active["sessions_used"]), 0)
    data["active_subscription"] = active
    debt_row = conn.execute(
        """
        SELECT COALESCE(SUM(MAX(total_vnd - discount_vnd - paid_vnd, 0)), 0) AS debt
        FROM invoices WHERE member_id = ? AND status != 'cancelled'
        """,
        (int(member["id"]),),
    ).fetchone()
    data["debt_vnd"] = int(debt_row["debt"] or 0)
    face_external_id = get_face_external_id(conn, int(member["id"]))
    data["face_external_id"] = face_external_id
    data["face_code"] = face_external_id or str(member["code"])
    face_seen = conn.execute(
        """
        SELECT id FROM face_events
        WHERE member_id = ? AND result IN ('checkin', 'checkout', 'duplicate', 'enrolled')
        ORDER BY id DESC LIMIT 1
        """,
        (int(member["id"]),),
    ).fetchone()
    data["face_seen"] = face_seen is not None
    data["face_status"] = "Đã nhận mặt" if face_seen is not None else "Chờ quét mặt"
    attendance = conn.execute(
        """
        SELECT COUNT(*) AS visits, COUNT(DISTINCT date(checkin_at, ?)) AS workout_days, MAX(checkin_at) AS last_checkin
        FROM checkins WHERE member_id = ? AND result = 'accepted'
        """,
        (_tz_modifier(), int(member["id"])),
    ).fetchone()
    data["workout_days_total"] = int(attendance["workout_days"] or 0)
    data["visits_total"] = int(attendance["visits"] or 0)
    data["last_checkin_at"] = _to_local_text(attendance["last_checkin"])
    return data


def _batch_enrich_members(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[dict]:
    """Làm giàu danh sách hội viên bằng 6 câu truy vấn gộp thay vì 8*N câu truy vấn lẻ,
    giúp máy yếu chạy mượt ngay cả khi phòng tập có hàng nghìn hội viên.
    """
    if not rows:
        return []
    day_text = today().isoformat()
    tz_mod = _tz_modifier()
    member_ids = [int(r["id"]) for r in rows]
    placeholders = ",".join("?" for _ in member_ids)

    frozen_ids = {
        int(r["member_id"])
        for r in conn.execute(
            f"SELECT DISTINCT member_id FROM subscriptions WHERE member_id IN ({placeholders}) AND status = 'active' AND frozen_until IS NOT NULL AND frozen_until >= ?",
            (*member_ids, day_text),
        ).fetchall()
    }
    upcoming_ids = {
        int(r["member_id"])
        for r in conn.execute(
            f"SELECT DISTINCT member_id FROM subscriptions WHERE member_id IN ({placeholders}) AND status = 'active' AND start_date > ?",
            (*member_ids, day_text),
        ).fetchall()
    }
    # Đã từng bắt đầu gói thì tập thử bị thay thế (xem _trial_active).
    started_ids = {
        int(r["member_id"])
        for r in conn.execute(
            f"SELECT DISTINCT member_id FROM subscriptions WHERE member_id IN ({placeholders}) AND start_date <= ?",
            (*member_ids, day_text),
        ).fetchall()
    }
    active_by_member: dict[int, dict] = {}
    for sub_row in conn.execute(
        f"""
        SELECT s.*, p.name AS plan_name, p.price_vnd AS plan_price_vnd, pr.name AS promotion_name
        FROM subscriptions s
        JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = s.promotion_id
        WHERE s.member_id IN ({placeholders})
          AND s.status = 'active' AND s.start_date <= ? AND s.end_date >= ?
          AND (s.frozen_until IS NULL OR s.frozen_until < ?)
          AND (s.sessions_total IS NULL OR s.sessions_used < s.sessions_total)
        ORDER BY s.end_date DESC, s.id DESC
        """,
        (*member_ids, day_text, day_text, day_text),
    ).fetchall():
        mid = int(sub_row["member_id"])
        if mid not in active_by_member:
            active = dict(sub_row)
            start_day = parse_date(active["start_date"])
            end_day = parse_date(active["end_date"])
            active["total_days"] = max((end_day - start_day).days + 1, 0)
            active["days_remaining"] = max((end_day - today()).days + 1, 0)
            if active.get("sessions_total") is not None:
                active["sessions_remaining"] = max(int(active["sessions_total"]) - int(active["sessions_used"]), 0)
            active_by_member[mid] = active

    debt_by_member = {
        int(r["member_id"]): int(r["debt"] or 0)
        for r in conn.execute(
            f"""
            SELECT member_id, COALESCE(SUM(MAX(total_vnd - discount_vnd - paid_vnd, 0)), 0) AS debt
            FROM invoices
            WHERE member_id IN ({placeholders}) AND status != 'cancelled'
            GROUP BY member_id
            """,
            tuple(member_ids),
        ).fetchall()
    }

    face_ext_by_member: dict[int, str] = {}
    for r in conn.execute(
        f"""
        SELECT member_id, external_member_id
        FROM member_face_enrollments
        WHERE member_id IN ({placeholders}) AND status = 'enrolled'
        ORDER BY id DESC
        """,
        tuple(member_ids),
    ).fetchall():
        mid = int(r["member_id"])
        if mid not in face_ext_by_member:
            face_ext_by_member[mid] = str(r["external_member_id"])

    face_seen_ids = {
        int(r["member_id"])
        for r in conn.execute(
            f"""
            SELECT DISTINCT member_id FROM face_events
            WHERE member_id IN ({placeholders}) AND result IN ('checkin', 'checkout', 'duplicate', 'enrolled')
            """,
            tuple(member_ids),
        ).fetchall()
    }

    att_by_member = {
        int(r["member_id"]): r
        for r in conn.execute(
            f"""
            SELECT member_id, COUNT(*) AS visits, COUNT(DISTINCT date(checkin_at, ?)) AS workout_days, MAX(checkin_at) AS last_checkin
            FROM checkins
            WHERE member_id IN ({placeholders}) AND result = 'accepted'
            GROUP BY member_id
            """,
            (tz_mod, *member_ids),
        ).fetchall()
    }

    result: list[dict] = []
    for member in rows:
        mid = int(member["id"])
        data = dict(member)
        active = active_by_member.get(mid)
        if member["deleted_at"]:
            status = "deleted"
        elif member["is_locked"]:
            status = "locked"
        elif mid in frozen_ids:
            status = "frozen"
        elif active is not None:
            status = "active"
        elif (member["trial_until"] if "trial_until" in member.keys() else None) and member["trial_until"] >= day_text and mid not in started_ids:
            status = "trial"
        elif mid in upcoming_ids:
            status = "pending"
        else:
            status = "expired"
        data["status"] = status
        data["active_subscription"] = active
        data["debt_vnd"] = debt_by_member.get(mid, 0)
        face_ext = face_ext_by_member.get(mid, "")
        data["face_external_id"] = face_ext
        data["face_code"] = face_ext or str(member["code"])
        seen = mid in face_seen_ids
        data["face_seen"] = seen
        data["face_status"] = "Đã nhận mặt" if seen else "Chờ quét mặt"
        att = att_by_member.get(mid)
        data["workout_days_total"] = int(att["workout_days"] or 0) if att else 0
        data["visits_total"] = int(att["visits"] or 0) if att else 0
        data["last_checkin_at"] = _to_local_text(att["last_checkin"]) if att else None
        result.append(data)
    return result


def list_members(conn: sqlite3.Connection, query: str = "") -> list[dict]:
    query = (query or "").strip()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    q = f"%{escaped}%"
    phone_digits = normalize_phone(query)
    if phone_digits:
        rows = conn.execute(
            """
            SELECT * FROM members
            WHERE deleted_at IS NULL
              AND (? = '%%' OR full_name LIKE ? ESCAPE '\\' OR phone LIKE ? ESCAPE '\\' OR code LIKE ? ESCAPE '\\' OR phone LIKE ? ESCAPE '\\')
            ORDER BY full_name COLLATE NOCASE
            """,
            (q, q, q, q, f"%{phone_digits}%"),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM members
            WHERE deleted_at IS NULL
              AND (? = '%%' OR full_name LIKE ? ESCAPE '\\' OR phone LIKE ? ESCAPE '\\' OR code LIKE ? ESCAPE '\\')
            ORDER BY full_name COLLATE NOCASE
            """,
            (q, q, q, q),
        ).fetchall()
    if query:
        # Tìm không dấu: 'nguyen' vẫn ra 'Nguyễn'.
        needle = _strip_diacritics(query)
        seen = {int(r["id"]) for r in rows}
        extra_rows = []
        for row in conn.execute("SELECT * FROM members WHERE deleted_at IS NULL").fetchall():
            if int(row["id"]) in seen:
                continue
            hay = " ".join((_strip_diacritics(row["full_name"]), _strip_diacritics(row["code"]), _strip_diacritics(row["phone"])))
            if needle in hay:
                extra_rows.append(row)
                seen.add(int(row["id"]))
        if extra_rows:
            rows = list(rows) + extra_rows
    members = _batch_enrich_members(conn, list(rows))
    if query:
        members.sort(key=lambda m: m["full_name"].lower())
    return members


def validate_member_text(full_name: str, email: str, address: str, note: str) -> None:
    """Chặn chữ quá dài: tên/ghi chú dài hàng nghìn ký tự vẫn lưu được vào DB
    nhưng vỡ bảng và khung hiển thị. Giới hạn đủ rộng cho tên Việt dài."""
    if len(full_name) > 100:
        raise GymError("Họ tên quá dài (tối đa 100 ký tự)")
    if len(email) > 100:
        raise GymError("Email quá dài (tối đa 100 ký tự)")
    if len(address) > 200:
        raise GymError("Địa chỉ quá dài (tối đa 200 ký tự)")
    if len(note) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")


def validate_member_contact(phone: str, email: str) -> None:
    digits = normalize_phone(phone)
    if not digits.isdigit() or not (9 <= len(digits) <= 11):
        raise GymError("Số điện thoại không hợp lệ")
    if email and not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+", email):
        raise GymError("Email không hợp lệ")


def validate_birth_date(value: object) -> str | None:
    """Ngày sinh phải đúng định dạng ngày và không ở tương lai; rỗng thì không lưu."""
    raw = str(value or "").strip()
    if not raw:
        return None
    born = parse_date(raw)
    if born > today():
        raise GymError("Ngày sinh không được ở tương lai")
    if born < date(1900, 1, 1):
        raise GymError("Ngày sinh không hợp lệ")
    return born.isoformat()


def _next_birthday(born: date, year: int) -> date:
    """Sinh nhật năm year; người sinh 29/02 mừng vào 28/02 ở năm không nhuận."""
    try:
        return born.replace(year=year)
    except ValueError:
        return date(year, 2, 28)


def _face_external_in_use(conn: sqlite3.Connection, external: str, member_id: int) -> bool:
    # Mã mặt đã gắn cho hội viên khác (đang hoạt động) thì không dùng lại được.
    if (
        conn.execute(
            """
            SELECT e.id FROM member_face_enrollments e
            JOIN members m ON m.id = e.member_id
            WHERE e.external_member_id = ? AND e.member_id <> ? AND e.status = 'enrolled' AND m.deleted_at IS NULL
            LIMIT 1
            """,
            (external, member_id),
        ).fetchone()
        is not None
    ):
        return True
    # Mã hội viên cũng là mã nhận diện mặc định (resolve_face_member đối
    # chiếu mã hội viên TRƯỚC mã mặt): không ai được lấy mã hội viên của
    # người khác làm mã mặt — kể cả khi chủ mã đã đổi mã mặt khác hoặc đã bị
    # xóa (mã hội viên không bao giờ dùng lại, khôi phục vẫn nhận về chủ mã).
    return (
        conn.execute(
            "SELECT id FROM members WHERE code = ? AND id <> ? LIMIT 1",
            (external, member_id),
        ).fetchone()
        is not None
    )


@_serialized
def create_member(conn: sqlite3.Connection, payload: dict, created_by: int | None = None) -> dict:
    full_name = _text_value(payload.get("full_name", ""), "Họ tên")
    phone = normalize_phone(_text_value(payload.get("phone", ""), "Số điện thoại"))
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    validate_member_contact(phone, _text_value(payload.get("email", ""), "Email"))
    validate_member_text(
        full_name,
        _text_value(payload.get("email", ""), "Email"),
        _text_value(payload.get("address", ""), "Địa chỉ"),
        _text_value(payload.get("note", ""), "Ghi chú"),
    )
    if len(_text_value(payload.get("gender", ""), "Giới tính")) > 30:
        raise GymError("Giới tính quá dài")
    validate_birth_date(payload.get("birth_date"))
    birth_date = validate_birth_date(payload.get("birth_date"))
    trial_days = _parse_int(payload.get("trial_days") or 0, "Số ngày tập thử không hợp lệ")
    if trial_days < 0 or trial_days > 30:
        raise GymError("Số ngày tập thử phải từ 1 đến 30")
    is_locked = _bool_value(payload.get("is_locked", 0))
    if trial_days > 0 and is_locked:
        raise GymError("Hội viên đang bị tạm khóa, không cho tập thử được")
    code = _text_value(payload.get("code", ""), "Mã hội viên") or next_member_code(conn)
    if len(code) > 32:
        raise GymError("Mã hội viên quá dài (tối đa 32 ký tự)")
    face_external = _text_value(payload.get("face_external_id", ""), "Mã mặt") or code
    if _face_external_in_use(conn, face_external, -1):
        raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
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
                _text_value(payload.get("email", ""), "Email"),
                _text_value(payload.get("gender", ""), "Giới tính"),
                birth_date,
                _text_value(payload.get("address", ""), "Địa chỉ"),
                persist_face_image(_text_value(payload.get("avatar_path", ""), "Ảnh đại diện"), db_dir_for_conn(conn)),
                _text_value(payload.get("note", ""), "Ghi chú"),
                is_locked,
            ),
        )
        member_id = int(cur.lastrowid)
        upsert_face_enrollment(conn, member_id, face_external, commit=False)
        if trial_days > 0:
            start_trial(conn, member_id, trial_days, commit=False)
        if created_by is not None:
            audit(conn, created_by, "create_member", f"Thêm hội viên {full_name} ({phone})")
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GymError("Mã hội viên hoặc số điện thoại đã tồn tại") from exc
    except Exception:
        conn.rollback()
        raise
    return get_member(conn, member_id)


@_serialized
def start_trial(conn: sqlite3.Connection, member_id: int, days: int = 1, *, commit: bool = True) -> dict:
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa, không cho tập thử được")
    if days < 1 or days > 30:
        raise GymError("Số ngày tập thử phải từ 1 đến 30")
    if member.get("trial_until"):
        raise GymError("Hội viên đã từng tập thử, không cho tập thử lại")
    if active_subscription(conn, member_id) is not None:
        raise GymError("Hội viên đang có gói tập, không cần tập thử")
    future = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND status = 'active' AND start_date > ? LIMIT 1",
        (member_id, today().isoformat()),
    ).fetchone()
    if future is not None:
        raise GymError("Hội viên đã có gói tập sắp bắt đầu, không cần tập thử")
    trial_until = (today() + timedelta(days=days - 1)).isoformat()
    conn.execute("UPDATE members SET trial_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (trial_until, member_id))
    if commit:
        conn.commit()
    return get_member(conn, member_id)


def get_member(conn: sqlite3.Connection, member_id: int) -> dict:
    row = conn.execute("SELECT * FROM members WHERE id = ? AND deleted_at IS NULL", (member_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hội viên")
    return enrich_member(conn, row)


@_serialized
def update_member(conn: sqlite3.Connection, member_id: int, payload: dict, user_id: int | None = None) -> dict:
    # Khóa ghi (xem @_serialized): 2 người cùng gắn 1 mã mặt cho 2 hội viên
    # khác nhau cùng lúc thì người sau phải thấy người trước đã gắn — kiểm
    # tra trùng rồi mới ghi phải nguyên tử, không thì cả 2 cùng lọt rồi quét
    # sau nhận nhầm người.
    current = get_member(conn, member_id)
    _check_version(current, payload, "Hội viên")
    full_name = _text_value(payload.get("full_name", current["full_name"]), "Họ tên")
    phone = normalize_phone(_text_value(payload.get("phone", current["phone"]), "Số điện thoại"))
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    validate_member_contact(phone, _text_value(payload.get("email", current["email"]), "Email"))
    validate_member_text(
        full_name,
        _text_value(payload.get("email", current["email"]), "Email"),
        _text_value(payload.get("address", current["address"]), "Địa chỉ"),
        _text_value(payload.get("note", current["note"]), "Ghi chú"),
    )
    if len(_text_value(payload.get("gender", current["gender"]), "Giới tính")) > 30:
        raise GymError("Giới tính quá dài")
    validate_birth_date(payload.get("birth_date", current["birth_date"]))
    birth_date = validate_birth_date(payload.get("birth_date", current["birth_date"]))
    face_external = None
    if "face_external_id" in payload:
        face_external = _text_value(payload.get("face_external_id", ""), "Mã mặt") or current["code"]
        if _face_external_in_use(conn, face_external, member_id):
            raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
    try:
        conn.execute(
            """
            UPDATE members
            SET full_name = ?, phone = ?, email = ?, gender = ?, birth_date = ?, address = ?,
                avatar_path = ?, note = ?, is_locked = ?, updated_at = CURRENT_TIMESTAMP, version = version + 1
            WHERE id = ?
            """,
            (
                full_name,
                phone,
                _text_value(payload.get("email", current["email"]), "Email"),
                _text_value(payload.get("gender", current["gender"]), "Giới tính"),
                birth_date,
                _text_value(payload.get("address", current["address"]), "Địa chỉ"),
                persist_face_image(_text_value(payload.get("avatar_path", current["avatar_path"]), "Ảnh đại diện"), db_dir_for_conn(conn)),
                _text_value(payload.get("note", current["note"]), "Ghi chú"),
                _bool_value(payload.get("is_locked", current["is_locked"])),
                member_id,
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GymError("Số điện thoại đã tồn tại") from exc
    audit(conn, user_id, "update_member", f"Hội viên #{member_id} sửa thông tin: {full_name}, {phone}")
    conn.commit()
    if "face_external_id" in payload:
        upsert_face_enrollment(conn, member_id, _text_value(payload.get("face_external_id", ""), "Mã mặt") or current["code"])
    return get_member(conn, member_id)


@_serialized
def set_member_face_code(conn: sqlite3.Connection, member_id: int, payload: dict) -> dict:
    # Khóa ghi như update_member: gắn mã mặt cho 2 hội viên cùng lúc thì
    # người sau phải thấy người trước đã gắn.
    member = get_member(conn, member_id)
    external_id = str(payload.get("external_member_id") or payload.get("face_external_id") or "").strip()
    if not external_id:
        raise GymError("Thiếu mã mặt từ máy DAHAHI")
    owner = conn.execute(
        """
        SELECT e.member_id FROM member_face_enrollments e
        JOIN members m ON m.id = e.member_id
        WHERE e.external_member_id = ? AND e.status = 'enrolled' AND e.member_id != ? AND m.deleted_at IS NULL
        LIMIT 1
        """,
        (external_id, member_id),
    ).fetchone()
    if owner is not None:
        raise GymError("Mã mặt này đã gắn cho hội viên khác")
    code_owner = conn.execute(
        "SELECT id FROM members WHERE code = ? AND id != ? LIMIT 1",
        (external_id, member_id),
    ).fetchone()
    if code_owner is not None:
        raise GymError("Mã mặt này trùng mã hội viên của người khác")
    upsert_face_enrollment(conn, member_id, external_id)
    conn.execute(
        """
        UPDATE face_events
        SET member_id = ?, result = CASE WHEN result = 'rejected' THEN 'enrolled' ELSE result END
        WHERE external_member_id = ? AND member_id IS NULL
        """,
        (member_id, external_id),
    )
    conn.commit()
    return get_member(conn, int(member["id"]))


def member_detail(conn: sqlite3.Connection, member_id: int) -> dict:
    member = get_member(conn, member_id)
    subscriptions = list_subscriptions(conn, member_id)
    invoices = list_invoices(conn, member_id)
    payments = [
        _localize_times(item, ("paid_at",))
        for item in list_payments(conn)
        if int(item["member_id"]) == member_id
    ]
    checkins = [
        _localize_times(item)
        for item in rows_to_dicts(
            conn.execute(
                """
                SELECT c.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, p.name AS plan_name
                FROM checkins c
                JOIN members m ON m.id = c.member_id
                LEFT JOIN subscriptions s ON s.id = c.subscription_id
                LEFT JOIN plans p ON p.id = s.plan_id
                WHERE c.member_id = ?
                ORDER BY c.checkin_at DESC, c.id DESC
                LIMIT 30
                """,
                (member_id,),
            ).fetchall()
        )
    ]
    face_events = [
        _localize_times(item, ("occurred_at",))
        for item in rows_to_dicts(
            conn.execute(
                """
                SELECT e.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
                FROM face_events e
                LEFT JOIN members m ON m.id = e.member_id
                WHERE e.member_id = ?
                ORDER BY e.occurred_at DESC, e.id DESC
                LIMIT 20
                """,
                (member_id,),
            ).fetchall()
        )
    ]
    open_checkin = next((item for item in checkins if not item.get("checkout_at")), None)
    month_prefix = today().strftime("%Y-%m")
    attendance_rows = conn.execute(
        """
        SELECT date(checkin_at, ?) AS day, COUNT(*) AS visits, MIN(checkin_at) AS first_in, MAX(checkout_at) AS last_out
        FROM checkins WHERE member_id = ? AND result = 'accepted'
        GROUP BY date(checkin_at, ?) ORDER BY day DESC LIMIT 60
        """,
        (_tz_modifier(), member_id, _tz_modifier()),
    ).fetchall()
    attendance_dates = [
        _localize_times(item, ("first_in", "last_out")) for item in rows_to_dicts(attendance_rows)
    ]
    distinct_days = [parse_date(item["day"]) for item in attendance_dates]
    # Ngày bảo lưu là nghỉ có phép: không tính vào streak nhưng cũng không
    # làm đứt streak — streak chỉ đứt ở ngày nghỉ không phép.
    excused_days = set()
    for sub in conn.execute(
        "SELECT frozen_from, frozen_until FROM subscriptions WHERE member_id = ? AND frozen_from IS NOT NULL",
        (member_id,),
    ).fetchall():
        start = parse_date(sub["frozen_from"])
        end = parse_date(sub["frozen_until"]) if sub["frozen_until"] else today()
        day = start
        while day <= end and day <= today():
            excused_days.add(day)
            day += timedelta(days=1)
    streak = 0
    cursor = today()
    day_set = set(distinct_days)
    if cursor not in day_set and cursor not in excused_days:
        cursor -= timedelta(days=1)
    while cursor in day_set or cursor in excused_days:
        if cursor in day_set:
            streak += 1
        cursor -= timedelta(days=1)
    attendance = {
        "total_visits": int(member.get("visits_total") or 0),
        "total_days": int(member.get("workout_days_total") or 0),
        "days_this_month": sum(1 for item in attendance_dates if str(item["day"])[:7] == month_prefix),
        "visits_this_month": sum(int(item["visits"]) for item in attendance_dates if str(item["day"])[:7] == month_prefix),
        "last_checkin_at": member.get("last_checkin_at"),
        "current_streak_days": streak,
        "dates": attendance_dates,
    }
    return {
        "member": member,
        "attendance": attendance,
        "measurements": list_measurements(conn, member_id),
        "subscriptions": subscriptions,
        "invoices": invoices,
        "payments": payments[:30],
        "checkins": checkins,
        "face_events": face_events,
        "open_checkin": open_checkin,
        "sales": rows_to_dicts(conn.execute(
            """
            SELECT s.*, p.name AS product_name
            FROM sales s JOIN products p ON p.id = s.product_id
            WHERE s.member_id = ? ORDER BY s.created_at DESC, s.id DESC LIMIT 10
            """,
            (member_id,),
        ).fetchall()),
    }


@_serialized
def delete_member(conn: sqlite3.Connection, member_id: int, user_id: int | None = None) -> dict:
    member = get_member(conn, member_id)
    # Lượt quên check-out hôm trước tự đóng như đường điểm danh, không
    # chặn xóa oan; lượt đang trong phòng thật vẫn chặn ở dưới.
    close_stale_open_checkin(conn, member_id)
    # Gói xếp hàng chưa bắt đầu / đang bảo lưu / hết buổi vẫn là gói còn
    # hiệu lực (active_subscription chỉ thấy gói đang tập được hôm nay):
    # xóa hội viên lúc này là mất gói đã trả tiền.
    live_sub = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND status = 'active' AND end_date >= ? LIMIT 1",
        (member_id, today().isoformat()),
    ).fetchone()
    if live_sub is not None:
        raise GymError("Hội viên còn gói đang hoạt động, hủy gói trước khi xóa")
    if int(member.get("debt_vnd") or 0) > 0:
        raise GymError("Hội viên còn công nợ, thu đủ hoặc hủy hóa đơn trước khi xóa")
    open_row = conn.execute(
        "SELECT id FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' LIMIT 1",
        (member_id,),
    ).fetchone()
    if open_row is not None:
        raise GymError("Hội viên đang trong phòng tập, check-out trước khi xóa")
    future_pt = conn.execute(
        "SELECT id FROM pt_sessions WHERE member_id = ? AND status = 'scheduled' AND scheduled_at >= ? LIMIT 1",
        (member_id, _local_now_text()),
    ).fetchone()
    if future_pt is not None:
        raise GymError("Hội viên còn lịch PT sắp tới, hủy lịch trước khi xóa")
    future_class = conn.execute(
        """
        SELECT b.id FROM class_bookings b JOIN class_sessions s ON s.id = b.session_id
        WHERE b.member_id = ? AND b.status != 'cancelled' AND s.starts_at >= ? LIMIT 1
        """,
        (member_id, _local_now_text()),
    ).fetchone()
    if future_class is not None:
        raise GymError("Hội viên còn đặt chỗ lớp sắp tới, hủy đặt chỗ trước khi xóa")
    conn.execute(
        "UPDATE members SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (member_id,),
    )
    audit(conn, user_id, "delete_member", f"Xóa hội viên #{member_id} ({member['full_name']})")
    conn.commit()
    return {"ok": True}


@_serialized
def restore_member(conn: sqlite3.Connection, member_id: int, user_id: int | None = None) -> dict:
    row = conn.execute("SELECT id, code, phone FROM members WHERE id = ? AND deleted_at IS NOT NULL", (member_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hội viên đã xóa")
    # SĐT của người đã xóa có thể đã được hội viên mới dùng lại (chỉ mục
    # duy nhất chỉ tính người đang hoạt động): khôi phục lúc này vỡ
    # IntegrityError thô nếu không chặn trước.
    phone_owner = conn.execute(
        "SELECT id FROM members WHERE phone = ? AND deleted_at IS NULL AND id != ? LIMIT 1",
        (row["phone"], member_id),
    ).fetchone()
    if phone_owner is not None:
        raise GymError("Số điện thoại của hội viên đã xóa đang được hội viên khác sử dụng, không khôi phục được")
    conn.execute("UPDATE members SET deleted_at = NULL, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (member_id,))
    # Mã mặt của người này có thể đã bị người khác lấy trong lúc họ bị xóa
    # (mã của hội viên đã xóa được coi là còn trống): nếu vậy lần quét mã đó
    # sẽ nhận về người nào cũng được (LIMIT 1). Trả mã mặt của họ về mã hội
    # viên — mã này không bao giờ trùng ai nên lần quét sau nhận đúng người.
    enrolled = conn.execute(
        "SELECT external_member_id FROM member_face_enrollments WHERE member_id = ? AND status = 'enrolled' ORDER BY id DESC LIMIT 1",
        (member_id,),
    ).fetchone()
    if enrolled is not None and enrolled["external_member_id"] != row["code"]:
        if _face_external_in_use(conn, enrolled["external_member_id"], member_id):
            upsert_face_enrollment(conn, member_id, row["code"], commit=False)
    audit(conn, user_id, "restore_member", f"Hội viên #{member_id} được khôi phục")
    conn.commit()
    return get_member(conn, member_id)


def list_plans(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM plans WHERE deleted_at IS NULL ORDER BY price_vnd, name"
    ).fetchall()
    return rows_to_dicts(rows)


def _validate_plan_values(name: str, price: int, months: int, sessions: int | None, description: str) -> str:
    if price <= 0 or months <= 0:
        raise GymError("Gói tập cần giá hợp lệ và thời hạn lớn hơn 0")
    if price > 10**12 or months > 600:
        raise GymError("Giá hoặc thời hạn gói tập quá lớn")
    if sessions is not None and (sessions <= 0 or sessions > 100000):
        raise GymError("Số buổi phải lớn hơn 0 hoặc để trống")
    if len(name) > 100:
        raise GymError("Tên gói tập quá dài (tối đa 100 ký tự)")
    if len(description) > 1000:
        raise GymError("Mô tả gói tập quá dài")
    return name or f"{months} tháng"


@_serialized
def create_plan(conn: sqlite3.Connection, payload: dict) -> dict:
    name = _text_value(payload.get("name", ""), "Tên gói tập")
    price = _parse_int(payload.get("price_vnd", 0), "Giá gói tập không hợp lệ")
    months = _parse_int(payload.get("duration_months", 0), "Thời hạn gói tập không hợp lệ")
    sessions = _optional_int(payload.get("session_limit"))
    description = _text_value(payload.get("description", ""), "Mô tả gói tập")
    name = _validate_plan_values(name, price, months, sessions, description)
    duplicate = conn.execute(
        "SELECT id FROM plans WHERE deleted_at IS NULL AND duration_months = ? AND COALESCE(session_limit, -1) = COALESCE(?, -1) LIMIT 1",
        (months, sessions),
    ).fetchone()
    if duplicate:
        raise GymError("Đã có gói cùng thời hạn và số buổi, hãy sửa gói cũ thay vì tạo trùng")
    cur = conn.execute(
        """
        INSERT INTO plans(name, price_vnd, duration_months, session_limit, description, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, price, months, sessions, description, _bool_value(payload.get("is_active", True))),
    )
    conn.commit()
    return get_plan(conn, int(cur.lastrowid))


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict:
    row = conn.execute("SELECT * FROM plans WHERE id = ? AND deleted_at IS NULL", (plan_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy gói tập")
    return dict(row)


@_serialized
def update_plan(conn: sqlite3.Connection, plan_id: int, payload: dict) -> dict:
    current = get_plan(conn, plan_id)
    _check_version(current, payload, "Gói tập")
    name = _text_value(payload.get("name", current["name"]), "Tên gói tập")
    price = _parse_int(payload.get("price_vnd", current["price_vnd"]), "Giá gói tập không hợp lệ")
    months = _parse_int(payload.get("duration_months", current["duration_months"]), "Thời hạn gói tập không hợp lệ")
    sessions = _optional_int(payload.get("session_limit", current["session_limit"]))
    description = _text_value(payload.get("description", current["description"]), "Mô tả gói tập")
    name = _validate_plan_values(name, price, months, sessions, description)
    duplicate = conn.execute(
        "SELECT id FROM plans WHERE deleted_at IS NULL AND duration_months = ? AND COALESCE(session_limit, -1) = COALESCE(?, -1) AND id != ? LIMIT 1",
        (months, sessions, plan_id),
    ).fetchone()
    if duplicate:
        raise GymError("Đã có gói khác cùng thời hạn và số buổi")
    conn.execute(
        """
        UPDATE plans SET name = ?, price_vnd = ?, duration_months = ?, session_limit = ?,
            description = ?, is_active = ?, updated_at = CURRENT_TIMESTAMP, version = version + 1
        WHERE id = ?
        """,
        (name, price, months, sessions, description, _bool_value(payload.get("is_active", current["is_active"])), plan_id),
    )
    conn.commit()
    return get_plan(conn, plan_id)


@_serialized
def delete_plan(conn: sqlite3.Connection, plan_id: int) -> dict:
    get_plan(conn, plan_id)
    in_use = conn.execute(
        "SELECT id FROM subscriptions WHERE plan_id = ? AND status = 'active' AND end_date >= ? LIMIT 1",
        (plan_id, today().isoformat()),
    ).fetchone()
    if in_use:
        raise GymError("Gói đang có hội viên tập, không xóa được")
    conn.execute(
        "UPDATE plans SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (plan_id,),
    )
    conn.commit()
    return {"ok": True}


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return _parse_int(value)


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
        SELECT pr.*, p.name AS plan_name
        FROM promotions pr
        LEFT JOIN plans p ON p.id = pr.plan_id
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
        SELECT pr.*, p.name AS plan_name
        FROM promotions pr
        LEFT JOIN plans p ON p.id = pr.plan_id
        WHERE pr.id = ? AND pr.deleted_at IS NULL
        """,
        (promotion_id,),
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy khuyến mại")
    return enrich_promotion(dict(row))


def validate_promotion_payload(conn: sqlite3.Connection, payload: dict, current: dict | None = None) -> dict:
    current = current or {}
    name = _text_value(payload.get("name", current.get("name", "")), "Tên khuyến mại")
    if len(name) > 100:
        raise GymError("Tên khuyến mại quá dài (tối đa 100 ký tự)")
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
    if benefit_type not in {"discount_percent", "discount_fixed", "bonus_days"}:
        raise GymError("Loại khuyến mại không hợp lệ")
    applies_to = str(payload.get("applies_to", current.get("applies_to", "new_member" if benefit_type == "bonus_days" else "all")))
    if applies_to not in {"all", "new_member", "renewal"}:
        raise GymError("Đối tượng áp dụng khuyến mại không hợp lệ")
    discount_value = _parse_int(payload.get("discount_value", current.get("discount_value", 0)) or 0, "Giá trị giảm không hợp lệ")
    bonus_days = _parse_int(payload.get("bonus_days", current.get("bonus_days", 0)) or 0, "Số ngày tặng thêm không hợp lệ")
    if benefit_type == "discount_percent":
        if discount_value < 1 or discount_value > 100:
            raise GymError("Giảm theo phần trăm phải từ 1 đến 100")
        bonus_days = 0
    elif benefit_type == "discount_fixed":
        if discount_value <= 0 or discount_value > 10**12:
            raise GymError("Số tiền giảm phải lớn hơn 0")
        bonus_days = 0
    else:
        if bonus_days <= 0 or bonus_days > 3650:
            raise GymError("Số ngày tặng thêm phải từ 1 đến 3650")
        discount_value = 0
    usage_limit = _optional_int(payload.get("usage_limit", current.get("usage_limit")))
    if usage_limit is not None and (usage_limit <= 0 or usage_limit > 1000000):
        raise GymError("Giới hạn sử dụng khuyến mại phải lớn hơn 0")
    return {
        "usage_limit": usage_limit,
        "name": name,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "plan_id": plan_id,
        "benefit_type": benefit_type,
        "discount_value": discount_value,
        "bonus_days": bonus_days,
        "applies_to": applies_to,
        "is_active": _bool_value(payload.get("is_active", current.get("is_active", 1))),
    }


@_serialized
def create_promotion(conn: sqlite3.Connection, payload: dict) -> dict:
    data = validate_promotion_payload(conn, payload)
    cur = conn.execute(
        """
        INSERT INTO promotions(name, start_date, end_date, plan_id, benefit_type, discount_value, bonus_days, applies_to, is_active, usage_limit)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["bonus_days"], data["applies_to"], data["is_active"], data.get("usage_limit")),
    )
    conn.commit()
    return get_promotion(conn, int(cur.lastrowid))


@_serialized
def update_promotion(conn: sqlite3.Connection, promotion_id: int, payload: dict) -> dict:
    current = get_promotion(conn, promotion_id)
    _check_version(current, payload, "Khuyến mại")
    data = validate_promotion_payload(conn, payload, current)
    conn.execute(
        """
        UPDATE promotions SET name = ?, start_date = ?, end_date = ?, plan_id = ?, benefit_type = ?,
            discount_value = ?, bonus_days = ?, applies_to = ?, is_active = ?, usage_limit = ?, updated_at = CURRENT_TIMESTAMP, version = version + 1
        WHERE id = ?
        """,
        (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["bonus_days"], data["applies_to"], data["is_active"], data.get("usage_limit"), promotion_id),
    )
    conn.commit()
    return get_promotion(conn, promotion_id)


@_serialized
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



def promotion_value_for_plan(promotion: dict, plan: dict) -> int:
    price = int(plan["price_vnd"])
    if promotion["benefit_type"] == "discount_percent":
        return round(price * int(promotion["discount_value"] or 0) / 100)
    if promotion["benefit_type"] == "discount_fixed":
        return min(int(promotion["discount_value"] or 0), price)
    months = max(int(plan["duration_months"]) * 30, 1)
    return round(price * int(promotion.get("bonus_days") or 0) / months)


def best_promotion(conn: sqlite3.Connection, plan_id: int, member_id: int, registration_date: date | None = None) -> dict | None:
    """Ưu đãi tốt nhất còn hiệu lực vào ngày đăng ký cho gói và hội viên này."""
    plan = get_plan(conn, plan_id)
    registered_on = registration_date or today()
    previous = conn.execute("SELECT COUNT(*) AS total FROM subscriptions WHERE member_id = ?", (member_id,)).fetchone()["total"]
    best = None
    best_value = 0
    for promo in list_promotions(conn):
        if promotion_status(promo, registered_on) != "active":
            continue
        if promo.get("plan_id") is not None and int(promo["plan_id"]) != int(plan_id):
            continue
        if promo.get("applies_to") == "new_member" and int(previous) > 0:
            continue
        if promo.get("applies_to") == "renewal" and int(previous) == 0:
            continue
        if promo.get("usage_limit"):
            # Chỉ tính gói còn hiệu lực: gói đã hủy/đổi thì nhả suất lại.
            used = conn.execute("SELECT COUNT(*) AS total FROM subscriptions WHERE promotion_id = ? AND status = 'active'", (promo["id"],)).fetchone()["total"]
            if int(used) >= int(promo["usage_limit"]):
                continue
        value = promotion_value_for_plan(promo, plan)
        if value > best_value:
            best, best_value = promo, value
    return best


def validate_promotion_for_subscription(
    conn: sqlite3.Connection,
    promotion_id: object,
    plan_id: int,
    member_id: int,
    registration_date: date | None = None,
) -> dict | None:
    if promotion_id in (None, ""):
        return None
    promotion = get_promotion(conn, _parse_int(promotion_id, "Khuyến mại không hợp lệ"))
    # Khuyến mại tính theo ngày đăng ký (ngày lập đăng ký), không theo ngày bắt đầu tập:
    # đăng ký trong đợt khuyến mại rồi bắt đầu tập sau vẫn được hưởng.
    registered_on = registration_date or today()
    if promotion_status(promotion, registered_on) != "active":
        raise GymError("Khuyến mại không còn hiệu lực vào ngày đăng ký")
    if promotion["plan_id"] is not None and int(promotion["plan_id"]) != plan_id:
        raise GymError("Khuyến mại không áp dụng cho gói này")
    usage_limit = promotion.get("usage_limit")
    if usage_limit:
        # Chỉ tính gói còn hiệu lực: gói đã hủy/đổi thì nhả suất lại.
        used = conn.execute("SELECT COUNT(*) AS total FROM subscriptions WHERE promotion_id = ? AND status = 'active'", (promotion["id"],)).fetchone()["total"]
        if int(used) >= int(usage_limit):
            raise GymError("Khuyến mại đã đạt giới hạn số lượng sử dụng")
    applies_to = promotion.get("applies_to") or "all"
    if applies_to != "all":
        previous = conn.execute("SELECT COUNT(*) AS total FROM subscriptions WHERE member_id = ?", (member_id,)).fetchone()["total"]
        if applies_to == "new_member" and int(previous) > 0:
            raise GymError("Khuyến mại này chỉ áp dụng cho thành viên mới đăng ký lần đầu")
        if applies_to == "renewal" and int(previous) == 0:
            raise GymError("Khuyến mại này chỉ áp dụng cho thành viên gia hạn")
    return promotion


def active_subscription(conn: sqlite3.Connection, member_id: int, on: date | None = None) -> dict | None:
    day = (on or today()).isoformat()
    row = conn.execute(
        """
        SELECT s.*, p.name AS plan_name, p.price_vnd AS plan_price_vnd, pr.name AS promotion_name
        FROM subscriptions s JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = s.promotion_id
        WHERE s.member_id = ? AND s.status = 'active' AND s.start_date <= ? AND s.end_date >= ?
          AND (s.frozen_until IS NULL OR s.frozen_until < ?)
          AND (s.sessions_total IS NULL OR s.sessions_used < s.sessions_total)
        ORDER BY s.end_date DESC
        LIMIT 1
        """,
        (member_id, day, day, day),
    ).fetchone()
    return row_to_dict(row)


def get_subscription(conn: sqlite3.Connection, subscription_id: int) -> dict:
    row = conn.execute(
        """
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, p.name AS plan_name, pr.name AS promotion_name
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
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, p.name AS plan_name, pr.name AS promotion_name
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
    data = rows_to_dicts(conn.execute(sql, params).fetchall())
    for item in data:
        # Ngày đăng ký có chương trình khuyến mại nhưng không được áp dụng?
        # Khuyến mại tính theo NGÀY ĐĂNG KÝ (ngày lập đăng ký, tức ngày địa
        # phương của created_at), không theo ngày bắt đầu tập — giống hệt
        # validate_promotion_for_subscription. Dùng start_date sẽ sai khi
        # gia hạn (đăng ký hôm nay, gói bắt đầu sau khi khuyến mại đã hết)
        # hoặc đăng ký trước khi khuyến mại chạy mà gói bắt đầu trong đợt.
        created_at = str(item.get("created_at") or "")
        registration_day = parse_date(_local_date_of(created_at)) if created_at else parse_date(item["start_date"])
        previous = conn.execute(
            "SELECT COUNT(*) AS total FROM subscriptions WHERE member_id = ? AND id < ?",
            (item["member_id"], item["id"]),
        ).fetchone()["total"]
        missed = []
        for promo in list_promotions(conn):
            if promotion_status(promo, registration_day) != "active":
                continue
            if promo.get("plan_id") is not None and int(promo["plan_id"]) != int(item["plan_id"]):
                continue
            if promo.get("applies_to") == "new_member" and int(previous) > 0:
                continue
            if promo.get("applies_to") == "renewal" and int(previous) == 0:
                continue
            if item.get("promotion_id") and int(item["promotion_id"]) == int(promo["id"]):
                continue
            missed.append(promo["name"])
        item["missed_promotions"] = missed
    return data


@_serialized
def create_subscription(conn: sqlite3.Connection, payload: dict, renewed_from_id: int | None = None, created_by: int | None = None, queue_after_existing: bool = True) -> dict:
    member_id = _parse_int(payload.get("member_id", 0), "Hội viên không hợp lệ")
    plan_id = _parse_int(payload.get("plan_id", 0), "Gói tập không hợp lệ")
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    plan = get_plan(conn, plan_id)
    if not plan["is_active"]:
        raise GymError("Gói tập đang ngừng bán")
    registration_date = parse_date(payload.get("registration_date")) if payload.get("registration_date") else None
    # Không chọn khuyến mại thì tự áp dụng ưu đãi tốt nhất đang chạy (thêm hội viên
    # mới chọn gói là tự được hưởng). Chỉ khi người làm chọn rõ "Không áp dụng"
    # (gửi promotion_id = null) thì mới không áp dụng.
    if "promotion_id" not in payload:
        best = best_promotion(conn, plan_id, member_id, registration_date)
        payload = {**payload, "promotion_id": best["id"] if best else None}
    promotion = validate_promotion_for_subscription(conn, payload.get("promotion_id"), plan_id, member_id, registration_date)
    start = parse_date(payload.get("start_date"))
    bonus_days = int(promotion["bonus_days"]) if promotion and promotion["benefit_type"] == "bonus_days" else 0
    end = _subscription_end_or_error(start, int(plan["duration_months"]), bonus_days)
    # Mua thêm khi gói cũ còn hạn: gói mới xếp hàng bắt đầu sau khi mọi gói chồng chéo kết thúc.
    # Đổi gói thì gói mới thay gói hiện tại chạy từ hôm nay, chuỗi xếp hàng
    # phía sau dời ra sau gói mới (change_subscription lo phần dời).
    while queue_after_existing:
        overlap = conn.execute(
            """
            SELECT MAX(end_date) AS last_end FROM subscriptions
            WHERE member_id = ? AND status = 'active' AND start_date <= ? AND end_date >= ?
            """,
            (member_id, end.isoformat(), start.isoformat()),
        ).fetchone()
        if overlap is None or not overlap["last_end"]:
            break
        start = parse_date(overlap["last_end"]) + timedelta(days=1)
        end = _subscription_end_or_error(start, int(plan["duration_months"]), bonus_days)
    price = int(plan["price_vnd"])
    extra_discount = _parse_int(payload.get("extra_discount_vnd", 0) or 0, "Số tiền trừ không hợp lệ")
    if extra_discount < 0:
        raise GymError("Số tiền trừ không hợp lệ")
    discount = min(promotion_discount(promotion, price) + extra_discount, price)
    invoice_status = "paid" if price - discount <= 0 else "unpaid"
    notes = []
    if promotion:
        notes.append(f"Khuyến mại: {promotion['name']}")
    if extra_discount:
        notes.append(f"Trừ giá trị gói cũ còn lại: {extra_discount:,}đ".replace(",", "."))
    try:
        cur = conn.execute(
            """
            INSERT INTO subscriptions(member_id, plan_id, promotion_id, start_date, end_date, sessions_total, renewed_from_id, bonus_days_applied)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, plan_id, promotion["id"] if promotion else None, start.isoformat(), end.isoformat(), plan["session_limit"], renewed_from_id, bonus_days),
        )
        subscription_id = int(cur.lastrowid)
        inv_cur = conn.execute(
            """
            INSERT INTO invoices(member_id, subscription_id, promotion_id, total_vnd, discount_vnd, status, note, due_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, subscription_id, promotion["id"] if promotion else None, price, discount, invoice_status, "; ".join(notes), max(today() + timedelta(days=7), start).isoformat()),
        )
        conn.execute("UPDATE invoices SET code = ? WHERE id = ?", (f"HD{int(inv_cur.lastrowid):06d}", int(inv_cur.lastrowid)))
        if created_by is not None:
            audit(conn, created_by, "create_subscription", f"Đăng ký gói {plan['name']} cho hội viên #{member_id}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return get_subscription(conn, subscription_id)


@_serialized
def renew_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    old = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if old is None:
        raise GymError("Không tìm thấy đăng ký gói")
    if old["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã hủy/đổi, hãy đăng ký gói mới thay vì gia hạn")
    close_stale_open_checkin(conn, int(old["member_id"]))
    # Gói này đã có gói gia hạn xếp hàng thì không gia hạn nữa — bấm 2 lần
    # (hoặc 2 người cùng bấm) không được tạo 2 gói + 2 hóa đơn. Muốn gia hạn
    # tiếp thì gia hạn gói mới xếp hàng sau.
    existing = conn.execute(
        "SELECT id FROM subscriptions WHERE renewed_from_id = ? AND status = 'active' LIMIT 1",
        (subscription_id,),
    ).fetchone()
    if existing is not None:
        raise GymError("Gói này đã được gia hạn rồi, hãy gia hạn gói mới xếp hàng sau")
    old_end = parse_date(old["end_date"])
    start = max(today(), old_end + timedelta(days=1)) if old["status"] == "active" and old_end >= today() else today()
    return create_subscription(
        conn,
        {"member_id": old["member_id"], "plan_id": payload.get("plan_id") or old["plan_id"], "start_date": start.isoformat(), "promotion_id": payload.get("promotion_id")},
        renewed_from_id=subscription_id,
        created_by=user_id,
    )


@_serialized
def change_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    old = conn.execute("SELECT * FROM subscriptions WHERE id = ?", (subscription_id,)).fetchone()
    if old is None:
        raise GymError("Không tìm thấy đăng ký gói")
    if old["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã hủy/đổi, không đổi tiếp được")
    raw_plan_id = payload.get("plan_id")
    new_plan_id = int(old["plan_id"]) if raw_plan_id in (None, "") else _parse_int(raw_plan_id, "Gói tập không hợp lệ")
    if new_plan_id == int(old["plan_id"]):
        raise GymError("Gói mới trùng gói cũ, hãy dùng Gia hạn")
    # Kiểm tra gói mới trước khi chạm vào gói cũ: đổi thất bại thì gói cũ phải còn nguyên.
    member = get_member(conn, int(old["member_id"]))
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    new_plan = get_plan(conn, new_plan_id)
    if not new_plan["is_active"]:
        raise GymError("Gói tập đang ngừng bán")
    validate_promotion_for_subscription(conn, payload.get("promotion_id"), new_plan_id, int(old["member_id"]))
    close_stale_open_checkin(conn, int(old["member_id"]))
    # Đổi gói: trừ giá trị phần chưa dùng của gói cũ vào hóa đơn gói mới.
    credit = 0
    invoice = conn.execute(
        "SELECT * FROM invoices WHERE subscription_id = ? ORDER BY id DESC LIMIT 1", (subscription_id,)
    ).fetchone()
    if invoice is not None and old["status"] == "active":
        net_price = max(int(invoice["total_vnd"]) - int(invoice["discount_vnd"]), 0)
        if old["sessions_total"]:
            remaining = max(int(old["sessions_total"]) - int(old["sessions_used"]), 0)
            credit = round(net_price * remaining / int(old["sessions_total"]))
        else:
            start = parse_date(old["start_date"])
            end = parse_date(old["end_date"])
            total_days = max((end - start).days + 1, 1)
            remaining_days = max((end - today()).days + 1, 0) if end >= today() else 0
            credit = round(net_price * remaining_days / total_days)
    yesterday = (today() - timedelta(days=1)).isoformat()
    conn.execute(
        "UPDATE subscriptions SET status = 'changed', end_date = CASE WHEN end_date > ? THEN ? ELSE end_date END, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (yesterday, yesterday, subscription_id),
    )
    audit(conn, user_id, "change_subscription", f"Đổi gói #{subscription_id} sang gói #{new_plan_id}, trừ {credit}đ giá trị chưa dùng")
    # Gói cũ đã bắt đầu: gói mới thay thế chạy từ hôm nay, không xếp sau
    # chuỗi gia hạn đã mua (xếp sau thì hội viên không có gói nào chạy
    # hôm nay); chuỗi xếp hàng dời ra sau gói mới như khi bảo lưu.
    replaces_started = parse_date(old["start_date"]) <= today()
    try:
        new_sub = create_subscription(
            conn,
            {"member_id": old["member_id"], "plan_id": new_plan_id, "start_date": today().isoformat(), "promotion_id": payload.get("promotion_id"), "extra_discount_vnd": credit},
            renewed_from_id=subscription_id,
            created_by=user_id,
            queue_after_existing=not replaces_started,
        )
        if replaces_started:
            _shift_overlapping_queued(
                conn, int(old["member_id"]), int(new_sub["id"]),
                parse_date(new_sub["end_date"]),
            )
            conn.commit()
            new_sub = get_subscription(conn, int(new_sub["id"]))
        return new_sub
    except Exception:
        conn.rollback()
        raise


def get_invoice(conn: sqlite3.Connection, invoice_id: int) -> dict:
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn")
    data = dict(row)
    data["code"] = data.get("code") or f"HD{invoice_id:06d}"
    return data


def invoice_debt(invoice: dict) -> int:
    # Hóa đơn đã hủy không còn công nợ: phần chưa trả bị hủy theo gói,
    # phần đã trả đã hoàn/trừ vào paid_vnd lúc hủy. Tính nợ cho hóa đơn
    # hủy thì giao diện hiện nút Thu tiền + mã QR cho hóa đơn không thu
    # được nữa, lệch với nợ hội viên/chuông (vốn loại hóa đơn hủy).
    if invoice.get("status") == "cancelled":
        return 0
    return max(int(invoice["total_vnd"]) - int(invoice["discount_vnd"]) - int(invoice["paid_vnd"]), 0)


def list_invoices(conn: sqlite3.Connection, member_id: int | None = None) -> list[dict]:
    sql = """
        SELECT i.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar,
               p.name AS plan_name, pr.name AS promotion_name,
               pay_agg.last_paid AS last_paid_at, pay_agg.first_paid AS first_paid_at
        FROM invoices i
        JOIN members m ON m.id = i.member_id
        LEFT JOIN subscriptions s ON s.id = i.subscription_id
        LEFT JOIN plans p ON p.id = s.plan_id
        LEFT JOIN promotions pr ON pr.id = i.promotion_id
        LEFT JOIN (
            SELECT invoice_id, MAX(paid_at) AS last_paid, MIN(paid_at) AS first_paid
            FROM payments
            GROUP BY invoice_id
        ) pay_agg ON pay_agg.invoice_id = i.id
    """
    params: tuple = ()
    if member_id:
        sql += " WHERE i.member_id = ?"
        params = (member_id,)
    sql += " ORDER BY i.issued_at DESC, i.id DESC"
    data = rows_to_dicts(conn.execute(sql, params).fetchall())
    today_iso = today().isoformat()
    for item in data:
        item["debt_vnd"] = invoice_debt(item)
        # paid_at lưu UTC; biên nhận/hồ sơ cắt 10 ký tự đầu làm ngày thanh
        # toán nên phải đổi về giờ địa phương trước (00:30 giờ VN là 17:30
        # UTC hôm trước, không đổi thì biên nhận lệch ngày).
        _localize_times(item, ("last_paid_at", "first_paid_at"))
        item["overdue"] = bool(item["debt_vnd"] > 0 and item.get("due_date") and item["due_date"] < today_iso and item["status"] != "cancelled")
    return data


@_serialized
def record_payment(conn: sqlite3.Connection, payload: dict, received_by: int | None = None) -> dict:
    invoice_id = _parse_int(payload.get("invoice_id", 0), "Hóa đơn không hợp lệ")
    amount = _parse_int(payload.get("amount_vnd", 0), "Số tiền thanh toán không hợp lệ")
    method = str(payload.get("method", "cash"))
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán chỉ gồm tiền mặt hoặc chuyển khoản")
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if invoice is None:
        raise GymError("Không tìm thấy hóa đơn")
    if invoice["status"] == "cancelled":
        raise GymError("Hóa đơn đã hủy, không thu tiền được")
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
    if received_by is not None:
        code = invoice["code"] or f"HD{invoice_id:06d}"
        audit(conn, received_by, "record_payment", f"Thu {amount:,}đ hóa đơn {code}".replace(",", "."))
    conn.commit()
    row = conn.execute("SELECT * FROM payments WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    return dict(row)


def list_payments(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT pay.*, i.member_id, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
        FROM payments pay
        JOIN invoices i ON i.id = pay.invoice_id
        JOIN members m ON m.id = i.member_id
        ORDER BY pay.paid_at DESC, pay.id DESC
        """
    ).fetchall()
    return rows_to_dicts(rows)


def close_stale_open_checkin(conn: sqlite3.Connection, member_id: int, event_day: date | None = None) -> None:
    """Hội viên quên check-out hôm trước: tự đóng lượt cũ cuối ngày đó để hôm nay check-in mới.

    Có giờ ân hạn 30 phút: lượt vào cách đây chưa tới 30 phút mà vô tình qua
    nửa đêm (vào 23:58, quét ra 00:01) thì không coi là "quên hôm trước" —
    quét mặt phải check-out lượt đó chứ không mở lượt mới.
    """
    day = (event_day or today()).isoformat()
    row = conn.execute(
        """
        SELECT * FROM checkins
        WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' AND date(checkin_at, ?) < ?
          AND (julianday('now') - julianday(checkin_at)) * 86400 >= 1800
        ORDER BY id DESC LIMIT 1
        """,
        (member_id, _tz_modifier(), day),
    ).fetchone()
    if row is not None:
        # Cuối ngày địa phương của lượt cũ, lưu theo UTC như mọi mốc khác để
        # lúc đọc đổi về vẫn là 23:59:59 ngày đó (trước đây lưu thẳng giờ địa
        # phương nên sau khi thêm chiều đọc đổi UTC→địa phương thì lệch +7h).
        local_day = _local_date_of(str(row["checkin_at"]))
        checkout_utc = _to_utc_text(f"{local_day} 23:59:59")
        conn.execute(
            "UPDATE checkins SET checkout_at = ?, note = TRIM(note || ' Tự đóng do quên check-out') WHERE id = ?",
            (checkout_utc, row["id"]),
        )
        conn.commit()


def subscription_block_reason(conn: sqlite3.Connection, member_id: int, event_day: date | None = None) -> str:
    day = (event_day or today()).isoformat()
    frozen = conn.execute(
        "SELECT frozen_until FROM subscriptions WHERE member_id = ? AND status = 'active' AND frozen_until IS NOT NULL AND frozen_until >= ? ORDER BY frozen_until DESC LIMIT 1",
        (member_id, day),
    ).fetchone()
    if frozen:
        return f"Gói đang bảo lưu đến {frozen['frozen_until']}"
    exhausted = conn.execute(
        """
        SELECT id FROM subscriptions
        WHERE member_id = ? AND status = 'active' AND start_date <= ? AND end_date >= ?
          AND sessions_total IS NOT NULL AND sessions_used >= sessions_total
        LIMIT 1
        """,
        (member_id, day, day),
    ).fetchone()
    if exhausted:
        return "Đã hết buổi tập trong gói"
    future = conn.execute(
        "SELECT start_date FROM subscriptions WHERE member_id = ? AND status = 'active' AND start_date > ? ORDER BY start_date LIMIT 1",
        (member_id, day),
    ).fetchone()
    if future:
        return f"Gói bắt đầu từ {future['start_date']}, chưa tới ngày tập"
    expired = conn.execute(
        "SELECT end_date FROM subscriptions WHERE member_id = ? AND status = 'active' AND end_date < ? ORDER BY end_date DESC LIMIT 1",
        (member_id, day),
    ).fetchone()
    if expired:
        return f"Gói đã hết hạn ngày {expired['end_date']}"
    trial = conn.execute("SELECT trial_until FROM members WHERE id = ?", (member_id,)).fetchone()
    if trial and trial["trial_until"]:
        return f"Đã hết hạn tập thử ngày {trial['trial_until']}, cần đăng ký gói"
    return "Hội viên chưa đăng ký gói tập"


@_serialized
def check_in(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    member_id = _parse_int(payload.get("member_id", 0), "Hội viên không hợp lệ")
    source = str(payload.get("source", "manual"))
    if source not in {"manual", "face"}:
        raise GymError("Nguồn điểm danh không hợp lệ")
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    occurred_at = str(payload.get("occurred_at") or payload.get("checkin_at") or "").strip()
    event_day = parse_date(occurred_at[:10]) if occurred_at else None
    if event_day is not None and event_day > today():
        raise GymError("Thời gian điểm danh không được ở tương lai")
    # Lưu theo giờ UTC như CURRENT_TIMESTAMP; ngày địa phương vẫn tính từ occurred_at gốc.
    occurred_utc = _to_utc_text(occurred_at) if occurred_at else ""
    close_stale_open_checkin(conn, member_id, event_day)
    open_row = conn.execute(
        "SELECT * FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' ORDER BY id DESC LIMIT 1",
        (member_id,),
    ).fetchone()
    if open_row is not None:
        raise GymError("Hội viên đang trong phòng tập, cần check-out trước")
    subscription = active_subscription(conn, member_id, event_day)
    trial_active = _trial_active(
        conn, member_id, member.get("trial_until"), (event_day or today()).isoformat()
    )
    if subscription is None and not trial_active:
        raise GymError(subscription_block_reason(conn, member_id, event_day))
    if occurred_at:
        cur = conn.execute(
            """
            INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note, checkin_at)
            VALUES (?, ?, ?, ?, ?, 'accepted', ?, ?)
            """,
            (member_id, subscription["id"] if subscription else None, source, payload.get("device_id"), payload.get("match_score"), (str(payload.get("note", "")).strip() or "Tập thử") if subscription is None else str(payload.get("note", "")).strip(), occurred_utc),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note)
            VALUES (?, ?, ?, ?, ?, 'accepted', ?)
            """,
            (member_id, subscription["id"] if subscription else None, source, payload.get("device_id"), payload.get("match_score"), (str(payload.get("note", "")).strip() or "Tập thử") if subscription is None else str(payload.get("note", "")).strip()),
        )
    if subscription and subscription["sessions_total"] is not None:
        conn.execute(
            "UPDATE subscriptions SET sessions_used = sessions_used + 1, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (subscription["id"],),
        )
    if user_id is not None:
        audit(conn, user_id, "check_in", f"Check-in hội viên #{member_id} ({member['full_name']})")
    conn.commit()
    result = get_checkin(conn, int(cur.lastrowid))
    debt = int(member.get("debt_vnd") or 0)
    if debt > 0:
        result["warning"] = f"Hội viên còn nợ {debt:,}đ".replace(",", ".")
    return result


@_serialized
def check_out(conn: sqlite3.Connection, checkin_id: int, checkout_at: str | None = None, user_id: int | None = None) -> dict:
    row = conn.execute("SELECT * FROM checkins WHERE id = ?", (checkin_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt điểm danh")
    if row["checkout_at"]:
        raise GymError("Lượt điểm danh đã check-out")
    if checkout_at:
        conn.execute("UPDATE checkins SET checkout_at = ? WHERE id = ?", (_to_utc_text(checkout_at), checkin_id))
    else:
        conn.execute("UPDATE checkins SET checkout_at = CURRENT_TIMESTAMP WHERE id = ?", (checkin_id,))
    if user_id is not None:
        audit(conn, user_id, "check_out", f"Check-out hội viên #{row['member_id']}")
    conn.commit()
    return get_checkin(conn, checkin_id)


@_serialized
def close_all_open_checkins(conn: sqlite3.Connection, checkout_at: str | None = None) -> dict:
    """Đóng cửa: check-out đồng loạt mọi lượt còn mở, ghi giờ ra là lúc đóng cửa.

    Lượt quên check-out hôm trước đóng cuối ngày hôm qua như mọi đường
    khác, không ghi giờ ra là lúc đóng cửa hôm nay; lượt ân hạn qua nửa
    đêm (vào chưa tới 30 phút) vẫn đóng lúc đóng cửa."""
    now = _to_utc_text(checkout_at) if checkout_at else (datetime.now() - _local_utc_offset()).strftime("%Y-%m-%d %H:%M:%S")
    open_rows = conn.execute(
        "SELECT id, member_id FROM checkins"
        " WHERE checkout_at IS NULL AND result = 'accepted'"
    ).fetchall()
    for member_id in {int(row["member_id"]) for row in open_rows}:
        close_stale_open_checkin(conn, member_id)
    rows = conn.execute(
        "SELECT id FROM checkins WHERE checkout_at IS NULL AND result = 'accepted'"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE checkins SET checkout_at = ?, note = TRIM(COALESCE(note, '') || ' Tự đóng lúc đóng cửa') WHERE id = ?",
            (now, row["id"]),
        )
    conn.commit()
    return {"closed": len(open_rows)}


def get_checkin(conn: sqlite3.Connection, checkin_id: int) -> dict:
    row = conn.execute(
        """
        SELECT c.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, p.name AS plan_name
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
    return _localize_times(dict(row))


def list_checkins(conn: sqlite3.Connection, query: str = "", day: str = "") -> list[dict]:
    query = (query or "").strip()
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    q = f"%{escaped}%"
    phone_digits = normalize_phone(query)
    extra_member_ids: list[int] = []
    if query:
        needle = _strip_diacritics(query)
        for row in conn.execute("SELECT id, full_name, phone, code FROM members WHERE deleted_at IS NULL").fetchall():
            hay = " ".join((_strip_diacritics(row["full_name"]), _strip_diacritics(row["phone"]), _strip_diacritics(row["code"])))
            if needle in hay:
                extra_member_ids.append(int(row["id"]))
    phone_clause = " OR m.phone LIKE ? ESCAPE '\\'" if phone_digits else ""
    id_clause = ""
    params: list[object] = [q, q, q, q]
    if phone_digits:
        params.append(f"%{phone_digits}%")
    if extra_member_ids:
        id_clause = f" OR m.id IN ({','.join('?' for _ in extra_member_ids)})"
        params.extend(extra_member_ids)
    params.extend([day, _tz_modifier(), day])
    rows = conn.execute(
        f"""
        SELECT c.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, p.name AS plan_name
        FROM checkins c
        JOIN members m ON m.id = c.member_id
        LEFT JOIN subscriptions s ON s.id = c.subscription_id
        LEFT JOIN plans p ON p.id = s.plan_id
        WHERE (? = '%%' OR m.full_name LIKE ? ESCAPE '\\' OR m.phone LIKE ? ESCAPE '\\' OR m.code LIKE ? ESCAPE '\\'{phone_clause}{id_clause})
          AND (? = '' OR date(c.checkin_at, ?) = ?)
        ORDER BY c.checkin_at DESC, c.id DESC
        LIMIT 300
        """,
        tuple(params),
    ).fetchall()
    return [_localize_times(item) for item in rows_to_dicts(rows)]


def _extract_face_identifier(payload: dict) -> str:
    keys = (
        "external_member_id",
        "member_code",
        "identifier",
        "person_id",
        "personId",
        "user_id",
        "userId",
        "face_id",
        "faceId",
        "employee_id",
        "employeeId",
        "staff_id",
        "code",
    )
    for key in keys:
        value = payload.get(key)
        # Chỉ nhận mã dạng chữ/số nguyên: list/dict/bool/float lẻ biến thành
        # chuỗi "['HV0001']" lưu vào DB và poll trả về mãi.
        if isinstance(value, bool):
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()[:128]
    for nested_key in ("data", "person", "user", "employee", "member"):
        nested = payload.get(nested_key)
        if isinstance(nested, dict):
            value = _extract_face_identifier(nested)
            if value:
                return value
    return ""


def _looks_like_phone(identifier: str) -> bool:
    """Mã nhận diện có phải SĐT không: chỉ gồm số (có thể có +, khoảng trắng, ., -).

    normalize_phone() bỏ hết chữ cái nên mã mặt "FACE-0900001303" cũng thành
    SĐT 0900001303 — máy quét sẽ nhận nhầm người khác. Chỉ đối chiếu SĐT khi
    mã không chứa chữ cái.
    """
    text = str(identifier or "").strip().lstrip("+").replace(" ", "").replace(".", "").replace("-", "")
    return text.isdigit() and 9 <= len(text) <= 11


def resolve_face_member(conn: sqlite3.Connection, payload: dict) -> dict:
    if payload.get("member_id"):
        return get_member(conn, _parse_int(payload["member_id"], "Hội viên không hợp lệ"))
    identifier = _extract_face_identifier(payload)
    if not identifier:
        raise GymError("Thiếu mã nhận diện từ máy quét")
    # 1) Mã hội viên.
    row = conn.execute(
        "SELECT * FROM members WHERE deleted_at IS NULL AND code = ? LIMIT 1",
        (identifier,),
    ).fetchone()
    if row is not None:
        return enrich_member(conn, row)
    # 2) Mã mặt đã đăng ký — TRƯỚC SĐT: mã mặt toàn số (vd "0900001303")
    # mà đối chiếu SĐT trước sẽ nhận nhầm sang chủ số đó.
    row = conn.execute(
        """
        SELECT m.* FROM member_face_enrollments e
        JOIN members m ON m.id = e.member_id
        WHERE e.external_member_id = ? AND e.status = 'enrolled' AND m.deleted_at IS NULL
        LIMIT 1
        """,
        (identifier,),
    ).fetchone()
    if row is not None:
        return enrich_member(conn, row)
    # 3) SĐT — chỉ khi mã thật sự trông như SĐT.
    if _looks_like_phone(identifier):
        row = conn.execute(
            "SELECT * FROM members WHERE deleted_at IS NULL AND (phone = ? OR phone = ?) LIMIT 1",
            (identifier, normalize_phone(identifier)),
        ).fetchone()
        if row is not None:
            return enrich_member(conn, row)
    raise GymError("Không nhận diện được hội viên")


def _safe_device_id(value: object) -> int | None:
    try:
        return _optional_int(value)
    except GymError:
        return None


def _safe_match_score(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        score = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return score if math.isfinite(score) else None


def _cap_payload(node: object, depth: int = 0) -> object:
    """Cắt payload máy quét trước khi lưu: trường lạ dài hàng MB nằm nguyên
    trong raw_payload thì mỗi lượt poll trả về hàng MB cho trình duyệt."""
    if isinstance(node, str):
        return node[:1000]
    if depth > 6:
        return None
    if isinstance(node, dict):
        return {str(key)[:100]: _cap_payload(val, depth + 1) for key, val in list(node.items())[:50]}
    if isinstance(node, list):
        return [_cap_payload(item, depth + 1) for item in node[:50]]
    return node


def record_face_event(
    conn: sqlite3.Connection, payload: dict, member_id: int | None, result: str, reason: str = ""
) -> None:
    external_event_id = _face_external_event_id(payload)
    if external_event_id:
        # Phòng trùng: cùng một lượt quét chỉ ghi một dòng lịch sử.
        exists = conn.execute(
            "SELECT id FROM face_events WHERE external_event_id = ? LIMIT 1", (external_event_id,)
        ).fetchone()
        if exists is not None:
            return
    stored_payload = _cap_payload(externalize_payload_images(payload, db_dir_for_conn(conn)))
    occurred_raw = payload.get("occurred_at") or payload.get("event_time") or ""
    occurred_moment = _parse_event_datetime(occurred_raw)
    # Giờ rác/tương lai xa không lưu nguyên văn: poll xếp theo occurred_at
    # nên một lượt rác/tương lai nằm trên đầu danh sách mãi. Không có giờ
    # hợp lệ thì để DB ghi giờ hiện tại.
    if occurred_moment is not None and occurred_moment <= datetime.now() + timedelta(minutes=10):
        occurred_at = (occurred_moment - _local_utc_offset()).strftime("%Y-%m-%d %H:%M:%S")
    else:
        occurred_at = ""
    values = (
        _safe_device_id(payload.get("device_id")),
        member_id,
        _extract_face_identifier(payload),
        external_event_id,
        _safe_match_score(payload.get("match_score")),
        result,
        str(reason or "")[:300],
        json.dumps(stored_payload, ensure_ascii=False),
    )
    if occurred_at:
        conn.execute(
            """
            INSERT INTO face_events(device_id, member_id, external_member_id, external_event_id, match_score, result, reason, occurred_at, raw_payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (*values[:7], occurred_at, values[7]),
        )
    else:
        conn.execute(
            """
            INSERT INTO face_events(device_id, member_id, external_member_id, external_event_id, match_score, result, reason, raw_payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            values,
        )
    conn.commit()


def _face_external_event_id(payload: dict) -> str:
    """Mã lượt quét máy gửi kèm (nếu có) — dùng để chống xử lý trùng một lượt quét."""
    for key in ("external_event_id", "event_id", "attenId", "log_id", "record_id"):
        value = payload.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()[:128]
    return ""


@_serialized
def face_scan(conn: sqlite3.Connection, payload: dict) -> dict:
    # Khóa ghi: máy quét gửi dồn + nhân viên bấm tay cùng lúc thì lượt thua
    # phải thành "duplicate" (đã điểm danh rồi) chứ không thành "rejected"
    # oan với lý do "đang trong phòng" — lượt vào thì vẫn chỉ 1.
    # Máy quét gửi lại cùng một lượt quét (mạng chập chờn, webhook retry):
    # đã xử lý rồi thì trả lại kết quả cũ, không điểm danh lại — nếu không
    # lượt gửi lại sau 30 giây sẽ check-out oan hội viên vừa check-in.
    event_id = _face_external_event_id(payload)
    if event_id:
        identifier = _extract_face_identifier(payload)
        # Mã sự kiện trùng nhưng khác người (máy dùng lại mã): không được
        # nuốt lượt quét của người sau và trả về hội viên của người trước.
        # Lượt của người sau ghi dưới mã kèm hậu tố để poll vẫn hiện và
        # gửi lại của chính người đó vẫn chống trùng đúng.
        scoped_id = f"{event_id}#{identifier}" if identifier else event_id
        previous = conn.execute(
            "SELECT * FROM face_events WHERE external_event_id = ? ORDER BY id DESC LIMIT 1",
            (scoped_id,),
        ).fetchone()
        if previous is None and scoped_id != event_id:
            previous = conn.execute(
                "SELECT * FROM face_events WHERE external_event_id = ? ORDER BY id DESC LIMIT 1",
                (event_id,),
            ).fetchone()
            if previous is not None and identifier and previous["external_member_id"] not in ("", identifier):
                payload = {**payload, "external_event_id": scoped_id}
                previous = None
        if previous is not None:
            prev = dict(previous)
            if prev["result"] == "rejected":
                return {"accepted": False, "action": "rejected", "message": "Lượt quét này đã bị từ chối trước đó", "member": None, "checkin": None}
            member = get_member(conn, int(prev["member_id"])) if prev.get("member_id") else None
            open_row = None
            if member is not None:
                open_row = conn.execute(
                    "SELECT * FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' ORDER BY id DESC LIMIT 1",
                    (int(member["id"]),),
                ).fetchone()
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Đã ghi nhận lượt quét này rồi",
                "member": member,
                "checkin": get_checkin(conn, int(open_row["id"])) if open_row is not None else None,
            }
    # Máy quét gửi lại cùng một lượt quét nhưng KHÔNG kèm mã sự kiện (mạng
    # chập chờn, retry): không có external_event_id thì cửa sổ trùng 30 giây
    # chỉ đỡ được gửi lại nhanh — gửi lại sau 30 giây sẽ check-out oan hội
    # viên vừa check-in. Nhận ra gửi lại bằng giờ xảy ra của lượt quét
    # (occurred_at): gửi lại mang đúng giờ gốc, lượt quét thật mới mang giờ
    # khác. Không có cả mã sự kiện lẫn giờ thì không phân biệt được với lượt
    # quét thật nên vẫn xử lý như lượt mới.
    occurred_moment = _parse_event_datetime(payload.get("occurred_at") or payload.get("event_time") or "")
    if not event_id and occurred_moment is not None:
        identifier = _extract_face_identifier(payload)
        occurred_utc = (occurred_moment - _local_utc_offset()).strftime("%Y-%m-%d %H:%M:%S")
        if identifier:
            previous = conn.execute(
                "SELECT * FROM face_events WHERE external_member_id = ? AND occurred_at = ? ORDER BY id DESC LIMIT 1",
                (identifier, occurred_utc),
            ).fetchone()
            # Cùng giây nhưng direction ngược lượt trước (vào rồi ra ngay)
            # là lượt thật mới, không phải gửi lại.
            direction = str(payload.get("direction") or "").strip().lower()
            if previous is not None and (
                (direction in {"out", "checkout"} and previous["result"] == "checkin")
                or (direction in {"in", "checkin"} and previous["result"] == "checkout")
            ):
                previous = None
            if previous is not None:
                prev = dict(previous)
                if prev["result"] == "rejected":
                    return {"accepted": False, "action": "rejected", "message": "Lượt quét này đã bị từ chối trước đó", "member": None, "checkin": None}
                member = get_member(conn, int(prev["member_id"])) if prev.get("member_id") else None
                open_row = None
                if member is not None:
                    open_row = conn.execute(
                        "SELECT * FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' ORDER BY id DESC LIMIT 1",
                        (int(member["id"]),),
                    ).fetchone()
                return {
                    "accepted": True,
                    "action": "duplicate",
                    "message": "Đã ghi nhận lượt quét này rồi",
                    "member": member,
                    "checkin": get_checkin(conn, int(open_row["id"])) if open_row is not None else None,
                }
    try:
        member = resolve_face_member(conn, payload)
    except GymError as exc:
        identifier = _extract_face_identifier(payload)
        recent = None
        if identifier:
            recent = conn.execute(
                """
                SELECT id FROM face_events
                WHERE external_member_id = ? AND member_id IS NULL AND result = 'rejected'
                  AND (julianday('now') - julianday(occurred_at)) * 86400 < 30
                ORDER BY id DESC LIMIT 1
                """,
                (identifier,),
            ).fetchone()
        if recent is None:
            record_face_event(conn, payload, None, "rejected", str(exc))
        return {"accepted": False, "action": "rejected", "message": str(exc), "member": None, "checkin": None}
    member_id = int(member["id"])
    scan_image = persist_face_image(
        str(_first_value(payload, ("attenImage", "image", "image_url", "photo", "photo_url", "avatar", "avatar_path", "face_image")) or "").strip(),
        db_dir_for_conn(conn),
    )
    if scan_image and not member.get("avatar_path"):
        conn.execute("UPDATE members SET avatar_path = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (scan_image, member_id))
        conn.commit()
    open_row = conn.execute(
        """
        SELECT *, (julianday('now') - julianday(checkin_at)) * 86400 AS seconds_ago
        FROM checkins
        WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted'
        ORDER BY id DESC LIMIT 1
        """,
        (member_id,),
    ).fetchone()
    if open_row is not None and _local_date_of(str(open_row["checkin_at"])) < today().isoformat():
        close_stale_open_checkin(conn, member_id)
        # Ân hạn 30 phút: lượt vào chưa tới 30 phút mà qua nửa đêm thì
        # close_stale KHÔNG đóng — phải đọc lại lượt đang mở để check-out
        # đúng, không được quên nó rồi mở lượt mới (hoặc bị từ chối oan
        # "đang trong phòng" ở check_in bên dưới).
        open_row = conn.execute(
            """
            SELECT *, (julianday('now') - julianday(checkin_at)) * 86400 AS seconds_ago
            FROM checkins
            WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted'
            ORDER BY id DESC LIMIT 1
            """,
            (member_id,),
        ).fetchone()
    try:
        direction = str(payload.get("direction") or "").strip().lower()
        force_checkout = direction in {"out", "checkout"}
        force_checkin = direction in {"in", "checkin"}
        if force_checkout and open_row is None:
            # Máy/nút bấm nói rõ là lượt RA mà hội viên chưa vào: không được
            # rơi xuống check_in bên dưới thành điểm danh vào oan.
            record_face_event(
                conn, payload, member_id, "rejected",
                "Hội viên chưa check-in, không check-out được",
            )
            return {
                "accepted": False,
                "action": "rejected",
                "message": "Hội viên chưa check-in, không check-out được",
                "member": get_member(conn, member_id),
                "checkin": None,
            }
        if force_checkin and open_row is not None:
            # Nói rõ là lượt VÀO mà đang trong phòng: giữ nguyên lượt đang mở,
            # không toggle thành check-out như quét thường sau 30 giây.
            record_face_event(conn, payload, member_id, "duplicate")
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Hội viên đang trong phòng",
                "member": get_member(conn, member_id),
                "checkin": get_checkin(conn, int(open_row["id"])),
            }
        if open_row is not None and not force_checkout and float(open_row["seconds_ago"] or 0) < 30:
            record_face_event(conn, payload, member_id, "duplicate")
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Vừa điểm danh xong",
                "member": get_member(conn, member_id),
                "checkin": get_checkin(conn, int(open_row["id"])),
            }
        if open_row is not None:
            checkin = check_out(conn, int(open_row["id"]))
            record_face_event(conn, payload, member_id, "checkout")
            return {"accepted": True, "action": "checkout", "message": "Check-out thành công", "member": get_member(conn, member_id), "checkin": checkin}
        checkin = check_in(
            conn,
            {
                "member_id": member_id,
                "source": "face",
                "device_id": _safe_device_id(payload.get("device_id")),
                "match_score": _safe_match_score(payload.get("match_score")),
            },
        )
        record_face_event(conn, payload, member_id, "checkin")
        message = "Check-in thành công"
        if checkin.get("warning"):
            message += f" · {checkin['warning']}"
        return {"accepted": True, "action": "checkin", "message": message, "member": get_member(conn, member_id), "checkin": checkin}
    except GymError as exc:
        record_face_event(conn, payload, member_id, "rejected", str(exc))
        return {"accepted": False, "action": "rejected", "message": str(exc), "member": get_member(conn, member_id), "checkin": None}


@_serialized
def delete_face_event(conn: sqlite3.Connection, event_id: int) -> dict:
    row = conn.execute("SELECT id FROM face_events WHERE id = ?", (event_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt quét")
    conn.execute("DELETE FROM face_events WHERE id = ?", (event_id,))
    conn.commit()
    return {"deleted": True, "id": event_id}


def list_face_events(conn: sqlite3.Connection, since_id: int = 0, limit: int = 50) -> list[dict]:
    try:
        safe_limit = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        safe_limit = 50
    try:
        since_id = int(since_id or 0)
    except (TypeError, ValueError):
        since_id = 0
    if since_id > 0:
        # Poll tăng dần phải trả lượt CŨ nhất chưa thấy trước (id tăng dần):
        # trả mới-nhất-trước kèm LIMIT thì khi hơn 50 lượt mới dồn, phía JS
        # nhảy since_id tới id lớn nhất và mất hẳn đoạn giữa không hiện lại.
        rows = conn.execute(
            """
            SELECT e.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
            FROM face_events e
            LEFT JOIN members m ON m.id = e.member_id
            WHERE e.id > ?
            ORDER BY e.id ASC
            LIMIT ?
            """,
            (since_id, safe_limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT e.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
            FROM face_events e
            LEFT JOIN members m ON m.id = e.member_id
            ORDER BY e.occurred_at DESC, e.id DESC
            LIMIT ?
            """,
            (safe_limit,),
        ).fetchall()
    events = [_localize_times(event, ("occurred_at",)) for event in rows_to_dicts(rows)]
    # Lý do đã lưu tại thời điểm quét là chuẩn; chỉ lượt cũ chưa có reason
    # mới tính lại theo trạng thái hiện tại.
    rejected_mids = sorted({
        int(e["member_id"]) for e in events
        if e["result"] == "rejected" and e.get("member_id") and not e.get("reason")
    })
    if rejected_mids:
        placeholders = ",".join("?" for _ in rejected_mids)
        locked_map = {
            int(r["id"]): bool(r["is_locked"])
            for r in conn.execute(f"SELECT id, is_locked FROM members WHERE id IN ({placeholders})", tuple(rejected_mids)).fetchall()
        }
        # Cùng một hội viên bị từ chối nhiều lượt trong một lượt poll thì
        # lý do giống nhau: tính một lần, không chạy 5 query cho từng sự kiện.
        reason_cache: dict[int, str] = {}
        for event in events:
            if event["result"] == "rejected" and event.get("member_id") and not event.get("reason"):
                mid = int(event["member_id"])
                if mid not in reason_cache:
                    reason_cache[mid] = (
                        "Hội viên đang bị tạm khóa" if locked_map.get(mid)
                        else subscription_block_reason(conn, mid)
                    )
                event["reason"] = reason_cache[mid]
    return events


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: object) -> None:
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """,
        (key, "" if value is None else str(value)),
    )


VIETQR_SETTING_KEYS = {
    "bank": "vietqr_bank",
    "account": "vietqr_account",
    "account_name": "vietqr_account_name",
    "sepay_token": "vietqr_sepay_token",
}


def get_vietqr_settings(conn: sqlite3.Connection, for_role: str = "") -> dict:
    settings = {name: get_setting(conn, key) for name, key in VIETQR_SETTING_KEYS.items()}
    settings["sepay_set"] = bool(settings["sepay_token"])
    settings["sepay_token"] = ""
    if for_role == "trainer":
        # PT không xem tài chính: số tài khoản nhận tiền không cần cho PT
        # (nhân viên vẫn xem được để đối chiếu, chỉ admin sửa).
        settings["account"] = ""
        settings["account_name"] = ""
    return settings


@_serialized
def update_vietqr_settings(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    current = get_vietqr_settings(conn)

    def _text_field(name: str) -> str:
        value = payload.get(name, current[name])
        if value is None:
            return ""
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise GymError("Cài đặt VietQR không hợp lệ, kiểm tra lại ngân hàng/tài khoản/tên tài khoản")
        return str(value).strip()

    bank = _text_field("bank").upper()
    account = _text_field("account")
    account_name = _text_field("account_name")
    if bank and not (re.fullmatch(r"[A-Z0-9]{2,10}", bank) and re.search(r"[A-Z]", bank)):
        raise GymError("Mã ngân hàng VietQR chỉ gồm chữ cái và chữ số, ví dụ MB, VCB")
    if account and not (account.isascii() and account.isdigit() and len(account) <= 34):
        raise GymError("Số tài khoản VietQR chỉ gồm chữ số")
    if len(account_name) > 100 or any(ord(ch) < 32 for ch in account_name):
        raise GymError("Tên tài khoản VietQR quá dài hoặc chứa ký tự lạ")
    sepay_token = payload.get("sepay_token")
    if sepay_token:
        if not isinstance(sepay_token, str) or len(sepay_token.strip()) > 512 or re.search(r"\s", sepay_token.strip()):
            raise GymError("Mã SePay không hợp lệ")
        sepay_token = sepay_token.strip()
    set_setting(conn, "vietqr_bank", bank)
    set_setting(conn, "vietqr_account", account)
    set_setting(conn, "vietqr_account_name", account_name)
    if sepay_token:
        set_setting(conn, "vietqr_sepay_token", sepay_token)
    # Đổi tài khoản nhận tiền là thao tác nhạy cảm (tiền về nhầm tài khoản
    # là mất): phải ghi nhật ký kèm người đổi. Chỉ ghi 4 số cuối tài khoản,
    # không ghi mã SePay.
    masked = f"••••{account[-4:]}" if len(account) >= 4 else ("••••" if account else "")
    detail = f"Đổi cài đặt VietQR: ngân hàng {bank or '—'}"
    if masked:
        detail += f", tài khoản {masked}"
    if payload.get("sepay_token"):
        detail += " (đổi mã SePay)"
    audit(conn, user_id, "update_vietqr_settings", detail)
    conn.commit()
    return get_vietqr_settings(conn)


def vietqr_url(conn: sqlite3.Connection, invoice: dict, amount: int) -> str | None:
    settings = get_vietqr_settings(conn)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0 or amount > 10**12:
        return None
    if not settings["bank"] or not settings["account"]:
        return None
    from urllib.parse import quote
    code = invoice.get("code") or f"HD{int(invoice['id']):06d}"
    return (
        f"https://img.vietqr.io/image/{settings['bank']}-{settings['account']}-compact2.png"
        f"?amount={amount}&addInfo={quote(code)}&accountName={quote(settings['account_name'])}"
    )


def _sepay_tx_date(value: object) -> str:
    """Thời điểm chuyển tiền của 1 giao dịch SePay, chuẩn hóa về dạng
    YYYY-MM-DD HH:MM:SS giờ VN để đường hỏi SePay và webhook ghi cùng 1
    ghi chú cho cùng 1 giao dịch. Ngày rác trả rỗng (không nhét nguyên văn
    vào ghi chú chống trùng)."""
    if not isinstance(value, str):
        return ""
    raw = value.strip()
    if not raw:
        return ""
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is not None:
        # Có offset thì đổi về giờ VN thật; cắt offset như trước làm cùng
        # 1 giao dịch qua poll (Z) và webhook (giờ VN) thành 2 ghi chú
        # khác nhau, ghi tiền 2 lần.
        moment = moment.astimezone(timezone(timedelta(hours=7))).replace(tzinfo=None)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _sepay_codes(content: object) -> list[str]:
    """Mã hóa đơn HDxxxxxx trong nội dung chuyển khoản.

    Chấp nhận viết thường và khoảng trắng/gạch giữa HD và số (ngân hàng
    hay chèn), nhưng mã 7 số HD0000012 không được khớp hóa đơn HD000001.
    """
    if isinstance(content, bool) or not isinstance(content, (str, int)):
        return []
    return [
        "HD" + digits
        for digits in re.findall(r"HD[\s\-._]*(\d{6})(?!\d)", str(content).upper())
    ]


def _sepay_is_outgoing(item: dict) -> bool:
    """Giao dịch tiền ra không bao giờ được ghi thu cho hóa đơn, kể cả khi
    nội dung chứa mã HD (chủ phòng chuyển tiền đi ghi nội dung đó)."""
    for key in ("transferType", "transfer_type", "direction", "type"):
        value = item.get(key)
        if isinstance(value, str) and value.strip().lower() in {
            "out", "debit", "chi", "withdrawal", "money_out",
        }:
            return True
    return False


def _sepay_ref(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return re.sub(r"[\x00-\x1f\x7f]", "", str(value)).strip()[:128]


def _sepay_amount_value(raw: object) -> int:
    """Số tiền SePay: số nguyên/chuỗi số; chuỗi nhóm nghìn kiểu VN
    (300.000 / 300,000) hiểu đúng, bool/inf/nan/khổng lồ trả 0."""
    if isinstance(raw, bool) or raw is None or raw == "":
        return 0
    if isinstance(raw, int):
        return raw if abs(raw) <= 10**12 else 0
    if isinstance(raw, float):
        if not math.isfinite(raw) or abs(raw) > 10**12:
            return 0
        return int(raw)
    if isinstance(raw, str):
        text = raw.strip().replace(" ", "")
        if re.fullmatch(r"-?\d{1,3}([.,]\d{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
            return value if abs(value) <= 10**12 else 0
        try:
            value = float(text)
        except ValueError:
            return 0
        if not math.isfinite(value) or abs(value) > 10**12:
            return 0
        return int(value)
    return 0


def _sepay_note(ref: str, tx_date: str) -> str:
    """Ghi chú khoản thu SePay: có mã giao dịch thì theo mã; không có mã
    thì theo thời điểm chuyển (2 lần chuyển cùng số tiền khác thời điểm
    là 2 khoản khác nhau); không có cả 2 thì chỉ còn 'SePay'."""
    if ref:
        return f"SePay #{ref}"
    if tx_date:
        return f"SePay {tx_date}"
    return "SePay"


@_serialized
def _audit_sepay_unmatched(conn: sqlite3.Connection, code: str, amount: int, note: str,
                           reason: str = "đã hủy") -> None:
    """Tiền QR về hóa đơn đã hủy/đã thanh toán đủ: không ghi vào hóa đơn
    được, nhưng phải để lại nhật ký cho lễ tân biết mà hoàn lại cho khách —
    im lặng là mất tiền của khách. Chống trùng theo ghi chú giao dịch để
    poll/webhook gửi lại không spam nhật ký."""
    detail = f"SePay nhận {amount:,}đ cho hóa đơn {code} {reason} ({note}), cần hoàn lại cho khách".replace(",", ".")
    existing = conn.execute(
        "SELECT id FROM audit_logs WHERE action = 'sepay_unmatched' AND detail = ? LIMIT 1",
        (detail,),
    ).fetchone()
    if existing is None:
        audit(conn, None, "sepay_unmatched", detail)
        conn.commit()


@_serialized
def _audit_sepay_excess(conn: sqlite3.Connection, code: str, excess: int, note: str) -> None:
    """Khách chuyển thừa hơn công nợ: phần ghi vào hóa đơn bị kẹp theo nợ,
    phần thừa phải có dấu vết để hoàn lại, không mất hút."""
    if excess <= 0:
        return
    detail = f"SePay nhận thừa {excess:,}đ cho hóa đơn {code} ({note}), cần hoàn lại cho khách".replace(",", ".")
    existing = conn.execute(
        "SELECT id FROM audit_logs WHERE action = 'sepay_unmatched' AND detail = ? LIMIT 1",
        (detail,),
    ).fetchone()
    if existing is None:
        audit(conn, None, "sepay_unmatched", detail)
        conn.commit()


def check_sepay_payment(conn: sqlite3.Connection, invoice_id: int) -> dict:
    """Hỏi SePay xem đã có tiền chuyển khoản với nội dung mã hóa đơn chưa; có thì ghi nhận luôn."""
    token = get_setting(conn, "vietqr_sepay_token")
    if not token:
        raise GymError("Chưa cấu hình mã SePay, vào trang Thanh toán để nhập")
    invoice = get_invoice(conn, invoice_id)
    debt = invoice_debt(invoice)
    # Hóa đơn hủy/đã trả đủ có nợ = 0 nhưng vẫn phải hỏi SePay: khách lỡ
    # chuyển vào thì ghi audit sepay_unmatched để hoàn tiền (vòng 21/30),
    # không được trả "đã thanh toán" ngay ở đây.
    url = (
        "https://userapi.sepay.vn/v2/transactions?transfer_type=in&per_page=20&transaction_content="
        + urllib.parse.quote(invoice["code"])
    )
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raise GymError(f"Không hỏi được SePay (mã {exc.code}), kiểm tra lại mã SePay")
    except urllib.error.URLError:
        raise GymError("Không kết nối được SePay, kiểm tra mạng")
    except (TimeoutError, OSError):
        raise GymError("SePay trả lời quá chậm, thử lại sau")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    if not isinstance(data, dict) or data.get("success") is False:
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    items = data.get("data")
    if items is None:
        items = data.get("transactions")
    if items is None:
        items = []
    if not isinstance(items, list):
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    # 2 lần chuyển cùng số tiền, không có mã giao dịch thì lần 2 không được
    # tính trùng với lần 1: có thời điểm chuyển thì phân biệt bằng ghi chú,
    # không có thì đếm số lần xuất hiện trong danh sách SePay trả về so với
    # số khoản đã ghi. Gặp item đã ghi thì xét item sau, không trả về ngay
    # (danh sách cũ-trước mà trả về sớm thì giao dịch mới phía sau mất hút).
    # Một lần hỏi ghi hết các khoản một phần mới thấy, không dừng ở khoản
    # đầu rồi báo như đã trả đủ.
    matched_any = False
    recorded_total = 0
    seen_amounts: dict[int, int] = {}
    for item in items:
        if not isinstance(item, dict) or _sepay_is_outgoing(item):
            continue
        amount = _sepay_item_amount(item)
        content = item.get("transaction_content") or item.get("content") or ""
        codes = set(_sepay_codes(content))
        if codes != {invoice["code"]} or amount <= 0:
            continue
        matched_any = True
        ref = _sepay_ref(item.get("reference_number")) or _sepay_ref(item.get("id"))
        tx_date = _sepay_tx_date(item.get("transaction_date") or item.get("transactionDate") or item.get("transaction_time"))
        note = _sepay_note(ref, tx_date)
        # Kiểm tra trùng + ghi tiền phải nguyên tử dưới 1 khóa: 2 tab cùng
        # hỏi SePay 1 giao dịch thì tab sau phải thấy tab trước đã ghi,
        # không ghi lần 2 và không báo lỗi "vượt công nợ" oan. Chỉ khóa
        # đoạn này, không khóa lúc gọi SePay qua mạng.
        with _WRITE_LOCK:
            fresh_invoice = get_invoice(conn, invoice_id)
            if fresh_invoice["status"] == "cancelled":
                _audit_sepay_unmatched(conn, invoice["code"], amount, note)
                return {"paid": False, "amount": recorded_total, "invoice": invoice["code"],
                        "cancelled": True, "debt_vnd": 0, "fully_paid": False}
            fresh_debt = invoice_debt(fresh_invoice)
            if fresh_debt <= 0:
                # Đã trả đủ: giao dịch này đã ghi rồi thì trùng bình thường,
                # chưa ghi (thu tay trả đủ trước, khách vẫn chuyển QR) thì
                # để nhật ký hoàn tiền.
                already = (
                    _sepay_existing_payment(conn, note, invoice_id, amount, ref or tx_date, amount=amount)
                    if (ref or tx_date) else
                    _sepay_existing_payment(conn, note, invoice_id, amount, "", amount=amount)
                )
                if not already:
                    _audit_sepay_unmatched(conn, invoice["code"], amount, note, reason="đã thanh toán đủ")
                continue
            pay = min(amount, fresh_debt)
            if ref or tx_date:
                if _sepay_existing_payment(conn, note, invoice_id, pay, ref or tx_date, amount=amount):
                    continue
            else:
                seen_amounts[pay] = seen_amounts.get(pay, 0) + 1
                recorded_n = conn.execute(
                    "SELECT COUNT(*) AS n FROM payments WHERE note = ? AND invoice_id = ? AND amount_vnd IN (?, ?)",
                    (note, invoice_id, pay, amount),
                ).fetchone()["n"]
                if seen_amounts[pay] <= recorded_n:
                    continue
            record_payment(conn, {"invoice_id": invoice_id, "amount_vnd": pay, "method": "transfer", "note": note})
            audit(conn, None, "sepay_payment", f"SePay tự động thu {pay:,}đ hóa đơn {invoice['code']}".replace(",", "."))
            conn.commit()
            _audit_sepay_excess(conn, invoice["code"], amount - pay, note)
            recorded_total += pay
    fresh_invoice = get_invoice(conn, invoice_id)
    fresh_debt = invoice_debt(fresh_invoice)
    if fresh_invoice["status"] == "cancelled":
        return {"paid": False, "amount": recorded_total, "invoice": invoice["code"],
                "cancelled": True, "debt_vnd": 0, "fully_paid": False}
    if recorded_total > 0:
        return {"paid": True, "amount": recorded_total, "invoice": invoice["code"],
                "debt_vnd": fresh_debt, "fully_paid": fresh_debt <= 0}
    if matched_any or fresh_debt <= 0:
        return {"paid": True, "amount": 0, "invoice": invoice["code"], "duplicate": True,
                "debt_vnd": fresh_debt, "fully_paid": fresh_debt <= 0}
    return {"paid": False, "invoice": invoice["code"], "amount": 0,
            "debt_vnd": fresh_debt, "fully_paid": False}

def _sepay_item_amount(item: dict) -> int:
    """Số tiền vào của một giao dịch SePay trả về. Có amount_in (kể cả 0)
    thì chỉ dùng nó — giao dịch ra amount_in=0 mà lấy transferAmount là
    ghi thu oan tiền đã chi đi."""
    if "amount_in" in item and item.get("amount_in") not in (None, ""):
        return _sepay_amount_value(item.get("amount_in"))
    if "amount_in" in item:
        return 0
    return _sepay_amount_value(item.get("transferAmount"))


def _webhook_amount(payload: dict) -> int:
    """Số tiền webhook gửi: SePay trả số nguyên, gặp chữ/số lẻ thì xử lý mềm thay vì vỡ 500."""
    raw = payload.get("transferAmount")
    if raw in (None, ""):
        raw = payload.get("amount")
    return _sepay_amount_value(raw)


def _sepay_tx_utc(tx_date: str) -> str:
    """Thời điểm chuyển (giờ VN do SePay báo, dạng YYYY-MM-DD HH:MM:SS)
    đổi về UTC để so với paid_at trong DB. Không đổi được thì trả rỗng."""
    try:
        naive = datetime.strptime(tx_date, "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return ""
    return naive.replace(tzinfo=timezone(timedelta(hours=7))).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _sepay_existing_payment(conn: sqlite3.Connection, note: str, invoice_id: int, pay: int, ref: str, amount: int | None = None):
    """Tìm khoản đã ghi cho cùng 1 giao dịch SePay.

    Có mã giao dịch hoặc thời điểm chuyển thì trùng theo ghi chú (ghi chú đã
    chứa mã/thời điểm nên mỗi giao dịch có ghi chú riêng, kể cả khi số tiền
    ghi lần sau khác do đã có khoản thu tay xen giữa); không có cả 2 thì
    trùng theo cả số tiền — đường hỏi SePay dùng thêm cách đếm số lần xuất
    hiện trong danh sách để 2 lần chuyển cùng số tiền vẫn ghi được cả 2.

    Tương thích ghi chú cũ (trước vòng 12): chuyển không mã ghi bằng "SePay"
    trần, còn từ vòng 12 ghi bằng "SePay {thời điểm}". Khoản cũ nhận ra bằng:
    cùng hóa đơn + cùng số tiền gốc + chuyển trước lúc ghi (paid_at) — chuyển
    khác sau đó không bị tính trùng.
    """
    if amount is None:
        amount = pay
    if ref:
        row = conn.execute(
            "SELECT id, amount_vnd FROM payments WHERE note = ? AND invoice_id = ?",
            (note, invoice_id),
        ).fetchone()
        if row is not None:
            return row
        tx_utc = _sepay_tx_utc(ref)
        if tx_utc:
            return conn.execute(
                "SELECT id, amount_vnd FROM payments WHERE note = 'SePay' AND invoice_id = ?"
                " AND amount_vnd = ? AND paid_at >= datetime(?, '-10 minutes')"
                " ORDER BY paid_at DESC LIMIT 1",
                (invoice_id, amount, tx_utc),
            ).fetchone()
        return None
    return conn.execute(
        "SELECT id, amount_vnd FROM payments WHERE note = ? AND invoice_id = ? AND amount_vnd IN (?, ?)",
        (note, invoice_id, pay, amount),
    ).fetchone()


def apply_sepay_webhook(conn: sqlite3.Connection, payload: dict, token: str | None) -> dict:
    stored = get_setting(conn, "vietqr_sepay_token")
    if not stored:
        # Chưa cấu hình mã thì webhook mở cho bất kỳ ai gọi được — phải chặn.
        raise GymError("Chưa cấu hình mã xác thực webhook SePay, vào trang Thanh toán để nhập")
    if token != stored:
        raise GymError("Webhook không đúng mã xác thực")
    if isinstance(payload, list):
        # SePay gửi lại theo lô: xử lý từng giao dịch, khoản đã ghi thì bỏ
        # qua, khoản mới thì ghi (như đường hỏi SePay ở vòng 12 đã làm).
        seen_amounts: dict[tuple[int, int], int] = {}
        recorded = duplicates = failed = 0
        results = []
        for item in payload:
            if not isinstance(item, dict):
                failed += 1
                results.append({"ok": False, "reason": "Dữ liệu giao dịch không hợp lệ"})
                continue
            res = _apply_sepay_webhook_item(conn, item, seen_amounts)
            results.append(res)
            if res.get("ok") and res.get("duplicate"):
                duplicates += 1
            elif res.get("ok"):
                recorded += 1
            else:
                failed += 1
        return {"ok": True, "processed": len(payload), "recorded": recorded,
                "duplicates": duplicates, "failed": failed, "results": results}
    if not isinstance(payload, dict):
        return {"ok": False, "reason": "Dữ liệu webhook không hợp lệ"}
    return _apply_sepay_webhook_item(conn, payload)


def _apply_sepay_webhook_item(conn: sqlite3.Connection, payload: dict,
                              seen_amounts: dict[tuple[int, int], int] | None = None) -> dict:
    """Xử lý 1 giao dịch webhook. seen_amounts chỉ dùng khi xử lý theo lô:
    đếm số lần xuất hiện của từng (hóa đơn, số tiền) không mã/không ngày
    trong lô để 2 lần chuyển cùng số tiền vẫn ghi được cả 2."""
    if _sepay_is_outgoing(payload):
        return {"ok": False, "reason": "Giao dịch tiền ra, không ghi thu"}
    content = payload.get("content") or payload.get("description") or ""
    amount = _webhook_amount(payload)
    ref = _sepay_ref(payload.get("id")) or _sepay_ref(payload.get("referenceCode"))
    tx_date = _sepay_tx_date(payload.get("transactionDate") or payload.get("transaction_date") or payload.get("transaction_time"))
    codes = set(_sepay_codes(content))
    if len(codes) != 1 or amount <= 0:
        return {"ok": False, "reason": "Không khớp mã hóa đơn"}
    code = next(iter(codes))
    invoice = conn.execute("SELECT * FROM invoices WHERE code = ?", (code,)).fetchone()
    if invoice is None:
        return {"ok": False, "reason": "Không tìm thấy hóa đơn"}
    note = _sepay_note(ref, tx_date)
    if invoice["status"] == "cancelled":
        _audit_sepay_unmatched(conn, code, amount, note)
        return {"ok": False, "reason": "Hóa đơn đã hủy, tiền cần hoàn lại cho khách"}
    debt = invoice_debt(dict(invoice))
    pay = min(amount, debt)
    if pay <= 0:
        # Tiền về hóa đơn đã trả đủ (thu tay trước): để nhật ký hoàn khách,
        # trừ khi chính giao dịch này đã được ghi rồi.
        with _WRITE_LOCK:
            already = (
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, ref or tx_date, amount=amount)
                if (ref or tx_date) else
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, "", amount=amount)
            )
            if already:
                return {"ok": True, "duplicate": True}
            _audit_sepay_unmatched(conn, code, amount, note, reason="đã thanh toán đủ")
        return {"ok": False, "reason": "Hóa đơn đã thanh toán đủ, tiền cần hoàn lại cho khách"}
    # Kiểm tra trùng + ghi tiền phải nguyên tử dưới 1 khóa (xem check_sepay_payment):
    # SePay gửi webhook lại 2 lần cùng lúc thì lần sau phải thấy lần trước đã ghi.
    with _WRITE_LOCK:
        fresh = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice["id"],)).fetchone()
        if fresh["status"] == "cancelled":
            _audit_sepay_unmatched(conn, code, amount, note)
            return {"ok": False, "reason": "Hóa đơn đã hủy, tiền cần hoàn lại cho khách"}
        fresh_debt = invoice_debt(dict(fresh))
        if fresh_debt <= 0:
            already = (
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, ref or tx_date, amount=amount)
                if (ref or tx_date) else
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, "", amount=amount)
            )
            if already:
                return {"ok": True, "duplicate": True}
            _audit_sepay_unmatched(conn, code, amount, note, reason="đã thanh toán đủ")
            return {"ok": False, "reason": "Hóa đơn đã thanh toán đủ, tiền cần hoàn lại cho khách"}
        pay = min(amount, fresh_debt)
        if ref or tx_date:
            existing = _sepay_existing_payment(conn, note, int(invoice["id"]), pay, ref or tx_date, amount=amount)
            if existing:
                return {"ok": True, "duplicate": True}
        elif seen_amounts is not None:
            key = (int(invoice["id"]), pay)
            seen_amounts[key] = seen_amounts.get(key, 0) + 1
            recorded_n = conn.execute(
                "SELECT COUNT(*) AS n FROM payments WHERE note = 'SePay' AND invoice_id = ? AND amount_vnd IN (?, ?)",
                (invoice["id"], pay, amount),
            ).fetchone()["n"]
            if seen_amounts[key] <= recorded_n:
                return {"ok": True, "duplicate": True}
        else:
            existing = _sepay_existing_payment(conn, note, int(invoice["id"]), pay, "", amount=amount)
            if existing:
                return {"ok": True, "duplicate": True}
        try:
            record_payment(conn, {"invoice_id": invoice["id"], "amount_vnd": pay, "method": "transfer", "note": note})
        except GymError as exc:
            return {"ok": False, "reason": str(exc)}
        audit(conn, None, "sepay_payment", f"SePay tự động thu {pay:,}đ hóa đơn {code}".replace(",", "."))
        conn.commit()
        _audit_sepay_excess(conn, code, amount - pay, note)
        return {"ok": True, "invoice": code, "amount": pay}


DAHAHI_SETTING_KEYS = {
    "enabled": "dahahi_enabled",
    "domain": "dahahi_domain",
    "api_url": "dahahi_api_url",
    "app_key": "dahahi_app_key",
    "secret_key": "dahahi_secret_key",
    "device_code": "dahahi_device_code",
    "poll_minutes": "dahahi_poll_minutes",
    "last_sync_at": "dahahi_last_sync_at",
    "last_status": "dahahi_last_status",
}


def get_dahahi_settings(conn: sqlite3.Connection, include_secret: bool = False, for_role: str = "") -> dict:
    settings = {name: get_setting(conn, key) for name, key in DAHAHI_SETTING_KEYS.items()}
    settings["enabled"] = settings["enabled"] == "1"
    try:
        settings["poll_minutes"] = max(int(settings["poll_minutes"] or 10), 1)
    except ValueError:
        settings["poll_minutes"] = 10
    settings["secret_set"] = bool(settings["secret_key"])
    if for_role == "trainer":
        settings["app_key"] = ""
    if not include_secret:
        settings["secret_key"] = ""
    return settings


@_serialized
def update_dahahi_settings(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    current = get_dahahi_settings(conn, include_secret=True)
    set_setting(conn, DAHAHI_SETTING_KEYS["enabled"], "1" if payload.get("enabled") else "0")
    set_setting(conn, DAHAHI_SETTING_KEYS["domain"], str(payload.get("domain", current["domain"])).strip())
    set_setting(conn, DAHAHI_SETTING_KEYS["api_url"], str(payload.get("api_url", current["api_url"])).strip())
    set_setting(conn, DAHAHI_SETTING_KEYS["app_key"], str(payload.get("app_key", current["app_key"])).strip())
    secret = str(payload.get("secret_key", "")).strip()
    if secret:
        set_setting(conn, DAHAHI_SETTING_KEYS["secret_key"], secret)
    set_setting(conn, DAHAHI_SETTING_KEYS["device_code"], str(payload.get("device_code", current["device_code"])).strip())
    try:
        poll_minutes = max(int(payload.get("poll_minutes", current["poll_minutes"])), 1)
    except (TypeError, ValueError):
        poll_minutes = 10
    set_setting(conn, DAHAHI_SETTING_KEYS["poll_minutes"], poll_minutes)
    # Như VietQR: đổi kết nối máy quét phải ghi nhật ký, không ghi Secret Key.
    domain = str(payload.get("domain", current["domain"])).strip()
    device_code = str(payload.get("device_code", current["device_code"])).strip()
    detail = f"Đổi cài đặt DAHAHI: domain {domain or '—'}, thiết bị {device_code or '—'}"
    if secret:
        detail += " (đổi Secret Key)"
    audit(conn, user_id, "update_dahahi_settings", detail)
    conn.commit()
    return get_dahahi_settings(conn)


def _first_value(record: dict, keys: tuple[str, ...]) -> object:
    for key in keys:
        value = record.get(key)
        if value not in (None, ""):
            return value
    return ""


def _parse_event_datetime(value: object) -> datetime | None:
    if value in (None, "") or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        timestamp = float(value)
        if not math.isfinite(timestamp):
            return None
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        try:
            return datetime.fromtimestamp(timestamp)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit():
        return _parse_event_datetime(int(text))
    # Có offset múi giờ (Z, +00:00, +09:00...): đổi về giờ địa phương thật,
    # không cắt offset rồi coi giờ tường là giờ địa phương (lệch 7h với Z).
    if re.search(r"(Z|[+-]\d{2}:?\d{2})$", text):
        try:
            aware = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            aware = None
        if aware is not None and aware.tzinfo is not None:
            return aware.astimezone().replace(tzinfo=None)
    normalized = text.replace("T", " ").replace("Z", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(normalized[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _dahahi_identifier(record: dict) -> str:
    value = _first_value(
        record,
        (
            "employee_code",
            "personcode",
            "personCode",
            "member_code",
            "external_member_id",
            "person_id",
            "personId",
            "user_id",
            "userId",
            "employee_id",
            "employeeId",
            "staff_id",
            "face_id",
            "faceId",
            "code",
        ),
    )
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
        return str(value).strip()[:128]
    return _extract_face_identifier(record)


def _dahahi_event_time(record: dict) -> datetime | None:
    return _parse_event_datetime(
        _first_value(
            record,
            ("attenTime", "attendance_time", "check_time", "checkTime", "time", "timestamp", "created_at", "datetime", "dateTime", "occurred_at"),
        )
    )


def _dahahi_event_id(record: dict, identifier: str, event_time: datetime | None, device_code: str) -> str:
    value = _first_value(record, ("attenId", "event_id", "log_id", "record_id", "id"))
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
        return f"dahahi:{device_code}:{value}" if device_code else f"dahahi:{value}"
    time_text = event_time.isoformat(sep=" ") if event_time else ""
    # Vào/ra cùng một giây khác direction là hai lượt thật: mã tổng hợp
    # không kèm direction thì lượt ra bị chống trùng nuốt mất.
    direction = str(record.get("direction") or "").strip().lower()
    return f"dahahi:{device_code}:{identifier}:{time_text}:{direction}"


def _dahahi_image(record: dict) -> str:
    value = str(_first_value(record, ("attenImage", "image", "image_url", "photo", "photo_url", "avatar", "avatar_path", "face_image")) or "").strip()
    if not value:
        return ""
    if value.startswith(("http://", "https://", "data:image/")):
        return value
    if len(value) > 100 and all(char.isalnum() or char in "+/=" for char in value[:200]):
        return f"data:image/jpeg;base64,{value}"
    return ""


@_serialized
def import_dahahi_records(conn: sqlite3.Connection, records: list[dict], device_code: str = "") -> dict:
    normalized: list[tuple[datetime, dict, str, str]] = []
    invalid = 0
    for record in records:
        if not isinstance(record, dict):
            invalid += 1
            continue
        identifier = _dahahi_identifier(record)
        event_time = _dahahi_event_time(record)
        if not identifier or event_time is None:
            # Thiếu mã hoặc thiếu giờ: đếm vào lỗi, không lặng lẽ bỏ qua.
            invalid += 1
            continue
        normalized.append((event_time, record, identifier, _dahahi_event_id(record, identifier, event_time, device_code)))
    normalized.sort(key=lambda item: item[0])
    summary = {"total": len(normalized), "checkin": 0, "checkout": 0, "duplicate": 0, "rejected": invalid, "skipped": 0}
    for event_time, record, identifier, event_id in normalized:
        occurred_at = event_time.strftime("%Y-%m-%d %H:%M:%S")
        payload = dict(record)
        payload.update({"external_member_id": identifier, "external_event_id": event_id, "occurred_at": occurred_at, "source": "dahahi"})
        if event_time > datetime.now() + timedelta(minutes=10):
            # Đồng hồ máy lệch tương lai: check-in đã bị chặn ngày tương
            # lai nhưng check-out thì đóng lượt với giờ ra tương lai. Không
            # ghi mã sự kiện để đồng bộ lại sau khi máy đúng giờ còn xử lý.
            record_face_event(
                conn, {**payload, "external_event_id": ""}, None, "rejected",
                "Thời gian điểm danh ở tương lai",
            )
            summary["rejected"] += 1
            continue
        exists = conn.execute(
            "SELECT external_member_id FROM face_events WHERE external_event_id = ? LIMIT 1",
            (event_id,),
        ).fetchone()
        if exists is not None and exists[0] not in ("", identifier):
            # Mã sự kiện trùng khác người: xử lý lượt này dưới mã kèm hậu
            # tố thay vì bỏ qua lặng lẽ như bản trùng.
            event_id = f"{event_id}#{identifier}"
            payload["external_event_id"] = event_id
            exists = conn.execute(
                "SELECT external_member_id FROM face_events WHERE external_event_id = ? LIMIT 1",
                (event_id,),
            ).fetchone()
        if exists is not None:
            summary["skipped"] += 1
            continue
        try:
            member = resolve_face_member(conn, payload)
        except GymError as exc:
            record_face_event(conn, payload, None, "rejected", str(exc))
            summary["rejected"] += 1
            continue
        member_id = int(member["id"])
        image = persist_face_image(_dahahi_image(record), db_dir_for_conn(conn))
        if image and not member.get("avatar_path"):
            conn.execute("UPDATE members SET avatar_path = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (image, member_id))
            conn.commit()
        open_row = conn.execute(
            """
            SELECT *, (julianday(?) - julianday(checkin_at)) * 86400 AS seconds_ago
            FROM checkins
            WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted'
            ORDER BY id DESC LIMIT 1
            """,
            (_to_utc_text(occurred_at), member_id),
        ).fetchone()
        if (
            open_row is not None
            and _local_date_of(str(open_row["checkin_at"])) < event_time.date().isoformat()
            and float(open_row["seconds_ago"] or 0) >= 1800
        ):
            # Vào hôm qua quên ra, hôm nay vào lại: đóng lượt cũ cuối ngày
            # hôm qua rồi check-in mới như quét trực tiếp, không tính lượt
            # hôm nay thành check-out. Ân hạn 30 phút qua nửa đêm giữ nguyên
            # (tính theo giờ sự kiện, không theo giờ đồng bộ).
            local_day = _local_date_of(str(open_row["checkin_at"]))
            conn.execute(
                "UPDATE checkins SET checkout_at = ?, note = TRIM(note || ' Tự đóng do quên check-out') WHERE id = ?",
                (_to_utc_text(f"{local_day} 23:59:59"), open_row["id"]),
            )
            conn.commit()
            open_row = None
        direction = str(record.get("direction") or "").strip().lower()
        force_checkout = direction in {"out", "checkout"}
        force_checkin = direction in {"in", "checkin"}
        try:
            if force_checkout and open_row is None:
                # Đồng bộ nói rõ lượt RA mà chưa vào: rejected, không
                # toggle thành điểm danh vào oan như quét thường.
                record_face_event(
                    conn, payload, member_id, "rejected",
                    "Hội viên chưa check-in, không check-out được",
                )
                summary["rejected"] += 1
            elif force_checkin and open_row is not None:
                record_face_event(conn, payload, member_id, "duplicate")
                summary["duplicate"] += 1
            elif open_row is not None and not force_checkout and float(open_row["seconds_ago"] or 0) < 30:
                record_face_event(conn, payload, member_id, "duplicate")
                summary["duplicate"] += 1
            elif open_row is not None:
                check_out(conn, int(open_row["id"]), occurred_at)
                record_face_event(conn, payload, member_id, "checkout")
                summary["checkout"] += 1
            else:
                check_in(conn, {"member_id": member_id, "source": "face", "occurred_at": occurred_at, "note": "DAHAHI"})
                record_face_event(conn, payload, member_id, "checkin")
                summary["checkin"] += 1
        except GymError as exc:
            record_face_event(conn, payload, member_id, "rejected", str(exc))
            summary["rejected"] += 1
    return summary


def _extract_dahahi_records(data: object) -> list[dict] | None:
    """None = JSON không đúng dạng danh sách lượt quét (chuỗi/null/số,
    khóa data không phải danh sách): đồng bộ phải báo lỗi chứ không báo
    thành công 0 lượt rồi đẩy mốc last_sync qua mất dữ liệu thật."""
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        if not data:
            return []
        for key in ("data", "items", "records", "attenList", "attendance", "logs", "result"):
            if key not in data:
                continue
            value = data.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
            if isinstance(value, dict):
                nested = _extract_dahahi_records(value)
                if nested:
                    return nested
                continue
            return None
        # Một bản ghi đơn lẻ ở tầng ngoài cùng.
        if _dahahi_identifier(data) and _dahahi_event_time(data) is not None:
            return [data]
        # Dict chỉ chứa metadata phân trang kèm danh sách rỗng đã xử lý ở
        # trên; dict lạ khác coi như sai dạng.
        if any(key in data for key in ("total", "totalCount", "count", "page")):
            return []
        return None
    return None


def _dahahi_total(data: object) -> int:
    if isinstance(data, dict):
        for key in ("total", "totalCount", "count"):
            value = data.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return int(value)
            if isinstance(value, str) and value.strip().isdigit():
                return int(value.strip())
    return 0


def _fetch_dahahi_json(url: str, headers: dict, params: dict) -> object:
    full_url = url
    if params:
        full_url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    request = urllib.request.Request(full_url, headers=headers, method="GET")
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8") or "{}")


def sync_dahahi(conn: sqlite3.Connection, fetcher=None) -> dict:
    settings = get_dahahi_settings(conn, include_secret=True)
    domain = settings["domain"].strip().rstrip("/")
    api_url = settings["api_url"].strip()
    if not domain and not api_url:
        raise GymError("Chưa nhập website DAHAHI hoặc API URL")
    if not settings["secret_key"]:
        raise GymError("Chưa nhập API Secret Key DAHAHI")
    if domain and not domain.startswith(("http://", "https://")):
        domain = f"https://{domain}"
    if api_url and not api_url.startswith(("http://", "https://")):
        api_url = f"https://{api_url}"
    urls = [api_url] if api_url else [f"{domain}{path}" for path in ("/api/attendance", "/api/attendances", "/api/checkin", "/api/timekeeping", "/api/logs")]
    last_sync = settings["last_sync_at"] or (today() - timedelta(days=1)).isoformat()
    params = {
        "device_code": settings["device_code"],
        "deviceId": settings["device_code"],
        "from": last_sync,
        "to": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "app_key": settings["app_key"],
    }
    params = {key: value for key, value in params.items() if value}
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {settings['secret_key']}",
        "X-App-Key": settings["app_key"],
        "X-Secret-Key": settings["secret_key"],
        "X-Device-Code": settings["device_code"],
    }
    headers = {key: value for key, value in headers.items() if value}
    errors: list[str] = []
    last_empty: tuple[str, dict] | None = None
    for url in urls:
        try:
            data = fetcher(url, headers, params) if fetcher else _fetch_dahahi_json(url, headers, params)
            records = _extract_dahahi_records(data)
            if records is None:
                errors.append(f"{url}: dữ liệu trả về không đúng dạng danh sách lượt quét")
                if api_url:
                    break
                continue
            # API phân trang: total lớn hơn trang đầu thì lấy tiếp các
            # trang sau, không đẩy mốc last_sync qua mất phần chưa lấy.
            total = _dahahi_total(data)
            page = 1
            while total > len(records) and page < 20:
                page += 1
                page_params = {**params, "page": page, "page_size": max(len(records), 1)}
                page_data = (
                    fetcher(url, headers, page_params)
                    if fetcher
                    else _fetch_dahahi_json(url, headers, page_params)
                )
                page_records = _extract_dahahi_records(page_data)
                if not page_records:
                    break
                known = {json.dumps(item, sort_keys=True, ensure_ascii=False, default=str) for item in records}
                fresh = [
                    item for item in page_records
                    if json.dumps(item, sort_keys=True, ensure_ascii=False, default=str) not in known
                ]
                if not fresh:
                    break
                records.extend(fresh)
            result = import_dahahi_records(conn, records, settings["device_code"])
            if result["total"] == 0 and not api_url and url != urls[-1]:
                # Endpoint đoán trúng trả 200 nhưng rỗng: có thể đoán sai đường
                # dẫn, thử endpoint tiếp theo thay vì báo thành công 0 lượt.
                last_empty = (url, result)
                continue
            status = f"Đã đồng bộ {result['total']} lượt: vào {result['checkin']}, ra {result['checkout']}, bỏ qua {result['skipped']}, lỗi {result['rejected']}"
            set_setting(conn, DAHAHI_SETTING_KEYS["last_sync_at"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            set_setting(conn, DAHAHI_SETTING_KEYS["last_status"], status)
            conn.commit()
            return {"ok": True, "url": url, "status": status, **result}
        except urllib.error.HTTPError as exc:
            errors.append(f"{url}: HTTP {exc.code}")
            if exc.code not in {404, 405}:
                break
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            break
    if last_empty is not None:
        # Mọi endpoint đều trả rỗng: đúng là không có lượt quét mới.
        url, result = last_empty
        status = f"Đã đồng bộ {result['total']} lượt: vào {result['checkin']}, ra {result['checkout']}, bỏ qua {result['skipped']}, lỗi {result['rejected']}"
        set_setting(conn, DAHAHI_SETTING_KEYS["last_sync_at"], datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        set_setting(conn, DAHAHI_SETTING_KEYS["last_status"], status)
        conn.commit()
        return {"ok": True, "url": url, "status": status, **result}
    status = "Không đồng bộ được DAHAHI: " + "; ".join(errors)
    set_setting(conn, DAHAHI_SETTING_KEYS["last_status"], status)
    conn.commit()
    raise GymError(status)


def audit(conn: sqlite3.Connection, user_id: int | None, action: str, detail: str = "") -> None:
    conn.execute("INSERT INTO audit_logs(user_id, action, detail) VALUES (?, ?, ?)", (user_id, action, detail))


def _check_version(current: dict, payload: dict, label: str) -> None:
    """Khóa lạc quan: form gửi kèm version lúc mở; nếu đã có người sửa trước
    (version đã tăng) thì chặn, không ghi đè lặng lẽ."""
    expected = payload.get("expected_version")
    if expected in (None, ""):
        return
    try:
        expected_int = _parse_int(expected)
    except GymError:
        raise GymError("Phiên bản dữ liệu không hợp lệ, tải lại trang rồi sửa tiếp") from None
    if expected_int != int(current.get("version") or 0):
        raise GymError(f"{label} đã được người khác sửa, tải lại trang rồi sửa tiếp")


def strip_member_list_financials(members: list[dict], role: str) -> list[dict]:
    """PT chỉ xem hội viên để dạy, không xem được công nợ."""
    if role != "trainer":
        return members
    return [{**m, "debt_vnd": 0} for m in members]


def strip_member_detail_financials(detail: dict, role: str) -> dict:
    """PT mở hồ sơ chỉ xem lịch tập, không xem được hóa đơn/thanh toán/bán hàng."""
    if role != "trainer":
        return detail
    out = dict(detail)
    out["invoices"] = []
    out["payments"] = []
    out["sales"] = []
    member = dict(detail.get("member") or {})
    member["debt_vnd"] = 0
    out["member"] = member
    return out


def strip_dashboard_financials(dashboard_data: dict, role: str) -> dict:
    """PT không xem tài chính: tổng quan trả về doanh thu bằng 0 với vai trò PT."""
    if role != "trainer":
        return dashboard_data
    out = dict(dashboard_data)
    for key in ("revenue_today_vnd", "revenue_month_vnd", "revenue_year_vnd"):
        out[key] = 0
    out["low_stock_products"] = [
        {**item, "price_vnd": 0} for item in dashboard_data.get("low_stock_products", [])
    ]
    return out


def strip_trainer_financials(trainers: list[dict], role: str) -> list[dict]:
    """PT xem lịch dạy nhưng không xem hoa hồng của mình hay PT khác."""
    if role != "trainer":
        return trainers
    return [{**t, "commission_percent": 0, "commission_total_vnd": 0} for t in trainers]


def strip_pt_session_financials(sessions: list[dict], role: str) -> list[dict]:
    if role != "trainer":
        return sessions
    return [{**s, "price_vnd": 0, "commission_vnd": 0} for s in sessions]


def list_audit_logs(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    return rows_to_dicts(conn.execute(
        """
        SELECT a.*, u.username FROM audit_logs a LEFT JOIN users u ON u.id = a.user_id
        ORDER BY a.id DESC LIMIT ?
        """, (limit,)
    ).fetchall())


def subscription_used_value(conn: sqlite3.Connection, subscription: dict) -> int:
    invoice = conn.execute(
        "SELECT * FROM invoices WHERE subscription_id = ? ORDER BY id DESC LIMIT 1", (subscription["id"],)
    ).fetchone()
    if invoice is None:
        return 0
    net_price = max(int(invoice["total_vnd"]) - int(invoice["discount_vnd"]), 0)
    if subscription.get("sessions_total"):
        used = min(int(subscription["sessions_used"]), int(subscription["sessions_total"]))
        return round(net_price * used / int(subscription["sessions_total"]))
    start = parse_date(subscription["start_date"])
    end = parse_date(subscription["end_date"])
    total_days = max((end - start).days + 1, 1)
    used_days = min(max((today() - start).days + 1, 0), total_days) if today() >= start else 0
    return round(net_price * used_days / total_days)


def _shift_overlapping_queued(conn: sqlite3.Connection, member_id: int, exclude_id: int, current_end: date) -> None:
    """Bảo lưu kéo dài ngày kết thúc gói hiện tại: gói xếp hàng phía sau
    (gia hạn đã mua) phải dời theo để không chồng chéo 2 gói cùng chạy.
    Chỉ dời gói tương lai bị chồng, giữ nguyên thời lượng; gói ở xa
    không bị động vào."""
    rows = conn.execute(
        "SELECT id, start_date, end_date FROM subscriptions"
        " WHERE member_id = ? AND id != ? AND status = 'active' AND start_date > ?"
        " ORDER BY start_date, id",
        (member_id, exclude_id, today().isoformat()),
    ).fetchall()
    cur_end = current_end
    for row in rows:
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        if start > cur_end:
            continue
        delta = (cur_end + timedelta(days=1) - start).days
        new_start = start + timedelta(days=delta)
        new_end = end + timedelta(days=delta)
        conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " queue_shift_days = queue_shift_days + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_start.isoformat(), new_end.isoformat(), delta, row["id"]),
        )
        # Hạn thu dời theo cùng số ngày gói bị dời (giữ khoảng ân hạn sau
        # ngày bắt đầu), trừ hóa đơn đã quá hạn từ trước (due_date trước
        # ngày bắt đầu cũ): bảo lưu không tha quá hạn.
        conn.execute(
            "UPDATE invoices SET due_date = CASE WHEN due_date >= ?"
            " THEN date(due_date, ?) ELSE due_date END"
            " WHERE subscription_id = ? AND status != 'cancelled'",
            (start.isoformat(), f"+{delta} days", row["id"]),
        )
        cur_end = new_end


def _shift_contiguous_queued_back(
    conn: sqlite3.Connection, member_id: int, exclude_id: int, old_end: date, remaining: int
) -> None:
    """Mở bảo lưu sớm: gói xếp hàng nối tiếp ngay sau gói này (gia hạn mua
    lúc đang bảo lưu) dời ngược lại cùng số ngày, không để hở quãng trống
    không có gói nào chạy. Gói tương lai ở xa không nối tiếp thì giữ nguyên."""
    expected_start = old_end + timedelta(days=1)
    rows = conn.execute(
        "SELECT id, start_date, end_date, queue_shift_days FROM subscriptions"
        " WHERE member_id = ? AND id != ? AND status = 'active' AND start_date >= ?"
        " ORDER BY start_date, id",
        (member_id, exclude_id, expected_start.isoformat()),
    ).fetchall()
    for row in rows:
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        if start != expected_start:
            continue
        # Gói bị bảo lưu dời đi bao nhiêu thì dời ngược bấy nhiêu: gói sau
        # quãng gói đã hủy chỉ bị dời một phần, dời ngược đủ remaining sẽ
        # kéo nó sớm hơn ngày gốc. Gói mua lúc đang bảo lưu (chưa bị dời
        # lần nào) thì dời ngược đủ remaining để không hở quãng trống.
        shifted = int(row["queue_shift_days"] or 0)
        back = min(remaining, shifted) if shifted else remaining
        new_start = start - timedelta(days=back)
        conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " queue_shift_days = queue_shift_days - ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (
                new_start.isoformat(),
                (end - timedelta(days=back)).isoformat(),
                back if shifted else 0,
                row["id"],
            ),
        )
        # Hạn thu đã dời theo lúc bảo lưu thì dời ngược cùng số ngày
        # (giữ khoảng ân hạn sau ngày bắt đầu); hóa đơn quá hạn từ trước
        # (due trước ngày bắt đầu cũ) giữ nguyên.
        conn.execute(
            "UPDATE invoices SET due_date = date(due_date, ?)"
            " WHERE subscription_id = ? AND status != 'cancelled' AND due_date >= ?",
            (f"-{back} days", row["id"], start.isoformat()),
        )
        expected_start = end + timedelta(days=1)


@_serialized
def freeze_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] != "active":
        raise GymError("Chỉ bảo lưu được gói đang hoạt động")
    if parse_date(subscription["start_date"]) > today():
        raise GymError("Gói chưa bắt đầu, chưa cần bảo lưu")
    if parse_date(subscription["end_date"]) < today():
        raise GymError("Gói đã hết hạn, không bảo lưu được")
    if subscription.get("frozen_until") and subscription["frozen_until"] >= today().isoformat():
        raise GymError("Gói đang trong thời gian bảo lưu")
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    open_row = conn.execute(
        "SELECT id FROM checkins WHERE member_id = ? AND checkout_at IS NULL AND result = 'accepted' LIMIT 1",
        (subscription["member_id"],),
    ).fetchone()
    if open_row is not None:
        raise GymError("Hội viên đang trong phòng tập, check-out trước khi bảo lưu")
    days = _parse_int(payload.get("days", 0) or 0, "Số ngày bảo lưu không hợp lệ")
    if days <= 0:
        raise GymError("Số ngày bảo lưu phải lớn hơn 0")
    frozen_until = today() + timedelta(days=days - 1)
    new_end = parse_date(subscription["end_date"]) + timedelta(days=days)
    conn.execute(
        "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?, end_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (today().isoformat(), frozen_until.isoformat(), new_end.isoformat(), subscription_id),
    )
    _shift_overlapping_queued(conn, int(subscription["member_id"]), subscription_id, new_end)
    audit(conn, user_id, "freeze_subscription", f"Gói #{subscription_id} bảo lưu {days} ngày: {payload.get('reason', '')}")
    conn.commit()
    return get_subscription(conn, subscription_id)


@_serialized
def resume_subscription(conn: sqlite3.Connection, subscription_id: int, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    frozen_until = subscription.get("frozen_until")
    if not frozen_until or frozen_until < today().isoformat():
        raise GymError("Gói không đang bảo lưu")
    remaining = (parse_date(frozen_until) - today()).days + 1
    old_end = parse_date(subscription["end_date"])
    new_end = old_end - timedelta(days=remaining)
    _shift_contiguous_queued_back(
        conn, int(subscription["member_id"]), subscription_id, old_end, remaining
    )
    # Giữ lại cửa sổ đã bảo lưu (frozen_from..hôm qua) thay vì xóa trắng:
    # ngày bảo lưu là nghỉ có phép, streak Ngày đi tập không đứt vì nó.
    conn.execute(
        "UPDATE subscriptions SET frozen_until = ?, end_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        ((today() - timedelta(days=1)).isoformat(), new_end.isoformat(), subscription_id),
    )
    audit(conn, user_id, "resume_subscription", f"Gói #{subscription_id} mở bảo lưu sớm, trừ {remaining} ngày")
    conn.commit()
    return get_subscription(conn, subscription_id)


@_serialized
def cancel_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã kết thúc")
    # Lượt quên check-out hôm trước đóng cuối ngày hôm qua, không ghi giờ
    # ra là lúc hủy hôm nay; lượt đang trong phòng thật vẫn đóng ngay.
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    open_row = conn.execute(
        "SELECT id FROM checkins WHERE member_id = ? AND subscription_id = ? AND checkout_at IS NULL AND result = 'accepted' ORDER BY id DESC LIMIT 1",
        (subscription["member_id"], subscription_id),
    ).fetchone()
    if open_row is not None:
        check_out(conn, int(open_row["id"]))
    invoice = conn.execute(
        "SELECT * FROM invoices WHERE subscription_id = ? ORDER BY id DESC LIMIT 1", (subscription_id,)
    ).fetchone()
    refund_amount = 0
    if invoice is not None:
        used_value = subscription_used_value(conn, subscription)
        refund_amount = max(int(invoice["paid_vnd"]) - used_value, 0)
        if refund_amount > 0:
            conn.execute(
                "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason, created_by) VALUES (?, ?, ?, ?, ?)",
                (invoice["id"], subscription["member_id"], refund_amount, str(payload.get("reason", "")), user_id),
            )
            conn.execute(
                "UPDATE invoices SET paid_vnd = paid_vnd - ?, status = 'cancelled' WHERE id = ?",
                (refund_amount, invoice["id"]),
            )
        else:
            conn.execute("UPDATE invoices SET status = 'cancelled' WHERE id = ?", (invoice["id"],))
    # Giữ lại cửa sổ đã bảo lưu nếu gói đang bảo lưu (frozen_until về hôm
    # qua thay vì xóa trắng) để streak Ngày đi tập không đứt oan.
    frozen_until = subscription.get("frozen_until")
    new_frozen_until = (
        (today() - timedelta(days=1)).isoformat()
        if frozen_until and frozen_until >= today().isoformat()
        else frozen_until
    )
    conn.execute(
        "UPDATE subscriptions SET status = 'cancelled', frozen_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (new_frozen_until, subscription_id),
    )
    audit(conn, user_id, "cancel_subscription", f"Gói #{subscription_id} hủy, hoàn {refund_amount}đ: {payload.get('reason', '')}")
    conn.commit()
    result = get_subscription(conn, subscription_id)
    result["refund_vnd"] = refund_amount
    return result


@_serialized
def transfer_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] != "active":
        raise GymError("Chỉ chuyển nhượng được gói đang hoạt động")
    if parse_date(subscription["end_date"]) < today():
        raise GymError("Gói đã hết hạn, không chuyển nhượng được")
    if subscription.get("sessions_total") is not None and int(subscription["sessions_used"]) >= int(subscription["sessions_total"]):
        raise GymError("Gói đã hết buổi tập, không chuyển nhượng được")
    target_id = _parse_int(payload.get("to_member_id", 0), "Hội viên nhận không hợp lệ")
    target = get_member(conn, target_id)
    if target["is_locked"]:
        raise GymError("Hội viên nhận đang bị tạm khóa")
    if target_id == int(subscription["member_id"]):
        raise GymError("Hội viên nhận trùng hội viên hiện tại")
    # Lượt quên check-out hôm trước tự đóng, không chặn chuyển nhượng oan;
    # lượt đang trong phòng thật (kể cả ân hạn qua nửa đêm) vẫn chặn.
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    open_row = conn.execute(
        "SELECT id FROM checkins WHERE member_id = ? AND subscription_id = ? AND checkout_at IS NULL AND result = 'accepted' LIMIT 1",
        (subscription["member_id"], subscription_id),
    ).fetchone()
    if open_row is not None:
        raise GymError("Hội viên cũ đang trong phòng tập, check-out trước khi chuyển nhượng")
    # Chặn theo chồng chéo ngày thật: gói xếp hàng tương lai không chồng
    # gói hiện tại của người nhận thì chuyển được; ngược lại gói hiện tại
    # chồng gói xếp hàng của người nhận thì không (2 gói cùng chạy).
    overlap = conn.execute(
        """
        SELECT id FROM subscriptions
        WHERE member_id = ? AND status = 'active' AND start_date <= ? AND end_date >= ?
        LIMIT 1
        """,
        (target_id, subscription["end_date"], subscription["start_date"]),
    ).fetchone()
    if overlap is not None:
        raise GymError("Hội viên nhận đang có gói chồng thời gian với gói chuyển nhượng")
    future_pt = conn.execute(
        "SELECT id FROM pt_sessions WHERE member_id = ? AND status = 'scheduled' AND scheduled_at >= ? LIMIT 1",
        (subscription["member_id"], _local_now_text()),
    ).fetchone()
    if future_pt is not None:
        raise GymError("Hội viên cũ còn lịch PT sắp tới, hủy lịch PT trước khi chuyển nhượng")
    conn.execute(
        "UPDATE subscriptions SET member_id = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (target_id, subscription_id),
    )
    conn.execute("UPDATE invoices SET member_id = ? WHERE subscription_id = ?", (target_id, subscription_id))
    audit(conn, user_id, "transfer_subscription", f"Gói #{subscription_id} chuyển từ hội viên {subscription['member_id']} sang {target_id}")
    conn.commit()
    return get_subscription(conn, subscription_id)


@_serialized
def create_expense(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    category = str(payload.get("category", "")).strip()
    amount = _parse_int(payload.get("amount_vnd", 0) or 0, "Số tiền chi phí không hợp lệ")
    if not category:
        raise GymError("Chi phí cần danh mục")
    if amount <= 0:
        raise GymError("Số tiền chi phí phải lớn hơn 0")
    spent_on_date = parse_date(payload.get("spent_on"))
    if spent_on_date > today():
        # Gõ nhầm năm (2027 thay 2026) thì chi phí biến mất khỏi báo cáo kỳ
        # hiện tại, lợi nhuận hiện thừa mà không ai biết. Chi phí đã chi
        # thật không nằm ở tương lai.
        raise GymError("Ngày chi không được ở tương lai")
    spent_on = spent_on_date.isoformat()
    cur = conn.execute(
        "INSERT INTO expenses(spent_on, category, amount_vnd, note) VALUES (?, ?, ?, ?)",
        (spent_on, category, amount, str(payload.get("note", ""))),
    )
    audit(conn, user_id, "create_expense", f"{category}: {amount}đ")
    conn.commit()
    return dict(conn.execute("SELECT * FROM expenses WHERE id = ?", (int(cur.lastrowid),)).fetchone())


def list_expenses(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> list[dict]:
    # Lọc một phía cũng phải có tác dụng: trước đây thiếu một đầu là trả
    # toàn bộ chi phí, bảng chi phí trong báo cáo hiện cả kỳ khác.
    clauses = []
    params: list[str] = []
    if date_from:
        clauses.append("spent_on >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("spent_on <= ?")
        params.append(date_to)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return rows_to_dicts(conn.execute(
        f"SELECT * FROM expenses{where} ORDER BY spent_on DESC, id DESC", params
    ).fetchall())


@_serialized
def delete_expense(conn: sqlite3.Connection, expense_id: int, user_id: int | None = None) -> dict:
    cur = conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    if cur.rowcount == 0:
        raise GymError("Không tìm thấy chi phí")
    audit(conn, user_id, "delete_expense", f"Chi phí #{expense_id}")
    conn.commit()
    return {"ok": True}


def report_summary(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> dict:
    start = parse_date(date_from) if date_from else today().replace(day=1)
    end = parse_date(date_to) if date_to else today()
    if end < start:
        raise GymError("Ngày kết thúc báo cáo phải sau ngày bắt đầu")
    revenue = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE date(paid_at, ?) BETWEEN ? AND ?",
        (_tz_modifier(), start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    refunds = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM refunds WHERE date(created_at, ?) BETWEEN ? AND ?",
        (_tz_modifier(), start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    expenses = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM expenses WHERE spent_on BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    # Doanh thu theo gói = tiền đã thu thật trong kỳ TRỪ hoàn tiền trong kỳ,
    # tính theo ngày trả tiền / ngày hoàn tiền (hóa đơn phát hành tháng trước
    # nhưng trả tháng này vẫn tính vào tháng này, hoàn tháng nào trừ tháng đó,
    # nếu không tổng theo gói lệch với tổng doanh thu). Gói có hóa đơn phát
    # hành trong kỳ nhưng chưa trả vẫn hiện với doanh thu 0. Hóa đơn đã hủy
    # vẫn tính phần tiền giữ lại (đã thu − đã hoàn), không loại cả hóa đơn.
    by_plan = conn.execute(
        """
        SELECT p.name AS plan_name, COUNT(DISTINCT i.id) AS invoices,
               COALESCE(SUM(pay.pay_sum), 0) - COALESCE(SUM(ref.ref_sum), 0) AS revenue_vnd
        FROM invoices i JOIN subscriptions s ON s.id = i.subscription_id JOIN plans p ON p.id = s.plan_id
        LEFT JOIN (
            SELECT invoice_id, SUM(amount_vnd) AS pay_sum FROM payments
            WHERE date(paid_at, ?) BETWEEN ? AND ? GROUP BY invoice_id
        ) pay ON pay.invoice_id = i.id
        LEFT JOIN (
            SELECT invoice_id, SUM(amount_vnd) AS ref_sum FROM refunds
            WHERE date(created_at, ?) BETWEEN ? AND ? GROUP BY invoice_id
        ) ref ON ref.invoice_id = i.id
        WHERE date(i.issued_at, ?) BETWEEN ? AND ?
           OR pay.invoice_id IS NOT NULL OR ref.invoice_id IS NOT NULL
        GROUP BY p.id ORDER BY revenue_vnd DESC
        """,
        (
            _tz_modifier(), start.isoformat(), end.isoformat(),
            _tz_modifier(), start.isoformat(), end.isoformat(),
            _tz_modifier(), start.isoformat(), end.isoformat(),
        ),
    ).fetchall()
    by_method = conn.execute(
        """
        SELECT method, COUNT(*) AS total_count, COALESCE(SUM(amount_vnd), 0) AS total_vnd
        FROM payments WHERE date(paid_at, ?) BETWEEN ? AND ? GROUP BY method
        """, (_tz_modifier(), start.isoformat(), end.isoformat())
    ).fetchall()
    peak_hours = conn.execute(
        """
        SELECT CAST(strftime('%H', checkin_at, ?) AS INTEGER) AS hour, COUNT(*) AS total
        FROM checkins WHERE date(checkin_at, ?) BETWEEN ? AND ? AND result = 'accepted'
        GROUP BY hour ORDER BY hour
        """, (_tz_modifier(), _tz_modifier(), start.isoformat(), end.isoformat())
    ).fetchall()
    at_risk = conn.execute(
        """
        SELECT m.id, m.full_name, m.code, m.phone, m.avatar_path, MAX(c.checkin_at) AS last_checkin, MAX(s.end_date) AS end_date, MIN(s.start_date) AS min_start
        FROM members m
        JOIN subscriptions s ON s.member_id = m.id AND s.status = 'active' AND s.end_date >= ?
        LEFT JOIN checkins c ON c.member_id = m.id AND c.result = 'accepted'
        WHERE m.deleted_at IS NULL AND m.is_locked = 0
          AND NOT EXISTS (
              SELECT 1 FROM subscriptions f
              WHERE f.member_id = m.id AND f.status = 'active'
                AND f.frozen_until IS NOT NULL AND f.frozen_until >= ?
          )
        GROUP BY m.id
        HAVING MIN(s.start_date) <= date(?, '-14 days')
           AND (last_checkin IS NULL OR date(last_checkin, ?) <= date(?, '-14 days'))
        ORDER BY last_checkin
        """, (today().isoformat(), today().isoformat(), today().isoformat(), _tz_modifier(), today().isoformat())
    ).fetchall()
    # Bảo lưu là nghỉ có phép: trừ những ngày bảo lưu nằm trong quãng vắng
    # mặt khỏi số ngày vắng. Vừa mở bảo lưu dài hôm qua thì chưa phải
    # "nghỉ 14+ ngày", nhưng bảo lưu ngắn giữa quãng vắng dài vẫn liệt kê.
    at_risk_rows = rows_to_dicts(at_risk)
    if at_risk_rows:
        placeholders = ",".join("?" for _ in at_risk_rows)
        freeze_windows: dict[int, list[tuple[date, date]]] = {}
        for r in conn.execute(
            f"""
            SELECT member_id, frozen_from, frozen_until FROM subscriptions
            WHERE member_id IN ({placeholders}) AND frozen_from IS NOT NULL AND frozen_until IS NOT NULL
            """,
            tuple(int(r["id"]) for r in at_risk_rows),
        ).fetchall():
            freeze_windows.setdefault(int(r["member_id"]), []).append(
                (parse_date(r["frozen_from"]), parse_date(r["frozen_until"]))
            )
        kept = []
        for item in at_risk_rows:
            absence_start = (
                parse_date(_local_date_of(str(item["last_checkin"])))
                if item.get("last_checkin")
                else parse_date(item["min_start"])
            )
            absent_days = (today() - absence_start).days
            # Gộp các cửa sổ bảo lưu chồng nhau trước khi cộng: hai gói cùng
            # bảo lưu một quãng mà cộng đôi thì ngày nghỉ có phép bị trừ
            # gấp đôi, người vắng thật lâu bị giấu khỏi danh sách.
            overlaps = []
            for frozen_from, frozen_until in freeze_windows.get(int(item["id"]), []):
                overlap_start = max(frozen_from, absence_start)
                overlap_end = min(frozen_until, today())
                if overlap_end >= overlap_start:
                    overlaps.append((overlap_start, overlap_end))
            excused = 0
            merged_end = None
            for overlap_start, overlap_end in sorted(overlaps):
                if merged_end is None or overlap_start > merged_end + timedelta(days=1):
                    excused += (overlap_end - overlap_start).days + 1
                    merged_end = overlap_end
                elif overlap_end > merged_end:
                    excused += (overlap_end - merged_end).days
                    merged_end = overlap_end
            if absent_days - excused >= 14:
                item.pop("min_start", None)
                kept.append(item)
        at_risk_rows = kept
    new_members = conn.execute(
        "SELECT COUNT(*) AS total FROM members WHERE date(created_at, ?) BETWEEN ? AND ? AND deleted_at IS NULL",
        (_tz_modifier(), start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    checkins = conn.execute(
        "SELECT COUNT(*) AS total FROM checkins WHERE date(checkin_at, ?) BETWEEN ? AND ? AND result = 'accepted'",
        (_tz_modifier(), start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    inside_now = conn.execute(
        "SELECT COUNT(*) AS total FROM checkins WHERE checkout_at IS NULL AND result = 'accepted'"
    ).fetchone()["total"]
    pos_revenue = conn.execute(
        "SELECT COALESCE(SUM(total_vnd), 0) AS total FROM sales WHERE date(created_at, ?) BETWEEN ? AND ?",
        (_tz_modifier(), start.isoformat(), end.isoformat()),
    ).fetchone()["total"]
    # Tổng doanh thu trừ hoàn tiền như dashboard: trước đây báo cáo hiện
    # doanh thu gộp còn dashboard hiện ròng, hai trang lệch nhau đúng
    # khoản hoàn; doanh thu theo gói (đã trừ hoàn) + bán hàng cũng không
    # khớp tổng. membership_revenue_vnd giữ số gộp đã thu để đối chiếu.
    net_revenue = int(revenue) + int(pos_revenue) - int(refunds)
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "revenue_vnd": net_revenue,
        "membership_revenue_vnd": int(revenue),
        "pos_revenue_vnd": int(pos_revenue),
        "refunds_vnd": int(refunds),
        "expenses_vnd": int(expenses),
        "profit_vnd": net_revenue - int(expenses),
        "new_members": int(new_members),
        "checkins": int(checkins),
        "inside_now": int(inside_now),
        "by_plan": rows_to_dicts(by_plan),
        "by_method": rows_to_dicts(by_method),
        "peak_hours": rows_to_dicts(peak_hours),
        "at_risk": [_localize_times(item, ("last_checkin",)) for item in at_risk_rows],
        "expenses": list_expenses(conn, start.isoformat(), end.isoformat()),
    }


@_serialized
def create_trainer(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    name = str(payload.get("full_name", "")).strip()
    if not name:
        raise GymError("PT cần họ tên")
    commission = int(payload.get("commission_percent", 0) or 0)
    if commission < 0 or commission > 100:
        raise GymError("Hoa hồng PT phải từ 0 đến 100%")
    cur = conn.execute(
        "INSERT INTO trainers(user_id, full_name, phone, specialty, commission_percent) VALUES (?, ?, ?, ?, ?)",
        (_optional_int(payload.get("user_id")), name, str(payload.get("phone", "")), str(payload.get("specialty", "")), commission),
    )
    audit(conn, user_id, "create_trainer", name)
    conn.commit()
    return dict(conn.execute("SELECT * FROM trainers WHERE id = ?", (int(cur.lastrowid),)).fetchone())


def list_trainers(conn: sqlite3.Connection) -> list[dict]:
    return rows_to_dicts(conn.execute(
        """
        SELECT t.*, COUNT(p.id) AS sessions_total,
               COALESCE(SUM(CASE WHEN p.status = 'completed' THEN p.commission_vnd ELSE 0 END), 0) AS commission_total_vnd
        FROM trainers t LEFT JOIN pt_sessions p ON p.trainer_id = t.id
        WHERE t.deleted_at IS NULL
        GROUP BY t.id ORDER BY t.full_name
        """
    ).fetchall())


@_serialized
def delete_trainer(conn: sqlite3.Connection, trainer_id: int, user_id: int | None = None) -> dict:
    future = conn.execute(
        "SELECT id FROM pt_sessions WHERE trainer_id = ? AND status = 'scheduled' AND scheduled_at >= ? LIMIT 1",
        (trainer_id, _local_now_text()),
    ).fetchone()
    if future is not None:
        raise GymError("PT còn lịch dạy sắp tới, hủy hoặc chuyển lịch trước khi xóa")
    conn.execute("UPDATE trainers SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?", (trainer_id,))
    audit(conn, user_id, "delete_trainer", f"PT #{trainer_id}")
    conn.commit()
    return {"ok": True}


@_serialized
def create_pt_session(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    trainer_id = int(payload.get("trainer_id", 0))
    member_id = int(payload.get("member_id", 0))
    trainer = conn.execute("SELECT * FROM trainers WHERE id = ? AND deleted_at IS NULL", (trainer_id,)).fetchone()
    if trainer is None:
        raise GymError("Không tìm thấy PT")
    member = get_member(conn, member_id)
    scheduled_at = str(payload.get("scheduled_at", "")).strip()
    if not scheduled_at:
        raise GymError("Buổi PT cần thời gian")
    session_day = parse_date(scheduled_at[:10])
    if scheduled_at[:16] < datetime.now().strftime("%Y-%m-%d %H:%M"):
        raise GymError("Không đặt lịch PT vào thời gian đã qua")
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    covering = conn.execute(
        "SELECT id FROM subscriptions WHERE member_id = ? AND status = 'active' AND start_date <= ? AND end_date >= ? LIMIT 1",
        (member_id, session_day.isoformat(), session_day.isoformat()),
    ).fetchone()
    if covering is None and not (member.get("trial_until") and member["trial_until"] >= session_day.isoformat()):
        raise GymError(subscription_block_reason(conn, member_id, session_day))
    overlap = conn.execute(
        """
        SELECT id FROM pt_sessions
        WHERE trainer_id = ? AND status = 'scheduled'
          AND ABS((julianday(scheduled_at) - julianday(?)) * 1440) < 60
        LIMIT 1
        """,
        (trainer_id, scheduled_at),
    ).fetchone()
    if overlap is not None:
        raise GymError("PT đã có lịch dạy trong vòng 60 phút quanh giờ này")
    price = int(payload.get("price_vnd", 0) or 0)
    cur = conn.execute(
        "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at, price_vnd, note) VALUES (?, ?, ?, ?, ?)",
        (trainer_id, member_id, scheduled_at, price, str(payload.get("note", ""))),
    )
    audit(conn, user_id, "create_pt_session", f"PT {trainer_id} - hội viên {member_id} lúc {scheduled_at}")
    conn.commit()
    return get_pt_session(conn, int(cur.lastrowid))


def get_pt_session(conn: sqlite3.Connection, session_id: int) -> dict:
    row = conn.execute(
        """
        SELECT p.*, t.full_name AS trainer_name, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
        FROM pt_sessions p JOIN trainers t ON t.id = p.trainer_id JOIN members m ON m.id = p.member_id
        WHERE p.id = ?
        """, (session_id,)
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy buổi PT")
    return dict(row)


def list_pt_sessions(conn: sqlite3.Connection) -> list[dict]:
    return rows_to_dicts(conn.execute(
        """
        SELECT p.*, t.full_name AS trainer_name, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
        FROM pt_sessions p JOIN trainers t ON t.id = p.trainer_id JOIN members m ON m.id = p.member_id
        ORDER BY p.scheduled_at DESC
        """
    ).fetchall())


@_serialized
def update_pt_session_status(conn: sqlite3.Connection, session_id: int, payload: dict, user_id: int | None = None) -> dict:
    status = str(payload.get("status", ""))
    if status not in {"scheduled", "completed", "cancelled", "no_show"}:
        raise GymError("Trạng thái buổi PT không hợp lệ")
    session = get_pt_session(conn, session_id)
    if session["status"] == "completed" and status == "cancelled":
        raise GymError("Buổi PT đã hoàn thành không hủy được, hoa hồng đã ghi nhận")
    commission = 0
    if status == "completed":
        trainer = conn.execute("SELECT * FROM trainers WHERE id = ?", (session["trainer_id"],)).fetchone()
        commission = round(int(session["price_vnd"]) * int(trainer["commission_percent"]) / 100)
    conn.execute(
        "UPDATE pt_sessions SET status = ?, commission_vnd = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (status, commission, session_id),
    )
    audit(conn, user_id, "update_pt_session", f"Buổi PT #{session_id}: {status}")
    conn.commit()
    return get_pt_session(conn, session_id)


def list_users(conn: sqlite3.Connection) -> list[dict]:
    return rows_to_dicts(conn.execute(
        "SELECT id, username, full_name, role, is_active, created_at FROM users ORDER BY id"
    ).fetchall())


@_serialized
def create_user(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    from app.db import hash_password

    username = str(payload.get("username", "")).strip()
    password = str(payload.get("password", ""))
    role = str(payload.get("role", "staff"))
    if not username or len(password) < 6:
        raise GymError("Tài khoản cần tên đăng nhập và mật khẩu từ 6 ký tự")
    # Tên đăng nhập không phân biệt hoa thường (đăng nhập dùng LOWER): chặn
    # cả biến thể chỉ khác hoa thường, nếu không "Admin" và "admin" thành
    # 2 tài khoản khác nhau mà đăng nhập không phân biệt được.
    clash = conn.execute("SELECT id FROM users WHERE LOWER(username) = ? LIMIT 1", (username.lower(),)).fetchone()
    if clash is not None:
        raise GymError("Tên đăng nhập đã tồn tại")
    if role not in {"admin", "staff", "trainer"}:
        raise GymError("Vai trò không hợp lệ")
    try:
        cur = conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role) VALUES (?, ?, ?, ?)",
            (username, hash_password(password), str(payload.get("full_name", "")), role),
        )
    except sqlite3.IntegrityError as exc:
        raise GymError("Tên đăng nhập đã tồn tại") from exc
    audit(conn, user_id, "create_user", f"{username} ({role})")
    conn.commit()
    return dict(conn.execute("SELECT id, username, full_name, role, is_active FROM users WHERE id = ?", (int(cur.lastrowid),)).fetchone())


@_serialized
def update_user(conn: sqlite3.Connection, target_id: int, payload: dict, user_id: int | None = None) -> dict:
    from app.db import hash_password

    row = conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy tài khoản")
    role = str(payload.get("role", row["role"]))
    if role not in {"admin", "staff", "trainer"}:
        raise GymError("Vai trò không hợp lệ")
    # Kiểm tra mật khẩu TRƯỚC lệnh UPDATE đầu tiên: trước đây kiểm tra sau
    # nên đổi tên + mật khẩu ngắn thì lỗi ném ra nhưng UPDATE đã chạy (chỉ
    # nhờ rollback của API mới không lưu — gọi trực tiếp là lưu mất).
    if payload.get("password") and len(str(payload["password"])) < 6:
        raise GymError("Mật khẩu phải từ 6 ký tự")
    is_active = 1 if payload.get("is_active", row["is_active"]) else 0
    if target_id == user_id and not is_active:
        raise GymError("Không tự khóa tài khoản đang đăng nhập")
    if row["role"] == "admin" and (role != "admin" or not is_active):
        admins = conn.execute(
            "SELECT COUNT(*) AS total FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?", (target_id,)
        ).fetchone()["total"]
        if int(admins) == 0:
            raise GymError("Không thể hạ quyền/khóa quản trị viên cuối cùng")
    # Đổi quyền/khóa/mật khẩu thì phiên đang đăng nhập phải hết hiệu lực ngay.
    session_version = int(row["session_version"] or 0) if "session_version" in row.keys() else 0
    if role != row["role"] or is_active != int(row["is_active"]) or payload.get("password"):
        session_version += 1
    conn.execute(
        "UPDATE users SET full_name = ?, role = ?, is_active = ?, session_version = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (str(payload.get("full_name", row["full_name"])), role, is_active, session_version, target_id),
    )
    if payload.get("password"):
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(str(payload["password"])), target_id))
    audit(conn, user_id, "update_user", f"Tài khoản #{target_id}: {role}, active={is_active}")
    conn.commit()
    return dict(conn.execute("SELECT id, username, full_name, role, is_active FROM users WHERE id = ?", (target_id,)).fetchone())


def get_notifications(conn: sqlite3.Connection, role: str = "") -> list[dict]:
    """Chuông thông báo: gom các việc cần chú ý từ dữ liệu hiện có.

    PT không xem tài chính nên chuông của PT không có mục công nợ (kèm số
    tiền) và sắp hết hàng; các mục hết hạn/tập thử/mặt mới vẫn hiện.
    """
    members = list_members(conn)
    data = dashboard(conn, members)
    items: list[dict] = []
    for item in data.get("expiring_soon", []):
        bonus = int(item.get("bonus_days_applied") or 0)
        detail = f"{item['plan_name']} · hết hạn {item['end_date']}"
        if bonus:
            detail += f" · gồm +{bonus} ngày khuyến mại"
        items.append({"kind": "expiring", "title": f"{item['member_name']} sắp hết hạn",
                      "detail": detail, "member_id": item["member_id"], "page": "members"})
    for member in members:
        sub = member.get("active_subscription") or {}
        total = sub.get("sessions_total")
        if total is not None:
            left = max(int(total) - int(sub.get("sessions_used") or 0), 0)
            if 0 < left <= 2:
                bonus = int(sub.get("bonus_days_applied") or 0)
                detail = f"Còn {left}/{total} buổi tập"
                if bonus:
                    detail += f" · gói có +{bonus} ngày khuyến mại"
                items.append({"kind": "sessions", "title": f"{member['full_name']} sắp hết buổi tập",
                              "detail": detail, "member_id": member["id"], "page": "members"})
    for member in members if role != "trainer" else []:
        if int(member.get("debt_vnd") or 0) > 0:
            items.append({"kind": "debt", "title": f"{member['full_name']} còn nợ {int(member['debt_vnd']):,}đ".replace(",", "."),
                          "detail": "Bấm để thu tiền", "member_id": member["id"], "page": "payments"})
    for item in data.get("trials", []):
        items.append({"kind": "trial", "title": f"{item['full_name']} đang tập thử",
                      "detail": f"Tập thử đến {item['trial_until']}", "member_id": item["id"], "page": "members"})
    for item in data.get("low_stock_products", []) if role != "trainer" else []:
        items.append({"kind": "stock", "title": f"{item['name']} sắp hết hàng",
                      "detail": f"Còn {item['stock']} trong kho", "member_id": None, "page": "pos"})
    unknown = conn.execute(
        "SELECT COUNT(*) AS total FROM face_events WHERE result = 'rejected' AND member_id IS NULL AND external_member_id != ''"
    ).fetchone()["total"]
    if unknown:
        items.append({"kind": "face", "title": f"{unknown} mặt mới chưa gắn hội viên",
                      "detail": "Vào trang Điểm danh để gắn", "member_id": None, "page": "checkins"})
    return items


def dashboard(conn: sqlite3.Connection, members: list[dict] | None = None) -> dict:
    # Chuông thông báo đã có sẵn danh sách hội viên thì dùng lại, tránh
    # list_members (9 query + dựng 2000 hồ sơ) chạy 3 lần cho một lần chuông.
    if members is None:
        members = list_members(conn)
    day = today().isoformat()
    month_prefix = today().strftime("%Y-%m")
    year_prefix = today().strftime("%Y")
    # Doanh thu = tiền đã thu thật: trừ khoản hoàn tiền khi hủy gói (báo cáo
    # đã trừ trong lợi nhuận, tổng quan trước đây chưa trừ nên thu thừa).
    revenue_today = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE date(paid_at, ?) = ?", (_tz_modifier(), day)
    ).fetchone()["total"] + conn.execute(
        "SELECT COALESCE(SUM(total_vnd), 0) AS total FROM sales WHERE date(created_at, ?) = ?", (_tz_modifier(), day)
    ).fetchone()["total"] - conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM refunds WHERE date(created_at, ?) = ?", (_tz_modifier(), day)
    ).fetchone()["total"]
    revenue_month = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE strftime('%Y-%m', paid_at, ?) = ?", (_tz_modifier(), month_prefix)
    ).fetchone()["total"] + conn.execute(
        "SELECT COALESCE(SUM(total_vnd), 0) AS total FROM sales WHERE strftime('%Y-%m', created_at, ?) = ?", (_tz_modifier(), month_prefix)
    ).fetchone()["total"] - conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM refunds WHERE strftime('%Y-%m', created_at, ?) = ?", (_tz_modifier(), month_prefix)
    ).fetchone()["total"]
    revenue_year = conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE strftime('%Y', paid_at, ?) = ?", (_tz_modifier(), year_prefix)
    ).fetchone()["total"] + conn.execute(
        "SELECT COALESCE(SUM(total_vnd), 0) AS total FROM sales WHERE strftime('%Y', created_at, ?) = ?", (_tz_modifier(), year_prefix)
    ).fetchone()["total"] - conn.execute(
        "SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM refunds WHERE strftime('%Y', created_at, ?) = ?", (_tz_modifier(), year_prefix)
    ).fetchone()["total"]
    checkins_today = conn.execute(
        "SELECT COUNT(*) AS total FROM checkins WHERE date(checkin_at, ?) = ? AND result = 'accepted'", (_tz_modifier(), day)
    ).fetchone()["total"]
    expiring_rows = conn.execute(
        """
        SELECT s.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar, m.phone, p.name AS plan_name
        FROM subscriptions s
        JOIN members m ON m.id = s.member_id
        JOIN plans p ON p.id = s.plan_id
        WHERE s.status = 'active' AND s.end_date BETWEEN ? AND date(?, '+30 days')
          AND NOT EXISTS (
              SELECT 1 FROM subscriptions next_sub
              WHERE next_sub.member_id = s.member_id AND next_sub.status = 'active'
                AND next_sub.start_date > s.end_date
          )
        ORDER BY s.end_date
        """,
        (day, day),
    ).fetchall()
    expiring = []
    for row in expiring_rows:
        item = dict(row)
        days_left = (parse_date(item["end_date"]) - today()).days
        item["days_remaining"] = days_left
        item["reminder_tier"] = (
            "Hết hạn hôm nay" if days_left == 0 else
            "Còn 1 ngày" if days_left == 1 else
            "Nhắc gấp" if days_left <= 3 else
            "Nhắc trong tuần" if days_left <= 7 else
            "Nhắc trước 2 tuần" if days_left <= 14 else
            "Nhắc trước 1 tháng"
        )
        expiring.append(item)
    popular_plans = conn.execute(
        """
        SELECT p.id, p.name, COUNT(s.id) AS total
        FROM plans p LEFT JOIN subscriptions s ON s.plan_id = p.id
        WHERE p.deleted_at IS NULL
        GROUP BY p.id ORDER BY total DESC, p.name LIMIT 5
        """
    ).fetchall()
    inside_now = conn.execute(
        "SELECT COUNT(*) AS total FROM checkins WHERE checkout_at IS NULL AND result = 'accepted'"
    ).fetchone()["total"]
    pt_today = conn.execute(
        "SELECT COUNT(*) AS total FROM pt_sessions WHERE date(scheduled_at) = ? AND status = 'scheduled'", (day,)
    ).fetchone()["total"]
    trials = []
    for item in members:
        trial_until = item.get("trial_until")
        # Chỉ liệt kê người thật sự đang tập thử: đã bắt đầu gói (dù bảo
        # lưu/hết buổi/đã hủy) thì tập thử đã bị thay thế (xem _trial_active),
        # active_subscription trống không có nghĩa là đang tập thử.
        if not trial_until or item.get("status") != "trial":
            continue
        days_left = (parse_date(trial_until) - today()).days
        if days_left >= -7:
            trials.append({"id": item["id"], "full_name": item["full_name"], "code": item["code"], "phone": item["phone"], "avatar_path": item["avatar_path"], "trial_until": trial_until, "days_left": days_left})
    trials.sort(key=lambda item: item["trial_until"])
    birthdays = []
    for item in members:
        if not item.get("birth_date"):
            continue
        try:
            born = parse_date(item["birth_date"])
        except GymError:
            # Dữ liệu cũ lưu sai định dạng: bỏ qua hội viên này, không làm sập tổng quan.
            continue
        upcoming = _next_birthday(born, today().year)
        if upcoming < today():
            upcoming = _next_birthday(born, today().year + 1)
        in_days = (upcoming - today()).days
        if in_days <= 7:
            birthdays.append({"id": item["id"], "full_name": item["full_name"], "code": item["code"], "phone": item["phone"], "avatar_path": item["avatar_path"], "birthday": upcoming.isoformat(), "in_days": in_days})
    birthdays.sort(key=lambda item: item["in_days"])
    low_stock = rows_to_dicts(conn.execute(
        "SELECT * FROM products WHERE deleted_at IS NULL AND is_active = 1 AND stock <= 5 ORDER BY stock, name LIMIT 10"
    ).fetchall())
    classes_today = rows_to_dicts(conn.execute(
        """
        SELECT cs.*, t.full_name AS trainer_name,
               (SELECT COUNT(*) FROM class_bookings cb WHERE cb.session_id = cs.id AND cb.status = 'booked') AS booked_count
        FROM class_sessions cs LEFT JOIN trainers t ON t.id = cs.trainer_id
        WHERE date(cs.starts_at) = ? ORDER BY cs.starts_at
        """, (day,)
    ).fetchall())
    return {
        "inside_now": int(inside_now),
        "pt_sessions_today": int(pt_today),
        "frozen_members": sum(1 for item in members if item["status"] == "frozen"),
        "total_members": len(members),
        "active_members": sum(1 for item in members if item["status"] == "active"),
        "expired_members": sum(1 for item in members if item["status"] == "expired"),
        "locked_members": sum(1 for item in members if item["status"] == "locked"),
        # created_at lưu UTC: hội viên thêm lúc 00:30 ngày 1 giờ VN có
        # created_at UTC còn tháng trước, phải đổi về ngày địa phương
        # mới khớp số hội viên mới trong báo cáo.
        "new_members_month": sum(
            1 for item in members
            if item.get("created_at") and _local_date_of(str(item["created_at"]))[:7] == month_prefix
        ),
        "checkins_today": int(checkins_today),
        "revenue_today_vnd": int(revenue_today),
        "revenue_month_vnd": int(revenue_month),
        "revenue_year_vnd": int(revenue_year),
        "expiring_soon": expiring,
        "trials": trials,
        "birthdays": birthdays,
        "low_stock_products": low_stock,
        "classes_today": classes_today,
        "active_promotions": list_promotions(conn, active_only=True),
        "popular_plans": rows_to_dicts(popular_plans),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@_serialized
def create_class_session(conn: sqlite3.Connection, payload: dict) -> dict:
    title = str(payload.get("title", "")).strip()
    starts_at = str(payload.get("starts_at", "")).strip()
    capacity = int(payload.get("capacity") or 20)
    if not title or not starts_at:
        raise GymError("Lớp học cần tên lớp và thời gian bắt đầu")
    if capacity < 1:
        raise GymError("Sức chứa lớp phải lớn hơn 0")
    trainer_id = payload.get("trainer_id") or None
    if trainer_id:
        row = conn.execute("SELECT id FROM trainers WHERE id = ?", (int(trainer_id),)).fetchone()
        if row is None:
            raise GymError("Không tìm thấy huấn luyện viên")
    cur = conn.execute(
        "INSERT INTO class_sessions(title, trainer_id, starts_at, capacity, note) VALUES (?, ?, ?, ?, ?)",
        (title, int(trainer_id) if trainer_id else None, starts_at, capacity, str(payload.get("note", "")).strip()),
    )
    conn.commit()
    return get_class_session(conn, int(cur.lastrowid))


def get_class_session(conn: sqlite3.Connection, session_id: int) -> dict:
    row = conn.execute(
        """
        SELECT cs.*, t.full_name AS trainer_name,
               (SELECT COUNT(*) FROM class_bookings cb WHERE cb.session_id = cs.id AND cb.status = 'booked') AS booked_count,
               (SELECT COUNT(*) FROM class_bookings cb WHERE cb.session_id = cs.id AND cb.status = 'waitlist') AS waitlist_count
        FROM class_sessions cs LEFT JOIN trainers t ON t.id = cs.trainer_id
        WHERE cs.id = ?
        """,
        (session_id,),
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lớp học")
    data = dict(row)
    bookings = conn.execute(
        """
        SELECT cb.*, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
        FROM class_bookings cb JOIN members m ON m.id = cb.member_id
        WHERE cb.session_id = ? AND cb.status != 'cancelled'
        ORDER BY cb.status = 'waitlist', cb.id
        """,
        (session_id,),
    ).fetchall()
    data["bookings"] = rows_to_dicts(bookings)
    return data


def list_class_sessions(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT cs.*, t.full_name AS trainer_name,
               (SELECT COUNT(*) FROM class_bookings cb WHERE cb.session_id = cs.id AND cb.status = 'booked') AS booked_count,
               (SELECT COUNT(*) FROM class_bookings cb WHERE cb.session_id = cs.id AND cb.status = 'waitlist') AS waitlist_count
        FROM class_sessions cs LEFT JOIN trainers t ON t.id = cs.trainer_id
        WHERE date(cs.starts_at) >= date('now', '-1 day')
        ORDER BY cs.starts_at
        """
    ).fetchall()
    return rows_to_dicts(rows)


@_serialized
def book_class(conn: sqlite3.Connection, session_id: int, member_id: int) -> dict:
    session = get_class_session(conn, session_id)
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    if str(session["starts_at"])[:16] < datetime.now().strftime("%Y-%m-%d %H:%M"):
        raise GymError("Lớp học đã qua, không đặt chỗ được")
    session_day = parse_date(str(session["starts_at"])[:10])
    trial_covers = bool(member.get("trial_until")) and str(member["trial_until"]) >= session_day.isoformat()
    if active_subscription(conn, member_id, session_day) is None and not trial_covers:
        raise GymError(subscription_block_reason(conn, member_id, session_day))
    duplicate = conn.execute(
        "SELECT id FROM class_bookings WHERE session_id = ? AND member_id = ? AND status != 'cancelled' LIMIT 1",
        (session_id, member_id),
    ).fetchone()
    if duplicate:
        raise GymError("Hội viên đã đặt chỗ lớp này")
    booked_count = int(session["booked_count"] or 0)
    status = "booked" if booked_count < int(session["capacity"]) else "waitlist"
    cur = conn.execute(
        "INSERT INTO class_bookings(session_id, member_id, status) VALUES (?, ?, ?)",
        (session_id, member_id, status),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "session_id": session_id, "member_id": member_id, "status": status}


@_serialized
def cancel_class_booking(conn: sqlite3.Connection, booking_id: int) -> dict:
    row = conn.execute("SELECT * FROM class_bookings WHERE id = ?", (booking_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt đặt chỗ")
    if row["status"] == "cancelled":
        raise GymError("Lượt đặt chỗ đã hủy")
    was_booked = row["status"] == "booked"
    conn.execute("UPDATE class_bookings SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (booking_id,))
    promoted = None
    if was_booked:
        session = get_class_session(conn, int(row["session_id"]))
        session_day = parse_date(str(session["starts_at"])[:10])
        waiting_rows = conn.execute(
            "SELECT * FROM class_bookings WHERE session_id = ? AND status = 'waitlist' ORDER BY id",
            (row["session_id"],),
        ).fetchall()
        for waiting in waiting_rows:
            try:
                candidate = get_member(conn, int(waiting["member_id"]))
            except GymError:
                continue
            trial_covers = bool(candidate.get("trial_until")) and str(candidate["trial_until"]) >= session_day.isoformat()
            if candidate["is_locked"] or (active_subscription(conn, int(waiting["member_id"]), session_day) is None and not trial_covers):
                continue
            conn.execute("UPDATE class_bookings SET status = 'booked', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (waiting["id"],))
            promoted = int(waiting["member_id"])
            break
    conn.commit()
    return {"id": booking_id, "status": "cancelled", "promoted_member_id": promoted}


@_serialized
def create_product(conn: sqlite3.Connection, payload: dict) -> dict:
    name = str(payload.get("name", "")).strip()
    price = _parse_int(payload.get("price_vnd") or 0, "Giá bán không hợp lệ")
    stock = _parse_int(payload.get("stock") or 0, "Tồn kho không hợp lệ")
    if not name:
        raise GymError("Sản phẩm cần tên")
    if price <= 0 or stock < 0:
        raise GymError("Giá bán phải lớn hơn 0 và tồn kho không được âm")
    cur = conn.execute("INSERT INTO products(name, price_vnd, stock) VALUES (?, ?, ?)", (name, price, stock))
    conn.commit()
    return get_product(conn, int(cur.lastrowid))


def get_product(conn: sqlite3.Connection, product_id: int) -> dict:
    row = conn.execute("SELECT * FROM products WHERE id = ? AND deleted_at IS NULL", (product_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy sản phẩm")
    return dict(row)


def list_products(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM products WHERE deleted_at IS NULL ORDER BY name").fetchall()
    return rows_to_dicts(rows)


@_serialized
def update_product(conn: sqlite3.Connection, product_id: int, payload: dict) -> dict:
    current = get_product(conn, product_id)
    name = str(payload.get("name", current["name"])).strip()
    price = _parse_int(payload.get("price_vnd", current["price_vnd"]), "Giá bán không hợp lệ")
    stock = _parse_int(payload.get("stock", current["stock"]), "Tồn kho không hợp lệ")
    if not name or price <= 0 or stock < 0:
        raise GymError("Thông tin sản phẩm không hợp lệ")
    conn.execute(
        "UPDATE products SET name = ?, price_vnd = ?, stock = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (name, price, stock, product_id),
    )
    conn.commit()
    return get_product(conn, product_id)


@_serialized
def delete_product(conn: sqlite3.Connection, product_id: int) -> dict:
    get_product(conn, product_id)
    conn.execute("UPDATE products SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?", (product_id,))
    conn.commit()
    return {"id": product_id, "deleted": True}


@_serialized
def create_sale(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    product = get_product(conn, _parse_int(payload.get("product_id") or 0, "Sản phẩm không hợp lệ"))
    if not product["is_active"]:
        raise GymError("Sản phẩm đang ngừng bán")
    quantity = _parse_int(payload.get("quantity", 1), "Số lượng bán không hợp lệ")
    method = str(payload.get("method", "cash"))
    if quantity < 1:
        raise GymError("Số lượng bán phải lớn hơn 0")
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán không hợp lệ")
    if int(product["stock"]) < quantity:
        raise GymError(f"Sản phẩm chỉ còn {product['stock']} trong kho")
    member_id = payload.get("member_id") or None
    if member_id:
        member_id = _parse_int(member_id, "Hội viên không hợp lệ")
        get_member(conn, member_id)
    total = int(product["price_vnd"]) * quantity
    # Trừ kho nguyên tử: hai quầy bán cùng lúc thì chỉ một lượt trừ được,
    # lượt còn lại báo hết hàng rõ ràng thay vì vỡ CHECK constraint.
    cur = conn.execute(
        "UPDATE products SET stock = stock - ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND stock >= ?",
        (quantity, product["id"], quantity),
    )
    if cur.rowcount == 0:
        raise GymError(f"Sản phẩm chỉ còn {product['stock']} trong kho")
    cur = conn.execute(
        "INSERT INTO sales(product_id, member_id, quantity, total_vnd, method, created_by) VALUES (?, ?, ?, ?, ?, ?)",
        (product["id"], member_id, quantity, total, method, user_id),
    )
    if user_id is not None:
        audit(conn, user_id, "create_sale", f"Bán {quantity}x {product['name']} {total:,}đ".replace(",", "."))
    conn.commit()
    return {"id": int(cur.lastrowid), "product_id": product["id"], "member_id": member_id, "quantity": quantity, "total_vnd": total, "method": method}


@_serialized
def delete_payment(conn: sqlite3.Connection, payment_id: int, user_id: int | None = None) -> dict:
    row = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy giao dịch thanh toán")
    invoice = conn.execute("SELECT * FROM invoices WHERE id = ?", (row["invoice_id"],)).fetchone()
    if invoice is not None and invoice["status"] == "cancelled":
        # Hoàn tiền lúc hủy gói đã tính trên phiếu thu này: xóa phiếu thì
        # doanh thu còn khoản hoàn trừ một mình, lợi nhuận âm oan.
        raise GymError("Hóa đơn đã hủy, không xóa phiếu thu được")
    conn.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
    if invoice is not None and invoice["status"] != "cancelled":
        paid = conn.execute("SELECT COALESCE(SUM(amount_vnd), 0) AS total FROM payments WHERE invoice_id = ?", (row["invoice_id"],)).fetchone()["total"]
        net = int(invoice["total_vnd"]) - int(invoice["discount_vnd"])
        status = "paid" if int(paid) >= net else "partial" if int(paid) > 0 else "unpaid"
        conn.execute("UPDATE invoices SET paid_vnd = ?, status = ? WHERE id = ?", (int(paid), status, row["invoice_id"]))
    audit(conn, user_id, "delete_payment", f"Xóa giao dịch thanh toán #{payment_id} số tiền {row['amount_vnd']}đ")
    conn.commit()
    return {"deleted": True, "id": payment_id}


@_serialized
def cancel_sale(conn: sqlite3.Connection, sale_id: int, user_id: int | None = None) -> dict:
    # Khóa ghi: 2 quầy cùng hủy 1 đơn thì chỉ 1 lượt hoàn kho, lượt còn
    # lại báo không tìm thấy thay vì hoàn kho gấp đôi/gấp nhiều lần.
    row = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn bán hàng")
    conn.execute("UPDATE products SET stock = stock + ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (int(row["quantity"]), row["product_id"]))
    conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
    audit(conn, user_id, "cancel_sale", f"Hủy bán hàng #{sale_id}, hoàn {row['quantity']} vào kho")
    conn.commit()
    return {"deleted": True, "id": sale_id}


def list_sales(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT s.*, p.name AS product_name, m.full_name AS member_name, m.code AS member_code, m.avatar_path AS member_avatar
        FROM sales s JOIN products p ON p.id = s.product_id LEFT JOIN members m ON m.id = s.member_id
        ORDER BY s.id DESC LIMIT 100
        """
    ).fetchall()
    return rows_to_dicts(rows)


@_serialized
def add_measurement(conn: sqlite3.Connection, member_id: int, payload: dict) -> dict:
    get_member(conn, member_id)
    measured_on = str(payload.get("measured_on") or today().isoformat())
    if parse_date(measured_on) > today():
        raise GymError("Ngày đo không được ở tương lai")
    weight = payload.get("weight_kg")
    height = payload.get("height_cm")
    body_fat = payload.get("body_fat_percent")
    if weight in ("", None) and height in ("", None) and body_fat in ("", None):
        raise GymError("Cần nhập ít nhất một chỉ số")
    for label, value, cap in (
        ("Cân nặng", weight, 500),
        ("Chiều cao", height, 300),
        ("Mỡ cơ thể", body_fat, 100),
    ):
        if value not in ("", None):
            try:
                num = float(value)
            except (TypeError, ValueError):
                raise GymError(f"{label} không hợp lệ") from None
            if not math.isfinite(num) or num <= 0 or num > cap:
                raise GymError(f"{label} phải lớn hơn 0 và không quá {cap}")
    cur = conn.execute(
        "INSERT INTO member_measurements(member_id, measured_on, weight_kg, height_cm, body_fat_percent, note) VALUES (?, ?, ?, ?, ?, ?)",
        (member_id, measured_on, float(weight) if weight not in ("", None) else None, float(height) if height not in ("", None) else None, float(body_fat) if body_fat not in ("", None) else None, str(payload.get("note", "")).strip()),
    )
    conn.commit()
    return {"id": int(cur.lastrowid), "member_id": member_id}


def list_measurements(conn: sqlite3.Connection, member_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM member_measurements WHERE member_id = ? ORDER BY measured_on DESC, id DESC",
        (member_id,),
    ).fetchall()
    data = rows_to_dicts(rows)
    for item in data:
        if item.get("weight_kg") and item.get("height_cm"):
            item["bmi"] = round(float(item["weight_kg"]) / ((float(item["height_cm"]) / 100) ** 2), 1)
        else:
            item["bmi"] = None
    return data
