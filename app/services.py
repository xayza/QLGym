from __future__ import annotations

import calendar
import contextlib
import functools
import gzip
import hashlib
import io
import json
import math
import re
import secrets
import sqlite3
import threading
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import date, datetime, timedelta, timezone

from .db import db_dir_for_conn, externalize_payload_images, normalize_phone, persist_face_image, verify_password


class GymError(ValueError):
    pass


_WRITE_LOCK = threading.RLock()
_WRITE_DEPTH = threading.local()
# Đang đóng cửa (server bật khi bấm Đóng cửa): thao tác ghi đang xếp hàng
# chờ khóa phải bị chặn khi tới lượt, không ghi sau khi đã check-out hết
# và sao lưu. close_all_open_checkins là ngoại lệ duy nhất (chính nó đóng).
_CLOSING_EVENT = threading.Event()


def closing_event() -> threading.Event:
    """Cờ đóng cửa dùng chung server/services (một Event duy nhất)."""
    return _CLOSING_EVENT


def _shop_closed(conn: sqlite3.Connection) -> bool:
    """Cờ đóng cửa lưu trong DB: bản app bấm Đóng cửa check-out hết và
    sao lưu, bản app khác cùng DB vẫn nhận ghi/quét sau đó thì lượt mở
    còn sót và sao lưu thiếu dữ liệu ghi sau. Event trong tiến trình
    không thấy được tiến trình kia nên phải hỏi DB."""
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'shop_closed'"
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row) and str(row[0]) == "1"


def clear_shop_closed(conn: sqlite3.Connection) -> None:
    """Mở lại app (server run() gọi lúc khởi động): xóa cờ đóng cửa."""
    _CLOSING_EVENT.clear()
    try:
        set_setting(conn, "shop_closed", "0")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()


def _is_locked_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


@contextlib.contextmanager
def _write_txn(conn: sqlite3.Connection, *, allow_closing: bool = False):
    """Khóa ghi trong tiến trình + BEGIN IMMEDIATE xuyên tiến trình.

    RLock chỉ khóa các luồng của một bản app: mở thêm một bản QLGym nữa
    (cổng khác) cùng DB thì hai tiến trình cùng đọc công nợ cũ rồi cùng
    ghi, thu trùng tiền. BEGIN IMMEDIATE giữ khóa ghi SQLite ngay từ lúc
    kiểm tra, tiến trình kia phải chờ (busy_timeout) rồi đọc số liệu mới.
    Hàm ghi lồng nhau không tự commit ở giữa (vòng 78): commit giữa chừng
    nhả khóa SQLite cho tiến trình kia chen vào giữa kiểm tra và ghi.
    Connection đang có giao dịch của người gọi thì không tự commit/rollback
    hộ; giao dịch do chính hàm này mở thì chốt lại khi xong/lỗi.
    """
    with _WRITE_LOCK:
        # Xét cờ đóng cửa SAU khi lấy được khóa: thao tác xếp hàng chờ khóa
        # từ trước lúc đóng cửa không được ghi khi tới lượt. Hàm ghi lồng
        # nhau (đang chạy dở một thao tác) thì không chặn giữa chừng.
        depth = getattr(_WRITE_DEPTH, "depth", 0)
        if depth == 0 and _CLOSING_EVENT.is_set() and not allow_closing:
            raise GymError("Đang đóng cửa, không nhận thao tác mới")
        _WRITE_DEPTH.depth = depth + 1
        try:
            began = False
            if not conn.in_transaction:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    began = True
                except sqlite3.OperationalError as exc:
                    if _is_locked_error(exc):
                        raise GymError(
                            "Dữ liệu đang bận (có thể một bản QLGym khác đang ghi), thử lại sau"
                        ) from exc
                    raise
            try:
                # Xét cờ đóng cửa trong DB SAU khi giữ khóa ghi SQLite:
                # thao tác xếp hàng chờ khóa từ trước lúc bản app khác
                # đóng cửa không được ghi khi tới lượt.
                if depth == 0 and not allow_closing and _shop_closed(conn):
                    raise GymError("Đang đóng cửa, không nhận thao tác mới")
                yield
            except BaseException:
                if began and conn.in_transaction:
                    try:
                        conn.rollback()
                    except sqlite3.Error:
                        pass
                raise
            else:
                if began and conn.in_transaction:
                    conn.commit()
        finally:
            _WRITE_DEPTH.depth = depth


def _serialized(fn):
    """Khóa ghi: hai quầy thu tiền/check-in cùng lúc không được đọc số liệu cũ rồi ghi đè nhau.

    Mọi đường ghi (hội viên/gói/khuyến mại/điểm danh/tiền/bán hàng/lớp/PT/
    tài khoản/cài đặt/đồng bộ DAHAHI) đều qua khóa này: kiểm tra-rồi-ghi
    của một luồng không xen kẽ với luồng khác (vòng 32), kể cả khác tiến
    trình nhờ BEGIN IMMEDIATE (vòng 48). Khóa là RLock nên hàm đã khóa gọi
    hàm đã khóa khác (gia hạn -> đăng ký, đồng bộ -> check-in) không tự
    khóa chết. Chỉ đọc thì không khóa.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        conn = args[0] if args else kwargs.get("conn")
        if conn is None:
            with _WRITE_LOCK:
                return fn(*args, **kwargs)
        with _write_txn(conn, allow_closing=fn.__name__ == "close_all_open_checkins"):
            return fn(*args, **kwargs)
    return wrapper


def _read_snapshot(fn):
    """Đọc nhiều query trên một snapshot WAL nhất quán.

    Không có giao dịch đọc thì mỗi query thấy một thời điểm khác nhau:
    khoản thu commit giữa lúc dashboard đang đọc làm doanh thu một nơi
    có, một nơi không. BEGIN (deferred) chốt snapshot ở lần đọc đầu;
    connection đang trong giao dịch (đang ghi dở) thì đọc như cũ.
    """
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        conn = args[0] if args else kwargs.get("conn")
        if conn is None or conn.in_transaction:
            return fn(*args, **kwargs)
        conn.execute("BEGIN")
        try:
            return fn(*args, **kwargs)
        finally:
            if conn.in_transaction:
                conn.rollback()
    return wrapper


def write_lock() -> threading.RLock:
    """Khóa ghi dùng chung cho thao tác ghi ngoài services (tối ưu DB)."""
    return _WRITE_LOCK


def _strip_diacritics(text: str) -> str:
    """Bỏ dấu tiếng Việt để tìm 'nguyen' vẫn ra 'Nguyễn'."""
    import unicodedata

    # NFKC trước: tên/gõ toàn giác (Ａｎｎａ) và dạng tương thích khác
    # phải khớp chữ thường, không thì tìm không ra người. Ký tự vô hình/
    # bidi đời cũ chèn giữa tên ("Ngu\u200byen") cũng phải bỏ, không thì
    # gõ đúng tên vẫn trống. Một số chữ Latinh không tách dấu bằng NFD
    # (ø/ł/ß...) được đổi về dạng gõ thường.
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="ignore")
    decomposed = unicodedata.normalize(
        "NFD", unicodedata.normalize("NFKC", str(text or "")))
    stripped = "".join(
        ch for ch in decomposed
        if unicodedata.category(ch) not in {"Mn", "Me", "Cf"}
        and (ord(ch) >= 32 or ch.isspace()) and ord(ch) != 127)
    replacements = {
        "đ": "d", "Đ": "d", "ß": "ss", "ẞ": "ss", "æ": "ae",
        "Æ": "ae", "œ": "oe", "Œ": "oe", "ø": "o", "Ø": "o",
        "ł": "l", "Ł": "l", "þ": "th", "Þ": "th", "ð": "d",
        "Ð": "d", "ŋ": "n", "Ŋ": "n",
    }
    for source, target in replacements.items():
        stripped = stripped.replace(source, target)
    return stripped.lower()


def _member_search_haystacks(
    conn: sqlite3.Connection, include_deleted: bool = False
) -> dict[int, str]:
    """Chuỗi tìm kiếm không dấu của từng hội viên: tên, mã hội viên, SĐT,
    email và mã mặt đã đăng ký. Lễ tân gõ mã mặt/email phải ra đúng người
    như gõ tên/SĐT/mã hội viên. Lịch sử ra vào vẫn tìm được hội viên đã
    xóa (include_deleted) như mệnh đề JOIN cũ."""
    face_codes: dict[int, list[str]] = {}
    for row in conn.execute(
        "SELECT member_id, external_member_id, status"
        " FROM member_face_enrollments"
    ).fetchall():
        # Status đời cũ toàn giác/vô hình (ｅｎｒｏｌｌｅｄ) vẫn là đã
        # đăng ký mặt: so bằng SQL lower(trim()) thì mã mặt không tìm
        # được người dù quét vẫn nhận.
        status = row["status"]
        if isinstance(status, (bytes, bytearray)):
            status = bytes(status).decode("utf-8", errors="ignore")
        status_key = "".join(
            ch for ch in unicodedata.normalize("NFKC", str(status or ""))
            if unicodedata.category(ch) not in ("Cf", "Cc")
        ).strip().lower()
        if status_key != "enrolled":
            continue
        # member_id BLOB/toàn giác chèn lúc app đang chạy vẫn là cùng
        # hội viên: int() nguyên văn bỏ qua làm mã mặt không tìm được.
        member_id = _safe_id_or_none(row["member_id"])
        if not member_id or member_id <= 0:
            continue
        face_codes.setdefault(member_id, []).append(row["external_member_id"])
    haystacks: dict[int, str] = {}
    for row in conn.execute(
        "SELECT id, full_name, phone, code, email, deleted_at FROM members"
    ).fetchall():
        if not include_deleted and _soft_deleted(row["deleted_at"]):
            continue
        # SĐT đời cũ dạng +84 có dấu cách (trùng số nên migration giữ
        # nguyên) vẫn phải tìm được bằng dạng 090... như SĐT đã chuẩn hóa.
        parts = [row["full_name"], row["phone"],
                 normalize_phone(row["phone"] or ""), row["code"],
                 row["email"] or ""]
        parts.extend(face_codes.get(int(row["id"]), []))
        haystacks[int(row["id"])] = " ".join(_strip_diacritics(part) for part in parts)
    return haystacks


def _matches_search(query: str, haystack: str) -> bool:
    """Mọi từ trong truy vấn đều phải có mặt (không dấu, không phân biệt
    thứ tự): "nguyen duc"/"van nguyen" vẫn ra "Nguyễn Văn Đức" dù bỏ từ
    đệm hay đảo họ tên, thay vì chỉ khớp nguyên chuỗi con. Dấu câu ngăn
    cách ("nguyen, duc", "nguyen-duc") không dính vào từ; đầu số +84
    tách riêng vẫn khớp SĐT dạng 0xxxxxxxxx trong haystack."""
    # Từ không thuộc Latinh (王伟, Cyrillic...) cũng là một từ phải
    # khớp: regex chỉ a-z bỏ qua chúng làm "王伟 nguyen" khớp oan
    # người tên Nguyen dù không có chữ Vương/Vĩ nào.
    raw_tokens = re.findall(
        r"[a-z0-9@._%+]+|[^\W\d_]+", _strip_diacritics(query), re.UNICODE)
    tokens = [token.strip("@.-") for token in raw_tokens]
    tokens = [token for token in tokens if token]
    if not tokens:
        # Truy vấn chỉ gồm dấu câu ("\", "-") vẫn tìm nguyên văn trong tên.
        literal = _strip_diacritics(query).strip()
        return bool(literal) and literal in haystack
    query_digits = normalize_phone(query)
    phone_query = len(query_digits) >= 9 and query_digits in haystack

    def token_matches(token: str) -> bool:
        if token in haystack:
            return True
        # SĐT gõ chấm nhóm số (0901.234.567/+84.901...) là cách gõ quen
        # thuộc: token chứa dấu chấm không nằm nguyên văn trong haystack
        # nên phải so theo dãy số đã chuẩn hóa như dạng dấu cách/gạch.
        if re.fullmatch(r"\+?[0-9][0-9.]*", token):
            digits = normalize_phone(token)
            if len(digits) >= 4 and digits in haystack:
                return True
        # "+84901234567"/"+84" đứng riêng: đổi về dạng 0... để khớp SĐT.
        if token.startswith("+84") and token[3:].isdigit():
            # +84 kèm số 0 đầu (+840901234567) là cùng số với 0901234567.
            return normalize_phone(token) in haystack
        if token in {"+84", "84"} and phone_query:
            return True
        return False

    return all(token_matches(token) for token in tokens)


def today() -> date:
    return date.today()


def _local_utc_offset() -> timedelta:
    """Chênh lệch giờ địa phương so với UTC *lúc này* (Bangkok là +7 giờ).

    Chỉ đúng cho mốc hiện tại: múi giờ có DST (America/New_York) đổi offset
    theo mùa nên đổi giờ của ngày khác phải dùng offset tại chính mốc đó
    (xem _to_utc_text/_to_local_text), không dùng offset hôm nay.
    """
    return datetime.now().astimezone().utcoffset() or timedelta(0)


def _tz_modifier() -> str:
    """Modifier cho date()/strftime() của SQLite để đổi mốc UTC sang giờ địa phương.

    SQLite lưu CURRENT_TIMESTAMP theo giờ UTC, còn nghiệp vụ tính theo ngày
    địa phương; không đổi thì giao dịch 00:00-07:00 giờ Bangkok bị tính sang
    ngày hôm trước (doanh thu hôm nay thiếu, quét mặt buổi sáng không check-out được).
    Dùng 'localtime' của SQLite để offset tính theo từng dòng (đúng cả mùa
    DST khác mùa hiện tại), thay vì một offset cố định của hôm nay.
    """
    return "localtime"


def _clean_datetime_text(value: object) -> str:
    """Ngày/giờ toàn giác hoặc chèn ký tự vô hình là cùng một mốc:
    '2026\\u200b-12-09' không được thành ngày rác làm gói/khuyến mại
    mất hiệu lực hoặc lượt điểm danh biến mất."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in {"Cf", "Cc", "Zl", "Zp"}
    ).strip()


def _offset_delta(text: str) -> timedelta | None:
    """Offset cuối chuỗi -> timedelta; phút/giây >= 60 hoặc tổng
    >= 24 giờ là offset rác, fromisoformat vẫn lặng lẽ gập thành
    offset khác (+07:99 thành +08:39) làm instant lệch."""
    match = re.search(
        r"([Zz]|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)$", text)
    if not match:
        return None
    raw = match.group(1)
    if raw in ("Z", "z"):
        return timedelta(0)
    digits = raw[1:].replace(":", "")
    hours = int(digits[:2])
    minutes = int(digits[2:4] or 0)
    seconds = int(digits[4:6] or 0)
    if hours > 23 or minutes >= 60 or seconds >= 60:
        return None
    delta = timedelta(hours=hours, minutes=minutes, seconds=seconds)
    return delta if raw[0] == "+" else -delta


def _has_invalid_offset(text: str) -> bool:
    return bool(re.search(
        r"([Zz]|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)$", text)
    ) and _offset_delta(text) is None


def _safe_parse_date(value: object) -> date | None:
    """Ngày thuần ISO thật trong DB; dạng rác đời cũ trả None thay vì
    để so chuỗi biến '9999-99-99' thành hạn vô hạn hoặc làm sập trang."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = _clean_datetime_text(value)
    for pattern, order in (
            (r"(\d{4})-(\d{1,2})-(\d{1,2})", (0, 1, 2)),
            (r"(\d{4})(\d{2})(\d{2})", (0, 1, 2)),
            (r"(\d{4})/(\d{1,2})/(\d{1,2})", (0, 1, 2)),
            (r"(\d{1,2})/(\d{1,2})/(\d{4})", (2, 1, 0)),
            (r"(\d{1,2})-(\d{1,2})-(\d{4})", (2, 1, 0)),
            (r"(\d{4})\.(\d{1,2})\.(\d{1,2})", (0, 1, 2)),
            (r"(\d{1,2})\.(\d{1,2})\.(\d{4})", (2, 1, 0))):
        match = re.fullmatch(pattern, text)
        if not match:
            continue
        parts = [int(match.group(index + 1)) for index in order]
        try:
            return date(parts[0], parts[1], parts[2])
        except ValueError:
            return None
    return None


def _valid_date_sql(column: str) -> str:
    """Điều kiện SQL ngày thuần ISO thật: date() của SQLite chuẩn hóa
    2026-02-30 thành 2026-03-02 và trả NULL cho ngày rác/compact, nên
    chỉ ngày canonical mới bằng chính nó."""
    return f"date({column}) = {column}"


def _stored_moment(value: object) -> datetime | None:
    """Mốc đã lưu -> instant UTC. Chuỗi naive là UTC như CURRENT_TIMESTAMP;
    chuỗi legacy kèm T/Z/offset phải tôn trọng offset, không đổi giờ hai lần."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = repr(value)
    if not isinstance(value, str):
        return None
    text = _clean_datetime_text(value)
    if _has_invalid_offset(text):
        return None
    if ":" not in text:
        # Ngày thuần ở cột *_at chèn lúc app đang chạy là nửa đêm địa
        # phương như chuẩn hóa khi mở DB/báo cáo: trả None thì hồ sơ
        # hiện khoản thu/lượt vào tương lai và lượt mở ngày thuần
        # không bao giờ tự đóng.
        day = _safe_parse_date(text)
        if day is not None:
            return datetime(
                day.year, day.month, day.day).astimezone(timezone.utc)
        # Epoch đời cũ chèn lúc app đang chạy (chưa qua chuẩn hóa khi
        # mở DB) vẫn là instant thật, không phải chuỗi rác.
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
            parsed = _parse_event_datetime(text)
            if parsed is not None:
                return parsed.astimezone(timezone.utc)
        return None
    iso = re.sub(r"[Zz]$", "+00:00", text)
    iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
    iso = re.sub(r"([+-]\d{2})$", r"\1:00", iso)
    # Offset có giây (+07:00:30) fromisoformat không nhận; gập giây offset
    # vào phút để instant không lệch.
    offset_seconds = re.search(r"([+-])(\d{2}):(\d{2}):(\d{2})$", iso)
    if offset_seconds:
        sign = 1 if offset_seconds.group(1) == "+" else -1
        total = sign * (
            int(offset_seconds.group(2)) * 3600
            + int(offset_seconds.group(3)) * 60
            + int(offset_seconds.group(4))
        )
        sign_text = "+" if total >= 0 else "-"
        total = abs(total)
        iso = iso[:offset_seconds.start()] + (
            f"{sign_text}{total // 3600:02d}:{(total % 3600) // 60:02d}"
            f":{total % 60:02d}"
        )
        # Python 3.11+ nhận offset HH:MM:SS; giữ nguyên dạng đã chuẩn hóa.
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        # Dạng tường địa phương đời cũ (AM/PM, dd-mm-yyyy, slash,
        # compact) chèn lúc app đang chạy: đọc như giờ máy quét rồi
        # đổi về UTC, khớp chuẩn hóa khi mở DB. ISO một chữ số vẫn
        # là UTC như ISO naive nên không đi đường này.
        if re.search(r"[AaPp][Mm]\s*$", text) or not re.match(
                r"\d{4}-\d{1,2}-\d{1,2}(?:[ T]|$)", text):
            parsed = _parse_event_datetime(text)
            if parsed is not None:
                return parsed.astimezone(timezone.utc)
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _stored_moment_or_date(value: object) -> datetime | None:
    """Mốc lưu biến thể hoặc ngày thuần đời cũ -> instant UTC.

    Ngày thuần (kể cả dd-mm-yyyy/toàn giác/BLOB) là nửa đêm địa
    phương của ngày đó: SQL date() từng tính khoản thu/lượt vào/
    hội viên mới ngày thuần, còn _stored_moment trả None làm báo
    cáo/dashboard mất hẳn bản ghi chèn lúc app đang chạy."""
    moment = _stored_moment(value)
    if moment is not None:
        return moment
    day = _safe_parse_date(value)
    if day is None:
        return None
    return datetime(day.year, day.month, day.day).astimezone(timezone.utc)


def _future_checkin_cutoff_utc() -> str:
    """Mốc UTC tối đa còn coi là bản ghi hiện tại: đồng hồ lệch ít phút
    được ân hạn 10 phút như đường ghi; bản ghi tương lai xa đời cũ
    (tiền/lượt vào/hội viên mới) chưa tính vào báo cáo/dashboard."""
    return (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime(
        "%Y-%m-%d %H:%M:%S")


def _local_date_of(timestamp: str) -> str:
    """Ngày địa phương của một mốc thời gian lưu theo giờ UTC."""
    moment = _stored_moment(timestamp)
    if moment is None:
        day = _safe_parse_date(timestamp)
        return day.isoformat() if day is not None else timestamp[:10]
    return moment.astimezone().date().isoformat()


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
    return _utc_text_of_local(moment)


def _utc_text_of_local(moment: datetime) -> str:
    """Mốc giờ địa phương (naive) -> chuỗi UTC lưu DB, offset tại chính mốc
    đó (ngày mùa DST khác hôm nay không lệch 1 giờ)."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _local_naive_from_aware(aware: datetime) -> datetime:
    """Mốc aware -> giờ tường địa phương naive, giữ fold của giờ lặp DST.

    replace(tzinfo=None) thường làm mất lần lặp thứ hai của giờ fall-back
    (01:10-05:00 thành 01:10 tường rồi đổi UTC như 01:10-04:00, lệch
    1 giờ). Đặt fold=1 khi offset thật khớp lần lặp thứ hai để
    astimezone() sau đó vẫn ra đúng instant."""
    local = aware.astimezone()
    naive = local.replace(tzinfo=None)
    if (
        naive.replace(fold=0).astimezone().utcoffset() != local.utcoffset()
        and naive.replace(fold=1).astimezone().utcoffset() == local.utcoffset()
    ):
        naive = naive.replace(fold=1)
    return naive


def _now_local() -> datetime:
    """Giờ địa phương hiện tại dạng naive, đúng fold nếu đang trong giờ lặp."""
    return _local_naive_from_aware(datetime.now(timezone.utc))


def _moment_instant(moment: datetime) -> datetime:
    """Instant UTC của một mốc giờ tường địa phương (xét cả fold)."""
    return moment.astimezone(timezone.utc)


def _event_text_with_offset(moment: datetime) -> str:
    """Chuỗi giờ địa phương kèm offset để qua lại giữa các hàm không mất fold."""
    return moment.astimezone().isoformat(sep=" ", timespec="seconds")


def _to_local_text(value):
    """Đổi mốc giờ UTC đã lưu về giờ địa phương để hiện lên màn hình.

    Đi cùng _to_utc_text: lưu UTC + hiện giờ địa phương. Lượt vào 05:30 sáng
    giờ Bangkok lưu thành 22:30 UTC hôm trước; không đổi thì bảng Lịch sử
    hiện 22:30, ngày "Lần cuối" lệch sang hôm trước và lọc "hôm nay" trượt.
    """
    if not value:
        return value
    # Ngày thuần biến thể (09-12-2026/toàn giác) xuất CSV giữ nguyên
    # văn thì Excel hiểu nhầm tháng/ngày: canonical về nửa đêm địa
    # phương như báo cáo đã tính bản ghi ngày thuần.
    moment = _stored_moment(value) or _stored_moment_or_date(value)
    if moment is None:
        return value
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _localize_times(row, keys=("checkin_at", "checkout_at")):
    """Đổi các mốc giờ UTC trong một dòng trả về thành giờ địa phương."""
    for key in keys:
        if row.get(key):
            row[key] = _to_local_text(row[key])
    return row


def parse_date(value: str | None, default: date | None = None) -> date:
    if not value:
        return default or today()
    if not isinstance(value, str):
        raise GymError("Ngày tháng không hợp lệ")
    try:
        return date.fromisoformat(_clean_datetime_text(value))
    except ValueError as exc:
        raise GymError("Ngày tháng không hợp lệ") from exc


def _parse_int(value: object, message: str = "Số nhập không hợp lệ") -> int:
    if isinstance(value, bool):
        raise GymError(message)
    if isinstance(value, int):
        if abs(value) > 10**15:
            raise GymError(message)
        return value
    if isinstance(value, float):
        if value.is_integer() and abs(value) <= 10**15:
            return int(value)
        raise GymError(message)
    if isinstance(value, str):
        # int() nhận cả "300_000" và chữ số không phải ASCII (Ả Rập,
        # toàn giác): số tiền/thời hạn gõ lạ phải báo lỗi rõ như các
        # đường parse tiền khác, không lặng lẽ thành số khác ý người nhập.
        text = value.strip()
        if not re.fullmatch(r"[+-]?[0-9]+", text):
            raise GymError(message)
        value = int(text)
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
        lowered = _variant_key(value)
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
        # Surrogate lẻ (JSON \ud800) không mã hóa UTF-8 được: để lọt
        # xuống SQLite là UnicodeEncodeError thô thay vì lỗi thân thiện.
        if any(unicodedata.category(ch) == "Cs" for ch in value):
            raise GymError(f"{label} không hợp lệ")
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    raise GymError(f"{label} không hợp lệ")


def _validate_money_text(value: str, label: str, allow_newline: bool = False) -> None:
    """Chữ tiền một dòng (ghi chú thu, danh mục chi, lý do hủy) vào nhật
    ký/hồ sơ/CSV: ký tự điều khiển/xuống dòng lưu nguyên chèn được dòng
    nhật ký giả như tên hội viên vòng 65. Ghi chú chi phí vẫn xuống
    dòng được, chỉ chặn NUL/điều khiển khác."""
    # Ký tự vô hình/bidi (zero-width, đảo chiều) giả được ghi chú hệ
    # thống SePay và đảo chữ lý do hủy/hoàn trong nhật ký/hồ sơ.
    invisible = any(
        unicodedata.category(ch) in {"Cf", "Zl", "Zp"} for ch in value)
    if allow_newline:
        bad = invisible or any(
            (ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
            for ch in value)
    else:
        bad = invisible or any(
            ord(ch) < 32 or ord(ch) == 127 for ch in value)
    if bad:
        raise GymError(f"{label} không hợp lệ")


def _validate_visible_label(value: str, label: str) -> None:
    """Nhãn một dòng phải nhìn thấy được: tên chỉ gồm zero-width hoặc
    chứa ký tự đảo chiều bidi thì dropdown/bảng hiện dòng trống hoặc
    chữ đảo ngược, lễ tân không phân biệt được sản phẩm/danh mục."""
    invisible = {"\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
                 "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                 "\u2060", "\ufeff"}
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in invisible
           or unicodedata.category(ch) == "Cs" for ch in value):
        raise GymError(f"{label} không hợp lệ")


def _clean_visible_text(value: object) -> str:
    """Chữ đời cũ để hiện một dòng: bỏ ký tự điều khiển/vô hình/bidi,
    gộp khoảng trắng; chỉ dấu tổ hợp/khoảng trắng thì thành rỗng."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and unicodedata.category(ch) not in {"Cf", "Zl", "Zp"} else " "
        for ch in unicodedata.normalize("NFKC", str(value or ""))
    )
    text = " ".join(text.split())
    return text if any(ch.isalnum() for ch in text) else ""


def _visible_label_or(value: object, fallback: str) -> str:
    return _clean_visible_text(value) or fallback


def _audit_text(value: object, limit: int = 1000) -> str:
    """Nhật ký là một dòng: tên/lý do đời cũ chứa xuống dòng, ký tự
    điều khiển hoặc bidi không được chèn dòng giả/đảo chữ khi admin
    xem; chi tiết khổng lồ cũng bị cắt để một dòng không phình DB."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and unicodedata.category(ch) not in {"Cf", "Zl", "Zp"} else " "
        for ch in unicodedata.normalize("NFKC", str(value or ""))
    )
    return " ".join(text.split())[:limit]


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


def _variant_text(value: object) -> str:
    """Chữ đời cũ dạng BLOB/toàn giác/vô hình về dạng nhìn thấy chuẩn:
    'ａｄｍｉｎ', 'admin\\u200b', b'admin' đều là admin."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
        and ord(ch) >= 32 and ord(ch) != 127).strip()


def _variant_key(value: object) -> str:
    return " ".join(_variant_text(value).split()).casefold()


def _soft_deleted(value: object) -> bool:
    """deleted_at đời cũ rỗng/khoảng trắng/zero-width/'false'/0 là
    chưa xóa: so `IS NULL` nguyên văn thì bản ghi thành ma, biến mất
    khỏi dashboard/báo cáo/chuông dù chưa ai xóa."""
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return _variant_key(value) not in {
        "", "false", "0", "no", "off", "null", "none"}


def _canonical_role(value: object) -> str:
    role = _variant_key(value)
    return role if role in {"admin", "staff", "trainer"} else ""


def _user_is_active(value: object) -> bool:
    # is_active tài khoản dạng chuỗi số '2'/'２'/BLOB/'1.0' là cùng
    # giá trị đang dùng với số 2 như gói/sản phẩm và JS legacyBool:
    # chỉ nhận '1' thì tài khoản bị khóa oan, quản trị viên dự phòng
    # cũng không được tính khi hạ quyền quản trị viên còn lại.
    return bool(_legacy_active_value(value))


def _member_locked_value(value: object) -> int:
    """is_locked đời cũ ngoài 0/1 ('false'/2/'yes') về 0/1 như migration
    mở DB, để sửa hồ sơ từng phần không vỡ _bool_value."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value >= 1 else 0
    return 1 if _variant_key(value) in {"1", "true", "yes", "on"} else 0


def _safe_id_or_none(value: object) -> int | None:
    """Mã liên kết đời cũ TEXT/BLOB/toàn giác -> int để JSON và so
    sánh nghiêm ngặt phía giao diện khớp; rác/số lẻ về None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, float):
        return int(value) if value.is_integer() and abs(value) <= 10**15 else None
    if isinstance(value, str):
        # Mã nhập từ bảng tính có thể dính zero-width/khoảng trắng
        # trong lòng số ('1\u200b', '1 000') hoặc thập phân .00.
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            and not ch.isspace())
        if re.fullmatch(r"[+-]?[0-9]+", text):
            value = int(text)
        elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", text):
            value = int(re.split(r"[.,]", text, maxsplit=1)[0])
        else:
            return None
    if not isinstance(value, int) or abs(value) > 10**15:
        return None
    return value


def _safe_int_or_none(value: object) -> int | None:
    return _safe_id_or_none(value)


def _is_open_checkout(value: object) -> bool:
    """checkout_at đời cũ 'false'/0/rỗng/vô hình là chưa check-out:
    so `IS NULL`/truthy nguyên văn thì lượt đang trong phòng thành đã
    ra, quét mặt mở lượt mới trừ buổi lần hai."""
    return not _soft_deleted(value)


def _checkin_accepted(row: dict) -> bool:
    return _variant_key(row.get("result")) == "accepted"


def _member_checkin_rows(
        conn: sqlite3.Connection, member_id: int) -> list[dict]:
    """Lượt của một hội viên kể cả member_id BLOB/toàn giác chèn lúc
    app đang chạy: lọc trước dòng đúng mã + dòng mã biến thể, xét
    giá trị thật ở Python thay vì JOIN/so nguyên văn trong SQL."""
    return [
        item for item in rows_to_dicts(conn.execute(
            "SELECT * FROM checkins WHERE member_id = ?"
            " OR typeof(member_id) <> 'integer'", (member_id,)).fetchall())
        if _safe_id_or_none(item.get("member_id")) == member_id
    ]


def _open_checkin_rows(
        conn: sqlite3.Connection,
        member_id: int | None = None) -> list[dict]:
    rows = (
        _member_checkin_rows(conn, member_id) if member_id is not None
        else rows_to_dicts(conn.execute(
            "SELECT * FROM checkins").fetchall()))
    return [
        item for item in rows
        if _checkin_accepted(item) and _is_open_checkout(
            item.get("checkout_at"))
    ]


def _latest_open_checkin(
        conn: sqlite3.Connection, member_id: int,
        cutoff: datetime | None) -> dict | None:
    candidates = [
        item for item in _open_checkin_rows(conn, member_id)
        if (moment := _stored_moment(item.get("checkin_at"))) is not None
        and (cutoff is None or moment <= cutoff)
    ]
    if not candidates:
        return None
    return max(
        candidates, key=lambda item: _safe_id_or_none(item.get("id")) or 0)


def _due_open_checkins(
        conn: sqlite3.Connection, member_id: int,
        subscription_id: int | None = None) -> list[dict]:
    """Lượt đang trong phòng xét theo giá trị thật: query nguyên văn
    checkout_at IS NULL/result='accepted'/mã nguyên văn trượt lượt
    BLOB/toàn giác/checkout_at='false' chèn lúc app đang chạy, nên
    bảo lưu/chuyển nhượng được khi đang trong phòng và hủy gói không
    check-out lượt thuộc gói."""
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    return [
        item for item in _open_checkin_rows(conn, member_id)
        if (subscription_id is None
            or _safe_id_or_none(item.get("subscription_id"))
            == subscription_id)
        and (moment := _stored_moment(item.get("checkin_at"))) is not None
        and (cutoff is None or moment <= cutoff)
    ]


def _member_lookup_for_ids(
        conn: sqlite3.Connection, member_ids: set[int]) -> dict[int, dict]:
    ids = sorted({mid for mid in member_ids if mid})
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    return {
        int(row["id"]): dict(row)
        for row in conn.execute(
            "SELECT id, full_name, code, avatar_path, deleted_at,"
            f" is_locked FROM members WHERE id IN ({placeholders})",
            tuple(ids)).fetchall()
    }


def _all_member_ids(conn: sqlite3.Connection) -> set[int]:
    return {
        int(row[0]) for row in conn.execute(
            "SELECT id FROM members").fetchall()
    }


def _clean_avatar_value(value: object) -> str:
    text = _variant_text(value)
    if re.fullmatch(r"/faces/[^\s/\\\"'<>`][^\s/\\\"'<>`]*", text) \
            and ".." not in text:
        return text
    if re.fullmatch(r"https?://[^\s\"'<>\\`]+", text):
        return text
    if re.fullmatch(
            r"data:image/(?:png|jpe?g|webp|gif);base64,[A-Za-z0-9+/=]+",
            text):
        return text
    return ""


def _enrich_checkin_items(
        conn: sqlite3.Connection, items: list[dict]) -> list[dict]:
    """Gắn tên/mã/ảnh/gói theo mã đã chuẩn hóa: JOIN nguyên văn mất
    hội viên khi member_id/subscription_id dạng BLOB/toàn giác."""
    members = _member_lookup_for_ids(conn, {
        _safe_id_or_none(item.get("member_id")) or 0 for item in items})
    sub_ids = {
        _safe_id_or_none(item.get("subscription_id")) or 0
        for item in items}
    subscriptions: dict[int, dict] = {}
    if any(sub_ids):
        for row in conn.execute(
                "SELECT id, plan_id, plan_name_snapshot"
                " FROM subscriptions").fetchall():
            sid = _safe_id_or_none(row["id"])
            if sid in sub_ids:
                subscriptions[sid] = dict(row)
    plan_ids = {
        _safe_id_or_none(sub.get("plan_id")) or 0
        for sub in subscriptions.values()}
    plans: dict[int, str] = {}
    if any(plan_ids):
        for row in conn.execute(
                "SELECT id, name FROM plans").fetchall():
            pid = _safe_id_or_none(row["id"])
            if pid in plan_ids:
                plans[pid] = _clean_visible_text(row["name"])
    for item in items:
        member = members.get(
            _safe_id_or_none(item.get("member_id")) or 0) or {}
        item["member_name"] = _clean_visible_text(member.get("full_name"))
        item["member_code"] = _clean_visible_text(member.get("code"))
        item["member_avatar"] = _clean_avatar_value(
            member.get("avatar_path")) or None
        item["_member_deleted"] = _soft_deleted(member.get("deleted_at"))
        item["_member_exists"] = bool(member)
        sub = subscriptions.get(
            _safe_id_or_none(item.get("subscription_id")) or 0) or {}
        item["plan_name"] = (
            _clean_visible_text(sub.get("plan_name_snapshot"))
            or plans.get(_safe_id_or_none(sub.get("plan_id")) or 0, ""))
    return items


def _normalized_checkin_items(
        conn: sqlite3.Connection, items: list[dict]) -> list[dict]:
    _enrich_checkin_items(conn, items)
    for item in items:
        item["_in_moment"] = _stored_moment(item.get("checkin_at"))
        item["_out_moment"] = (
            None if _is_open_checkout(item.get("checkout_at"))
            else _stored_moment(item.get("checkout_at")))
        _normalize_checkin_row(item)
        _localize_times(item)
    return items


def _strip_checkin_hidden(item: dict) -> dict:
    for key in ("_in_moment", "_out_moment", "_member_deleted",
                "_member_exists", "_checkout_future"):
        item.pop(key, None)
    return item


def _safe_version(value: object) -> int:
    # Version/session_version rác dạng chữ, số lẻ, Infinity hoặc khổng
    # lồ không được vỡ int() thành 500; -1 là dấu hiệu phiên/dữ liệu
    # không tin được, nơi sửa tài khoản sẽ ghi lại số nguyên an toàn.
    # BLOB/toàn giác (b'2'/'２') là version thật đời cũ: đọc về 0 làm
    # token cũ version 0 sống lại sau khi đã đổi mật khẩu/hạ quyền.
    # Nhóm nghìn '1.000'/'1.000.000' giao diện legacyNumber đọc
    # 1000/1000000: server đọc 1/0 thì form sửa lệch version và khóa
    # lạc quan reset. Thập phân toàn 0 '1000.00' vẫn là 1000.
    if isinstance(value, bool) or value is None:
        return -1
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, float):
        if not value.is_integer() or abs(value) > 10**15:
            return -1
        value = int(value)
    if isinstance(value, str):
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", value)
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
            return -1
    if not isinstance(value, int) or not 0 <= value <= 10**15:
        # Âm cũng là rác không tin được: đọc về 0 làm token version 0
        # đã bị đá vì đổi mật khẩu sống lại (vòng 117).
        return -1
    return value


def _member_next_version(conn: sqlite3.Connection, member_id: int) -> int:
    """Version kế tiếp của hội viên theo giá trị thật: SQL
    version = version + 1 ép version toàn giác '３' thành 0 rồi +1,
    khóa lạc quan reset về 1 và form cũ expected_version=1 ghi đè
    được hồ sơ vừa sửa."""
    row = conn.execute(
        "SELECT version FROM members WHERE id = ?", (member_id,)).fetchone()
    raw_version = row["version"] if row else None
    if _safe_version(raw_version) < 0:
        # Version âm/rác ghi lại 1 thì form cũ expected_version=1 lọt
        # khóa lạc quan như sản phẩm vòng 129/tài khoản vòng 132.
        return (1 << 40) + secrets.randbits(40)
    return _safe_version(raw_version) + 1


def _canonical_utc_text(value: object) -> str:
    """Mốc lưu UTC biến thể (dd-mm-yyyy/toàn giác/epoch/BLOB) về chuỗi
    UTC canonical; ngày thuần về nửa đêm, rác thật giữ dạng nhìn thấy."""
    moment = _stored_moment(value)
    if moment is not None:
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    day = _safe_parse_date(value)
    if day is not None:
        return day.isoformat() + " 00:00:00"
    return _variant_text(value)


def _canonical_schedule_text(value: object) -> str:
    """Giờ lịch địa phương biến thể về canonical để so sánh/sắp xếp;
    rác thật giữ dạng nhìn thấy thay vì vỡ danh sách."""
    try:
        return _schedule_text(value, "Thời gian lịch")
    except GymError:
        # Lịch đời cũ chỉ có ngày thuần là nửa đêm địa phương như
        # chuẩn hóa khi mở DB, không giữ nguyên văn làm so sánh
        # lịch sắp tới/đã qua lệch.
        day = _safe_parse_date(value)
        if day is not None:
            return day.isoformat() + " 00:00:00"
        return _variant_text(value)


def _legacy_active_value(value: object) -> int:
    """is_active đời cũ ngoài 0/1: 'false' truthy nên gói/khuyến mại đã
    tắt vẫn bán/tự áp dụng, 2 làm form sửa vỡ _bool_value."""
    if value is None:
        return 1
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value >= 1 else 0
    text = _variant_key(value)
    if text in {"1", "true", "yes", "on"}:
        return 1
    # is_active lưu dạng chữ '2'/'２' là cùng giá trị với số 2 (đang
    # bán như giao diện legacyBool): chỉ nhận '1' là gói đang bán
    # thành ngưng bán oan, form sửa tick lại lưu là đổi trạng thái.
    if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", text):
        return 1 if float(text) >= 1 else 0
    return 0


def _safe_nonnegative_int(value: object) -> int:
    try:
        return max(_parse_int(value), 0)
    except GymError:
        return 0


def _legacy_stored_int(value: object) -> int:
    """Số nguyên đời cũ đã lưu dạng BLOB/toàn giác/nhóm nghìn (bảng
    TEXT affinity nhập từ bảng tính): _parse_int chặt của đường nhập
    mới từ chối nên giá/tồn/số tiền hiện 0 dù migration mở DB giữ
    đúng giá trị. Chỉ dùng cho dữ liệu đã lưu, không cho payload mới."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            return 0
        number = int(value)
    elif isinstance(value, str):
        # Số tiền từ bảng tính: zero-width/khoảng trắng trong lòng số
        # ('300\u200b000', '300 000') và thập phân toàn 0
        # ('100000.00', '100.000,00') vẫn là số nguyên thật; số lẻ
        # thật ('100000.50') vẫn về 0 như trước.
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
            and not ch.isspace())
        if re.fullmatch(r"[+-]?[0-9]+", text):
            number = int(text)
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            number = int(re.sub(r"[.,]", "", text))
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            number = int(re.sub(r"[.,]", "", text.rsplit(
                "." if text.rfind(".") > text.rfind(",") else ",",
                1)[0]))
        elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", text):
            number = int(re.split(r"[.,]", text, maxsplit=1)[0])
        else:
            return 0
    else:
        return 0
    return number if 0 <= number <= 10**15 else 0


def _canonical_method(value: object) -> str:
    """Phương thức tiền biến thể hoa/toàn giác/zero-width và nhãn
    tiếng Việt/ngân hàng về dạng chuẩn cash/transfer; lạ giữ nguyên
    văn đã cắt khoảng trắng, không tự đoán."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    cleaned = "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
    ).strip().lower()
    # Bỏ dấu tiếng Việt + dấu phân cách: 'Tiền mặt', 'chuyển khoản',
    # 'bank-transfer', 'VietQR' là cùng hai phương thức, giữ nguyên
    # văn thì báo cáo tách dòng và thu tiền bị từ chối oan.
    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", cleaned)
        if unicodedata.category(ch) != "Mn").replace("đ", "d")
    key = re.sub(r"[^a-z0-9]", "", folded)
    if key in {"cash", "tienmat", "cashpayment", "cod"}:
        return "cash"
    if key in {"transfer", "chuyenkhoan", "banktransfer",
               "vietqr", "qr", "qrcode", "sepay"}:
        return "transfer"
    return _clean_visible_text(value)


def _invoice_status(value: object) -> str:
    """Status hóa đơn biến thể hoa/toàn giác/vô hình/BLOB chèn lúc app
    đang chạy vẫn là status thật; so nguyên văn thì hóa đơn đã hủy
    vẫn thu tiền/xóa phiếu/sinh QR được."""
    return _variant_key(value)


def _invoice_cancelled(status: object) -> bool:
    return _invoice_status(status) == "cancelled"


def _canonical_invoice_code(value: object, invoice_id: object = 0) -> str:
    """Mã hóa đơn biến thể hoa thường/toàn giác/gạch nhóm/BLOB chèn lúc
    app đang chạy vẫn là mã HD chuẩn: giữ nguyên văn thì QR ghi nội
    dung chữ thường, poll so mã hoa không khớp và webhook tra mã chuẩn
    không tìm thấy hóa đơn, tiền về mà không ghi được."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    match = re.search(
        r"HD[\s\-._/:]*((?:[0-9][\s\-._/:]*){5}[0-9])(?![0-9])",
        text.upper())
    if match:
        return "HD" + re.sub(r"[^0-9]", "", match.group(1))
    safe_id = _safe_id_or_none(invoice_id) or 0
    return f"HD{safe_id:06d}" if safe_id else _clean_visible_text(value)


def _safe_sessions(subscription: dict) -> tuple[int | None, int]:
    """(tổng buổi, đã dùng) an toàn với dữ liệu đời cũ: tổng rác coi
    không giới hạn như hồ sơ vòng 80, đã dùng rác/âm về 0 (âm từng cho
    thêm buổi), đã dùng vượt tổng kẹp về tổng."""
    raw_total = subscription.get("sessions_total")
    if raw_total in (None, ""):
        total = None
    else:
        # BLOB/toàn giác/nhóm nghìn chèn lúc app đang chạy vẫn là số
        # buổi thật như migration mở DB, không thành không giới hạn.
        parsed = _legacy_stored_int(raw_total)
        total = parsed if parsed > 0 else None
    used = _legacy_stored_int(subscription.get("sessions_used"))
    if total is not None:
        used = min(used, total)
    return total, used


def _safe_queue_shift(value: object) -> int:
    return min(_legacy_stored_int(value), 36600)


def _subscription_status(value: object) -> str:
    """Status gói biến thể hoa/toàn giác/vô hình chèn lúc app đang
    chạy vẫn là status thật; so nguyên văn thì gói đã hủy gia hạn
    tiếp được còn gói active không bảo lưu/chuyển được."""
    status = _variant_key(value)
    return status if status in {
        "active", "expired", "changed", "cancelled"} else status


def _stored_date_text(value: object) -> str | None:
    parsed = _safe_parse_date(value)
    if parsed is not None:
        return parsed.isoformat()
    return _variant_text(value) or None


def _clean_multiline_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if unicodedata.category(ch) not in {"Cf", "Cs", "Zl", "Zp"}
        and (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127
    ).strip()
    return text if any(ch.isalnum() for ch in text) else ""


def _normalize_expense_data(data: dict) -> dict:
    """Chi phí biến thể chèn lúc app đang chạy về giá trị thật như
    migration mở DB: ngày dd-mm-yyyy/toàn giác/BLOB không mất khỏi
    lọc kỳ/báo cáo, số tiền nhóm nghìn/toàn giác/âm không tính sai
    lợi nhuận, danh mục/ghi chú vô hình/bidi không hiện dòng trống."""
    data["id"] = _safe_id_or_none(data.get("id")) or 0
    data["spent_on"] = _stored_date_text(data.get("spent_on"))
    data["category"] = _visible_label_or(
        data.get("category"), "Chi phí không tên")
    data["amount_vnd"] = _legacy_stored_int(data.get("amount_vnd"))
    data["note"] = _clean_multiline_text(data.get("note"))
    if "created_at" in data:
        moment = _stored_moment(data.get("created_at"))
        data["created_at"] = (
            moment.strftime("%Y-%m-%d %H:%M:%S") if moment is not None
            else _variant_text(data.get("created_at")) or None)
    return data


def _pos_revenue_vnd(
    conn: sqlite3.Connection, start: date, end: date, cutoff: str
) -> int:
    """Doanh thu POS trong kỳ tính trong Python: thành tiền/giờ bán
    đời cũ BLOB/toàn giác/nhóm nghìn/epoch/dd-mm-yyyy chèn lúc app
    đang chạy bị SUM/date() SQL nguyên văn tính 0/cắt cụt/mất hẳn,
    số âm còn trừ doanh thu oan."""
    cutoff_moment = _stored_moment(cutoff)
    total = 0
    for row in conn.execute("SELECT total_vnd, created_at FROM sales"):
        moment = _stored_moment_or_date(row["created_at"])
        if moment is None:
            continue
        if cutoff_moment is not None and moment > cutoff_moment:
            continue
        local_day = moment.astimezone().date()
        if start <= local_day <= end:
            total += _legacy_stored_int(row["total_vnd"])
    return total


def _money_events(
        conn: sqlite3.Connection, table: str, time_column: str
) -> list[dict]:
    """Phiếu thu/hoàn tiền xét theo giá trị thật một lần quét:
    số tiền nhóm nghìn/toàn giác/BLOB/âm, mã hóa đơn BLOB/toàn giác
    và giờ dd-mm-yyyy/epoch/ngày thuần chèn lúc app đang chạy bị
    SUM/date()/JOIN SQL nguyên văn tính 0/mất khỏi doanh thu."""
    events = []
    for row in conn.execute(
            f"SELECT * FROM {table}").fetchall():
        item = dict(row)
        moment = _stored_moment_or_date(item.get(time_column))
        events.append({
            "invoice_id": _safe_id_or_none(item.get("invoice_id")),
            "amount_vnd": _legacy_stored_int(item.get("amount_vnd")),
            "method": item.get("method"),
            "moment": moment,
            "local_day": (
                moment.astimezone().date() if moment is not None else None),
        })
    return events


def _event_in_period(
        event: dict, start: date, end: date,
        cutoff_moment: datetime | None) -> bool:
    moment = event.get("moment")
    local_day = event.get("local_day")
    return (
        moment is not None and local_day is not None
        and start <= local_day <= end
        and (cutoff_moment is None or moment <= cutoff_moment))


def _normalize_plan_data(data: dict) -> dict:
    """Gói đời cũ raw qua API/đăng ký: deleted_at 'false'/vô hình
    không phải đã xóa, tên vô hình/toàn giác và số BLOB không hiện
    dòng trống/vỡ JSON hay tạo trùng được."""
    months = _legacy_stored_int(data.get("duration_months")) or 1
    data["id"] = _safe_id_or_none(data.get("id")) or 0
    data["duration_months"] = months
    data["name"] = _clean_visible_text(data.get("name")) or f"{months} tháng"
    data["description"] = _clean_multiline_text(data.get("description"))
    data["price_vnd"] = _legacy_stored_int(data.get("price_vnd"))
    sessions = _legacy_stored_int(data.get("session_limit"))
    data["session_limit"] = sessions if sessions > 0 else None
    data["is_active"] = _legacy_active_value(data.get("is_active"))
    data["deleted_at"] = (
        _canonical_utc_text(data.get("deleted_at"))
        if _soft_deleted(data.get("deleted_at")) else None)
    data["version"] = max(_safe_version(data.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in data:
            # Giờ biến thể dd-mm-yyyy/toàn giác nguyên văn qua API lệch
            # chuẩn UTC như hội viên vòng 125.
            data[key] = _canonical_utc_text(data.get(key)) or None
    return data


def _invoice_ledger(
        conn: sqlite3.Connection) -> dict[int, tuple[int, str | None]]:
    """Sổ đã thu thật theo hóa đơn: phiếu thu trừ hoàn tiền, cắt
    khoản tương lai xa ở hiện tại + ân hạn 10 phút như migration.

    Cột invoices.paid_vnd chèn/sửa lúc app đang chạy có thể lệch sổ
    (thổi phồng thành trả đủ, thu nhỏ thành chưa trả, phiếu thu chèn
    tay chưa cập nhật cột): tin cột thì công nợ một nơi, doanh thu
    một nẻo, thu trùng/chặn thu oan và hủy gói hoàn tiền chưa thu.
    """
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    paid: dict[int, int] = {}
    last_paid: dict[int, datetime] = {}
    tables = {
        row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table, time_col, sign in (
            ("payments", "paid_at", 1), ("refunds", "created_at", -1)):
        if table not in tables:
            continue
        for row in conn.execute(
                f"SELECT invoice_id, amount_vnd, {time_col} FROM {table}"
        ).fetchall():
            invoice_id = _safe_id_or_none(row["invoice_id"])
            if not invoice_id or invoice_id <= 0:
                continue
            moment = _stored_moment(row[time_col])
            if moment is not None and cutoff is not None and moment > cutoff:
                continue
            paid[invoice_id] = paid.get(invoice_id, 0) + sign * (
                _legacy_stored_int(row["amount_vnd"]))
            if sign > 0 and moment is not None and (
                    invoice_id not in last_paid
                    or moment > last_paid[invoice_id]):
                last_paid[invoice_id] = moment
    return {
        invoice_id: (
            max(amount, 0),
            last_paid[invoice_id].strftime("%Y-%m-%d %H:%M:%S")
            if invoice_id in last_paid else None)
        for invoice_id, amount in paid.items()}


def _normalize_invoice_data(
        data: dict,
        ledger: dict[int, tuple[int, str | None]] | None = None) -> dict:
    """Hóa đơn biến thể chèn lúc app đang chạy về giá trị thật như
    migration mở DB: mã liên kết/số tiền BLOB/toàn giác/nhóm nghìn
    không thành 0/mất hội viên, status hủy biến thể không thu tiếp
    được, giảm/credit/giảm nợ kẹp theo tổng để biên nhận không cộng
    thừa, status rác suy lại theo số tiền."""
    data["id"] = _safe_id_or_none(data.get("id")) or 0
    for key in ("member_id", "subscription_id", "promotion_id"):
        value = _safe_id_or_none(data.get(key))
        data[key] = value if value and value > 0 else None
    total = _legacy_stored_int(data.get("total_vnd"))
    discount = min(_legacy_stored_int(data.get("discount_vnd")), total)
    credit = min(_legacy_stored_int(data.get("credit_vnd")), discount)
    cancel_wipe = min(
        _legacy_stored_int(data.get("cancel_wipe_vnd")), discount - credit)
    paid = _legacy_stored_int(data.get("paid_vnd"))
    if ledger is not None:
        # Sổ phiếu thu/hoàn là nguồn thật; cột paid_vnd lệch sổ chèn
        # lúc app đang chạy không quyết công nợ/status nữa.
        paid, last_paid_at = ledger.get(data["id"], (0, None))
        data["last_paid_at"] = last_paid_at
    data["total_vnd"] = total
    data["discount_vnd"] = discount
    data["credit_vnd"] = credit
    data["cancel_wipe_vnd"] = cancel_wipe
    data["paid_vnd"] = paid
    status = _invoice_status(data.get("status"))
    if status != "cancelled":
        status = (
            "paid" if paid >= total - discount
            else "partial" if paid > 0
            else "unpaid")
    data["status"] = status
    data["code"] = _canonical_invoice_code(data.get("code"), data["id"])
    if "due_date" in data:
        data["due_date"] = _stored_date_text(data.get("due_date"))
    if "issued_at" in data:
        moment = _stored_moment(data.get("issued_at"))
        data["issued_at"] = (
            moment.strftime("%Y-%m-%d %H:%M:%S") if moment is not None
            else _variant_text(data.get("issued_at")) or None)
    if "note" in data:
        data["note"] = _clean_multiline_text(data.get("note"))
    if "promotion_name_snapshot" in data:
        data["promotion_name_snapshot"] = _clean_visible_text(
            data.get("promotion_name_snapshot"))
    return data


def _normalize_payment_data(data: dict) -> dict:
    """Phiếu thu biến thể chèn lúc app đang chạy: mã/số tiền/phương
    thức/giờ BLOB/toàn giác/nhóm nghìn về giá trị thật, không mất
    hội viên hay hiện 0đ/vỡ JSON."""
    data["id"] = _safe_id_or_none(data.get("id")) or 0
    for key in ("invoice_id", "received_by"):
        value = _safe_id_or_none(data.get(key))
        data[key] = value if value and value > 0 else None
    data["amount_vnd"] = _legacy_stored_int(data.get("amount_vnd"))
    if "method" in data:
        data["method"] = _canonical_method(data.get("method"))
    if "note" in data:
        data["note"] = _clean_multiline_text(data.get("note"))
    if "paid_at" in data:
        moment = _stored_moment(data.get("paid_at"))
        data["paid_at"] = (
            moment.strftime("%Y-%m-%d %H:%M:%S") if moment is not None
            else _variant_text(data.get("paid_at")) or None)
    return data


def _token_equals(provided: object, stored: object) -> bool:
    """So token theo bytes: compare_digest với str non-ASCII vỡ TypeError
    (header HTTP đọc dạng latin-1, mã lưu cũ có thể chứa ký tự có dấu)."""
    if not isinstance(provided, str) or not isinstance(stored, str):
        return False
    return bool(stored) and secrets.compare_digest(
        provided.encode("utf-8", "surrogatepass"),
        stored.encode("utf-8", "surrogatepass"),
    )


def _audit_login_failure(
        conn: sqlite3.Connection, action: str, detail: str,
        *, commit: bool = True) -> None:
    """Đăng nhập sai xoay tên bịa không được ghi nhật ký vô hạn làm phình
    DB: khóa tạm theo tên vẫn đếm đủ, nhưng dòng audit thất bại/khóa
    trong 5 phút gần nhất bị chặn trần để còn chỗ cho nhật ký thật."""
    try:
        recent = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action IN "
            "('login_failed', 'login_locked') "
            "AND created_at >= datetime('now', '-5 minutes')"
        ).fetchone()[0]
    except sqlite3.Error:
        recent = 0
    if int(recent or 0) < 20:
        audit(conn, None, action, detail)
    if commit:
        conn.commit()


def _login_failure_db_key(key: str) -> str:
    # Khóa tạm phải dùng chung hai bản app cùng DB: đếm chỉ trong bộ nhớ
    # thì mỗi bản cho thêm 5 lần sai. Hash tên để app_settings không lộ
    # danh sách tên đã thử đăng nhập.
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return f"login_failures:{digest}"


def _login_failure_stamps(stamps: object, now: float) -> list[float]:
    """Chỉ mốc sai thật trong 5 phút gần nhất mới khóa đăng nhập.

    Mốc Infinity/tương lai xa trong DB hoặc bộ nhớ từng làm
    ``now - stamp < 300`` đúng mãi, khóa tài khoản vĩnh viễn. Cho phép
    lệch đồng hồ tối đa 60 giây như token phiên.
    """
    if not isinstance(stamps, list):
        return []
    clean: list[float] = []
    for stamp in stamps:
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
            continue
        value = float(stamp)
        if math.isfinite(value) and -60 <= now - value < 300:
            clean.append(value)
    return clean


def _db_login_failure_state(
        conn: sqlite3.Connection, key: str, now: float) -> tuple[list[float], bool]:
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (_login_failure_db_key(key),)).fetchone()
    except sqlite3.Error:
        return [], False
    if row is None:
        return [], False
    try:
        parsed = json.loads(str(row[0] or "[]"))
    except (TypeError, ValueError):
        return [], False
    reported = False
    stamps = parsed
    if isinstance(parsed, dict):
        stamps = parsed.get("stamps")
        reported = parsed.get("reported") is True
    return _login_failure_stamps(stamps, now), reported


def _store_db_login_failures(
        conn: sqlite3.Connection, key: str, stamps: list[float],
        reported: bool) -> None:
    db_key = _login_failure_db_key(key)
    if not stamps and not reported:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (db_key,))
        return
    set_setting(conn, db_key, json.dumps(
        {"stamps": stamps, "reported": reported}))


def _prune_db_login_failures(
        conn: sqlite3.Connection, now: float, keep_key: str) -> None:
    """Xoay tên bịa không làm app_settings phình vô hạn: xóa mục hết hạn,
    quá 5000 mục thì đẩy mục cũ nhất ra như bảng đếm trong bộ nhớ."""
    try:
        rows = conn.execute(
            "SELECT key, value FROM app_settings"
            " WHERE key LIKE 'login_failures:%'").fetchall()
    except sqlite3.Error:
        return
    keep_db_key = _login_failure_db_key(keep_key)
    live: list[tuple[float, str]] = []
    for row in rows:
        db_key = str(row[0])
        if db_key == keep_db_key:
            continue
        try:
            parsed = json.loads(str(row[1] or "[]"))
        except (TypeError, ValueError):
            parsed = []
        stamps = parsed.get("stamps") if isinstance(parsed, dict) else parsed
        clean = _login_failure_stamps(stamps, now)
        if not clean:
            conn.execute(
                "DELETE FROM app_settings WHERE key = ?", (db_key,))
        else:
            live.append((max(clean), db_key))
    live.sort()
    for _stamp, db_key in live[:max(len(live) - 4999, 0)]:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (db_key,))


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> dict:
    import time as _time

    # Tên đăng nhập không phân biệt hoa thường: "Admin" vào được tài khoản
    # "admin". Trước đây tra cứu phân biệt hoa thường nhưng khóa đăng nhập
    # lại tính theo tên viết thường nên 5 lần sai với "ADMIN" khóa luôn
    # "admin" — hai chỗ không nhất quán.
    # Tên/mật khẩu khổng lồ (payload tới 5MB) không được ghi nguyên văn
    # vào nhật ký hay bảng đếm lần sai: trả lỗi chung như sai mật khẩu.
    if not isinstance(username, str) or not isinstance(password, str):
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    if len(username) > 128 or len(password) > 1024:
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    if _shop_closed(conn):
        raise GymError("Đang đóng cửa, không nhận thao tác mới")
    # Tên gõ sai ghi vào nhật ký: bỏ ký tự điều khiển/xuống dòng để không
    # chèn được dòng nhật ký giả.
    audit_name = _variant_text(username)[:64]
    # Đếm lần sai theo khóa biến thể: luân phiên gõ admin/ａｄｍｉｎ/
    # admin+zero-width không lách được khóa tạm 5 lần sai.
    key = _variant_key(username)
    exact_key = unicodedata.normalize("NFC", username.strip()).casefold()
    now = _time.time()
    db_failures, db_reported = _db_login_failure_state(conn, key, now)
    with _LOGIN_LOCK:
        if len(_login_failures) > 5000:
            # Tên bịa xoay vòng làm bảng phình vô hạn: dọn mục đã hết hạn.
            for stale in [k for k, stamps in _login_failures.items()
                          if not _login_failure_stamps(stamps, now)]:
                _login_failures.pop(stale, None)
                _login_lockout_reported.discard(stale)
        memory_failures = _login_failure_stamps(
            _login_failures.get(key, []), now)
        # Cùng một lần sai được ghi cả bộ nhớ lẫn DB (hai bản sao của
        # cùng một sổ): lấy bản dài hơn, không hợp nhất theo mốc thời
        # gian vì nhiều lần sai trong cùng một giây là nhiều lần thật.
        failures = (
            memory_failures if len(memory_failures) >= len(db_failures)
            else db_failures)
        was_locked = key in _login_lockout_reported or db_reported
        locked = len(failures) >= 5
        report_lock = locked and not was_locked
        if report_lock:
            _login_lockout_reported.add(key)
    if locked:
        if report_lock:
            with _write_txn(conn, allow_closing=True):
                current, _reported = _db_login_failure_state(conn, key, now)
                _store_db_login_failures(
                    conn, key,
                    current if len(current) >= len(failures) else failures,
                    True)
                _audit_login_failure(
                    conn, "login_locked",
                    f"Tài khoản {audit_name} bị khóa tạm 5 phút do đăng nhập sai nhiều lần",
                    commit=False)
        raise GymError("Đăng nhập sai quá nhiều lần, thử lại sau 5 phút")
    # SQLite LOWER chỉ hạ chữ ASCII: "ÄBC"/"äbc" từng thành 2 tài khoản
    # mà đăng nhập chỉ nhận một. So NFC + casefold phía Python; is_active
    # cũ dạng 2/'yes' cũng là đang dùng như migration đã chuẩn hóa.
    active_users = [
        row for row in conn.execute("SELECT * FROM users").fetchall()
        if _user_is_active(row["is_active"])
    ]
    # Khớp đúng dạng gõ trước: DB cũ có cả 'admin' lẫn 'ａｄｍｉｎ' là
    # hai tài khoản khác nhau, gõ dạng nào vào đúng dạng đó. Không có
    # dạng đúng mới khớp biến thể toàn giác/vô hình duy nhất.
    users = [
        row for row in active_users
        if unicodedata.normalize(
            "NFC",
            (bytes(row["username"]).decode("utf-8", errors="ignore")
             if isinstance(row["username"], (bytes, bytearray))
             else str(row["username"] or "")).strip()).casefold()
        == exact_key
    ] or [
        row for row in active_users
        if _variant_key(row["username"]) == key
    ]
    if len(users) > 1:
        raise GymError("Tên đăng nhập trùng lặp, liên hệ quản trị viên")
    user = users[0] if users else None
    # Tài khoản không tồn tại cũng chạy PBKDF2 với hash giả: thời gian trả
    # lời không lộ tên đăng nhập nào có thật.
    stored_hash = user["password_hash"] if user is not None else (
        "pbkdf2_sha256$" + "0" * 32 + "$" + "0" * 64
    )
    password_ok = verify_password(password, stored_hash)
    # Role lạ (DB bị sửa ngoài app sau migration) không fail-open kiểu
    # nhân viên: coi như đăng nhập sai, không cấp phiên.
    if user is not None and not _canonical_role(user["role"]):
        password_ok = False
    if user is None or not password_ok:
        # Ghi lần sai dưới khóa ghi xuyên tiến trình: hai bản app cùng
        # đếm một sổ trong DB, không mỗi bản một khóa tạm riêng.
        with _write_txn(conn, allow_closing=True):
            db_current, db_reported_now = _db_login_failure_state(
                conn, key, now)
            with _LOGIN_LOCK:
                # Đọc lại danh sách hiện tại rồi cộng thêm: các lượt sai
                # song song đã ghi trong lúc kiểm tra mật khẩu không bị
                # ghi đè mất. Bảng đếm có trần: xoay hàng vạn tên bịa
                # trong 5 phút không làm phình bộ nhớ, mục cũ nhất bị
                # đẩy ra trước.
                if key not in _login_failures:
                    while len(_login_failures) >= 5000:
                        oldest = min(
                            _login_failures,
                            key=lambda name: max(_login_failures[name] or [0]))
                        _login_failures.pop(oldest, None)
                        _login_lockout_reported.discard(oldest)
                memory_current = _login_failure_stamps(
                    _login_failures.get(key, []), now)
                current = list(
                    memory_current
                    if len(memory_current) >= len(db_current)
                    else db_current)
                # Đợt khóa trước đã hết hạn: cờ đã-báo-khóa phải tắt để
                # lần khóa sau vẫn ghi nhật ký.
                reported = (
                    key in _login_lockout_reported or db_reported_now
                ) if current else False
                if not current:
                    _login_lockout_reported.discard(key)
                current.append(now)
                _login_failures[key] = current
            _prune_db_login_failures(conn, now, key)
            _store_db_login_failures(conn, key, current, reported)
            _audit_login_failure(
                conn, "login_failed", f"Đăng nhập sai: {audit_name}",
                commit=False)
        raise GymError("Sai tên đăng nhập hoặc mật khẩu")
    # Kiểm tra mật khẩu (PBKDF2) chạy ngoài khóa nên admin có thể đổi mật
    # khẩu/khóa/hạ quyền, hoặc bản app kia đóng cửa, ngay trong lúc đó:
    # chốt đăng nhập dưới khóa ghi xuyên tiến trình và đọc lại tài khoản
    # + cờ đóng cửa ngay tại điểm cấp phiên.
    with _write_txn(conn):
        fresh = conn.execute(
            "SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        if (
            fresh is None
            or not _user_is_active(fresh["is_active"])
            or not _canonical_role(fresh["role"])
            or fresh["password_hash"] != user["password_hash"]
            or _safe_version(fresh["session_version"]) != _safe_version(
                user["session_version"] if "session_version" in user.keys() else 0)
            or _safe_version(fresh["session_version"]) < 0
        ):
            raise GymError("Sai tên đăng nhập hoặc mật khẩu")
        with _LOGIN_LOCK:
            _login_failures.pop(key, None)
            _login_lockout_reported.discard(key)
        _store_db_login_failures(conn, key, [], False)
        if was_locked:
            audit(conn, None, "login_unlocked",
                  f"Tài khoản {audit_name} mở khóa sau khi bị khóa tạm")
        raw = dict(fresh)
        raw.pop("password_hash", None)
        session_version = raw.pop("session_version", 0)
        data = _public_user(raw)
        data["is_active"] = 1
        # Server cấp token theo đúng version tại thời điểm xác thực
        # (không đọc lại sau): đổi mật khẩu sau đó thì token này chết
        # như phiên cũ.
        data["_session_version"] = _safe_version(session_version)
        audit(conn, int(fresh["id"]), "login_success",
              f"Đăng nhập thành công: {audit_name}")
    return data


def next_member_code(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM members").fetchone()
    number = int(row["max_id"]) + 1
    # Mã tay/mã mặt có thể giữ sẵn mã tương lai (HV0003 khi mới có 2 hội
    # viên): sinh đúng mã đó thì thêm hội viên bị chặn vĩnh viễn vì mã kế
    # tiếp không bao giờ đổi. Nhảy qua mọi mã đã có người giữ.
    while True:
        code = f"HV{number:04d}"
        taken = _face_external_in_use(conn, code, -1)
        if not taken:
            return code
        number += 1


def _member_started_package(
        conn: sqlite3.Connection, member_id: int, day_text: str) -> bool:
    """Đã từng bắt đầu gói tính tới day_text, gồm gói đã chuyển nhượng
    đi (dòng subscriptions sang tên người nhận, chỉ còn nhật ký):
    không xét nhật ký thì người bán chuyển gói đã bắt đầu đi xong tập
    thử cũ hồi sinh, vào tập miễn phí dù gói đã thuộc người mua."""
    day = _safe_parse_date(day_text)
    if day is not None and any(
            (_safe_parse_date(item.get("start_date")) or date.max) <= day
            for item in _subscription_rows(conn, {member_id})):
        return True
    for sub_id in _transferred_away_ids(conn, member_id):
        row = conn.execute(
            "SELECT start_date FROM subscriptions WHERE id = ?",
            (sub_id,)).fetchone()
        start = _safe_parse_date(row["start_date"]) if row else None
        if row is None or (start is not None
                           and start.isoformat() <= day_text):
            return True
    return False


def _trial_active(conn: sqlite3.Connection, member_id: int, trial_until: object, day_text: str) -> bool:
    """Tập thử chỉ còn hiệu lực khi chưa từng bắt đầu gói nào: đã đăng ký
    gói (dù đang bảo lưu, hết buổi hay đã hủy) thì tập thử bị thay thế,
    không được hồi sinh để vào tập miễn phí qua mặt gói. Gói xếp hàng
    chưa bắt đầu thì tập thử vẫn dùng được tới ngày gói bắt đầu."""
    trial_day = _safe_parse_date(trial_until)
    # App chỉ cấp tập thử tối đa 30 ngày: trial_until năm 2999 đời cũ
    # là ngày rác, không cho vào tập miễn phí vô hạn.
    if trial_day is None or trial_day.isoformat() < day_text:
        return False
    try:
        day = date.fromisoformat(day_text)
    except ValueError:
        return False
    if trial_day > day + timedelta(days=30):
        return False
    return not _member_started_package(conn, member_id, day_text)


def member_status(conn: sqlite3.Connection, member: sqlite3.Row, on: date | None = None) -> str:
    if _soft_deleted(member["deleted_at"]):
        return "deleted"
    if _member_locked_value(member["is_locked"]):
        return "locked"
    day = on or today()
    member_id = _safe_id_or_none(member["id"]) or 0
    candidates = _subscription_rows(conn, {member_id})
    windows = _freeze_windows_by_subscription(conn)
    if any(
            item["status"] == "active"
            and (_safe_parse_date(item.get("start_date")) or date.max) <= day
            and (_safe_parse_date(item.get("end_date")) or date.min) >= day
            and _subscription_frozen_on(item, day, windows)
            for item in candidates):
        return "frozen"
    if any(
            item["status"] == "active"
            and (_safe_parse_date(item.get("start_date")) or date.max) <= day
            and (_safe_parse_date(item.get("end_date")) or date.min) >= day
            and not _subscription_frozen_on(item, day, windows)
            and (item["sessions_total"] is None
                 or item["sessions_used"] < item["sessions_total"])
            for item in candidates):
        return "active"
    trial_until = member["trial_until"] if "trial_until" in member.keys() else None
    if _trial_active(conn, member_id, trial_until, day.isoformat()):
        return "trial"
    upcoming = any(
        item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.min) > day
        and _safe_parse_date(item.get("end_date")) is not None
        for item in candidates)
    return "pending" if upcoming else "expired"

def get_face_external_id(conn: sqlite3.Connection, member_id: int) -> str:
    # Status đời cũ biến thể toàn giác/thừa khoảng trắng chèn lúc app
    # đang chạy vẫn là đã đăng ký mặt như đường tìm kiếm vòng 106.
    rows = [
        row for row in conn.execute(
            "SELECT member_id, external_member_id, status"
            " FROM member_face_enrollments"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'"
            " ORDER BY id DESC", (member_id,)).fetchall()
        if _safe_id_or_none(row["member_id"]) == member_id
    ]
    for row in rows:
        if _variant_key(row["status"]) == "enrolled":
            return _variant_text(row["external_member_id"])
    return ""


def _validate_face_code(external: str) -> None:
    # Ký tự điều khiển (xuống dòng/NUL/tab) trong mã mặt không bao giờ
    # khớp lượt quét thật và vỡ hiển thị/nhật ký.
    # Ký tự vô hình/đảo chiều trong mã mặt: lượt quét thật chứa chúng bị
    # _clean_scan_code coi như không có mã, mã đã đăng ký không bao giờ
    # khớp được, hồ sơ chờ quét mặt vĩnh viễn.
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _INVISIBLE_SCAN_CHARS
           or unicodedata.category(ch) == "Cs" for ch in external):
        raise GymError("Mã mặt không hợp lệ")


def upsert_face_enrollment(conn: sqlite3.Connection, member_id: int, external_id: object, *, commit: bool = True) -> None:
    if external_id is None:
        external = ""
    elif isinstance(external_id, bool) or not isinstance(external_id, (str, int)):
        raise GymError("Mã mặt không hợp lệ")
    else:
        # Mã toàn giác đăng ký phải lưu dạng chuẩn như lượt quét trích ra,
        # không thì quét ASCII không bao giờ khớp mã đã đăng ký.
        external = unicodedata.normalize("NFKC", str(external_id).strip())
    if len(external) > 128:
        raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
    _validate_face_code(external)
    if not external:
        for row in conn.execute(
            "SELECT id, member_id, status FROM member_face_enrollments"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'",
            (member_id,),
        ).fetchall():
            if _safe_id_or_none(row["member_id"]) != member_id:
                continue
            if _variant_key(row["status"]) == "enrolled":
                conn.execute(
                    "UPDATE member_face_enrollments"
                    " SET status = 'disabled', member_id = ?"
                    " WHERE id = ?",
                    (member_id, int(row["id"])),
                )
        if commit:
            conn.commit()
        return
    duplicate = _face_external_in_use(conn, external, member_id)
    if duplicate:
        raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
    row = next((
        candidate for candidate in conn.execute(
            "SELECT id, member_id FROM member_face_enrollments"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'"
            " ORDER BY id DESC", (member_id,)).fetchall()
        if _safe_id_or_none(candidate["member_id"]) == member_id
    ), None)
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
            SET external_member_id = ?, status = 'enrolled', enrolled_at = CURRENT_TIMESTAMP,
                member_id = ?
            WHERE id = ?
            """,
            (external, member_id, int(row["id"])),
        )
    if commit:
        conn.commit()


def _avatar_usable(conn: sqlite3.Connection, avatar: str) -> bool:
    """Ảnh hồ sơ còn dùng được không: /faces/ mà file đã mất (dọn ổ, chuyển
    máy) thì prefix vẫn "đẹp" nên ảnh quét mới không bao giờ thay vào,
    hồ sơ/toast vỡ ảnh vĩnh viễn."""
    if avatar.startswith(("http://", "https://", "data:image/")):
        return True
    if avatar.startswith("/faces/"):
        name = avatar[len("/faces/"):]
        if not name or "/" in name or ".." in name:
            return False
        db_dir = db_dir_for_conn(conn)
        return db_dir is None or (db_dir / "faces" / name).is_file()
    return False


def _attach_unknown_face_events(
    conn: sqlite3.Connection, member_id: int, external_id: str
) -> None:
    """Gắn các lượt quét mặt lạ cùng mã cho hội viên vừa được gắn mã.

    So mã không phân biệt hoa thường như lúc nhận diện: lượt lạ "FACE77"
    mà gắn mã "face77" trước đây vẫn nằm rejected/member_id NULL, chuông
    và danh sách mặt lạ vẫn báo chưa gắn. Ảnh vừa quét của lượt lạ cũng
    thành ảnh hồ sơ nếu hội viên chưa có ảnh dùng được."""
    external_id = unicodedata.normalize("NFKC", str(external_id or "").strip())
    # Mã/member_id biến thể toàn giác/BLOB chèn lúc app đang chạy:
    # so COLLATE NOCASE/NOT IN nguyên văn thì lượt lạ không gắn được,
    # còn member_id toàn giác của hội viên thật bị coi mồ côi ghi đè.
    member_ids = _all_member_ids(conn)
    rows = [
        row for row in conn.execute(
            "SELECT * FROM face_events"
            " WHERE external_member_id = ? COLLATE NOCASE"
            " OR typeof(external_member_id) = 'blob'"
            " OR external_member_id GLOB '*[^ -~]*'"
            " OR external_member_id LIKE ' %'"
            " OR external_member_id LIKE '% '"
            " ORDER BY id DESC", (external_id,)).fetchall()
        if _identity_key(row["external_member_id"])
        == _identity_key(external_id)
        and _safe_id_or_none(row["member_id"]) not in member_ids
    ]
    if not rows:
        return
    member = conn.execute(
        "SELECT avatar_path FROM members WHERE id = ?", (member_id,)
    ).fetchone()
    current_avatar = _variant_text(member["avatar_path"]) if member else ""
    if not _avatar_usable(conn, current_avatar):
        for row in rows:
            raw_payload = row["raw_payload"]
            if isinstance(raw_payload, (bytes, bytearray)):
                raw_payload = bytes(raw_payload).decode(
                    "utf-8", errors="ignore")
            try:
                parsed = json.loads(raw_payload or "{}")
            except (TypeError, ValueError):
                parsed = {}
            image = ""
            if isinstance(parsed, dict):
                image = persist_face_image(
                    _scan_image_value(parsed), db_dir_for_conn(conn)
                )
            if image:
                conn.execute(
                    "UPDATE members SET avatar_path = ?,"
                    " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (image, member_id),
                )
                break
    for row in rows:
        rejected = _variant_key(row["result"]) == "rejected"
        conn.execute(
            "UPDATE face_events SET member_id = ?,"
            " result = ?, reason = ? WHERE id = ?",
            (member_id,
             "enrolled" if rejected else row["result"],
             "" if rejected else row["reason"],
             int(row["id"])),
        )


def _decorate_subscription(sub: dict | None) -> dict | None:
    if sub:
        start_day = _safe_parse_date(sub.get("start_date"))
        end_day = _safe_parse_date(sub.get("end_date"))
        if start_day is None or end_day is None:
            # Ngày gói đời cũ sai định dạng: hiện 0 ngày thay vì làm
            # sập danh sách hội viên/dashboard/chuông.
            sub["total_days"] = 0
            sub["days_remaining"] = 0
        else:
            sub["total_days"] = max((end_day - start_day).days + 1, 0)
            sub["days_remaining"] = max((end_day - today()).days + 1, 0)
        # Buổi đã dùng BLOB/chữ vẫn phải chuẩn hóa kể cả khi tổng
        # buổi trống (không giới hạn), không trả BLOB vỡ JSON.
        total, used = _safe_sessions(sub)
        sub["sessions_total"] = total
        sub["sessions_used"] = used
        sub["sessions_remaining"] = (
            None if total is None else total - used)
    return sub


def _normalize_subscription_data(
        data: dict, member: dict | None = None,
        plan: dict | None = None,
        promotion: dict | None = None) -> dict:
    """Đăng ký đời cũ raw qua API/thao tác: status/ngày/mã liên kết/
    buổi/bonus/queue/snapshot biến thể về giá trị thật, JOIN nguyên
    văn không làm mất gói hiện tại hay hiện BLOB/dòng trống."""
    for key in ("id", "member_id", "plan_id"):
        data[key] = _safe_id_or_none(data.get(key)) or 0
    for key in ("promotion_id", "renewed_from_id"):
        value = _safe_id_or_none(data.get(key))
        data[key] = value if value and value > 0 else None
    data["status"] = _subscription_status(data.get("status"))
    for key in ("start_date", "end_date", "frozen_from", "frozen_until"):
        if key in data:
            data[key] = _stored_date_text(data.get(key))
    data["bonus_days_applied"] = min(
        _legacy_stored_int(data.get("bonus_days_applied")), 36500)
    data["queue_shift_days"] = _safe_queue_shift(
        data.get("queue_shift_days"))
    plan_data = _normalize_plan_data(dict(plan)) if plan else None
    plan_snapshot = _clean_visible_text(data.get("plan_name_snapshot"))
    data["plan_name_snapshot"] = plan_snapshot
    data["plan_name"] = (
        _clean_visible_text(data.get("plan_name"))
        or plan_snapshot
        or (plan_data["name"] if plan_data else "Không rõ gói"))
    if plan_data is not None:
        data["plan_price_vnd"] = plan_data["price_vnd"]
    promotion_snapshot = _clean_visible_text(
        data.get("promotion_name_snapshot"))
    data["promotion_name_snapshot"] = promotion_snapshot
    data["promotion_name"] = (
        _clean_visible_text(data.get("promotion_name"))
        or promotion_snapshot
        or _clean_visible_text(promotion.get("name") if promotion else "")
        or None)
    member_code = _variant_text(
        (member or {}).get("code") or data.get("member_code"))
    member_present = member is not None or bool(
        _clean_visible_text(data.get("member_name")) or member_code)
    if member_present and not member_code and data["member_id"]:
        member_code = f"HV{data['member_id']:04d}"
    data["member_code"] = member_code if member_present else ""
    data["member_name"] = (
        _clean_visible_text((member or {}).get("full_name"))
        or _clean_visible_text(data.get("member_name"))
        or (f"Hội viên {member_code}" if member_present and member_code
            else "Hội viên không tên" if member_present else ""))
    data["member_avatar"] = persist_face_image(
        _variant_text(
            (member or {}).get("avatar_path")
            or data.get("member_avatar")), None)
    for key in ("created_at", "updated_at"):
        if key in data:
            data[key] = _canonical_utc_text(data.get(key)) or None
    return _decorate_subscription(data)


def _subscription_candidates(
        conn: sqlite3.Connection,
        member_ids: set[int] | None = None) -> list[dict]:
    """Mọi đăng ký đã chuẩn hóa để xét theo giá trị thật thay vì
    status/ngày/mã nguyên văn trong SQL. JOIN theo mã BLOB/toàn giác
    không khớp nên map hội viên/gói/khuyến mại theo mã đã chuẩn hóa
    (một query UNION cho cả ba map để chuông không phình query)."""
    members: dict[int, dict] = {}
    plans: dict[int, dict] = {}
    promotions: dict[int, dict] = {}
    for row in conn.execute(
            """
            SELECT 'member' AS kind, id, full_name, code, avatar_path,
                   NULL AS name, NULL AS description, NULL AS price_vnd,
                   NULL AS duration_months, NULL AS session_limit,
                   NULL AS is_active, NULL AS deleted_at,
                   NULL AS version, NULL AS created_at, NULL AS updated_at
            FROM members
            UNION ALL
            SELECT 'plan', id, NULL, NULL, NULL, name, description,
                   price_vnd, duration_months, session_limit, is_active,
                   deleted_at, version, created_at, updated_at
            FROM plans
            UNION ALL
            SELECT 'promotion', id, NULL, NULL, NULL, name, NULL, NULL,
                   NULL, NULL, NULL, NULL, NULL, NULL, NULL
            FROM promotions
            """).fetchall():
        item = dict(row)
        kind = item.pop("kind")
        key = _safe_id_or_none(item.get("id")) or 0
        {"member": members, "plan": plans,
         "promotion": promotions}[kind][key] = item
    result = []
    for row in conn.execute("SELECT * FROM subscriptions").fetchall():
        raw = dict(row)
        member_id = _safe_id_or_none(raw.get("member_id")) or 0
        if member_ids is not None and member_id not in member_ids:
            continue
        result.append(_normalize_subscription_data(
            raw,
            members.get(member_id),
            plans.get(_safe_id_or_none(raw.get("plan_id")) or 0),
            promotions.get(_safe_id_or_none(raw.get("promotion_id")) or 0),
        ))
    return result


def _subscription_rows(
        conn: sqlite3.Connection,
        member_ids: set[int] | None = None) -> list[dict]:
    """Đăng ký chuẩn hóa tối thiểu một query cho đường chỉ xét
    status/ngày/mã/buổi, không cần tên hội viên/gói/khuyến mại."""
    result = []
    for row in conn.execute("SELECT * FROM subscriptions").fetchall():
        raw = dict(row)
        member_id = _safe_id_or_none(raw.get("member_id")) or 0
        if member_ids is not None and member_id not in member_ids:
            continue
        result.append(_normalize_subscription_data(raw))
    return result

def _freeze_windows_by_subscription(
        conn: sqlite3.Connection) -> dict[int, list[tuple[date, date]]]:
    windows: dict[int, set[tuple[date, date]]] = {}
    for row in conn.execute(
            "SELECT subscription_id, frozen_from, frozen_until"
            " FROM subscription_freezes").fetchall():
        subscription_id = _safe_id_or_none(row["subscription_id"])
        start = _safe_parse_date(row["frozen_from"])
        end = _safe_parse_date(row["frozen_until"])
        if subscription_id and start and end and end >= start:
            windows.setdefault(subscription_id, set()).add((start, end))
    return {key: sorted(value) for key, value in windows.items()}


def _subscription_frozen_on(
        subscription: dict, day: date,
        windows_by_subscription: dict[int, list[tuple[date, date]]] | None = None,
        conn: sqlite3.Connection | None = None) -> bool:
    frozen_from = _safe_parse_date(subscription.get("frozen_from"))
    frozen_until = _safe_parse_date(subscription.get("frozen_until"))
    if frozen_until is not None and frozen_until >= day and (
            frozen_from is None or frozen_from <= day):
        return True
    if windows_by_subscription is None and conn is not None:
        windows_by_subscription = _freeze_windows_by_subscription(conn)
    return any(
        start <= day <= end
        for start, end in (windows_by_subscription or {}).get(
            _safe_id_or_none(subscription.get("id")) or 0, []))


def _invoices_for_subscriptions(
        conn: sqlite3.Connection,
        subscription_ids: list[int]) -> list[dict]:
    """Hóa đơn theo mã đăng ký đã chuẩn hóa: subscription_id BLOB/
    toàn giác không làm hủy/đổi gói mất hóa đơn và hoàn 0đ."""
    wanted = set(subscription_ids)
    ledger = _invoice_ledger(conn)
    result = []
    for row in conn.execute("SELECT * FROM invoices").fetchall():
        item = _normalize_invoice_data(dict(row), ledger)
        if (item.get("subscription_id") or 0) in wanted:
            result.append(item)
    return result


def _changed_chain_ids(
        conn: sqlite3.Connection, subscription: dict) -> list[int]:
    by_id = {item["id"]: item for item in _subscription_rows(conn)}
    chain_ids = [subscription["id"]]
    cursor = subscription
    while cursor.get("renewed_from_id"):
        predecessor = by_id.get(cursor["renewed_from_id"])
        if (
            predecessor is None
            or predecessor["status"] != "changed"
            or predecessor["id"] in chain_ids
        ):
            break
        chain_ids.append(predecessor["id"])
        cursor = predecessor
    return chain_ids

def current_subscription(
    conn: sqlite3.Connection, member_id: int, active: dict | None = None
) -> dict | None:
    """Gói còn hiệu lực để hiển thị: đang tập được, hoặc bảo lưu/hết buổi
    trong kỳ, hoặc xếp hàng sắp bắt đầu. active_subscription chỉ là gói
    tập được hôm nay nên hồ sơ/danh sách từng báo "Chưa có gói" cho
    người đang bảo lưu/xếp hàng/hết buổi."""
    if active is not None:
        return active
    day = today()
    candidates = [
        item for item in _subscription_candidates(conn, {member_id})
        if item["status"] == "active"
        and _safe_parse_date(item.get("start_date")) is not None
        and _safe_parse_date(item.get("end_date")) is not None
        and _safe_parse_date(item["end_date"]) >= day
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: (
        _safe_parse_date(item["start_date"]) > day,
        _safe_parse_date(item["start_date"])
        if _safe_parse_date(item["start_date"]) > day else date.min,
        -_safe_parse_date(item["end_date"]).toordinal(),
        -item["id"],
    ))
    return candidates[0]


def _face_seen_identifiers(code: str, phone: str, face_external_id: str) -> set[str]:
    """Mã nhận diện còn trỏ về hội viên này: mã mặt hiện tại, mã hội viên
    và SĐT (máy có thể gửi SĐT làm mã). Đổi mã mặt xong mà lượt quét cũ
    dùng mã mặt cũ thì mặt mới chưa từng quét, không báo "Đã nhận mặt"."""
    identifiers = {str(code or "").strip().lower(),
                   str(face_external_id or "").strip().lower()}
    digits = normalize_phone(phone or "")
    if digits:
        identifiers.add(digits)
        identifiers.add(digits[1:] if digits.startswith("0") else digits)
        identifiers.add("+84" + (digits[1:] if digits.startswith("0") else digits))
    return {item for item in identifiers if item}


def _event_identifier_matches(external: object, identifiers: set[str]) -> bool:
    text = str(external or "").strip().lower()
    if not text:
        return False
    if text in identifiers:
        return True
    digits = normalize_phone(text)
    return bool(digits) and digits in identifiers


def _normalize_member_data(conn: sqlite3.Connection, data: dict) -> dict:
    """Hồ sơ đời cũ raw qua API: tên vô hình hiện dòng trống, mã/SĐT/
    email toàn giác không khớp hiển thị/tìm kiếm, avatar scheme lạ vào
    thẻ img, version toàn giác làm form sửa lệch version server."""
    member_id = _safe_id_or_none(data.get("id")) or 0
    data["id"] = member_id
    code = _variant_text(data.get("code")) or f"HV{member_id:04d}"
    data["code"] = code
    data["full_name"] = _clean_visible_text(
        data.get("full_name")) or f"Hội viên {code}"
    phone = _variant_text(data.get("phone"))
    data["phone"] = normalize_phone(phone) or phone
    for key in ("email", "gender", "address"):
        data[key] = _clean_visible_text(data.get(key))
    note = data.get("note")
    if isinstance(note, (bytes, bytearray)):
        note = bytes(note).decode("utf-8", errors="ignore")
    data["note"] = "".join(
        ch for ch in unicodedata.normalize("NFKC", str(note or ""))
        if unicodedata.category(ch) not in {"Cf", "Cs"}
        and (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127
    ).strip()
    # Chỉ lọc scheme lạ: /faces/ mất file vẫn giữ nguyên hồ sơ cũ để
    # đường sửa avatar rác không xóa mất ảnh đã lưu (vòng 65).
    data["avatar_path"] = persist_face_image(
        _variant_text(data.get("avatar_path")), None)
    born = _safe_parse_date(data.get("birth_date"))
    data["birth_date"] = (
        born.isoformat()
        if born is not None and date(1900, 1, 1) <= born <= today()
        else (_variant_text(data.get("birth_date")) or None))
    trial = _safe_parse_date(data.get("trial_until"))
    data["trial_until"] = (
        trial.isoformat()
        if trial is not None and trial <= today() + timedelta(days=30)
        else None)
    data["is_locked"] = _member_locked_value(data.get("is_locked"))
    data["deleted_at"] = (
        _canonical_utc_text(data.get("deleted_at"))
        if _soft_deleted(data.get("deleted_at")) else None)
    data["version"] = max(_safe_version(data.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in data:
            # Giờ biến thể dd-mm-yyyy/toàn giác nguyên văn qua API làm
            # hồ sơ/danh sách lệch chuẩn UTC như tài khoản vòng 117.
            data[key] = _canonical_utc_text(data.get(key)) or None
    return data


def enrich_member(conn: sqlite3.Connection, member: sqlite3.Row) -> dict:
    data = _normalize_member_data(conn, dict(member))
    data["status"] = member_status(conn, member)
    active = _decorate_subscription(active_subscription(conn, int(member["id"])))
    data["active_subscription"] = active
    data["current_subscription"] = current_subscription(
        conn, int(member["id"]), active)
    # Công nợ hồ sơ tính bằng invoice_debt như danh sách hóa đơn:
    # SQL MAX(total-discount-paid) với status biến thể ' Cancelled '
    # hoặc tiền dạng chữ đời cũ báo nợ oan/lệch biên nhận.
    ledger = _invoice_ledger(conn)
    data["debt_vnd"] = sum(
        invoice_debt(item)
        for item in (
            _normalize_invoice_data(dict(row), ledger)
            for row in conn.execute("SELECT * FROM invoices").fetchall())
        if item.get("member_id") == int(member["id"]))
    face_external_id = get_face_external_id(conn, int(member["id"]))
    data["face_external_id"] = face_external_id
    data["face_code"] = face_external_id or data["code"]
    identifiers = _face_seen_identifiers(
        data["code"], data["phone"], face_external_id)
    face_seen = any(
        _variant_key(row["result"]) in {
            "checkin", "checkout", "duplicate", "enrolled", "accepted"}
        and _event_identifier_matches(
            _variant_text(row["external_member_id"]), identifiers)
        for row in conn.execute(
            "SELECT member_id, external_member_id, result FROM face_events"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'",
            (int(member["id"]),),
        ).fetchall()
        if _safe_id_or_none(row["member_id"]) == int(member["id"])
    )
    data["face_seen"] = face_seen
    data["face_status"] = "Đã nhận mặt" if face_seen else "Chờ quét mặt"
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    moments = [
        moment for item in _member_checkin_rows(conn, int(member["id"]))
        if _checkin_accepted(item)
        and (moment := _stored_moment(item.get("checkin_at"))) is not None
        and (cutoff is None or moment <= cutoff)
    ]
    data["workout_days_total"] = len({
        moment.astimezone().date() for moment in moments})
    data["visits_total"] = len(moments)
    data["last_checkin_at"] = (
        max(moments).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        if moments else None)
    # Đã từng đăng ký gồm cả gói đã chuyển nhượng đi: giao diện xét
    # thành viên mới/gia hạn cho khuyến mại phải khớp server, state
    # subscriptions không còn gói của người bán nữa.
    data["has_previous_subscription"] = (
        _member_previous_count(conn, int(member["id"])) > 0)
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

    # Đăng ký biến thể chèn lúc app đang chạy xét theo giá trị thật
    # như hồ sơ từng người, không để danh sách báo hết hạn/chưa có gói.
    subscription_candidates = _subscription_candidates(
        conn, set(member_ids))
    freeze_windows = _freeze_windows_by_subscription(conn)
    day = today()
    frozen_ids = {
        item["member_id"] for item in subscription_candidates
        if item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.max) <= day
        and (_safe_parse_date(item.get("end_date")) or date.min) >= day
        and _subscription_frozen_on(item, day, freeze_windows)
    }
    upcoming_ids = {
        item["member_id"] for item in subscription_candidates
        if item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.min) > day
        and _safe_parse_date(item.get("end_date")) is not None
    }
    # Đã từng bắt đầu gói thì tập thử bị thay thế (xem _trial_active);
    # đã từng đăng ký gồm cả gói đã chuyển nhượng đi (nhật ký chuyển
    # nhượng là dấu vết của người bán) cho cờ has_previous_subscription.
    # Gộp một query để chuông không phình số query theo hội viên.
    started_ids: set[int] = set()
    previous_ids: set[int] = set()
    member_id_set = set(member_ids)
    for r in conn.execute(
        f"SELECT member_id, start_date, 0 AS transferred,"
        f" 1 AS sub_exists FROM subscriptions"
        f" WHERE member_id IN ({placeholders})"
        " UNION ALL"
        " SELECT CAST(substr(a.detail, instr(a.detail, 'hội viên ') + 9)"
        " AS INTEGER) AS member_id, s.start_date AS start_date,"
        " 1 AS transferred, (s.id IS NOT NULL) AS sub_exists"
        " FROM audit_logs a LEFT JOIN subscriptions s"
        " ON s.id = CAST(substr(a.detail, 6,"
        " instr(a.detail, ' chuyển') - 6) AS INTEGER)"
        " WHERE a.action = 'transfer_subscription'",
        tuple(member_ids),
    ).fetchall():
        mid = int(r["member_id"] or 0)
        if mid not in member_id_set:
            continue
        previous_ids.add(mid)
        start_day = _safe_parse_date(r["start_date"])
        if (start_day is not None and start_day.isoformat() <= day_text) or (
                r["transferred"] and not r["sub_exists"]):
            started_ids.add(mid)
    for item in subscription_candidates:
        previous_ids.add(item["member_id"])
        start_day = _safe_parse_date(item.get("start_date"))
        if start_day is not None and start_day <= day:
            started_ids.add(item["member_id"])
    active_by_member: dict[int, dict] = {}
    active_candidates = [
        item for item in subscription_candidates
        if item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.max) <= day
        and (_safe_parse_date(item.get("end_date")) or date.min) >= day
        and not _subscription_frozen_on(item, day, freeze_windows)
        and (item["sessions_total"] is None
             or item["sessions_used"] < item["sessions_total"])
    ]
    active_candidates.sort(key=lambda item: (
        -_safe_parse_date(item["end_date"]).toordinal(), -item["id"]))
    for item in active_candidates:
        active_by_member.setdefault(item["member_id"], item)

    current_by_member: dict[int, dict] = dict(active_by_member)
    current_candidates = [
        item for item in subscription_candidates
        if item["member_id"] not in current_by_member
        and item["status"] == "active"
        and _safe_parse_date(item.get("start_date")) is not None
        and (_safe_parse_date(item.get("end_date")) or date.min) >= day
    ]
    current_candidates.sort(key=lambda item: (
        _safe_parse_date(item["start_date"]) > day,
        _safe_parse_date(item["start_date"])
        if _safe_parse_date(item["start_date"]) > day else date.min,
        -_safe_parse_date(item["end_date"]).toordinal(),
        -item["id"],
    ))
    for item in current_candidates:
        current_by_member.setdefault(item["member_id"], item)

    debt_by_member: dict[int, int] = {}
    ledger = _invoice_ledger(conn)
    for r in conn.execute("SELECT * FROM invoices").fetchall():
        item = _normalize_invoice_data(dict(r), ledger)
        mid = item.get("member_id") or 0
        if mid not in member_id_set:
            continue
        debt_by_member[mid] = debt_by_member.get(mid, 0) + invoice_debt(item)

    face_ext_by_member: dict[int, str] = {}
    for r in conn.execute(
        "SELECT member_id, external_member_id, status"
        " FROM member_face_enrollments ORDER BY id DESC"
    ).fetchall():
        if _variant_key(r["status"]) != "enrolled":
            continue
        mid = _safe_id_or_none(r["member_id"])
        if mid in member_id_set and mid not in face_ext_by_member:
            face_ext_by_member[mid] = _variant_text(r["external_member_id"])

    face_events_by_member: dict[int, list[str]] = {}
    for r in conn.execute(
        "SELECT member_id, external_member_id, result FROM face_events"
    ).fetchall():
        if _variant_key(r["result"]) not in {
                "checkin", "checkout", "duplicate", "enrolled", "accepted"}:
            continue
        mid = _safe_id_or_none(r["member_id"])
        if mid in member_id_set:
            face_events_by_member.setdefault(mid, []).append(
                _variant_text(r["external_member_id"]))

    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    att_by_member: dict[int, dict] = {}
    for r in conn.execute(
            "SELECT member_id, checkin_at, result FROM checkins"
    ).fetchall():
        mid = _safe_id_or_none(r["member_id"])
        if mid not in member_id_set or _variant_key(r["result"]) != "accepted":
            continue
        moment = _stored_moment(r["checkin_at"])
        if moment is None or (cutoff is not None and moment > cutoff):
            continue
        att = att_by_member.setdefault(mid, {
            "visits": 0, "days": set(), "last": None})
        att["visits"] += 1
        att["days"].add(moment.astimezone().date())
        if att["last"] is None or moment > att["last"]:
            att["last"] = moment

    result: list[dict] = []
    for member in rows:
        mid = int(member["id"])
        data = _normalize_member_data(conn, dict(member))
        active = active_by_member.get(mid)
        if _soft_deleted(member["deleted_at"]):
            status = "deleted"
        elif _member_locked_value(member["is_locked"]):
            status = "locked"
        elif mid in frozen_ids:
            status = "frozen"
        elif active is not None:
            status = "active"
        elif (_safe_parse_date(member["trial_until"]) if "trial_until" in member.keys() else None) is not None and day_text <= _safe_parse_date(member["trial_until"]).isoformat() <= (today() + timedelta(days=30)).isoformat() and mid not in started_ids:
            status = "trial"
        elif mid in upcoming_ids:
            status = "pending"
        else:
            status = "expired"
        data["status"] = status
        data["active_subscription"] = active
        data["current_subscription"] = current_by_member.get(mid)
        data["debt_vnd"] = debt_by_member.get(mid, 0)
        face_ext = face_ext_by_member.get(mid, "")
        data["face_external_id"] = face_ext
        data["face_code"] = face_ext or data["code"]
        identifiers = _face_seen_identifiers(
            data["code"], data["phone"], face_ext)
        seen = any(
            _event_identifier_matches(external, identifiers)
            for external in face_events_by_member.get(mid, []))
        data["face_seen"] = seen
        data["face_status"] = "Đã nhận mặt" if seen else "Chờ quét mặt"
        att = att_by_member.get(mid)
        data["workout_days_total"] = len(att["days"]) if att else 0
        data["visits_total"] = int(att["visits"]) if att else 0
        data["last_checkin_at"] = (
            att["last"].astimezone().strftime("%Y-%m-%d %H:%M:%S")
            if att and att["last"] is not None else None)
        data["has_previous_subscription"] = mid in previous_ids
        result.append(data)
    return result


@_read_snapshot
def list_members(conn: sqlite3.Connection, query: str = "") -> list[dict]:
    query = (query or "").strip()
    rows = [
        row for row in conn.execute(
            "SELECT * FROM members ORDER BY full_name COLLATE NOCASE"
        ).fetchall()
        if not _soft_deleted(row["deleted_at"])
    ]
    if query:
        # Mọi từ phải khớp haystack không dấu (tên+mã+SĐT+email+mã mặt):
        # mệnh đề LIKE/SĐT cũ khớp một mình nên "0901234567 hong" vẫn ra
        # Đức dù từ "hong" không thuộc về Đức.
        haystacks = _member_search_haystacks(conn)
        rows = [
            row for row in rows
            if _matches_search(query, haystacks.get(int(row["id"]), ""))
        ]
    members = _batch_enrich_members(conn, list(rows))
    members.sort(key=lambda m: m["full_name"].casefold())
    return members


def validate_member_text(
    full_name: str, email: str, address: str, note: str, gender: str = ""
) -> None:
    """Chặn chữ quá dài: tên/ghi chú dài hàng nghìn ký tự vẫn lưu được vào DB
    nhưng vỡ bảng và khung hiển thị. Giới hạn đủ rộng cho tên Việt dài.
    Ký tự điều khiển trong tên/giới tính/địa chỉ/email (ô một dòng) và
    NUL trong ghi chú cũng bị chặn; ghi chú vẫn xuống dòng được."""
    for label, value in (("Họ tên", full_name), ("Email", email),
                         ("Địa chỉ", address), ("Giới tính", gender)):
        if value:
            _validate_visible_label(value, label)
    # Tên chỉ gồm dấu tổ hợp/ký tự vô hình hiện thành dòng trống trong
    # bảng, lễ tân không phân biệt được người.
    if full_name and not any(ch.isalnum() for ch in full_name):
        raise GymError("Họ tên không hợp lệ")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS
           or unicodedata.category(ch) == "Cs" for ch in note):
        raise GymError("Ghi chú không hợp lệ")
    if len(full_name) > 100:
        raise GymError("Họ tên quá dài (tối đa 100 ký tự)")
    if len(email) > 100:
        raise GymError("Email quá dài (tối đa 100 ký tự)")
    if len(address) > 200:
        raise GymError("Địa chỉ quá dài (tối đa 200 ký tự)")
    if len(note) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")


def validate_member_contact(phone: str, email: str) -> None:
    email = unicodedata.normalize("NFKC", str(email or "")).strip()
    # normalize_phone bỏ hết chữ cái nên "abc0901234567xyz" từng lưu thành
    # SĐT hợp lệ: chỉ nhận số và dấu phân cách quen thuộc, + ở đầu.
    raw = unicodedata.normalize("NFKC", str(phone or "")).strip()
    if re.search(r"[^0-9+ .()\-]", raw) or raw.count("+") > 1 or ("+" in raw and not raw.startswith("+")):
        raise GymError("Số điện thoại không hợp lệ")
    digits = normalize_phone(phone)
    if not digits.isdigit() or not (9 <= len(digits) <= 11):
        raise GymError("Số điện thoại không hợp lệ")
    if email and (not re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+", email)
                  or email.split("@", 1)[0].startswith(".")
                  or email.split("@", 1)[0].endswith(".")
                  or ".." in email.split("@", 1)[0]):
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


def _validate_member_code(code: str) -> None:
    # Mã hội viên là mã nhận diện máy quét đối chiếu đầu tiên: khoảng
    # trắng/ký tự lạ trong mã (gõ tay qua API) làm mã không bao giờ khớp
    # lượt quét và vỡ hiển thị/tìm kiếm. Chỉ chữ/số/gạch ngang/gạch dưới.
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", code):
        raise GymError("Mã hội viên chỉ gồm chữ, số, gạch ngang và gạch dưới")


def _identity_key(value: object) -> str:
    """Khóa so mã nhận diện: NFKC + bỏ khoảng trắng/vô hình + thường.
    Mã đời cũ toàn giác/thừa khoảng trắng (' ＨＶ9001 ') là cùng mã với
    HV9001 ở lượt quét, so chính xác thì tạo trùng mã/mã mặt được."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc"))
    return text.strip().casefold()


def _phone_in_use(
        conn: sqlite3.Connection, phone: str, member_id: int = -1) -> bool:
    """SĐT đang hoạt động trùng sau chuẩn hóa, kể cả dòng đời cũ lưu
    dạng +84/thiếu số 0 mà chỉ mục duy nhất chính xác bỏ qua."""
    target = normalize_phone(phone)
    if not target:
        return False
    return any(
        not _soft_deleted(row["deleted_at"])
        and normalize_phone(row["phone"]) == target
        for row in conn.execute(
            "SELECT phone, deleted_at FROM members WHERE id <> ?",
            (member_id,)))


def _member_code_phone_collision(
    conn: sqlite3.Connection, code: str, phone: str, member_id: int = -1
) -> bool:
    """Mã hội viên trùng SĐT người khác (hoặc SĐT trùng mã người khác) thì
    quét mã đó nhận về chủ mã thay vì chủ số — nhận nhầm người. Mã mặt
    trùng SĐT vẫn giữ thiết kế vòng 14/15 (máy có thể cấp mã là SĐT),
    nhưng mã hội viên/SĐT do lễ tân nhập thì không được va nhau."""
    code_phone = normalize_phone(code)
    phone_variants = {phone}
    if phone.startswith("0") and len(phone) == 10:
        phone_variants.add(phone[1:])
    variant_keys = {_identity_key(variant) for variant in phone_variants}
    for row in conn.execute(
            "SELECT code, phone, deleted_at FROM members WHERE id <> ?",
            (member_id,)):
        if _soft_deleted(row["deleted_at"]):
            continue
        if code_phone and normalize_phone(row["phone"]) == code_phone:
            return True
        if _identity_key(row["code"]) in variant_keys:
            return True
    return False


def _face_external_in_use(conn: sqlite3.Connection, external: str, member_id: int) -> bool:
    key = _identity_key(external)
    if not key:
        return False
    # Mã mặt đã gắn cho hội viên khác (đang hoạt động) thì không dùng
    # lại được, kể cả mã đời cũ toàn giác/thừa khoảng trắng.
    enrollment_rows = conn.execute(
        "SELECT member_id, external_member_id, status"
        " FROM member_face_enrollments").fetchall()
    owners = _member_lookup_for_ids(conn, {
        _safe_id_or_none(row["member_id"]) or 0
        for row in enrollment_rows})
    if any(
            _variant_key(row["status"]) == "enrolled"
            and _safe_id_or_none(row["member_id"]) not in (None, member_id)
            and not _soft_deleted(
                (owners.get(_safe_id_or_none(row["member_id"]) or 0)
                 or {}).get("deleted_at"))
            and _safe_id_or_none(row["member_id"]) in owners
            and _identity_key(row["external_member_id"]) == key
            for row in enrollment_rows):
        return True
    # Mã hội viên cũng là mã nhận diện mặc định (resolve_face_member đối
    # chiếu mã hội viên TRƯỚC mã mặt): không ai được lấy mã hội viên của
    # người khác làm mã mặt — kể cả khi chủ mã đã đổi mã mặt khác hoặc đã bị
    # xóa (mã hội viên không bao giờ dùng lại, khôi phục vẫn nhận về chủ mã).
    return any(
        _identity_key(row["code"]) == key
        for row in conn.execute(
            "SELECT code FROM members WHERE id <> ?", (member_id,)))


def _usable_avatar_or_empty(conn: sqlite3.Connection, avatar: str) -> str:
    """Avatar /faces/ đúng dạng nhưng file không tồn tại thì hồ sơ vỡ ảnh
    vĩnh viễn và chặn ảnh quét mới thay vào: coi như chưa có ảnh."""
    return avatar if _avatar_usable(conn, avatar) else ""


@_serialized
def create_member(conn: sqlite3.Connection, payload: dict, created_by: int | None = None) -> dict:
    full_name = _text_value(payload.get("full_name", ""), "Họ tên")
    raw_phone = _text_value(payload.get("phone", ""), "Số điện thoại")
    phone = normalize_phone(raw_phone)
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    email = unicodedata.normalize(
        "NFKC", _text_value(payload.get("email", ""), "Email"))
    validate_member_contact(raw_phone, email)
    validate_member_text(
        full_name,
        email,
        _text_value(payload.get("address", ""), "Địa chỉ"),
        _text_value(payload.get("note", ""), "Ghi chú"),
        _text_value(payload.get("gender", ""), "Giới tính"),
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
    code = unicodedata.normalize(
        "NFKC", _text_value(payload.get("code", ""), "Mã hội viên")
    ) or next_member_code(conn)
    if len(code) > 32:
        raise GymError("Mã hội viên quá dài (tối đa 32 ký tự)")
    _validate_member_code(code)
    if _member_code_phone_collision(conn, code, phone):
        raise GymError("Mã hội viên hoặc số điện thoại trùng mã nhận diện của hội viên khác")
    if _phone_in_use(conn, phone):
        raise GymError("Mã hội viên hoặc số điện thoại đã tồn tại")
    face_external = _text_value(payload.get("face_external_id", ""), "Mã mặt") or code
    _validate_face_code(face_external)
    if len(face_external) > 128:
        raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
    if _face_external_in_use(conn, code, -1) or _face_external_in_use(conn, face_external, -1):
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
                email,
                _text_value(payload.get("gender", ""), "Giới tính"),
                birth_date,
                _text_value(payload.get("address", ""), "Địa chỉ"),
                _usable_avatar_or_empty(conn, persist_face_image(_text_value(payload.get("avatar_path", ""), "Ảnh đại diện"), db_dir_for_conn(conn))),
                _text_value(payload.get("note", ""), "Ghi chú"),
                is_locked,
            ),
        )
        member_id = int(cur.lastrowid)
        upsert_face_enrollment(conn, member_id, face_external, commit=False)
        _attach_unknown_face_events(conn, member_id, face_external)
        if trial_days > 0:
            start_trial(conn, member_id, trial_days, commit=False, user_id=created_by)
        if created_by is not None:
            audit(conn, created_by, "create_member", f"Thêm hội viên {full_name} ({phone})")
        result = get_member(conn, member_id)
        conn.commit()
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GymError("Mã hội viên hoặc số điện thoại đã tồn tại") from exc
    except Exception:
        conn.rollback()
        raise
    return result


def _transferred_away_ids(
        conn: sqlite3.Connection, member_id: int) -> list[int]:
    """Gói hội viên từng giữ rồi chuyển nhượng đi: dòng subscriptions
    đã sang tên người nhận nên đếm theo member_id hiện tại thì người
    bán thành "người mới" lại (tập thử/khuyến mại người mới lần hai).
    Nhật ký chuyển nhượng là dấu vết còn lại của lịch sử đó."""
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name = 'audit_logs'"
    ).fetchone():
        return []
    ids = []
    pattern = re.compile(
        rf"^Gói #(\d+) chuyển từ hội viên {int(member_id)} sang \d+$")
    for row in conn.execute(
        "SELECT detail FROM audit_logs WHERE action = 'transfer_subscription'"
    ).fetchall():
        match = pattern.match(str(row["detail"] or ""))
        if match:
            ids.append(int(match.group(1)))
    return ids


def _member_previous_count(
        conn: sqlite3.Connection, member_id: int,
        before_subscription_id: int | None = None) -> int:
    count = sum(
        1 for item in _subscription_rows(conn, {member_id})
        if before_subscription_id is None
        or item["id"] < before_subscription_id)
    transferred = [
        sub_id for sub_id in _transferred_away_ids(conn, member_id)
        if before_subscription_id is None or sub_id < before_subscription_id
    ]
    return count + len(transferred)


@_serialized
def start_trial(conn: sqlite3.Connection, member_id: int, days: int = 1, *, commit: bool = True, user_id: int | None = None) -> dict:
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa, không cho tập thử được")
    days = _parse_int(days, "Số ngày tập thử không hợp lệ")
    if days < 1 or days > 30:
        raise GymError("Số ngày tập thử phải từ 1 đến 30")
    # trial_until rác đời cũ không phải đã tập thử: chặn theo chuỗi
    # truthy thì hội viên không bao giờ tập thử được nữa.
    existing_trial = _safe_parse_date(member.get("trial_until"))
    if existing_trial is not None and existing_trial <= today() + timedelta(days=30):
        raise GymError("Hội viên đã từng tập thử, không cho tập thử lại")
    if active_subscription(conn, member_id) is not None:
        raise GymError("Hội viên đang có gói tập, không cần tập thử")
    # Đã từng bắt đầu gói (hết hạn/hủy) thì tập thử không còn hiệu lực
    # (xem _trial_active): cấp lúc này chỉ đốt lượt tập thử duy nhất vào
    # trial_until vô hiệu, trạng thái vẫn expired, không vào tập được.
    # Ngày rác không tính đã bắt đầu; gói đã chuyển nhượng đi vẫn tính
    # nếu ngày bắt đầu của nó đã tới. Ngày bắt đầu biến thể
    # dd-mm-yyyy/compact/toàn giác SQL date() không nhận: cấp tập thử
    # đốt lượt vào trial_until vô hiệu như trên.
    if _member_started_package(conn, member_id, today().isoformat()):
        raise GymError("Hội viên đã từng đăng ký gói tập, không cho tập thử")
    future = any(
        item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.min) > today()
        and _safe_parse_date(item.get("end_date")) is not None
        for item in _subscription_rows(conn, {member_id}))
    if future:
        raise GymError("Hội viên đã có gói tập sắp bắt đầu, không cần tập thử")
    trial_until = (today() + timedelta(days=days - 1)).isoformat()
    conn.execute("UPDATE members SET trial_until = ?, updated_at = CURRENT_TIMESTAMP, "
        "version = ? WHERE id = ?",
        (trial_until, _member_next_version(conn, member_id), member_id))
    audit(conn, user_id, "start_trial", f"Hội viên #{member_id} tập thử {days} ngày đến {trial_until}")
    result = get_member(conn, member_id)
    if commit:
        conn.commit()
    return result


@_read_snapshot
def get_member(conn: sqlite3.Connection, member_id: int) -> dict:
    if isinstance(member_id, bool) or not isinstance(member_id, int) or abs(member_id) > 10**15:
        raise GymError("Không tìm thấy hội viên")
    row = conn.execute(
        "SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    if row is None or _soft_deleted(row["deleted_at"]):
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
    # Mã hội viên không đổi được: gửi mã khác từng bị bỏ qua lặng lẽ, lễ
    # tân tưởng đã đổi mã trong khi máy quét vẫn đối chiếu mã cũ.
    # null là không gửi (giữ nguyên), chuỗi rỗng mới là xóa/reset tường
    # minh: API sửa từng phần gửi null từng xóa mất avatar, reset mã
    # mặt về mã hội viên hoặc báo lỗi tên/SĐT/khóa.
    sent = {key for key, value in payload.items() if value is not None}

    def field(key: str, label: str) -> str:
        if key not in sent:
            return str(current[key] or "")
        return _text_value(payload.get(key), label)

    if "code" in sent:
        sent_code = _text_value(payload.get("code", ""), "Mã hội viên")
        if sent_code and _identity_key(sent_code) != _identity_key(
                current["code"]):
            raise GymError("Không đổi được mã hội viên")
    full_name = field("full_name", "Họ tên")
    raw_phone = field("phone", "Số điện thoại")
    phone = normalize_phone(raw_phone)
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    # Chỉ kiểm tra chặt trường gửi tường minh: trường cũ đời trước dạng
    # rác (email/ngày sinh/ghi chú) không được khóa chết việc sửa SĐT
    # qua API. Form giao diện gửi đủ trường nên vẫn kiểm tra đủ.
    email = unicodedata.normalize("NFKC", field("email", "Email"))
    address = field("address", "Địa chỉ")
    note = field("note", "Ghi chú")
    gender = field("gender", "Giới tính")
    if "phone" in sent or "email" in sent:
        validate_member_contact(
            raw_phone if "phone" in sent else "0900000000",
            email if "email" in sent else "")
    validate_member_text(
        full_name if "full_name" in sent else "x",
        email if "email" in sent else "",
        address if "address" in sent else "",
        note if "note" in sent else "",
        gender if "gender" in sent else "",
    )
    if "gender" in sent and len(gender) > 30:
        raise GymError("Giới tính quá dài")
    if "birth_date" in sent:
        birth_date = validate_birth_date(payload.get("birth_date"))
    else:
        birth_date = current["birth_date"]
    if _member_code_phone_collision(conn, str(current["code"]), phone, member_id):
        raise GymError("Số điện thoại trùng mã nhận diện của hội viên khác")
    if ("phone" in sent
            and phone != normalize_phone(str(current["phone"] or ""))
            and _phone_in_use(conn, phone, member_id)):
        raise GymError("Số điện thoại đã tồn tại")
    face_external = None
    if "face_external_id" in sent:
        face_external = _text_value(payload.get("face_external_id", ""), "Mã mặt") or current["code"]
        _validate_face_code(face_external)
        if len(face_external) > 128:
            raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
        if _face_external_in_use(conn, face_external, member_id):
            raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
    raw_avatar = field("avatar_path", "Ảnh đại diện")
    avatar_path = persist_face_image(raw_avatar, db_dir_for_conn(conn))
    if raw_avatar and not avatar_path:
        # Avatar rác gửi lên không được xóa lặng lẽ ảnh hồ sơ cũ; muốn
        # xóa ảnh thì gửi chuỗi rỗng tường minh.
        avatar_path = str(current["avatar_path"] or "")
    elif avatar_path.startswith("/faces/") and not _avatar_usable(conn, avatar_path) \
            and avatar_path != str(current["avatar_path"] or ""):
        # Đường dẫn /faces/ đúng dạng nhưng file mất: thay vào là vỡ ảnh
        # hồ sơ và chặn ảnh quét mới, giữ ảnh cũ dùng được.
        avatar_path = str(current["avatar_path"] or "")
    try:
        conn.execute(
            """
            UPDATE members
            SET full_name = ?, phone = ?, email = ?, gender = ?, birth_date = ?, address = ?,
                avatar_path = ?, note = ?, is_locked = ?, updated_at = CURRENT_TIMESTAMP, version = ?
            WHERE id = ?
            """,
            (
                full_name,
                phone,
                email,
                gender,
                birth_date,
                address,
                avatar_path,
                note,
                _bool_value(payload["is_locked"]) if "is_locked" in sent
                else _member_locked_value(current["is_locked"]),
                _member_next_version(conn, member_id),
                member_id,
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GymError("Số điện thoại đã tồn tại") from exc
    audit(conn, user_id, "update_member", f"Hội viên #{member_id} sửa thông tin: {full_name}, {phone}")
    if "face_external_id" in sent:
        face_code = _text_value(payload.get("face_external_id", ""), "Mã mặt") or current["code"]
        # Không commit giữa chừng: hồ sơ + mã mặt là một thao tác, bản
        # app kia không chen vào giữa kiểm tra trùng và ghi mã mặt.
        upsert_face_enrollment(conn, member_id, face_code, commit=False)
        _attach_unknown_face_events(conn, member_id, face_code)
    result = get_member(conn, member_id)
    conn.commit()
    return result


@_serialized
def set_member_face_code(conn: sqlite3.Connection, member_id: int, payload: dict, user_id: int | None = None) -> dict:
    # Khóa ghi như update_member: gắn mã mặt cho 2 hội viên cùng lúc thì
    # người sau phải thấy người trước đã gắn.
    member = get_member(conn, member_id)
    raw_external = payload.get("external_member_id")
    if raw_external is None or raw_external == "":
        raw_external = payload.get("face_external_id")
    external_id = _text_value(raw_external, "Mã mặt")
    if not external_id:
        raise GymError("Thiếu mã mặt từ máy DAHAHI")
    _validate_face_code(external_id)
    if len(external_id) > 128:
        raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
    if _face_external_in_use(conn, external_id, member_id):
        raise GymError("Mã mặt này đã gắn cho hội viên khác")
    upsert_face_enrollment(conn, member_id, external_id, commit=False)
    # Tăng version: form sửa hồ sơ mở từ trước không được ghi đè lặng lẽ
    # sau khi mã mặt đã đổi ở nơi khác.
    conn.execute(
        "UPDATE members SET version = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (_member_next_version(conn, member_id), member_id),
    )
    _attach_unknown_face_events(conn, member_id, external_id)
    audit(conn, user_id, "set_face_code", f"Gắn mã mặt {external_id} cho hội viên #{member_id}")
    result = get_member(conn, int(member["id"]))
    conn.commit()
    return result


@_read_snapshot
def member_detail(conn: sqlite3.Connection, member_id: int) -> dict:
    member = get_member(conn, member_id)
    subscriptions = list_subscriptions(conn, member_id)
    invoices = list_invoices(conn, member_id)
    # Thanh toán mồ côi đời cũ (hóa đơn đã mất) cho member_id NULL: lọc
    # bằng int() trên mọi thanh toán làm sập hồ sơ mọi hội viên.
    cutoff = _stored_moment(_future_checkin_cutoff_utc())

    def _not_future(value: object) -> bool:
        moment = _stored_moment(value)
        return moment is None or cutoff is None or moment <= cutoff

    # Bản ghi tương lai xa đời cũ chưa phải lịch sử thật: hiện trong
    # mục gần đây là đẩy lượt/thanh toán thật ra khỏi giới hạn hiển thị
    # và báo người chưa tới như đã đến/đã trả/đã mua.
    payments = [
        _localize_times(item, ("paid_at",))
        for item in list_payments(conn)
        if _safe_int_or_none(item.get("member_id")) == member_id
        and _not_future(item.get("paid_at"))
    ]
    # Lượt/mặt biến thể chèn lúc app đang chạy xét theo giá trị thật:
    # JOIN/WHERE nguyên văn làm hồ sơ trống, streak 0, mất lượt mở.
    raw_checkins = _member_checkin_rows(conn, member_id)
    checkin_items = _normalized_checkin_items(conn, [
        dict(item) for item in raw_checkins
        if _not_future(item.get("checkin_at"))])
    for item in checkin_items:
        if item["_out_moment"] is not None and cutoff is not None \
                and item["_out_moment"] > cutoff:
            item["checkout_at"] = None
            item["_out_moment"] = None
            item["_checkout_future"] = True
        item["plan_name"] = _visible_label_or(
            item.get("plan_name"), "Không rõ gói")
    checkin_items.sort(
        key=lambda item: (
            item["_in_moment"]
            or datetime.min.replace(tzinfo=timezone.utc),
            item.get("id") or 0),
        reverse=True)
    checkins = [
        _strip_checkin_hidden(dict(item))
        for item in checkin_items[:30]]
    raw_face_items = [
        item for item in rows_to_dicts(conn.execute(
            "SELECT * FROM face_events"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'",
            (member_id,)).fetchall())
        if _safe_id_or_none(item.get("member_id")) == member_id
        and _not_future(item.get("occurred_at"))]
    member_lookup = _member_lookup_for_ids(conn, {member_id})
    member_row = member_lookup.get(member_id) or {}
    for item in raw_face_items:
        item["member_name"] = member_row.get("full_name", "")
        item["member_code"] = member_row.get("code", "")
        item["member_avatar"] = member_row.get("avatar_path")
    raw_face_items.sort(
        key=lambda item: (
            _stored_moment(item.get("occurred_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            _safe_id_or_none(item.get("id")) or 0),
        reverse=True)
    face_events = [
        _public_face_event(_localize_times(item, ("occurred_at",)))
        for item in raw_face_items[:20]
    ]
    # Lượt đang trong phòng tra riêng: lấy trong 30 lượt gần nhất thì
    # lượt mở cũ bị lượt đóng ghi bù mới hơn đẩy ra, hồ sơ hiện nút
    # Check-in dù người vẫn đang trong phòng.
    open_candidates = [
        item for item in checkin_items
        if item.get("result") == "accepted"
        and item["_out_moment"] is None
        and (item.get("_checkout_future") or _is_open_checkout(
            next((raw.get("checkout_at") for raw in raw_checkins
                  if _safe_id_or_none(raw.get("id")) == item.get("id")),
                 None)))
    ]
    open_checkin = None
    if open_candidates:
        open_item = dict(open_candidates[0])
        open_item["checkout_at"] = None
        open_checkin = _strip_checkin_hidden(open_item)
    month_prefix = today().strftime("%Y-%m")
    by_day: dict[date, dict] = {}
    for item in checkin_items:
        if item.get("result") != "accepted" or item["_in_moment"] is None:
            continue
        if cutoff is not None and item["_in_moment"] > cutoff:
            continue
        day = item["_in_moment"].astimezone().date()
        entry = by_day.setdefault(day, {
            "day": day.isoformat(), "visits": 0,
            "first_in": item["_in_moment"], "last_out": None,
            "has_open": False})
        entry["visits"] += 1
        if item["_in_moment"] < entry["first_in"]:
            entry["first_in"] = item["_in_moment"]
        if item["_out_moment"] is not None and (
                cutoff is None or item["_out_moment"] <= cutoff):
            if entry["last_out"] is None \
                    or item["_out_moment"] > entry["last_out"]:
                entry["last_out"] = item["_out_moment"]
        else:
            entry["has_open"] = True
    attendance_dates = []
    for day in sorted(by_day, reverse=True)[:60]:
        entry = by_day[day]
        attendance_dates.append({
            "day": entry["day"], "visits": entry["visits"],
            "first_in": entry["first_in"].astimezone().strftime(
                "%Y-%m-%d %H:%M:%S"),
            "last_out": (
                entry["last_out"].astimezone().strftime(
                    "%Y-%m-%d %H:%M:%S")
                if entry["last_out"] is not None else None),
            "has_open": bool(entry["has_open"]),
        })
    # Streak tính trên toàn bộ ngày đi tập: attendance_dates chỉ lấy 60
    # ngày gần nhất để hiển thị nên streak dài hơn 60 bị cắt cụt ở 60.
    distinct_days = list(by_day)
    # Ngày bảo lưu là nghỉ có phép: không tính vào streak nhưng cũng không
    # làm đứt streak — streak chỉ đứt ở ngày nghỉ không phép.
    # Mọi cửa sổ bảo lưu (lịch sử vòng 34 + cột cũ), gộp chồng nhau rồi
    # nhảy qua cả quãng thay vì trải từng ngày: bảo lưu rất dài không
    # làm vòng lặp phình theo số ngày.
    excused: list[tuple[date, date]] = []
    for start, end in _freeze_windows(conn, [member_id]).get(member_id, []):
        end = min(end, today())
        if end < start:
            continue
        if excused and start <= excused[-1][1] + timedelta(days=1):
            excused[-1] = (excused[-1][0], max(excused[-1][1], end))
        else:
            excused.append((start, end))

    def _excused_window(day: date) -> tuple[date, date] | None:
        for start, end in excused:
            if start <= day <= end:
                return (start, end)
        return None

    streak = 0
    cursor = today()
    day_set = set(distinct_days)
    if cursor not in day_set and _excused_window(cursor) is None:
        cursor -= timedelta(days=1)
    while True:
        if cursor in day_set:
            streak += 1
            if cursor == date.min:
                break
            cursor -= timedelta(days=1)
            continue
        window = _excused_window(cursor)
        if window is None or window[0] == date.min:
            # Cửa sổ bảo lưu đời cũ từ 0001-01-01: nhảy về trước
            # ngày đầu tiên của lịch tràn OverflowError sập hồ sơ.
            break
        cursor = window[0] - timedelta(days=1)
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
        "sales": _enrich_sale_rows(conn, [
            row for row in conn.execute(
                "SELECT * FROM sales ORDER BY id DESC").fetchall()
            if _safe_id_or_none(row["member_id"]) == member_id
            and _not_future(row["created_at"])
        ][:10]),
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
    live_sub = any(
        item["status"] == "active"
        and _safe_parse_date(item.get("start_date")) is not None
        and (_safe_parse_date(item.get("end_date")) or date.min) >= today()
        for item in _subscription_rows(conn, {member_id}))
    if live_sub:
        raise GymError("Hội viên còn gói đang hoạt động, hủy gói trước khi xóa")
    if int(member.get("debt_vnd") or 0) > 0:
        raise GymError("Hội viên còn công nợ, thu đủ hoặc hủy hóa đơn trước khi xóa")
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    if any(
            (moment := _stored_moment(item.get("checkin_at"))) is not None
            and (cutoff is None or moment <= cutoff)
            for item in _open_checkin_rows(conn, member_id)):
        raise GymError("Hội viên đang trong phòng tập, check-out trước khi xóa")
    # Lịch PT/lớp giờ biến thể (dd-mm-yyyy/toàn giác) so chuỗi SQL
    # nguyên văn không thấy là sắp tới: xóa được hội viên còn lịch.
    # Xét giá trị thật ở Python như các đường PT/lớp vòng 117.
    now_text = _local_now_text()

    def _future_schedule(value: object) -> bool:
        try:
            text = _schedule_text(value, "Thời gian lịch")
        except GymError:
            day = _safe_parse_date(value)
            text = day.isoformat() + " 00:00:00" if day else ""
        return bool(text) and text >= now_text

    future_pt = any(
        _safe_id_or_none(row["member_id"]) == member_id
        and _variant_key(row["status"]) == "scheduled"
        and _future_schedule(row["scheduled_at"])
        for row in conn.execute("SELECT * FROM pt_sessions").fetchall())
    if future_pt:
        raise GymError("Hội viên còn lịch PT sắp tới, hủy lịch trước khi xóa")
    class_starts = {
        _safe_id_or_none(row["id"]): row["starts_at"]
        for row in conn.execute("SELECT * FROM class_sessions").fetchall()}
    future_class = any(
        _safe_id_or_none(row["member_id"]) == member_id
        and _variant_key(row["status"]) != "cancelled"
        and _future_schedule(
            class_starts.get(_safe_id_or_none(row["session_id"])))
        for row in conn.execute("SELECT * FROM class_bookings").fetchall())
    if future_class:
        raise GymError("Hội viên còn đặt chỗ lớp sắp tới, hủy đặt chỗ trước khi xóa")
    conn.execute(
        "UPDATE members SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP,"
        " version = ? WHERE id = ?",
        (_member_next_version(conn, member_id), member_id),
    )
    audit(conn, user_id, "delete_member", f"Xóa hội viên #{member_id} ({member['full_name']})")
    conn.commit()
    return {"ok": True}


@_serialized
def restore_member(conn: sqlite3.Connection, member_id: int, user_id: int | None = None) -> dict:
    if isinstance(member_id, bool) or not isinstance(member_id, int) or abs(member_id) > 10**15:
        raise GymError("Không tìm thấy hội viên đã xóa")
    row = conn.execute(
        "SELECT id, code, phone, deleted_at FROM members WHERE id = ?",
        (member_id,)).fetchone()
    if row is None or not _soft_deleted(row["deleted_at"]):
        raise GymError("Không tìm thấy hội viên đã xóa")
    # SĐT của người đã xóa có thể đã được hội viên mới dùng lại (chỉ mục
    # duy nhất chỉ tính người đang hoạt động): khôi phục lúc này vỡ
    # IntegrityError thô nếu không chặn trước.
    if _phone_in_use(conn, str(row["phone"] or ""), member_id):
        raise GymError("Số điện thoại của hội viên đã xóa đang được hội viên khác sử dụng, không khôi phục được")
    if _face_external_in_use(conn, str(row["code"] or ""), member_id):
        raise GymError("Mã hội viên của hội viên đã xóa trùng mã nhận diện của hội viên khác, không khôi phục được")
    if _member_code_phone_collision(conn, str(row["code"]), str(row["phone"]), member_id):
        raise GymError("Mã hội viên hoặc số điện thoại của hội viên đã xóa trùng mã nhận diện của hội viên khác, không khôi phục được")
    conn.execute(
        "UPDATE members SET deleted_at = NULL, updated_at = CURRENT_TIMESTAMP,"
        " version = ? WHERE id = ?",
        (_member_next_version(conn, member_id), member_id))
    # Mã mặt của người này có thể đã bị người khác lấy trong lúc họ bị xóa
    # (mã của hội viên đã xóa được coi là còn trống): nếu vậy lần quét mã đó
    # sẽ nhận về người nào cũng được (LIMIT 1). Trả mã mặt của họ về mã hội
    # viên — mã này không bao giờ trùng ai nên lần quét sau nhận đúng người.
    enrolled_external = get_face_external_id(conn, member_id)
    enrolled = (
        {"external_member_id": enrolled_external}
        if enrolled_external else None)
    if enrolled is not None and enrolled["external_member_id"] != row["code"]:
        if _face_external_in_use(conn, enrolled["external_member_id"], member_id):
            upsert_face_enrollment(conn, member_id, row["code"], commit=False)
    audit(conn, user_id, "restore_member", f"Hội viên #{member_id} được khôi phục")
    result = get_member(conn, member_id)
    conn.commit()
    return result


def list_plans(conn: sqlite3.Connection) -> list[dict]:
    data = [
        _normalize_plan_data(dict(row))
        for row in conn.execute("SELECT * FROM plans").fetchall()
        if not _soft_deleted(row["deleted_at"])
    ]
    data.sort(key=lambda item: (item["price_vnd"], item["name"].casefold()))
    return data


def _plan_duplicate(
        conn: sqlite3.Connection, months: int,
        sessions: int | None, exclude_id: int | None = None) -> bool:
    return any(
        item["id"] != exclude_id
        and item["duration_months"] == months
        and item["session_limit"] == sessions
        for item in list_plans(conn))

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
    # Tên gói vào nhật ký/hồ sơ/CSV một dòng; ký tự điều khiển (xuống
    # dòng, NUL) lưu nguyên làm vỡ dòng nhật ký và hiển thị như tên
    # hội viên vòng 65. Mô tả vẫn xuống dòng được, chỉ chặn NUL/điều
    # khiển khác.
    if name:
        _validate_visible_label(name, "Tên gói tập")
        if not any(ch.isalnum() for ch in name):
            raise GymError("Tên gói tập không hợp lệ")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS for ch in description):
        raise GymError("Mô tả gói tập không hợp lệ")
    return name or f"{months} tháng"


@_serialized
def create_plan(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    raw_name = _text_value(payload.get("name", ""), "Tên gói tập")
    if raw_name:
        _validate_visible_label(raw_name, "Tên gói tập")
    name = " ".join(unicodedata.normalize("NFKC", raw_name).split())
    price = _parse_int(payload.get("price_vnd", 0), "Giá gói tập không hợp lệ")
    months = _parse_int(payload.get("duration_months", 0), "Thời hạn gói tập không hợp lệ")
    sessions = _optional_int(payload.get("session_limit"))
    description = unicodedata.normalize(
        "NFKC", _text_value(payload.get("description", ""), "Mô tả gói tập")).strip()
    name = _validate_plan_values(name, price, months, sessions, description)
    duplicate = _plan_duplicate(conn, months, sessions)
    if duplicate:
        raise GymError("Đã có gói cùng thời hạn và số buổi, hãy sửa gói cũ thay vì tạo trùng")
    cur = conn.execute(
        """
        INSERT INTO plans(name, price_vnd, duration_months, session_limit, description, is_active)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (name, price, months, sessions, description, _bool_value(payload.get("is_active", True))),
    )
    audit(
        conn, user_id, "create_plan",
        f"Gói {name}: {price:,}đ, {months} tháng".replace(f"{price:,}", f"{price:,}".replace(",", ".")),
    )
    result = get_plan(conn, int(cur.lastrowid))
    conn.commit()
    return result


def get_plan(conn: sqlite3.Connection, plan_id: int) -> dict:
    # bool True == id 1 trong SQLite, số khổng lồ vỡ OverflowError thô.
    plan_id = _parse_int(plan_id, "Không tìm thấy gói tập")
    row = conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
    if row is None or _soft_deleted(row["deleted_at"]):
        raise GymError("Không tìm thấy gói tập")
    return _normalize_plan_data(dict(row))

@_serialized
def update_plan(conn: sqlite3.Connection, plan_id: int, payload: dict, user_id: int | None = None) -> dict:
    current = get_plan(conn, plan_id)
    _check_version(current, payload, "Gói tập")
    raw_row = conn.execute(
        "SELECT * FROM plans WHERE id = ?", (current["id"],)).fetchone()
    raw_current = dict(raw_row) if raw_row is not None else current
    # Sửa từng phần: trường cũ rác đời trước không được chặn sửa trường
    # khác; chỉ trường gửi lên mới parse/kiểm tra, trường còn lại giữ
    # nguyên để quản trị viên sửa dần. Trường cũ còn cứu được (BLOB/
    # toàn giác/nhóm nghìn) thì lấy giá trị thật đã chuẩn hóa: giữ
    # nguyên văn làm _plan_duplicate so int với chuỗi nên tạo trùng
    # thời hạn+buổi được, nhật ký ghi tên dạng b'...' và DB giữ mãi
    # dạng biến thể.
    if "name" in payload:
        raw_name = _text_value(payload.get("name"), "Tên gói tập")
        if raw_name:
            _validate_visible_label(raw_name, "Tên gói tập")
        name = " ".join(unicodedata.normalize("NFKC", raw_name).split())
    elif _clean_visible_text(raw_current["name"]) and len(
            current["name"]) <= 100:
        name = current["name"]
    else:
        name = raw_current["name"]
    if "price_vnd" in payload:
        price = _parse_int(payload.get("price_vnd"), "Giá gói tập không hợp lệ")
    elif 0 < _legacy_stored_int(raw_current["price_vnd"]) <= 10**12:
        price = current["price_vnd"]
    else:
        price = raw_current["price_vnd"]
    if "duration_months" in payload:
        months = _parse_int(payload.get("duration_months"), "Thời hạn gói tập không hợp lệ")
    elif 0 < _legacy_stored_int(raw_current["duration_months"]) <= 600:
        months = current["duration_months"]
    else:
        months = raw_current["duration_months"]
    if "session_limit" in payload:
        sessions = _optional_int(payload.get("session_limit"))
    elif raw_current["session_limit"] in (None, ""):
        sessions = None
    elif 0 < _legacy_stored_int(raw_current["session_limit"]) <= 100000:
        sessions = current["session_limit"]
    else:
        sessions = raw_current["session_limit"]
    if "description" in payload:
        description = unicodedata.normalize(
            "NFKC", _text_value(payload.get("description"), "Mô tả gói tập")).strip()
    elif isinstance(raw_current["description"], (str, bytes, bytearray)) and len(
            current["description"]) <= 1000:
        description = current["description"]
    else:
        description = raw_current["description"]
    if isinstance(price, int) and isinstance(months, int) and (
            sessions is None or isinstance(sessions, int)) and isinstance(name, str) and isinstance(description, str):
        name = _validate_plan_values(name, price, months, sessions, description)
    else:
        if "name" in payload and name:
            _validate_visible_label(name, "Tên gói tập")
            if not any(ch.isalnum() for ch in name) or len(name) > 100:
                raise GymError("Tên gói tập không hợp lệ")
        if "price_vnd" in payload and not (0 < price <= 10**12):
            raise GymError("Giá gói tập không hợp lệ")
        if "duration_months" in payload and not (1 <= months <= 600):
            raise GymError("Thời hạn gói tập không hợp lệ")
        if "session_limit" in payload and sessions is not None and not (1 <= sessions <= 100000):
            raise GymError("Số buổi gói tập không hợp lệ")
        if "description" in payload and (
                len(description) > 1000
                or any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
                       or ch in _INVISIBLE_SCAN_CHARS for ch in description)):
            raise GymError("Mô tả gói tập không hợp lệ")
        if not name and isinstance(months, int):
            name = f"{months} tháng"
    if "duration_months" in payload or "session_limit" in payload:
        duplicate = _plan_duplicate(
            conn, months, sessions, exclude_id=current["id"])
        if duplicate:
            raise GymError("Đã có gói khác cùng thời hạn và số buổi")
    is_active = _bool_value(payload["is_active"]) if "is_active" in payload else current["is_active"]
    conn.execute(
        """
        UPDATE plans SET name = ?, price_vnd = ?, duration_months = ?, session_limit = ?,
            description = ?, is_active = ?, deleted_at = NULL,
            updated_at = CURRENT_TIMESTAMP, version = ?
        WHERE id = ?
        """,
        (name, price, months, sessions, description, is_active,
         current["version"] + 1, current["id"]),
    )
    audit(
        conn, user_id, "update_plan",
        f"Gói {current['name']} -> {name}: "
        f"{current['price_vnd']}đ -> {price}đ, "
        f"{current['duration_months']} -> {months} tháng",
    )
    result = get_plan(conn, int(current["id"]))
    conn.commit()
    return result


@_serialized
def delete_plan(conn: sqlite3.Connection, plan_id: int, user_id: int | None = None) -> dict:
    current = get_plan(conn, plan_id)
    in_use = any(
        item["plan_id"] == current["id"]
        and item["status"] == "active"
        and (_safe_parse_date(item.get("end_date")) or date.min) >= today()
        for item in _subscription_rows(conn))
    if in_use:
        raise GymError("Gói đang có hội viên tập, không xóa được")
    conn.execute(
        "UPDATE plans SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP, "
        "version = ? WHERE id = ?",
        (current["version"] + 1, current["id"]),
    )
    audit(conn, user_id, "delete_plan", f"Gói {current['name']}")
    conn.commit()
    return {"ok": True}


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return _parse_int(value)


def _promotion_benefit_type(value: object) -> str:
    """Loại ưu đãi biến thể hoa/toàn giác/vô hình chèn lúc app đang
    chạy vẫn là loại thật; lạ giữ dạng sạch để form báo không hợp lệ."""
    benefit = _variant_key(value)
    return benefit if benefit in {
        "discount_percent", "discount_fixed", "bonus_days"
    } else _variant_text(value)


def _promotion_applies_to(value: object) -> str:
    applies = _variant_key(value)
    return applies if applies in {
        "all", "new_member", "renewal"} else _variant_text(value)


def _stored_int_or_none(value: object) -> int | None:
    """Số nguyên đã lưu dạng BLOB/toàn giác/nhóm nghìn -> int có dấu;
    rác thật trả None để phân biệt với 0/âm/vượt trần."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float):
        if not value.is_integer():
            return None
        number = int(value)
    else:
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", errors="ignore")
        if not isinstance(value, str):
            return None
        text = unicodedata.normalize("NFKC", value).strip()
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch) not in {"Cf", "Zl", "Zp"})
        if re.fullmatch(r"[+-]?[0-9]+", text):
            number = int(text)
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            number = int(re.sub(r"[.,]", "", text))
        else:
            return None
    return number if abs(number) <= 10**15 else None


def _promotion_values_valid(promotion: dict) -> bool:
    """Số liệu khuyến mại đời cũ còn dùng được không: usage_limit/
    discount_value/bonus_days/plan_id dạng chữ, âm hoặc vượt trần từng
    làm list/best/tự áp dụng vỡ ValueError thô, giảm âm vỡ CHECK hóa
    đơn, tặng ngày âm rút ngắn hạn. Chương trình rác coi như không
    chạy (inactive) tới khi quản trị viên sửa đúng trường đó. Dạng lưu
    còn cứu được (BLOB/toàn giác/nhóm nghìn, loại/đối tượng biến thể)
    chèn lúc app đang chạy vẫn là giá trị thật như migration mở DB."""
    # Dict từng phần (chỉ ngày/is_active) giữ hợp đồng cũ của
    # promotion_status: chỉ xét trường thật sự có mặt.
    benefit = _promotion_benefit_type(promotion.get("benefit_type"))
    if "benefit_type" in promotion and benefit not in {
            "discount_percent", "discount_fixed", "bonus_days"}:
        return False
    if "applies_to" in promotion and _promotion_applies_to(
            promotion.get("applies_to")) not in {
            "all", "new_member", "renewal"}:
        return False
    plan_id = promotion.get("plan_id")
    if plan_id not in (None, ""):
        parsed_plan = _safe_id_or_none(plan_id)
        if parsed_plan is None or parsed_plan <= 0:
            return False
    usage = promotion.get("usage_limit")
    if usage not in (None, ""):
        parsed_usage = _stored_int_or_none(usage)
        # 0 đời cũ nghĩa không giới hạn như best/list vẫn hiểu.
        if parsed_usage is None or not (0 <= parsed_usage <= 1000000):
            return False
    if benefit == "discount_percent" and "discount_value" in promotion:
        value = _stored_int_or_none(promotion.get("discount_value"))
        return value is not None and 1 <= value <= 100
    if benefit == "discount_fixed" and "discount_value" in promotion:
        value = _stored_int_or_none(promotion.get("discount_value"))
        return value is not None and 1 <= value <= 10**12
    if benefit == "bonus_days" and "bonus_days" in promotion:
        value = _stored_int_or_none(promotion.get("bonus_days"))
        return value is not None and 1 <= value <= 3650
    return True


def promotion_status(promotion: dict, on: date | None = None) -> str:
    day = on or today()
    if _soft_deleted(promotion.get("deleted_at")):
        return "deleted"
    if not _legacy_active_value(promotion.get("is_active")):
        return "inactive"
    if promotion.get("values_valid") is False or not _promotion_values_valid(promotion):
        return "inactive"
    start = _safe_parse_date(promotion.get("start_date"))
    end = _safe_parse_date(promotion.get("end_date"))
    if start is None or end is None or end < start:
        # Ngày chạy rác đời cũ: không sập danh sách/dashboard và không
        # tự áp dụng như chương trình đang chạy vô hạn.
        return "inactive"
    if day < start:
        return "upcoming"
    if day > end:
        return "expired"
    return "active"


def _promotion_used_count(
    conn: sqlite3.Connection,
    promotion_id: int,
    on: date | None = None,
    exclude_subscription_id: int | None = None,
    before_subscription_id: int | None = None,
) -> int:
    # Suất usage_limit chỉ giữ bởi gói còn hiệu lực: hủy/đổi nhả suất,
    # gói đã hết hạn ngày cũng nhả (trước đây gói hết hạn giữ suất mãi).
    # Gói xếp hàng tương lai vẫn giữ suất đã đăng ký. Status/ngày/mã
    # biến thể xét theo giá trị thật như đăng ký.
    day = on or today()
    return sum(
        1 for item in _subscription_rows(conn)
        if item["promotion_id"] == promotion_id
        and item["status"] == "active"
        and _safe_parse_date(item.get("start_date")) is not None
        and (_safe_parse_date(item.get("end_date")) or date.min) >= day
        and (exclude_subscription_id is None
             or item["id"] != exclude_subscription_id)
        and (before_subscription_id is None
             or item["id"] < before_subscription_id))

def enrich_promotion(
        promotion: dict, conn: sqlite3.Connection | None = None) -> dict:
    """Khuyến mại raw qua API/đăng ký: deleted_at 'false'/vô hình
    không phải đã xóa, tên/ngày/loại/đối tượng/số liệu biến thể về
    giá trị thật, gói áp dụng xét theo mã đã chuẩn hóa thay vì JOIN
    nguyên văn làm chương trình biến mất hoặc hiện gói đã xóa oan."""
    raw_plan_id = promotion.get("plan_id")
    parsed_plan_id = _safe_id_or_none(raw_plan_id)
    plan_id_valid = raw_plan_id in (None, "") or (
        parsed_plan_id is not None and parsed_plan_id > 0)
    promotion["id"] = _safe_id_or_none(promotion.get("id")) or 0
    promotion["name"] = (
        _clean_visible_text(promotion.get("name"))
        or "Khuyến mại không tên")
    for key in ("start_date", "end_date"):
        if key in promotion:
            promotion[key] = _stored_date_text(promotion.get(key))
    promotion["plan_id"] = (
        parsed_plan_id if parsed_plan_id and parsed_plan_id > 0 else None)
    promotion["benefit_type"] = _promotion_benefit_type(
        promotion.get("benefit_type"))
    promotion["applies_to"] = _promotion_applies_to(
        promotion.get("applies_to"))
    promotion["is_active"] = _legacy_active_value(promotion.get("is_active"))
    # Trạng thái xét trên số liệu gốc trước khi kẹp hiển thị: chương
    # trình rác là inactive dù số hiện ra đã kẹp về khoảng đẹp.
    promotion["values_valid"] = _promotion_values_valid({
        **promotion, "plan_id": raw_plan_id})
    promotion["status"] = promotion_status(promotion)
    promotion["discount_value"] = _legacy_stored_int(
        promotion.get("discount_value"))
    if promotion["benefit_type"] == "discount_percent":
        promotion["discount_value"] = min(promotion["discount_value"], 100)
    promotion["bonus_days"] = min(
        _legacy_stored_int(promotion.get("bonus_days")), 3650)
    limit = _stored_int_or_none(promotion.get("usage_limit"))
    promotion["usage_limit"] = limit if limit and limit > 0 else None
    promotion["deleted_at"] = (
        _canonical_utc_text(promotion.get("deleted_at"))
        if _soft_deleted(promotion.get("deleted_at")) else None)
    promotion["version"] = max(_safe_version(promotion.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in promotion:
            # Giờ biến thể dd-mm-yyyy/toàn giác nguyên văn qua API lệch
            # chuẩn UTC như gói/hội viên vòng 125/126.
            promotion[key] = _canonical_utc_text(promotion.get(key)) or None

    if not plan_id_valid:
        promotion["plan_name"] = "(gói không hợp lệ)"
        promotion["plan_usable"] = False
    elif promotion["plan_id"] is None:
        promotion["plan_name"] = None
        promotion["plan_usable"] = True
    elif "plan_name" in promotion or "plan_is_active" in promotion \
            or "plan_deleted_at" in promotion:
        # Đường gọi cũ truyền sẵn cột JOIN: vẫn xét deleted/is_active
        # theo giá trị thật, tên gói BLOB/toàn giác/vô hình làm sạch.
        deleted = _soft_deleted(promotion.get("plan_deleted_at"))
        plan_name = _clean_visible_text(promotion.get("plan_name"))
        # Gói áp dụng không còn tồn tại (plan_id trỏ vào gói đã bị xóa
        # hẳn): plan_name trống làm giao diện hiện "Tất cả gói" dù
        # chương trình chỉ áp dụng cho một gói đã mất.
        promotion["plan_name"] = (
            f"{plan_name} (đã xóa)" if plan_name and deleted
            else plan_name or "(gói đã xóa)")
        promotion["plan_usable"] = bool(
            plan_name and not deleted and _legacy_active_value(
                promotion.get("plan_is_active")))
    promotion.pop("plan_is_active", None)
    promotion.pop("plan_deleted_at", None)
    if conn is not None or "used_count" in promotion:
        used = (
            _legacy_stored_int(promotion.get("used_count"))
            if "used_count" in promotion
            else _promotion_used_count(conn, int(promotion["id"])))
        promotion["used_count"] = used
        promotion["usage_exhausted"] = bool(
            promotion["usage_limit"]) and used >= promotion["usage_limit"]
    return promotion


@_read_snapshot
def list_promotions(conn: sqlite3.Connection, active_only: bool = False, plan_id: int | None = None) -> list[dict]:
    # Một query UNION cho khuyến mại + gói áp dụng + đăng ký giữ suất:
    # dashboard/chuông gọi list này, tách 3 query làm chuông phình
    # query (test vòng 29), JOIN nguyên văn lại trượt mã biến thể.
    rows = conn.execute(
        f"""
        SELECT 'promotion' AS kind, id, name, start_date, end_date, plan_id,
               benefit_type, discount_value, bonus_days, applies_to,
               usage_limit, is_active, created_at, updated_at, deleted_at,
               version, NULL AS price_vnd, NULL AS duration_months,
               NULL AS session_limit, NULL AS description,
               NULL AS promotion_id, NULL AS status
        FROM promotions
        UNION ALL
        SELECT 'plan', id, name, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
               NULL, is_active, created_at, updated_at, deleted_at, version,
               price_vnd, duration_months, session_limit, description,
               NULL, NULL
        FROM plans
        UNION ALL
        SELECT 'subscription', id, NULL, start_date, end_date, NULL, NULL,
               NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
               NULL, NULL, NULL, NULL, promotion_id, status
        FROM subscriptions
        """).fetchall()
    plans: dict[int, dict] = {}
    used_counts: dict[int, int] = {}
    promotion_rows = []
    day = today()
    for row in rows:
        item = dict(row)
        if item["kind"] == "plan":
            plans[_safe_id_or_none(item["id"]) or 0] = item
        elif item["kind"] == "subscription":
            promotion_id = _safe_id_or_none(item.get("promotion_id"))
            if (
                promotion_id
                and _subscription_status(item.get("status")) == "active"
                and _safe_parse_date(item.get("start_date")) is not None
                and (_safe_parse_date(item.get("end_date")) or date.min) >= day
            ):
                used_counts[promotion_id] = (
                    used_counts.get(promotion_id, 0) + 1)
        else:
            promotion_rows.append(item)
    data = []
    for raw in promotion_rows:
        if _soft_deleted(raw["deleted_at"]):
            continue
        parsed_plan_id = _safe_id_or_none(raw.get("plan_id"))
        plan = plans.get(parsed_plan_id or 0)
        if parsed_plan_id and parsed_plan_id > 0:
            if plan is None:
                raw.update(plan_name=None, plan_is_active=0,
                           plan_deleted_at=None)
            else:
                raw.update(
                    plan_name=_normalize_plan_data(dict(plan))["name"],
                    plan_is_active=plan.get("is_active"),
                    plan_deleted_at=plan.get("deleted_at"))
        raw["used_count"] = used_counts.get(
            _safe_id_or_none(raw.get("id")) or 0, 0)
        data.append(enrich_promotion(raw, conn))
    data.sort(key=lambda item: (
        _safe_parse_date(item.get("start_date")) or date.min,
        item["id"]), reverse=True)
    if active_only:
        data = [item for item in data if item["status"] == "active"]
    if plan_id is not None:
        data = [item for item in data if item["plan_id"] is None
                or item["plan_id"] == plan_id]
    return data


@_read_snapshot
def get_promotion(conn: sqlite3.Connection, promotion_id: int) -> dict:
    # bool True == id 1 trong SQLite, số khổng lồ vỡ OverflowError thô.
    promotion_id = _parse_int(promotion_id, "Không tìm thấy khuyến mại")
    row = conn.execute(
        "SELECT * FROM promotions WHERE id = ?", (promotion_id,)).fetchone()
    if row is None or _soft_deleted(row["deleted_at"]):
        raise GymError("Không tìm thấy khuyến mại")
    raw = dict(row)
    parsed_plan_id = _safe_id_or_none(raw.get("plan_id"))
    if parsed_plan_id and parsed_plan_id > 0:
        plan_row = conn.execute(
            "SELECT * FROM plans WHERE id = ?", (parsed_plan_id,)).fetchone()
        if plan_row is None:
            raw.update(plan_name=None, plan_is_active=0,
                       plan_deleted_at=None)
        else:
            plan = dict(plan_row)
            raw.update(
                plan_name=_normalize_plan_data(dict(plan))["name"],
                plan_is_active=plan.get("is_active"),
                plan_deleted_at=plan.get("deleted_at"))
    return enrich_promotion(raw, conn)


def validate_promotion_payload(conn: sqlite3.Connection, payload: dict, current: dict | None = None) -> dict:
    current = current or {}
    creating = not current
    # Sửa từng phần: trường cũ rác đời trước không được chặn sửa trường
    # khác (như gói CJ1); chỉ trường gửi tường minh mới parse/kiểm tra,
    # trường còn lại giữ nguyên để quản trị viên sửa dần. Chương trình
    # còn trường rác thì promotion_status coi như không chạy.
    if "name" in payload or creating:
        name = _text_value(payload.get("name", ""), "Tên khuyến mại")
        if not name:
            raise GymError("Khuyến mại cần tên chương trình")
        if len(name) > 100:
            raise GymError("Tên khuyến mại quá dài (tối đa 100 ký tự)")
        # Tên vào nhật ký/hồ sơ/CSV một dòng như tên gói/hội viên: ký tự
        # điều khiển chèn được dòng audit giả, tên vô hình/bidi/chỉ dấu
        # tổ hợp hiện thành dòng trống không phân biệt được chương trình.
        _validate_visible_label(name, "Tên khuyến mại")
        name = " ".join(unicodedata.normalize("NFKC", name).split())
        if not any(ch.isalnum() for ch in name) or len(name) > 100:
            raise GymError("Tên khuyến mại không hợp lệ")
    else:
        name = (_clean_visible_text(current.get("name"))
                or "Khuyến mại không tên")
    # Thiếu ngày chạy không tự thành hôm nay (parse_date mặc định hôm nay
    # cho đăng ký gói/chi phí): tạo khuyến mại quên ngày sẽ thành chương
    # trình 1 ngày hôm nay, sửa từng phần gửi null sẽ ghi đè ngày cũ.
    raw_start = payload.get("start_date") or current.get("start_date")
    raw_end = payload.get("end_date") or current.get("end_date")
    if not raw_start or not raw_end:
        raise GymError("Khuyến mại cần ngày bắt đầu và ngày kết thúc")
    def parse_sent_date(raw: object) -> date:
        # Ngày gửi dạng legacy/toàn giác vẫn là ngày thật; ngày không
        # tồn tại parse_date/_safe_parse_date đều từ chối.
        try:
            parsed = parse_date(_variant_text(raw))
        except GymError:
            parsed = _safe_parse_date(raw)
            if parsed is None:
                raise
        if parsed.year < 2000:
            # Gõ nhầm 0206 thay 2026: chương trình thành đã hết hạn từ
            # hàng trăm năm trước, không bao giờ tự áp dụng mà không
            # ai biết (như ngày chi/đo trước 2000 vòng 49).
            raise GymError("Ngày khuyến mại không hợp lệ")
        return parsed

    # Sửa từng phần từng ngày một: ngày còn lại rác đời cũ không chặn
    # sửa ngày kia (hai ngày đều rác thì không sửa được ngày nào
    # trước), chương trình vẫn inactive tới khi cả hai ngày đúng.
    start_sent = creating or bool(payload.get("start_date"))
    end_sent = creating or bool(payload.get("end_date"))
    start = parse_sent_date(raw_start) if start_sent else _safe_parse_date(raw_start)
    end = parse_sent_date(raw_end) if end_sent else _safe_parse_date(raw_end)
    if (start_sent or end_sent) and start is not None \
            and end is not None and end < start:
        raise GymError("Ngày kết thúc khuyến mại phải sau ngày bắt đầu")
    start_text = (
        start.isoformat() if start_sent and start is not None
        else _stored_date_text(raw_start) or raw_start)
    end_text = (
        end.isoformat() if end_sent and end is not None
        else _stored_date_text(raw_end) or raw_end)
    if "plan_id" in payload or creating:
        raw_plan_id = payload.get("plan_id")
        if raw_plan_id in (None, "") or not _variant_text(raw_plan_id):
            plan_id = None
        else:
            plan_id = _safe_id_or_none(raw_plan_id)
            if plan_id is None:
                raise GymError("Số nhập không hợp lệ")
        if plan_id is not None and plan_id != _safe_id_or_none(
                current.get("plan_id")):
            # Giữ nguyên gói áp dụng cũ thì được kể cả khi gói đó đã xóa
            # (sửa tên/ngày chương trình không bị chặn oan); đổi sang gói
            # khác thì gói mới phải tồn tại và chưa xóa.
            get_plan(conn, plan_id)
    else:
        current_plan_id = _safe_id_or_none(current.get("plan_id"))
        plan_id = (
            current_plan_id if current_plan_id and current_plan_id > 0
            else current.get("plan_id"))
    if "benefit_type" in payload or creating:
        benefit_type = _promotion_benefit_type(
            payload.get("benefit_type", "discount_percent"))
        if benefit_type not in {"discount_percent", "discount_fixed", "bonus_days"}:
            raise GymError("Loại khuyến mại không hợp lệ")
    else:
        benefit_type = _promotion_benefit_type(current.get("benefit_type"))
    if "applies_to" in payload or creating:
        applies_to = _promotion_applies_to(payload.get(
            "applies_to",
            "new_member" if benefit_type == "bonus_days" else "all"))
        if applies_to not in {"all", "new_member", "renewal"}:
            raise GymError("Đối tượng áp dụng khuyến mại không hợp lệ")
    else:
        applies_to = _promotion_applies_to(current.get("applies_to"))
    benefit_sent = creating or "benefit_type" in payload
    if benefit_type == "bonus_days":
        if "bonus_days" in payload or benefit_sent:
            bonus_days = _stored_int_or_none(
                payload.get("bonus_days", current.get("bonus_days", 0)) or 0)
            if bonus_days is None:
                raise GymError("Số ngày tặng thêm không hợp lệ")
            if bonus_days <= 0 or bonus_days > 3650:
                raise GymError("Số ngày tặng thêm phải từ 1 đến 3650")
        else:
            bonus_days = _stored_int_or_none(current.get("bonus_days"))
            if bonus_days is None:
                bonus_days = current.get("bonus_days", 0)
        discount_value = (
            0 if benefit_sent or "discount_value" in payload
            else current.get("discount_value", 0))
    elif benefit_type in {"discount_percent", "discount_fixed"}:
        if "discount_value" in payload or benefit_sent:
            discount_value = _stored_int_or_none(
                payload.get("discount_value",
                            current.get("discount_value", 0)) or 0)
            if discount_value is None:
                raise GymError("Giá trị giảm không hợp lệ")
            if benefit_type == "discount_percent":
                if discount_value < 1 or discount_value > 100:
                    raise GymError("Giảm theo phần trăm phải từ 1 đến 100")
            elif discount_value <= 0 or discount_value > 10**12:
                raise GymError("Số tiền giảm phải lớn hơn 0")
        else:
            discount_value = _stored_int_or_none(current.get("discount_value"))
            if discount_value is None:
                discount_value = current.get("discount_value", 0)
        bonus_days = (
            0 if benefit_sent or "bonus_days" in payload
            else current.get("bonus_days", 0))
    else:
        # Loại ưu đãi cũ rác: giữ nguyên số liệu chưa gửi, chương trình
        # inactive; số gửi tường minh để sửa dần phải được lưu, không
        # lặng lẽ bỏ qua rồi báo thành công.
        if "discount_value" in payload:
            discount_value = _stored_int_or_none(
                payload.get("discount_value") or 0)
            if discount_value is None:
                raise GymError("Giá trị giảm không hợp lệ")
        else:
            discount_value = _stored_int_or_none(current.get("discount_value"))
            if discount_value is None:
                discount_value = current.get("discount_value", 0)
        if "bonus_days" in payload:
            bonus_days = _stored_int_or_none(payload.get("bonus_days") or 0)
            if bonus_days is None:
                raise GymError("Số ngày tặng thêm không hợp lệ")
        else:
            bonus_days = _stored_int_or_none(current.get("bonus_days"))
            if bonus_days is None:
                bonus_days = current.get("bonus_days", 0)
    if "usage_limit" in payload or creating:
        raw_usage = payload.get("usage_limit")
        if raw_usage in (None, "") or not _variant_text(raw_usage):
            usage_limit = None
        else:
            usage_limit = _stored_int_or_none(raw_usage)
            if usage_limit is None:
                raise GymError("Số nhập không hợp lệ")
        if usage_limit is not None and (
                usage_limit <= 0 or usage_limit > 1000000):
            raise GymError("Giới hạn sử dụng khuyến mại phải lớn hơn 0")
    else:
        usage_limit = _stored_int_or_none(current.get("usage_limit"))
        if usage_limit is None:
            usage_limit = current.get("usage_limit")
    return {
        "usage_limit": usage_limit,
        "name": name,
        "start_date": start_text,
        "end_date": end_text,
        "plan_id": plan_id,
        "benefit_type": benefit_type,
        "discount_value": discount_value,
        "bonus_days": bonus_days,
        "applies_to": applies_to,
        "is_active": (
            _bool_value(payload["is_active"]) if "is_active" in payload
            else _legacy_active_value(current.get("is_active", 1))),
    }


@_serialized
def create_promotion(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    data = validate_promotion_payload(conn, payload)
    cur = conn.execute(
        """
        INSERT INTO promotions(name, start_date, end_date, plan_id, benefit_type, discount_value, bonus_days, applies_to, is_active, usage_limit)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["bonus_days"], data["applies_to"], data["is_active"], data.get("usage_limit")),
    )
    audit(conn, user_id, "create_promotion", f"Khuyến mại {data['name']}")
    result = get_promotion(conn, int(cur.lastrowid))
    conn.commit()
    return result


@_serialized
def update_promotion(conn: sqlite3.Connection, promotion_id: int, payload: dict, user_id: int | None = None) -> dict:
    current = get_promotion(conn, promotion_id)
    _check_version(current, payload, "Khuyến mại")
    # Dòng gốc chưa chuẩn hóa hiển thị: sửa từng phần giữ nguyên trường
    # cũ rác chưa gửi lên, không lặng lẽ "sửa" thành số đẹp rồi bật lại
    # chương trình (giảm 150% thành 100%, suất rác thành không giới hạn).
    raw = conn.execute(
        "SELECT * FROM promotions WHERE id = ?", (int(current["id"]),)
    ).fetchone()
    data = validate_promotion_payload(
        conn, payload, dict(raw) if raw is not None else current)
    if data["plan_id"] is not None and (
            _safe_int_or_none(data["plan_id"]) is None
            or _safe_int_or_none(data["plan_id"]) <= 0):
        # plan_id rác đời cũ ghi lại nguyên văn vỡ FOREIGN KEY: hạ về
        # NULL kèm tắt chương trình, quản trị viên chọn lại gói + bật
        # lại trong form sửa thay vì chương trình lặng lẽ thành mọi gói.
        data["plan_id"] = None
        data["is_active"] = 0
    # Benefit/applies rác đời cũ giữ nguyên để sửa dần: ghi lại nguyên
    # văn vỡ CHECK của schema mới thành IntegrityError thô, chặn cả
    # sửa tên/số tiền. Chỉ nới CHECK cho đúng câu UPDATE giữ rác này
    # (gửi benefit/applies lạ tường minh đã bị validate chặn trước).
    keep_garbage = (
        data["benefit_type"] not in {
            "discount_percent", "discount_fixed", "bonus_days"}
        or data["applies_to"] not in {"all", "new_member", "renewal"})
    try:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            """
            UPDATE promotions SET name = ?, start_date = ?, end_date = ?, plan_id = ?, benefit_type = ?,
                discount_value = ?, bonus_days = ?, applies_to = ?, is_active = ?, usage_limit = ?,
                deleted_at = NULL, updated_at = CURRENT_TIMESTAMP, version = ?
            WHERE id = ?
            """,
            (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["bonus_days"], data["applies_to"], data["is_active"], data.get("usage_limit"), current["version"] + 1, int(current["id"])),
        )
    finally:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
    audit(conn, user_id, "update_promotion", f"Khuyến mại {data['name']}")
    result = get_promotion(conn, int(current["id"]))
    conn.commit()
    return result


@_serialized
def delete_promotion(conn: sqlite3.Connection, promotion_id: int, user_id: int | None = None) -> dict:
    current = get_promotion(conn, promotion_id)
    # Chương trình benefit/applies rác đời cũ vẫn phải xóa được: UPDATE
    # deleted_at cũng xét CHECK cả dòng nên vỡ IntegrityError thô.
    keep_garbage = (
        current["benefit_type"] not in {
            "discount_percent", "discount_fixed", "bonus_days"}
        or current["applies_to"] not in {"all", "new_member", "renewal"})
    try:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = ON")
        conn.execute(
            "UPDATE promotions SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP, "
            "version = ? WHERE id = ?",
            (current["version"] + 1, int(current["id"])),
        )
    finally:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
    audit(conn, user_id, "delete_promotion", f"Khuyến mại {current['name']}")
    conn.commit()
    return {"ok": True}


def _round_half_up(numerator: int, denominator: int) -> int:
    # Làm tròn nửa lên như Math.round phía giao diện: round() của Python
    # là banker's rounding (2,5 -> 2) làm hóa đơn lệch 1đ so với preview.
    return (2 * numerator + denominator) // (2 * denominator)


def promotion_discount(promotion: dict | None, price_vnd: int) -> int:
    if not promotion:
        return 0
    benefit = _promotion_benefit_type(promotion.get("benefit_type"))
    if benefit == "discount_percent":
        percent = min(_legacy_stored_int(promotion.get("discount_value")), 100)
        return _round_half_up(price_vnd * percent, 100)
    if benefit == "discount_fixed":
        return min(_legacy_stored_int(promotion.get("discount_value")), price_vnd)
    return 0



def promotion_value_for_plan(promotion: dict, plan: dict) -> int:
    price = _legacy_stored_int(plan.get("price_vnd"))
    benefit = _promotion_benefit_type(promotion.get("benefit_type"))
    if benefit == "discount_percent":
        return _round_half_up(
            price * min(_legacy_stored_int(promotion.get("discount_value")), 100), 100)
    if benefit == "discount_fixed":
        return min(_legacy_stored_int(promotion.get("discount_value")), price)
    if benefit != "bonus_days":
        return 0
    months = max(_legacy_stored_int(plan.get("duration_months")) * 30, 1)
    return _round_half_up(
        price * min(_legacy_stored_int(promotion.get("bonus_days")), 3650), months)


def best_promotion(conn: sqlite3.Connection, plan_id: int, member_id: int, registration_date: date | None = None, exclude_subscription_id: int | None = None) -> dict | None:
    """Ưu đãi tốt nhất còn hiệu lực vào ngày đăng ký cho gói và hội viên này."""
    plan = get_plan(conn, plan_id)
    registered_on = registration_date or today()
    previous = _member_previous_count(conn, member_id)
    old_promotion_id = None
    if exclude_subscription_id is not None:
        old = conn.execute(
            "SELECT promotion_id FROM subscriptions WHERE id = ?",
            (exclude_subscription_id,),
        ).fetchone()
        if old is not None:
            old_promotion_id = _safe_id_or_none(old["promotion_id"])
    best = None
    # Giá trị quy đổi có thể làm tròn về 0 (tặng 1 ngày cho gói rẻ/dài,
    # giảm 1% gói 10đ): vẫn là ưu đãi thật và giao diện vẫn chọn, nên
    # chương trình áp dụng được đầu tiên phải thắng kể cả giá trị 0.
    best_value = -1
    for promo in list_promotions(conn):
        if promotion_status(promo, registered_on) != "active":
            continue
        if promo.get("plan_id") is not None and _safe_int_or_none(promo["plan_id"]) != int(plan_id):
            continue
        # Đổi gói tự áp dụng: giữ chính khuyến mại của gói cũ như khi
        # chọn tay (suất của gói cũ sắp nhả, đối tượng người mới vẫn
        # được giữ), không thì đổi gói lặng lẽ mất ưu đãi đang hưởng.
        reusing_own = old_promotion_id is not None and int(promo["id"]) == old_promotion_id
        if promo.get("applies_to") == "new_member" and int(previous) > 0 and not reusing_own:
            continue
        if promo.get("applies_to") == "renewal" and int(previous) == 0:
            continue
        if promo.get("usage_limit"):
            if _promotion_used_count(
                conn, int(promo["id"]), registered_on,
                exclude_subscription_id=exclude_subscription_id,
            ) >= int(promo["usage_limit"]):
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
    exclude_subscription_id: int | None = None,
) -> dict | None:
    if promotion_id in (None, ""):
        return None
    promotion = get_promotion(conn, _parse_int(promotion_id, "Khuyến mại không hợp lệ"))
    # Khuyến mại tính theo ngày đăng ký (ngày lập đăng ký), không theo ngày bắt đầu tập:
    # đăng ký trong đợt khuyến mại rồi bắt đầu tập sau vẫn được hưởng.
    registered_on = registration_date or today()
    if promotion_status(promotion, registered_on) != "active":
        raise GymError("Khuyến mại không còn hiệu lực vào ngày đăng ký")
    if promotion["plan_id"] is not None and _safe_int_or_none(promotion["plan_id"]) != plan_id:
        raise GymError("Khuyến mại không áp dụng cho gói này")
    usage_limit = promotion.get("usage_limit")
    if usage_limit:
        # Đổi gói dùng lại chính khuyến mại của gói cũ: suất của gói cũ
        # sắp nhả ra nên không tính gói cũ vào giới hạn.
        used = _promotion_used_count(
            conn, int(promotion["id"]), registered_on,
            exclude_subscription_id=exclude_subscription_id,
        )
        if used >= int(usage_limit):
            raise GymError("Khuyến mại đã đạt giới hạn số lượng sử dụng")
    applies_to = promotion.get("applies_to") or "all"
    # Đổi gói dùng lại chính khuyến mại của gói cũ (vd tặng ngày cho người
    # mới): hội viên không còn là người mới nữa nhưng đây là giữ nguyên
    # ưu đãi đã được hưởng lúc đăng ký đầu, không phải đăng ký mới.
    reusing_own = False
    if exclude_subscription_id is not None:
        old = conn.execute(
            "SELECT promotion_id FROM subscriptions WHERE id = ?",
            (exclude_subscription_id,),
        ).fetchone()
        reusing_own = bool(old) and _safe_id_or_none(old["promotion_id"]) == _safe_id_or_none(promotion["id"])
    if applies_to != "all" and not reusing_own:
        previous = _member_previous_count(conn, member_id)
        if applies_to == "new_member" and int(previous) > 0:
            raise GymError("Khuyến mại này chỉ áp dụng cho thành viên mới đăng ký lần đầu")
        if applies_to == "renewal" and int(previous) == 0:
            raise GymError("Khuyến mại này chỉ áp dụng cho thành viên gia hạn")
    return promotion


def active_subscription(conn: sqlite3.Connection, member_id: int, on: date | None = None) -> dict | None:
    # Bảo lưu chỉ chặn đúng những ngày cửa sổ bao phủ: quét bù lượt trước
    # ngày bảo lưu (máy mất mạng gửi lại) không bị chặn oan chỉ vì
    # frozen_until nằm ở tương lai, và cửa sổ cũ trong lịch sử vẫn chặn
    # đúng ngày của nó dù cột frozen_* đã bị cửa sổ mới ghi đè.
    day = on or today()
    windows = _freeze_windows_by_subscription(conn)
    candidates = [
        item for item in _subscription_candidates(conn, {member_id})
        if item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.max) <= day
        and (_safe_parse_date(item.get("end_date")) or date.min) >= day
        and not _subscription_frozen_on(item, day, windows)
        and (item["sessions_total"] is None
             or item["sessions_used"] < item["sessions_total"])
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: (
        -_safe_parse_date(item["end_date"]).toordinal(), -item["id"]))
    return candidates[0]


@_read_snapshot
def get_subscription(conn: sqlite3.Connection, subscription_id: int) -> dict:
    subscription_id = _parse_int(subscription_id, "Không tìm thấy đăng ký gói")
    for item in _subscription_candidates(conn):
        if item["id"] == subscription_id:
            return _fill_current_freeze(conn, item)
    raise GymError("Không tìm thấy đăng ký gói")

def _missed_promotion_names(
    conn: sqlite3.Connection,
    member_id: int,
    plan_id: int,
    registration_day: date,
    chosen_promotion_id: int | None,
    exclude_subscription_id: int | None = None,
) -> list[str]:
    """Chương trình hội viên áp dụng được vào ngày đăng ký nhưng không chọn.

    Chụp tại thời điểm đăng ký: sửa/xóa chương trình sau đó (đổi gói áp
    dụng, lùi ngày, đổi đối tượng) không được viết lại dòng khuyến mại
    trong hồ sơ, và chương trình lúc đăng ký chưa áp dụng được thì sửa
    sau cũng không thành "bỏ lỡ".
    """
    previous = _member_previous_count(conn, member_id)
    # Đổi gói chọn rõ không áp dụng: chính chương trình của gói cũ vẫn
    # áp dụng được (giữ suất/đối tượng người mới như CX4) nên hồ sơ
    # phải báo bỏ lỡ, không báo ngày thường.
    old_promotion_id = None
    if exclude_subscription_id is not None:
        old = conn.execute(
            "SELECT promotion_id FROM subscriptions WHERE id = ?",
            (exclude_subscription_id,),
        ).fetchone()
        if old is not None:
            old_promotion_id = _safe_id_or_none(old["promotion_id"])
    missed = []
    for promo in list_promotions(conn):
        if promotion_status(promo, registration_day) != "active":
            continue
        if promo.get("plan_id") is not None and _safe_int_or_none(promo["plan_id"]) != int(plan_id):
            continue
        reusing_own = (
            old_promotion_id is not None
            and int(promo["id"]) == old_promotion_id)
        if promo.get("applies_to") == "new_member" and int(previous) > 0 and not reusing_own:
            continue
        if promo.get("applies_to") == "renewal" and int(previous) == 0:
            continue
        if chosen_promotion_id and int(chosen_promotion_id) == int(promo["id"]):
            continue
        # Chương trình tạo sau lúc đăng ký (dù cùng ngày, lùi ngày chạy
        # về trước) thì lúc đăng ký chưa tồn tại, không phải bỏ lỡ: so
        # instant thật như đường tính động ở list_subscriptions, so
        # ngày thuần thì chương trình tạo chiều nay vẫn thành "bỏ lỡ"
        # cho đăng ký sáng nay. Đăng ký lùi ngày (nội bộ) thì mốc là
        # hết ngày đăng ký đó.
        promo_moment = _stored_moment(promo.get("created_at"))
        if promo_moment is not None:
            if registration_day >= today():
                if promo_moment > datetime.now(timezone.utc):
                    continue
            else:
                next_day = registration_day + timedelta(days=1)
                cutoff = datetime(
                    next_day.year, next_day.month,
                    next_day.day).astimezone(timezone.utc)
                if promo_moment >= cutoff:
                    continue
        if promo.get("usage_limit") and _promotion_used_count(
            conn, int(promo["id"]), registration_day,
            exclude_subscription_id=exclude_subscription_id,
        ) >= int(promo["usage_limit"]):
            continue
        missed.append(promo["name"])
    return missed


@_read_snapshot
def list_subscriptions(conn: sqlite3.Connection, member_id: int | None = None) -> list[dict]:
    if member_id is not None:
        member_id = _parse_int(member_id, "Hội viên không hợp lệ")
        if member_id <= 0:
            # member_id=0 từng bị coi như không lọc, trả đăng ký mọi
            # hội viên thay vì báo lỗi như list_invoices.
            raise GymError("Hội viên không hợp lệ")
    # Đăng ký mồ côi đời cũ vẫn hiện; mã liên kết/status/ngày biến
    # thể chuẩn hóa theo giá trị thật thay vì JOIN/LỌC nguyên văn.
    all_candidates = _subscription_candidates(conn)
    by_id = {item["id"]: item for item in all_candidates}
    data = [
        item for item in all_candidates
        if member_id is None or item["member_id"] == member_id
    ]
    # Sắp xếp theo instant thật: giờ tạo biến thể dd-mm-yyyy so chuỗi
    # nguyên văn đứng sau mọi mốc ISO dù mới hơn.
    data.sort(key=lambda item: (
        _stored_moment(item.get("created_at"))
        or datetime.min.replace(tzinfo=timezone.utc),
        item["id"]), reverse=True)
    # Cửa sổ bảo lưu hiện tại chỉ nằm trong lịch sử cũng phải hiện lên
    # frozen_from/frozen_until cho giao diện.
    windows = _freeze_windows_by_subscription(conn)
    for item in data:
        predecessor = by_id.get(item.get("renewed_from_id") or 0)
        item["renewed_promotion_id"] = (
            predecessor.get("promotion_id") if predecessor else None)
        item["renewed_status"] = (
            predecessor.get("status") if predecessor else None)
        current = [
            window for window in windows.get(item["id"], [])
            if window[0] <= today() <= window[1]]
        if current and str(item.get("frozen_until") or "") < today().isoformat():
            window = max(current, key=lambda value: value[1])
            item["frozen_from"] = window[0].isoformat()
            item["frozen_until"] = window[1].isoformat()
    for item in data:
        renewed_promotion_id = item.pop("renewed_promotion_id", None)
        renewed_status = item.pop("renewed_status", None)
        snapshot = item.pop("missed_promotions_snapshot", None)
        if snapshot is not None:
            if isinstance(snapshot, (bytes, bytearray)):
                snapshot = bytes(snapshot).decode("utf-8", errors="ignore")
            try:
                names = json.loads(snapshot)
            except (TypeError, ValueError):
                names = []
            cleaned: list[str] = []
            if isinstance(names, list):
                for name in names:
                    if not isinstance(name, str):
                        continue
                    # Snapshot đời cũ chứa tên vô hình/xuống dòng/trùng:
                    # hiện nguyên văn là dòng trống hoặc chèn dòng giả
                    # trong hồ sơ.
                    label = _clean_visible_text(name)
                    if label and label not in cleaned:
                        cleaned.append(label)
            item["missed_promotions"] = cleaned
            continue
        # Đăng ký cũ chưa có snapshot: tính động như trước.
        # Ngày đăng ký có chương trình khuyến mại nhưng không được áp dụng?
        # Khuyến mại tính theo NGÀY ĐĂNG KÝ (ngày lập đăng ký, tức ngày địa
        # phương của created_at), không theo ngày bắt đầu tập — giống hệt
        # validate_promotion_for_subscription. Dùng start_date sẽ sai khi
        # gia hạn (đăng ký hôm nay, gói bắt đầu sau khi khuyến mại đã hết)
        # hoặc đăng ký trước khi khuyến mại chạy mà gói bắt đầu trong đợt.
        created_at = str(item.get("created_at") or "")
        # Ngày gói/created_at đời cũ dạng rác không được làm sập hồ sơ:
        # không xác định được ngày đăng ký thì không báo bỏ lỡ khuyến mại.
        registration_day = (
            _safe_parse_date(_local_date_of(created_at)) if created_at else None
        ) or _safe_parse_date(item.get("start_date"))
        if registration_day is None:
            item["missed_promotions"] = []
            continue
        previous = _member_previous_count(
            conn, int(item["member_id"]), int(item["id"]))
        # Đăng ký cũ là gói đổi từ gói trước (gói trước status changed):
        # chính chương trình người mới của gói trước vẫn giữ được khi
        # đổi, bỏ lỡ thì phải báo như snapshot đường mới.
        old_promotion_id = (
            _safe_int_or_none(renewed_promotion_id)
            if renewed_status == "changed" else None)
        missed = []
        for promo in list_promotions(conn):
            if promotion_status(promo, registration_day) != "active":
                continue
            if promo.get("plan_id") is not None and _safe_int_or_none(promo["plan_id"]) != _safe_int_or_none(item["plan_id"]):
                continue
            reusing_own = (
                old_promotion_id is not None
                and _safe_int_or_none(promo["id"]) == old_promotion_id)
            if promo.get("applies_to") == "new_member" and int(previous) > 0 and not reusing_own:
                continue
            if promo.get("applies_to") == "renewal" and int(previous) == 0:
                continue
            if item.get("promotion_id") and _safe_int_or_none(item["promotion_id"]) == _safe_int_or_none(promo["id"]):
                continue
            # Chương trình tạo sau ngày đăng ký (dù lùi ngày chạy về
            # trước) thì lúc đăng ký chưa tồn tại, không phải bỏ lỡ.
            # So instant thật: giờ tạo khuyến mại dd-mm-yyyy so chuỗi
            # nguyên văn nhỏ hơn mốc ISO nên chương trình tạo sau lúc
            # đăng ký vẫn thành "bỏ lỡ".
            promo_moment = _stored_moment(promo.get("created_at"))
            created_moment = _stored_moment(created_at)
            if (promo_moment is not None and created_moment is not None
                    and promo_moment > created_moment):
                continue
            # Suất đã hết bởi các đăng ký trước đó thì hội viên này
            # không áp dụng được, không phải "có mà chưa áp dụng".
            if promo.get("usage_limit") and _safe_int_or_none(promo["id"]) is not None and _promotion_used_count(
                conn, int(promo["id"]), registration_day,
                before_subscription_id=int(item["id"]),
            ) >= int(promo["usage_limit"]):
                continue
            missed.append(promo["name"])
        item["missed_promotions"] = missed
    return data


@_serialized
def create_subscription(conn: sqlite3.Connection, payload: dict, renewed_from_id: int | None = None, created_by: int | None = None, queue_after_existing: bool = True, exclude_promotion_subscription_id: int | None = None, commit: bool = True) -> dict:
    member_id = _parse_int(payload.get("member_id", 0), "Hội viên không hợp lệ")
    plan_id = _parse_int(payload.get("plan_id", 0), "Gói tập không hợp lệ")
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    plan = get_plan(conn, plan_id)
    if not plan["is_active"]:
        raise GymError("Gói tập đang ngừng bán")
    raw_plan_row = conn.execute(
        "SELECT price_vnd, duration_months, session_limit FROM plans"
        " WHERE id = ?", (plan_id,)).fetchone()
    if raw_plan_row is not None:
        # Biến thể còn cứu được (BLOB/toàn giác) đã chuẩn hóa ở
        # get_plan; số rác thật không được lặng lẽ thành 1 tháng/
        # không giới hạn buổi khi đăng ký.
        if _legacy_stored_int(raw_plan_row["price_vnd"]) <= 0:
            raise GymError("Giá gói tập không hợp lệ")
        if _legacy_stored_int(raw_plan_row["duration_months"]) <= 0:
            raise GymError("Thời hạn gói tập không hợp lệ")
        raw_sessions = raw_plan_row["session_limit"]
        if raw_sessions not in (None, "") and _legacy_stored_int(
                raw_sessions) <= 0:
            raise GymError("Số buổi gói tập không hợp lệ")
    # Số liệu gói đời cũ rác: báo lỗi nghiệp vụ thay vì vỡ ValueError
    # thô giữa chừng đăng ký/gia hạn/đổi gói.
    plan_price = _parse_int(plan.get("price_vnd"), "Giá gói tập không hợp lệ")
    plan_months = _parse_int(plan.get("duration_months"), "Thời hạn gói tập không hợp lệ")
    plan_sessions = _optional_int(plan.get("session_limit"))
    if not (0 < plan_price <= 10**12):
        raise GymError("Giá gói tập không hợp lệ")
    if not (1 <= plan_months <= 600):
        raise GymError("Thời hạn gói tập không hợp lệ")
    if plan_sessions is not None and not (1 <= plan_sessions <= 100000):
        raise GymError("Số buổi gói tập không hợp lệ")
    registration_date = parse_date(payload.get("registration_date")) if payload.get("registration_date") else None
    # Không chọn khuyến mại thì tự áp dụng ưu đãi tốt nhất đang chạy (thêm hội viên
    # mới chọn gói là tự được hưởng). Chỉ khi người làm chọn rõ "Không áp dụng"
    # (gửi promotion_id = null) thì mới không áp dụng.
    if "promotion_id" not in payload:
        best = best_promotion(
            conn, plan_id, member_id, registration_date,
            exclude_subscription_id=exclude_promotion_subscription_id)
        payload = {**payload, "promotion_id": best["id"] if best else None}
    promotion = validate_promotion_for_subscription(conn, payload.get("promotion_id"), plan_id, member_id, registration_date, exclude_subscription_id=exclude_promotion_subscription_id)
    missed_snapshot = json.dumps(
        _missed_promotion_names(
            conn, member_id, plan_id, registration_date or today(),
            int(promotion["id"]) if promotion else None,
            exclude_subscription_id=exclude_promotion_subscription_id,
        ),
        ensure_ascii=False,
    )
    start = parse_date(payload.get("start_date"))
    if start.year < 2000:
        # Gõ nhầm 0206 thay 2026: gói hết hạn ngay, hóa đơn vẫn ghi nợ
        # thật cho một gói không tập được ngày nào.
        raise GymError("Ngày bắt đầu gói tập không hợp lệ")
    bonus_days = (min(_safe_nonnegative_int(promotion.get("bonus_days")), 3650)
                  if promotion and promotion["benefit_type"] == "bonus_days" else 0)
    end = _subscription_end_or_error(start, plan_months, bonus_days)
    # Mua thêm khi gói cũ còn hạn: gói mới xếp hàng bắt đầu sau khi mọi gói chồng chéo kết thúc.
    # Đổi gói thì gói mới thay gói hiện tại chạy từ hôm nay, chuỗi xếp hàng
    # phía sau dời ra sau gói mới (change_subscription lo phần dời).
    while queue_after_existing:
        overlap_ends = [
            _safe_parse_date(item.get("end_date"))
            for item in _subscription_rows(conn, {member_id})
            if item["status"] == "active"
            and (_safe_parse_date(item.get("start_date")) or date.max) <= end
            and (_safe_parse_date(item.get("end_date")) or date.min) >= start
        ]
        overlap_ends = [value for value in overlap_ends if value is not None]
        if not overlap_ends:
            break
        try:
            start = max(overlap_ends) + timedelta(days=1)
        except OverflowError as exc:
            raise GymError("Thời hạn gói tập không hợp lệ") from exc
        end = _subscription_end_or_error(start, plan_months, bonus_days)
    price = plan_price
    extra_discount = _parse_int(payload.get("extra_discount_vnd", 0) or 0, "Số tiền trừ không hợp lệ")
    if extra_discount < 0:
        raise GymError("Số tiền trừ không hợp lệ")
    promo_discount = promotion_discount(promotion, price)
    discount = min(promo_discount + extra_discount, price)
    # Phần credit đổi gói thật sự được trừ (kẹp theo giá sau khuyến mại):
    # discount_vnd gộp cả khuyến mại lẫn credit, không tách riêng thì
    # đổi gói lần hai/hủy sau đổi tính giá trị trên giá ròng đã trừ credit
    # một lần rồi, mất/thừa đúng phần credit.
    credit_vnd = max(discount - promo_discount, 0)
    invoice_status = "paid" if price - discount <= 0 else "unpaid"
    notes = []
    if promotion:
        notes.append(f"Khuyến mại: {promotion['name']}")
    if extra_discount:
        notes.append(f"Trừ giá trị gói cũ còn lại: {extra_discount:,}đ".replace(",", "."))
    try:
        cur = conn.execute(
            """
            INSERT INTO subscriptions(member_id, plan_id, promotion_id, promotion_name_snapshot, plan_name_snapshot, missed_promotions_snapshot, start_date, end_date, sessions_total, renewed_from_id, bonus_days_applied)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, plan_id, promotion["id"] if promotion else None, promotion["name"] if promotion else "", plan["name"], missed_snapshot, start.isoformat(), end.isoformat(), plan_sessions, renewed_from_id, bonus_days),
        )
        subscription_id = int(cur.lastrowid)
        inv_cur = conn.execute(
            """
            INSERT INTO invoices(member_id, subscription_id, promotion_id, promotion_name_snapshot, total_vnd, discount_vnd, credit_vnd, status, note, due_date)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, subscription_id, promotion["id"] if promotion else None, promotion["name"] if promotion else "", price, discount, credit_vnd, invoice_status, "; ".join(notes), max(today() + timedelta(days=7), start).isoformat()),
        )
        conn.execute("UPDATE invoices SET code = ? WHERE id = ?", (f"HD{int(inv_cur.lastrowid):06d}", int(inv_cur.lastrowid)))
        if created_by is not None:
            audit(conn, created_by, "create_subscription", f"Đăng ký gói {plan['name']} cho hội viên #{member_id}")
        result = get_subscription(conn, subscription_id)
        if commit:
            conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result


def _has_active_renewal(
    conn: sqlite3.Connection, subscription_id: int, member_id: int
) -> bool:
    """Gói đã có gia hạn còn hiệu lực cho chính hội viên này chưa.

    Gói gia hạn bị chuyển nhượng sang người khác thì không còn chặn
    người bán gia hạn lại; gói gia hạn bị đổi gói thì gói thay thế
    (renewed_from gói gia hạn) vẫn là gia hạn của gói gốc, không được
    gia hạn gói gốc thêm một gói nữa chồng chuỗi."""
    stack = [subscription_id]
    visited: set[int] = set()
    while stack:
        current_id = stack.pop()
        if current_id in visited:
            continue
        visited.add(current_id)
        for row in _subscription_rows(conn):
            if row["renewed_from_id"] != current_id:
                continue
            if row["member_id"] != member_id:
                continue
            if row["status"] == "active":
                return True
            if row["status"] == "changed":
                stack.append(row["id"])
    return False


@_serialized
def renew_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription_id = _parse_int(subscription_id, "Không tìm thấy đăng ký gói")
    old = get_subscription(conn, subscription_id)
    if old["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã hủy/đổi, hãy đăng ký gói mới thay vì gia hạn")
    close_stale_open_checkin(conn, int(old["member_id"]))
    # Gói này đã có gói gia hạn xếp hàng thì không gia hạn nữa — bấm 2 lần
    # (hoặc 2 người cùng bấm) không được tạo 2 gói + 2 hóa đơn. Muốn gia hạn
    # tiếp thì gia hạn gói mới xếp hàng sau.
    if _has_active_renewal(conn, subscription_id, int(old["member_id"])):
        raise GymError("Gói này đã được gia hạn rồi, hãy gia hạn gói mới xếp hàng sau")
    old_end = parse_date(old["end_date"])
    try:
        start = max(today(), old_end + timedelta(days=1)) if old["status"] == "active" and old_end >= today() else today()
    except OverflowError as exc:
        raise GymError("Thời hạn gói tập không hợp lệ") from exc
    raw_plan_id = payload.get("plan_id")
    if raw_plan_id in (None, ""):
        renew_plan_id = int(old["plan_id"])
    else:
        renew_plan_id = _parse_int(raw_plan_id, "Gói tập không hợp lệ")
        if renew_plan_id <= 0:
            raise GymError("Gói tập không hợp lệ")
    # Không gửi promotion_id thì để create_subscription tự áp dụng ưu đãi
    # tốt nhất như đăng ký mới; gửi null rõ ràng mới là "Không áp dụng".
    renew_payload = {"member_id": old["member_id"], "plan_id": renew_plan_id, "start_date": start.isoformat()}
    if "promotion_id" in payload:
        renew_payload["promotion_id"] = payload.get("promotion_id")
    return create_subscription(
        conn,
        renew_payload,
        renewed_from_id=subscription_id,
        created_by=user_id,
    )


@_serialized
def change_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription_id = _parse_int(subscription_id, "Không tìm thấy đăng ký gói")
    old = get_subscription(conn, subscription_id)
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
    if "promotion_id" in payload:
        validate_promotion_for_subscription(
            conn, payload.get("promotion_id"), new_plan_id, int(old["member_id"]),
            exclude_subscription_id=subscription_id,
        )
    close_stale_open_checkin(conn, int(old["member_id"]))
    # Đổi gói: trừ giá trị phần chưa dùng của gói cũ vào hóa đơn gói mới.
    credit = 0
    invoices = _invoices_for_subscriptions(conn, [subscription_id])
    invoice = max(invoices, key=lambda item: item["id"], default=None)
    if invoice is not None and old["status"] == "active" and not _invoice_cancelled(invoice["status"]):
        # Hóa đơn đã hủy (đã hoàn/đã quyết toán) mà vẫn cấp credit giá
        # trị chưa dùng là trừ tiền hai lần vào hóa đơn gói mới.
        credit = _subscription_remaining_value(conn, old)
    yesterday = today() - timedelta(days=1)
    old_start = parse_date(old["start_date"])
    old_end = parse_date(old["end_date"])
    # Gói xếp hàng chưa bắt đầu giữ nguyên khoảng ngày gốc; gói bắt đầu
    # hôm nay kết thúc hôm nay. Không ghi end_date trước start_date.
    changed_end = old_end if old_start > yesterday else max(old_start, min(old_end, yesterday))
    conn.execute(
        "UPDATE subscriptions SET status = 'changed', end_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (changed_end.isoformat(), subscription_id),
    )
    audit(conn, user_id, "change_subscription", f"Đổi gói #{subscription_id} sang gói #{new_plan_id}, trừ {credit}đ giá trị chưa dùng")
    # Gói cũ đã bắt đầu: gói mới thay thế chạy từ hôm nay. Gói cũ xếp
    # hàng chưa bắt đầu: gói mới giữ đúng vị trí của gói cũ trong chuỗi,
    # không xếp sau cả chuỗi phía sau. Chuỗi xếp hàng phía sau dời theo
    # thời lượng gói mới (dài hơn thì dời ra, ngắn hơn thì kéo về).
    replaces_started = old_start <= today()
    try:
        change_payload = {
            "member_id": old["member_id"],
            "plan_id": new_plan_id,
            "start_date": (today() if replaces_started else old_start).isoformat(),
            "extra_discount_vnd": credit,
        }
        if "promotion_id" in payload:
            change_payload["promotion_id"] = payload.get("promotion_id")
        new_sub = create_subscription(
            conn,
            change_payload,
            renewed_from_id=subscription_id,
            created_by=user_id,
            # Gói cũ đã hết hạn mà gói gia hạn đang chạy: gói thay thế
            # xếp hàng sau gói đang chạy, không chạy chồng hôm nay.
            queue_after_existing=old_end < today(),
            exclude_promotion_subscription_id=subscription_id,
            commit=False,
        )
        _adjust_queued_after_change(
            conn, int(old["member_id"]), int(new_sub["id"]),
            parse_date(new_sub["end_date"]), old_end,
        )
        result = get_subscription(conn, int(new_sub["id"]))
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise


def get_invoice(conn: sqlite3.Connection, invoice_id: int) -> dict:
    # bool True == id 1 trong SQLite, số khổng lồ vỡ OverflowError thô.
    invoice_id = _parse_int(invoice_id, "Không tìm thấy hóa đơn")
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn")
    return _normalize_invoice_data(dict(row), _invoice_ledger(conn))


def invoice_debt(invoice: dict) -> int:
    # Hóa đơn đã hủy không còn công nợ: phần chưa trả bị hủy theo gói,
    # phần đã trả đã hoàn/trừ vào paid_vnd lúc hủy. Tính nợ cho hóa đơn
    # hủy thì giao diện hiện nút Thu tiền + mã QR cho hóa đơn không thu
    # được nữa, lệch với nợ hội viên/chuông (vốn loại hóa đơn hủy).
    # Số tiền biến thể BLOB/toàn giác/nhóm nghìn là tiền thật như
    # migration mở DB, không thành 0 làm mất công nợ.
    if _invoice_cancelled(invoice.get("status")):
        return 0
    total = _legacy_stored_int(invoice.get("total_vnd"))
    discount = min(_legacy_stored_int(invoice.get("discount_vnd")), total)
    return max(total - discount
               - _legacy_stored_int(invoice.get("paid_vnd")), 0)


@_read_snapshot
def list_invoices(conn: sqlite3.Connection, member_id: int | None = None) -> list[dict]:
    if member_id is not None:
        member_id = _parse_int(member_id, "Hội viên không hợp lệ")
        if member_id <= 0:
            # member_id=0 trước đây bị coi như không lọc, trả toàn bộ
            # hóa đơn của mọi hội viên thay vì báo lỗi.
            raise GymError("Hội viên không hợp lệ")
    # JOIN nguyên văn không khớp mã liên kết BLOB/toàn giác chèn lúc
    # app đang chạy: map hội viên/gói/khuyến mại/đăng ký theo mã đã
    # chuẩn hóa như các vòng gói/khuyến mại trước.
    members = {}
    plans = {}
    promotions = {}
    subscriptions = {}
    for row in conn.execute(
            """
            SELECT 'member' AS kind, id, full_name, code, avatar_path,
                   NULL AS name, NULL AS plan_id,
                   NULL AS plan_name_snapshot
            FROM members
            UNION ALL
            SELECT 'plan', id, NULL, NULL, NULL, name, NULL, NULL
            FROM plans
            UNION ALL
            SELECT 'promotion', id, NULL, NULL, NULL, name, NULL, NULL
            FROM promotions
            UNION ALL
            SELECT 'subscription', id, NULL, NULL, NULL, NULL, plan_id,
                   plan_name_snapshot
            FROM subscriptions
            """).fetchall():
        item = dict(row)
        kind = item.pop("kind")
        key = _safe_id_or_none(item.get("id")) or 0
        {"member": members, "plan": plans, "promotion": promotions,
         "subscription": subscriptions}[kind][key] = item
    # Ngày thanh toán tương lai xa chưa phải lần trả thật: biên nhận/
    # hồ sơ không hiện ngày chưa tới (ân hạn lệch đồng hồ 10 phút).
    # Phiếu thu mã/giờ biến thể vẫn là lần trả thật.
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    paid_moments: dict[int, list[datetime]] = {}
    for row in conn.execute(
            "SELECT invoice_id, paid_at FROM payments").fetchall():
        payment_invoice_id = _safe_id_or_none(row["invoice_id"]) or 0
        moment = _stored_moment(row["paid_at"])
        if moment is not None and (cutoff is None or moment <= cutoff):
            paid_moments.setdefault(payment_invoice_id, []).append(moment)
    data = []
    today_iso = today().isoformat()
    ledger = _invoice_ledger(conn)
    for row in conn.execute("SELECT * FROM invoices").fetchall():
        item = _normalize_invoice_data(dict(row), ledger)
        if member_id is not None and item.get("member_id") != member_id:
            continue
        member = members.get(item.get("member_id") or 0) or {}
        subscription = subscriptions.get(
            item.get("subscription_id") or 0) or {}
        plan = plans.get(
            _safe_id_or_none(subscription.get("plan_id")) or 0) or {}
        promotion = promotions.get(item.get("promotion_id") or 0) or {}
        item["member_name"] = _clean_visible_text(member.get("full_name"))
        item["member_code"] = _clean_visible_text(member.get("code"))
        item["member_avatar"] = _variant_text(
            member.get("avatar_path")) or None
        # Snapshot chỉ ký tự vô hình thành dòng trống trên bảng/biên
        # nhận: rơi về tên gói/khuyến mại thật.
        item["plan_name"] = _visible_label_or(
            subscription.get("plan_name_snapshot"),
            _clean_visible_text(plan.get("name")))
        item["promotion_name"] = _visible_label_or(
            item.get("promotion_name_snapshot"),
            _clean_visible_text(promotion.get("name"))) or None
        item["debt_vnd"] = invoice_debt(item)
        moments = paid_moments.get(item["id"], [])
        item["last_paid_at"] = (
            max(moments).strftime("%Y-%m-%d %H:%M:%S") if moments else None)
        item["first_paid_at"] = (
            min(moments).strftime("%Y-%m-%d %H:%M:%S") if moments else None)
        # paid_at lưu UTC; biên nhận/hồ sơ cắt 10 ký tự đầu làm ngày thanh
        # toán nên phải đổi về giờ địa phương trước (00:30 giờ VN là 17:30
        # UTC hôm trước, không đổi thì biên nhận lệch ngày).
        _localize_times(item, ("last_paid_at", "first_paid_at"))
        due_day = _safe_parse_date(item.get("due_date"))
        item["overdue"] = bool(
            item["debt_vnd"] > 0 and due_day is not None
            and due_day.isoformat() < today_iso
            and not _invoice_cancelled(item["status"]))
        data.append(item)
    data.sort(
        key=lambda item: (
            _stored_moment(item.get("issued_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            item["id"]),
        reverse=True)
    return data


@_serialized
def record_payment(conn: sqlite3.Connection, payload: dict, received_by: int | None = None, *, commit: bool = True) -> dict:
    invoice_id = _parse_int(payload.get("invoice_id", 0), "Hóa đơn không hợp lệ")
    amount = _parse_int(payload.get("amount_vnd", 0), "Số tiền thanh toán không hợp lệ")
    method = _canonical_method(_text_value(
        payload.get("method", "cash"), "Phương thức thanh toán"))
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán chỉ gồm tiền mặt hoặc chuyển khoản")
    note = _text_value(payload.get("note", ""), "Ghi chú")
    if len(note) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")
    _validate_money_text(note, "Ghi chú")
    # Ghi chú dạng hệ thống SePay ("SePay", "SePay #mã", "SePay giờ chuyển")
    # là khóa chống trùng của khoản tự động: thu tay ghi đúng dạng đó thì
    # khoản SePay thật về sau bị coi là trùng và không ghi nữa. Chỉ đường
    # tự động (received_by None) mới được dùng ghi chú này.
    canonical_note = _canonical_sepay_note(note)
    if received_by is not None and (
        canonical_note == "SePay" or canonical_note.startswith("SePay #")
        or re.fullmatch(
            r"SePay \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", canonical_note)
    ):
        raise GymError("Ghi chú dạng SePay dành cho khoản thu tự động, nhập ghi chú khác")
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn")
    invoice = _normalize_invoice_data(dict(row), _invoice_ledger(conn))
    if _invoice_cancelled(invoice["status"]):
        raise GymError("Hóa đơn đã hủy, không thu tiền được")
    debt = invoice_debt(invoice)
    if amount <= 0 or amount > debt:
        raise GymError("Số tiền thanh toán phải lớn hơn 0 và không vượt quá công nợ")
    cur = conn.execute(
        "INSERT INTO payments(invoice_id, amount_vnd, method, received_by, note) VALUES (?, ?, ?, ?, ?)",
        (invoice_id, amount, method, received_by, note),
    )
    new_paid = invoice["paid_vnd"] + amount
    new_debt = invoice["total_vnd"] - invoice["discount_vnd"] - new_paid
    status = "paid" if new_debt <= 0 else "partial"
    conn.execute("UPDATE invoices SET paid_vnd = ?, status = ? WHERE id = ?", (new_paid, status, invoice_id))
    if received_by is not None:
        audit(conn, received_by, "record_payment", f"Thu {amount:,}đ hóa đơn {invoice['code']}".replace(",", "."))
    row = conn.execute("SELECT * FROM payments WHERE id = ?", (int(cur.lastrowid),)).fetchone()
    result = _normalize_payment_data(dict(row))
    if commit:
        conn.commit()
    return result


@_read_snapshot
def list_payments(conn: sqlite3.Connection) -> list[dict]:
    # JOIN nguyên văn không khớp invoice_id/member_id BLOB/toàn giác:
    # map hóa đơn/hội viên theo mã đã chuẩn hóa.
    invoices = {}
    members = {}
    for row in conn.execute(
            """
            SELECT 'invoice' AS kind, id, member_id, code, status,
                   NULL AS full_name, NULL AS member_code,
                   NULL AS avatar_path
            FROM invoices
            UNION ALL
            SELECT 'member', id, NULL, NULL, NULL, full_name, code,
                   avatar_path
            FROM members
            """).fetchall():
        item = dict(row)
        kind = item.pop("kind")
        key = _safe_id_or_none(item.get("id")) or 0
        if kind == "invoice":
            member_value = _safe_id_or_none(item.get("member_id"))
            invoices[key] = {
                "member_id": member_value if member_value and member_value > 0 else None,
                "code": _canonical_invoice_code(item.get("code"), key),
                "status": _invoice_status(item.get("status")),
            }
        else:
            members[key] = item
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    data = []
    for row in conn.execute("SELECT * FROM payments").fetchall():
        item = _normalize_payment_data(dict(row))
        invoice = invoices.get(item.get("invoice_id") or 0) or {}
        member_id = invoice.get("member_id")
        member = members.get(member_id or 0) or {}
        item["member_id"] = member_id
        item["invoice_code"] = invoice.get("code") or ""
        item["invoice_status"] = invoice.get("status") or ""
        item["member_name"] = _clean_visible_text(member.get("full_name"))
        item["member_code"] = _clean_visible_text(member.get("member_code"))
        item["member_avatar"] = _variant_text(
            member.get("avatar_path")) or None
        data.append(item)

    def sort_key(item: dict):
        moment = _stored_moment(item.get("paid_at"))
        valid = moment is not None and (
            cutoff is None or moment <= cutoff)
        return (
            1 if valid else 0,
            moment or datetime.min.replace(tzinfo=timezone.utc),
            item["id"])

    data.sort(key=sort_key, reverse=True)
    return data


def close_stale_open_checkin(
    conn: sqlite3.Connection,
    member_id: int,
    event_day: date | None = None,
    event_moment: datetime | None = None,
) -> None:
    """Hội viên quên check-out hôm trước: tự đóng lượt cũ cuối ngày đó để hôm nay check-in mới.

    Có giờ ân hạn 30 phút: lượt vào cách đây chưa tới 30 phút mà vô tình qua
    nửa đêm (vào 23:58, quét ra 00:01) thì không coi là "quên hôm trước" —
    quét mặt phải check-out lượt đó chứ không mở lượt mới.
    """
    day = (event_day or today()).isoformat()
    rows = [
        item for item in _open_checkin_rows(conn, member_id)
        if (moment := _stored_moment(item.get("checkin_at"))) is not None
        and moment.astimezone().date().isoformat() < day
    ]
    rows.sort(key=lambda item: _safe_id_or_none(item.get("id")) or 0)
    # Dữ liệu cũ có thể sót nhiều lượt mở quên check-out: chỉ đóng lượt
    # mới nhất thì lượt cũ còn "đang trong phòng" vĩnh viễn và chặn mọi
    # check-in sau. Đóng từng lượt theo cuối ngày của chính lượt đó.
    reference = event_moment or _now_local()
    for row in rows:
        # Ân hạn tính theo giờ sự kiện đang xử lý, không theo giờ máy lúc
        # ghi bù: lượt tay ghi bù 00:01 cho lượt vào 23:58 hôm trước mà xét
        # theo "bây giờ" (sáng hôm sau) thì đóng lượt cũ mở lượt mới oan.
        # So theo instant UTC để giờ lặp DST không làm ân hạn sai 1 giờ.
        checkin_utc = _stored_moment(row.get("checkin_at"))
        if checkin_utc is not None and (
            _moment_instant(reference) - checkin_utc
        ).total_seconds() < 1800:
            continue
        # Cuối ngày địa phương của lượt cũ, lưu theo UTC như mọi mốc khác để
        # lúc đọc đổi về vẫn là 23:59:59 ngày đó (trước đây lưu thẳng giờ địa
        # phương nên sau khi thêm chiều đọc đổi UTC→địa phương thì lệch +7h).
        local_day = checkin_utc.astimezone().date().isoformat()
        checkout_utc = _to_utc_text(f"{local_day} 23:59:59")
        note = _clean_visible_text(row.get("note"))
        conn.execute(
            "UPDATE checkins SET checkout_at = ?, note = ? WHERE id = ?",
            (checkout_utc,
             (note + " Tự đóng do quên check-out").strip(),
             _safe_id_or_none(row.get("id"))),
        )
    # Không commit tại đây: đóng lượt stale là một phần của thao tác gọi
    # nó (gia hạn/check-in/hủy...), commit giữa chừng nhả khóa ghi cho
    # tiến trình kia cùng qua kiểm tra phía sau.


def subscription_block_reason(conn: sqlite3.Connection, member_id: int, event_day: date | None = None) -> str:
    day = event_day or today()
    rows = [
        item for item in _subscription_rows(conn, {member_id})
        if item["status"] == "active"
        and _safe_parse_date(item.get("start_date")) is not None
        and _safe_parse_date(item.get("end_date")) is not None
    ]
    windows = _freeze_windows_by_subscription(conn)
    frozen_until_values = []
    for item in rows:
        frozen_from = _safe_parse_date(item.get("frozen_from"))
        frozen_until = _safe_parse_date(item.get("frozen_until"))
        if frozen_until is not None and frozen_until >= day and (
                frozen_from is None or frozen_from <= day):
            frozen_until_values.append(frozen_until)
        frozen_until_values.extend(
            end for start, end in windows.get(item["id"], [])
            if start <= day <= end)
    if frozen_until_values:
        return f"Gói đang bảo lưu đến {max(frozen_until_values).isoformat()}"
    if any(
            _safe_parse_date(item["start_date"]) <= day
            <= _safe_parse_date(item["end_date"])
            and item["sessions_total"] is not None
            and item["sessions_used"] >= item["sessions_total"]
            for item in rows):
        return "Đã hết buổi tập trong gói"
    future = [
        _safe_parse_date(item["start_date"]) for item in rows
        if _safe_parse_date(item["start_date"]) > day]
    if future:
        return f"Gói bắt đầu từ {min(future).isoformat()}, chưa tới ngày tập"
    expired = [
        _safe_parse_date(item["end_date"]) for item in rows
        if _safe_parse_date(item["end_date"]) < day]
    if expired:
        return f"Gói đã hết hạn ngày {max(expired).isoformat()}"
    trial = conn.execute("SELECT trial_until FROM members WHERE id = ?", (member_id,)).fetchone()
    trial_day = _safe_parse_date(trial["trial_until"]) if trial else None
    if trial_day is not None and trial_day < day:
        return f"Đã hết hạn tập thử ngày {trial_day.isoformat()}, cần đăng ký gói"
    return "Hội viên chưa đăng ký gói tập"

@_serialized
def check_in(conn: sqlite3.Connection, payload: dict, user_id: int | None = None, *, commit: bool = True) -> dict:
    member_id = _parse_int(payload.get("member_id", 0), "Hội viên không hợp lệ")
    # Source biến thể hoa thường/toàn giác/thừa khoảng trắng là cùng
    # nguồn như dữ liệu lưu đời cũ đã chuẩn hóa khi mở DB.
    source = _variant_key(payload.get("source", "manual"))
    if source not in {"manual", "face"}:
        raise GymError("Nguồn điểm danh không hợp lệ")
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    occurred_at = str(payload.get("occurred_at") or payload.get("checkin_at") or "").strip()
    event_day = None
    moment = None
    if occurred_at:
        # Giờ rác ("99:99:99") trước đây lưu nguyên văn vào checkin_at;
        # giờ tương lai trong hôm nay cũng lọt vì chỉ so ngày. So theo
        # instant UTC: giờ tường trong giờ lặp DST không nói lên trước/sau.
        moment = _parse_event_datetime(occurred_at)
        if moment is None:
            raise GymError("Thời gian điểm danh không hợp lệ")
        now_moment = _now_local()
        if _moment_instant(moment) > _moment_instant(now_moment) + timedelta(minutes=10):
            raise GymError("Thời gian điểm danh không được ở tương lai")
        # Đồng hồ máy quét lệch ít phút: kẹp về hiện tại như face_scan,
        # không lưu lượt vào ở tương lai.
        if _moment_instant(moment) > _moment_instant(now_moment):
            moment = now_moment
        occurred_at = _event_text_with_offset(moment)
        event_day = moment.date()
    # Lưu theo giờ UTC như CURRENT_TIMESTAMP; ngày địa phương vẫn tính từ occurred_at gốc.
    occurred_utc = _utc_text_of_local(moment) if moment is not None else ""
    note_text = _text_value(payload.get("note", ""), "Ghi chú điểm danh")[:1000]
    _validate_money_text(note_text, "Ghi chú điểm danh", allow_newline=True)
    device_id = _safe_device_id(conn, _record_lookup(payload, ("device_id", "deviceId")))
    match_score = _safe_match_score(_record_lookup(
        payload, ("match_score", "matchScore", "similarity", "confidence")))
    close_stale_open_checkin(conn, member_id, event_day, event_moment=moment)
    cutoff = _stored_moment(_future_checkin_cutoff_utc())
    member_rows = _member_checkin_rows(conn, member_id)
    if any(
            _checkin_accepted(item)
            and _is_open_checkout(item.get("checkout_at"))
            and (in_moment := _stored_moment(item.get("checkin_at")))
            is not None
            and (cutoff is None or in_moment <= cutoff)
            for item in member_rows):
        raise GymError("Hội viên đang trong phòng tập, cần check-out trước")
    if occurred_utc and moment is not None:
        # Ghi bù lượt vào nằm giữa một lượt đã vào/ra: mở thêm lượt chồng
        # lên lượt cũ và trừ thêm buổi cho cùng một buổi tập.
        event_instant = _moment_instant(moment)
        if any(
                _checkin_accepted(item)
                and not _is_open_checkout(item.get("checkout_at"))
                and (in_moment := _stored_moment(item.get("checkin_at")))
                is not None
                and (out_moment := _stored_moment(item.get("checkout_at")))
                is not None
                and in_moment < event_instant < out_moment
                for item in member_rows):
            raise GymError("Hội viên đã có lượt điểm danh vào lúc này")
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
            (member_id, subscription["id"] if subscription else None, source, device_id, match_score, (note_text or "Tập thử") if subscription is None else note_text, occurred_utc),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note)
            VALUES (?, ?, ?, ?, ?, 'accepted', ?)
            """,
            (member_id, subscription["id"] if subscription else None, source, device_id, match_score, (note_text or "Tập thử") if subscription is None else note_text),
        )
    if subscription:
        sessions_total, sessions_used = _safe_sessions(subscription)
        if sessions_total is not None:
            conn.execute(
                "UPDATE subscriptions SET sessions_used = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (sessions_used + 1, subscription["id"]),
            )
    if user_id is not None:
        audit(conn, user_id, "check_in", f"Check-in hội viên #{member_id} ({member['full_name']})")
    result = get_checkin(conn, int(cur.lastrowid))
    if commit:
        conn.commit()
    debt = int(member.get("debt_vnd") or 0)
    if debt > 0:
        result["warning"] = f"Hội viên còn nợ {debt:,}đ".replace(",", ".")
    return result


@_serialized
def check_out(conn: sqlite3.Connection, checkin_id: int, checkout_at: str | None = None, user_id: int | None = None, *, commit: bool = True) -> dict:
    checkin_id = _parse_int(checkin_id, "Không tìm thấy lượt điểm danh")
    row = conn.execute("SELECT * FROM checkins WHERE id = ?", (checkin_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt điểm danh")
    if _variant_key(row["result"]) == "rejected":
        # Lượt rejected đời cũ chưa có giờ ra không phải người đang trong
        # phòng: check-out nó ghi giờ ra giả vào lịch sử.
        raise GymError("Lượt điểm danh bị từ chối, không check-out được")
    if not _is_open_checkout(row["checkout_at"]):
        raise GymError("Lượt điểm danh đã check-out")
    if checkout_at:
        moment = _parse_event_datetime(checkout_at)
        if moment is None:
            raise GymError("Thời gian check-out không hợp lệ")
        now_moment = _now_local()
        if _moment_instant(moment) > _moment_instant(now_moment) + timedelta(minutes=10):
            raise GymError("Thời gian check-out không được ở tương lai")
        if _moment_instant(moment) > _moment_instant(now_moment):
            moment = now_moment
        # So theo instant UTC với checkin_at đã lưu UTC: so giờ tường thì
        # lượt ra ở lần lặp thứ hai của giờ DST (01:10-05:00) bị coi là
        # trước lượt vào 01:50-04:00 dù thực tế sau 20 phút.
        checkin_utc = _stored_moment(row["checkin_at"])
        if checkin_utc is not None and checkin_utc > _moment_instant(now_moment) + timedelta(minutes=10):
            raise GymError("Lượt điểm danh ở tương lai, chưa check-out được")
        checkout_utc = _utc_text_of_local(moment)
        if checkin_utc is not None and _moment_instant(moment) < checkin_utc:
            if checkin_utc - _moment_instant(moment) > timedelta(minutes=10):
                raise GymError("Giờ check-out không được trước giờ check-in")
            checkout_utc = checkin_utc.strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE checkins SET checkout_at = ? WHERE id = ?",
            (checkout_utc, checkin_id),
        )
    else:
        checkin_utc = _stored_moment(row["checkin_at"])
        if checkin_utc is not None and checkin_utc > datetime.now(timezone.utc) + timedelta(minutes=10):
            raise GymError("Lượt điểm danh ở tương lai, chưa check-out được")
        conn.execute("UPDATE checkins SET checkout_at = CURRENT_TIMESTAMP WHERE id = ?", (checkin_id,))
    if user_id is not None:
        audit(conn, user_id, "check_out",
              f"Check-out hội viên #{_safe_id_or_none(row['member_id'])}")
    result = get_checkin(conn, checkin_id)
    if commit:
        conn.commit()
    return result


@_serialized
def close_all_open_checkins(conn: sqlite3.Connection, checkout_at: str | None = None, *, respect_reopen: bool = False) -> dict:
    """Đóng cửa: check-out đồng loạt mọi lượt còn mở, ghi giờ ra là lúc đóng cửa.

    Lượt quên check-out hôm trước đóng cuối ngày hôm qua như mọi đường
    khác, không ghi giờ ra là lúc đóng cửa hôm nay; lượt ân hạn qua nửa
    đêm (vào chưa tới 30 phút) vẫn đóng lúc đóng cửa."""
    if respect_reopen and not _shop_closed(conn):
        # Lượt đóng vét 1 giây sau khi bấm Đóng cửa: bản app khác đã
        # khởi động lại (mở cửa, xóa cờ) trong lúc chờ thì ca mới đã
        # bắt đầu, không đóng lượt vào của ca mới theo lệnh cũ.
        return {"closed": 0}
    now = _to_utc_text(checkout_at) if checkout_at else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    now_moment = _stored_moment(now)
    def _due_open() -> list[dict]:
        return [
            item for item in _open_checkin_rows(conn)
            if (moment := _stored_moment(item.get("checkin_at")))
            is not None
            and (now_moment is None or moment <= now_moment)
        ]
    open_rows = _due_open()
    for member_id in {
            _safe_id_or_none(item.get("member_id")) for item in open_rows}:
        if member_id:
            close_stale_open_checkin(conn, member_id)
    for row in _due_open():
        note = _clean_visible_text(row.get("note"))
        conn.execute(
            "UPDATE checkins SET checkout_at = ?, note = ? WHERE id = ?",
            (now, (note + " Tự đóng lúc đóng cửa").strip(),
             _safe_id_or_none(row.get("id"))),
        )
    try:
        set_setting(conn, "shop_closed", "1")
    except sqlite3.Error:
        pass
    conn.commit()
    return {"closed": len(open_rows)}


def _normalize_checkin_row(item: dict) -> dict:
    for key in ("id", "member_id", "subscription_id", "device_id"):
        if key in item:
            item[key] = _safe_id_or_none(item.get(key))
    if "match_score" in item:
        item["match_score"] = _safe_match_score(item.get("match_score"))
    for key in ("note", "member_name", "member_code", "plan_name"):
        if key in item and item[key] is not None:
            item[key] = _clean_visible_text(item[key])
    if item.get("member_name") == "":
        item["member_name"] = "Hội viên không tên"
    if "member_avatar" in item:
        item["member_avatar"] = _clean_avatar_value(
            item["member_avatar"]) or None
    for key in ("source", "result"):
        if key in item:
            item[key] = _variant_key(item[key])
    # Giờ biến thể (dd-mm-yyyy/AM-PM/epoch/toàn giác) về chuỗi UTC
    # canonical để _localize_times đổi đúng một lần; checkout_at
    # 'false'/0 là chưa ra, không hiện nguyên văn như giờ ra.
    for key in ("checkin_at", "checkout_at", "created_at", "updated_at"):
        if key not in item:
            continue
        if key == "checkout_at" and _is_open_checkout(item.get(key)):
            item[key] = None
            continue
        moment = _stored_moment(item.get(key))
        if moment is not None:
            item[key] = moment.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(item.get(key), (bytes, bytearray)):
            item[key] = _clean_visible_text(item[key]) or None
    return item


@_read_snapshot
def get_checkin(conn: sqlite3.Connection, checkin_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM checkins WHERE id = ?", (checkin_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt điểm danh")
    item = _normalized_checkin_items(conn, [dict(row)])[0]
    return _strip_checkin_hidden(item)


@_read_snapshot
def list_checkins(
    conn: sqlite3.Connection, query: str = "", day: str = "", limit: int | None = 300
) -> list[dict]:
    query = (query or "").strip()
    day = (day or "").strip()
    if day:
        # Ngày lọc rác phải báo lỗi rõ như lọc chi phí/báo cáo, không im
        # lặng trả rỗng như hôm đó không có lượt ra vào nào.
        day = parse_date(day).isoformat()
    if limit is not None:
        limit = _parse_int(limit, "Giới hạn danh sách không hợp lệ")
        if limit <= 0:
            raise GymError("Giới hạn danh sách không hợp lệ")
    # Như list_members: mọi từ phải khớp haystack, mệnh đề SĐT/LIKE cũ
    # khớp một mình làm "0901234567 hong" vẫn ra lượt của Đức.
    matched_member_ids: set[int] | None = None
    if query:
        matched_member_ids = {
            member_id
            for member_id, hay in _member_search_haystacks(
                conn, include_deleted=True).items()
            if _matches_search(query, hay)
        }
    # Mã liên kết/giờ biến thể chèn lúc app đang chạy xét ở Python:
    # JOIN + date()/datetime() nguyên văn làm lượt mất khỏi danh sách,
    # lọc ngày và danh sách đang trong phòng.
    items = _normalized_checkin_items(conn, rows_to_dicts(
        conn.execute("SELECT * FROM checkins").fetchall()))
    items = [
        item for item in items
        if (matched_member_ids is None
            or item.get("member_id") in matched_member_ids)
        and (not day or (
            item["_in_moment"] is not None
            and item["_in_moment"].astimezone().date().isoformat() == day))
    ]
    items.sort(
        key=lambda item: (
            item["_in_moment"]
            or datetime.min.replace(tzinfo=timezone.utc),
            item.get("id") or 0),
        reverse=True)
    if limit is not None:
        # Lượt đang trong phòng phải luôn có mặt dù cũ hơn 300 lượt gần
        # nhất: nút Check-out ở bảng hội viên, đếm người lúc Đóng cửa và
        # bộ lọc "Đang trong phòng" đều đọc danh sách này.
        cutoff = _stored_moment(_future_checkin_cutoff_utc())
        head = items[:limit]
        seen = {item.get("id") for item in head}
        head.extend(
            item for item in items
            if item.get("id") not in seen
            and item["checkout_at"] is None
            and item["_in_moment"] is not None
            and (cutoff is None or item["_in_moment"] <= cutoff))
        head.sort(
            key=lambda item: (
                item["_in_moment"]
                or datetime.min.replace(tzinfo=timezone.utc),
                item.get("id") or 0),
            reverse=True)
        items = head
    return [_strip_checkin_hidden(item) for item in items]


def _norm_record_key(key: object) -> str:
    """Khóa JSON chuẩn hóa: toàn giác/ký tự vô hình, camelCase,
    snake_case, khoảng trắng và dấu chấm là cùng một khóa
    (attendanceId = attendance_id = ａｔｔｅｎｄａｎｃｅ＿ｉｄ)."""
    text = unicodedata.normalize("NFKC", str(key))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc"))
    return re.sub(r"[_\-\s.]+", "", text).lower()


def _record_lookup_all(record: dict, keys: tuple[str, ...]) -> list:
    """Mọi ứng viên của trường trong bản ghi máy quét, tầng ngoài trước,
    lồng trong data/person/.../event/attendance sau, không phân biệt hoa
    thường. Trường rác dạng chuỗi (" ", "???", "garbage") ở tầng ngoài
    từng che trường hợp lệ lồng trong data vì chỉ lấy giá trị đầu tiên:
    nơi gọi phải xét lần lượt tới ứng viên dùng được."""
    wanted = {_norm_record_key(key) for key in keys}
    found: list = []

    def walk(node: object, depth: int) -> None:
        if not isinstance(node, dict):
            return
        for key, value in node.items():
            # Trường rác list/dict/bool ở tầng ngoài không được che trường
            # hợp lệ lồng trong data (code=[] + data.code=HV0001 từng bị
            # rejected, direction=true + data.direction=out từng toggle).
            if (
                _norm_record_key(key) in wanted
                and value not in (None, "")
                and not isinstance(value, (bool, list, dict))
            ):
                found.append(value)
        if depth < 3:
            for key, value in node.items():
                if _norm_record_key(key) in {
                    "data", "person", "user", "employee", "member",
                    "event", "record", "attendance", "result", "payload",
                    "item", "log",
                }:
                    walk(value, depth + 1)

    walk(record, 0)
    return found


def _record_lookup(record: dict, keys: tuple[str, ...]) -> object:
    candidates = _record_lookup_all(record, keys)
    return candidates[0] if candidates else ""


_INVISIBLE_SCAN_CHARS = {"\u200b", "\u200c", "\u200d", "\u200e", "\u200f",
                         "\u202a", "\u202b", "\u202c", "\u202d", "\u202e",
                         "\u2060", "\ufeff"}


def _clean_scan_code(text: str) -> str:
    """Mã máy quét chứa ký tự điều khiển/zero-width/bidi không bao giờ khớp
    mã đã đăng ký, lưu nguyên thì chèn được dòng nhật ký giả khi xóa lượt
    quét và hiện dòng trống trong danh sách mặt lạ: coi như không có mã."""
    if any(ord(ch) < 32 or ord(ch) == 127 or ch in _INVISIBLE_SCAN_CHARS
           for ch in text):
        return ""
    return text


def _is_placeholder_code(text: str) -> bool:
    """Mã placeholder dùng chung mọi lượt (0/unknown/N/A/null): nhận làm
    mã người/thiết bị thì che mất mã hợp lệ ở khóa sau và mọi lượt lạ
    gộp thành một người/một máy."""
    return text.strip().lower() in {
        "0", "-1", "null", "none", "nil", "unknown", "n/a", "na", "-",
    }


def _extract_face_identifier(payload: dict) -> str:
    keys = (
        "external_member_id",
        "external_id",
        "externalId",
        "employee_code",
        "personCode",
        "member_code",
        "membercode",
        "identifier",
        "person_id",
        "personId",
        "personcode",
        "user_id",
        "userId",
        "face_id",
        "faceId",
        "facecode",
        "employee_id",
        "employeeId",
        "employeecode",
        "staff_id",
        "staffcode",
        "person_code",
        "staff_code",
        "face_code",
        "card_no",
        "card_number",
        "cardNo",
        "cardNumber",
        "badge_id",
        "card_id",
        "user_code",
        "emp_code",
        "member_no",
        "staff_no",
        "person_no",
        "code",
    )
    for key in keys:
        for value in _record_lookup_all(payload, (key,)):
            # Chỉ nhận mã dạng chữ/số nguyên: list/dict/bool/float lẻ biến
            # thành chuỗi "['HV0001']" lưu vào DB và poll trả về mãi.
            if isinstance(value, bool):
                continue
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, (str, int)) and str(value).strip():
                # Mã toàn giác (ＨＶ0001) là cùng mã với HV0001; cắt ở 128
                # từng làm mã 129 ký tự khớp nhầm người có mã là tiền tố.
                text = unicodedata.normalize("NFKC", str(value).strip())
                cleaned = _clean_scan_code(text[:1024])
                if cleaned and not _is_placeholder_code(cleaned):
                    return cleaned
    return ""


def _looks_like_phone(identifier: str) -> bool:
    """Mã nhận diện có phải SĐT không: chỉ gồm số (có thể có +, khoảng trắng, ., -).

    normalize_phone() bỏ hết chữ cái nên mã mặt "FACE-0900001303" cũng thành
    SĐT 0900001303 — máy quét sẽ nhận nhầm người khác. Chỉ đối chiếu SĐT khi
    mã không chứa chữ cái.
    """
    text = str(identifier or "").strip().lstrip("+").replace(" ", "").replace(".", "").replace("-", "")
    if not text.isdigit():
        return False
    # Dạng quốc tế 0084... dài 13 số vẫn là cùng SĐT như +84.../0...:
    # xét độ dài sau chuẩn hóa thay vì độ dài nguyên văn.
    normalized = normalize_phone(text)
    return normalized.startswith("0") and 9 <= len(normalized) <= 11


def _member_by_identifier(conn: sqlite3.Connection, identifier: str) -> dict | None:
    """Hội viên theo mã nhận diện (mã HV → mã mặt → SĐT), None nếu lạ.

    Mã/SĐT/deleted_at/status đăng ký mặt đời cũ biến thể toàn giác,
    thừa khoảng trắng, vô hình chèn lúc app đang chạy vẫn phải nhận
    đúng người như hồ sơ/danh sách, không quét thành mặt lạ."""
    members = [
        row for row in conn.execute(
            "SELECT id, code, phone, deleted_at FROM members").fetchall()
        if not _soft_deleted(row["deleted_at"])
    ]
    # 1) Mã hội viên.
    key = _identity_key(identifier)
    for row in members:
        if key and _identity_key(row["code"]) == key:
            return get_member(conn, int(row["id"]))
    # 2) Mã mặt đã đăng ký — TRƯỚC SĐT: mã mặt toàn số (vd "0900001303")
    # mà đối chiếu SĐT trước sẽ nhận nhầm sang chủ số đó.
    active_ids = {int(row["id"]) for row in members}
    for row in conn.execute(
        "SELECT member_id, external_member_id, status"
        " FROM member_face_enrollments ORDER BY id DESC"
    ).fetchall():
        member_id = _safe_id_or_none(row["member_id"])
        if (member_id in active_ids
                and _variant_key(row["status"]) == "enrolled"
                and key and _identity_key(row["external_member_id"]) == key):
            return get_member(conn, member_id)
    # 3) SĐT — chỉ khi mã thật sự trông như SĐT.
    if _looks_like_phone(identifier):
        target = normalize_phone(identifier)
        for row in members:
            if target and normalize_phone(row["phone"] or "") == target:
                return get_member(conn, int(row["id"]))
    return None

def resolve_face_member(conn: sqlite3.Connection, payload: dict) -> dict:
    identifier = _extract_face_identifier(payload)
    raw_member_id = _record_lookup(payload, ("member_id", "memberId"))
    if isinstance(raw_member_id, str):
        raw_member_id = unicodedata.normalize(
            "NFKC", raw_member_id).strip()
    if raw_member_id not in ("", None, 0, "0", False):
        try:
            member_id = _parse_int(raw_member_id, "Hội viên không hợp lệ")
        except GymError:
            # member_id rác nhưng mã nhận diện hợp lệ đi kèm: nhận theo mã,
            # không từ chối lượt quét của đúng người. memberID chứa mã
            # hội viên (HV0001) là định danh, không phải id số.
            if not identifier and isinstance(raw_member_id, str):
                identifier = _clean_scan_code(raw_member_id[:1024])
            if not identifier:
                raise
        else:
            member = get_member(conn, member_id)
            if identifier:
                # member_id của người này kèm mã của người khác là payload
                # mâu thuẫn: điểm danh lặng lẽ cho người theo member_id
                # từng ghi lượt vào/trừ buổi nhầm người.
                by_code = _member_by_identifier(conn, identifier)
                if by_code is not None and int(by_code["id"]) != member_id:
                    raise GymError("Mã nhận diện không khớp hội viên")
            return member
    if not identifier:
        raise GymError("Thiếu mã nhận diện từ máy quét")
    member = _member_by_identifier(conn, identifier)
    if member is None:
        raise GymError("Không nhận diện được hội viên")
    return member


def _safe_device_id(conn: sqlite3.Connection, value: object) -> int | None:
    # device_id máy quét gửi kèm thường không có trong bảng devices:
    # ghi thẳng thì vỡ FOREIGN KEY sau khi check-in đã commit, lượt quét
    # sập 500 dù hội viên đã vào phòng. Không có thiết bị thì để trống.
    try:
        device_id = _optional_int(value)
    except GymError:
        return None
    if device_id is None:
        return None
    row = conn.execute("SELECT id FROM face_devices WHERE id = ?", (device_id,)).fetchone()
    return device_id if row is not None else None


def _direction_kind(payload: dict) -> str:
    """Chuẩn hóa direction máy quét: check-in/check_out/enter/exit/ra/vao
    và lồng trong data/... đều là lượt vào/ra tường minh, không toggle."""
    for value in _record_lookup_all(
        payload,
        (
            "direction",
            "checkType",
            "check_type",
            "attenType",
            "atten_type",
            "direction_type",
            "attendance_type",
            "event_type",
            "eventtype",
            "in_out",
            "inout",
            "inOutType",
        ),
    ):
        if not isinstance(value, str):
            continue
        text = (
            _strip_diacritics(value.strip())
            .replace("-", "")
            .replace("_", "")
            .replace(" ", "")
        )
        if text in {
            "in", "checkin", "enter", "entry", "entrance", "inbound",
            "vao", "divao", "vaophong",
        }:
            return "in"
        if text in {
            "out", "checkout", "exit", "leave", "outbound",
            "ra", "dira", "rave",
        }:
            return "out"
    return ""


_EVENT_TIME_KEYS = (
    "occurred_at", "event_time", "eventTime", "attenTime",
    "attendance_time", "check_time", "checkTime", "checkin_time",
    "check_in_time", "scan_time", "auth_time", "verify_time",
    "punch_time", "time", "timestamp", "created_at", "createdAt",
    "datetime", "dateTime",
)


def _event_moment_from(
    payload: dict, keys: tuple[str, ...] = _EVENT_TIME_KEYS
) -> datetime | None:
    """Giờ sự kiện đầu tiên parse được: occurred_at rác không được che
    event_time/attenTime hợp lệ đi kèm, kể cả lồng trong data/... như
    mã nhận diện/direction/ảnh đã tra đệ quy."""
    for key in keys:
        for value in _record_lookup_all(payload, (key,)):
            moment = _parse_event_datetime(value)
            if moment is not None:
                return moment
    # Ngày + giờ tách riêng như đường DAHAHI (date=... + time=10:00):
    # bỏ qua thì lượt ghi bù bị ghi giờ nhận.
    if keys == _EVENT_TIME_KEYS:
        return _dahahi_event_time(payload)
    return None


def _normalize_scan_image(value: str) -> str:
    """Ảnh máy quét gửi base64 thô (không tiền tố data:) như đường DAHAHI
    đã nhận: chuẩn hóa để persist_face_image tách ra file được."""
    text = str(value or "").strip()
    if (
        len(text) > 100
        and not text.startswith(("http://", "https://", "data:", "/faces/"))
        and all(char.isalnum() or char in "+/=" for char in text[:200])
    ):
        return f"data:image/jpeg;base64,{text}"
    return text


def _scan_image_value(payload: dict) -> str:
    keys = ("attenImage", "image", "image_url", "imageUrl", "photo", "photo_url", "photoUrl", "picture", "snapshot", "capture", "avatar", "avatar_path", "face_image", "faceimage", "faceImage")
    for key in keys:
        for value in _record_lookup_all(payload, (key,)):
            if isinstance(value, str) and value.strip():
                normalized = _normalize_scan_image(value)
                # Ảnh rác tầng ngoài (javascript:/đường dẫn lạ) không được
                # che ảnh hợp lệ lồng trong data.
                if persist_face_image(normalized, None):
                    return normalized
    return ""


def _safe_match_score(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, str):
        value = unicodedata.normalize("NFKC", value).strip().replace(",", ".")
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


def _face_event_by_external_id(
        conn: sqlite3.Connection, event_id: str) -> dict | None:
    """Lượt đã ghi theo mã sự kiện kể cả mã toàn giác/BLOB chèn lúc
    app đang chạy: so nguyên văn thì retry toggle check-out oan."""
    rows = [
        item for item in rows_to_dicts(conn.execute(
            "SELECT * FROM face_events"
            " WHERE external_event_id = ?"
            " OR typeof(external_event_id) = 'blob'"
            " OR external_event_id GLOB '*[^ -~]*'"
            " OR external_event_id LIKE ' %'"
            " OR external_event_id LIKE '% '",
            (event_id,)).fetchall())
        if _identity_key(item.get("external_event_id"))
        == _identity_key(event_id)
    ]
    if not rows:
        return None
    return max(rows, key=lambda item: _safe_id_or_none(item.get("id")) or 0)


def record_face_event(
    conn: sqlite3.Connection, payload: dict, member_id: int | None, result: str, reason: str = "",
    *, commit: bool = True,
) -> None:
    external_event_id = _face_external_event_id(payload)
    if external_event_id:
        # Phòng trùng: cùng một lượt quét chỉ ghi một dòng lịch sử.
        if _face_event_by_external_id(conn, external_event_id) is not None:
            return
    stored_payload = _cap_payload(externalize_payload_images(payload, db_dir_for_conn(conn)))
    occurred_moment = _event_moment_from(payload)
    # Giờ rác/tương lai xa không lưu nguyên văn: poll xếp theo occurred_at
    # nên một lượt rác/tương lai nằm trên đầu danh sách mãi. Không có giờ
    # hợp lệ thì để DB ghi giờ hiện tại.
    if occurred_moment is not None and _moment_instant(occurred_moment) <= _moment_instant(_now_local()) + timedelta(minutes=10):
        occurred_at = _utc_text_of_local(occurred_moment)
    else:
        occurred_at = ""
    values = (
        _safe_device_id(conn, _record_lookup(payload, ("device_id", "deviceId"))),
        member_id,
        # Nhận diện xét mã đầy đủ (không khớp tiền tố), lưu trữ vẫn cắt
        # 128 để poll/danh sách mặt lạ không phình vì mã khổng lồ.
        _extract_face_identifier(payload)[:128],
        external_event_id,
        _safe_match_score(_record_lookup(
            payload, ("match_score", "matchScore", "similarity", "confidence"))),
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
    if commit:
        conn.commit()


def _recent_rejected_event(
    conn: sqlite3.Connection,
    *,
    member_id: int | None,
    identifier: str,
    reason: str,
    occurred_moment: datetime | None,
) -> bool:
    """Lượt rejected giống hệt vừa ghi: hội viên hết gói/mặt lạ đứng trước
    máy quét liên tục không sinh hàng loạt dòng rejected + toast trùng.
    Gửi lại đúng giờ xảy ra cũ (ghi bù) cũng là một lượt, kể cả mã mặt
    khác hoa thường."""
    moment = occurred_moment or _now_local()
    if _moment_instant(moment) > _moment_instant(_now_local()) + timedelta(minutes=10):
        moment = _now_local()
    if member_id is None and not identifier:
        return False
    moment_instant = _moment_instant(moment)
    reason_text = str(reason or "")[:300]
    for row in conn.execute(
            "SELECT member_id, external_member_id, result, reason,"
            " occurred_at FROM face_events"
            " WHERE lower(trim(CAST(result AS TEXT))) = 'rejected'"
            " OR typeof(result) = 'blob'"
            " OR result GLOB '*[^ -~]*'").fetchall():
        if _variant_key(row["result"]) != "rejected":
            continue
        if _clean_visible_text(row["reason"]) != _clean_visible_text(
                reason_text):
            continue
        if member_id is not None:
            if _safe_id_or_none(row["member_id"]) != member_id:
                continue
        elif _safe_id_or_none(row["member_id"]) is not None or (
                _identity_key(row["external_member_id"])
                != _identity_key(identifier[:128])):
            continue
        occurred = _stored_moment(row["occurred_at"])
        if occurred is None:
            continue
        delta = (moment_instant - occurred).total_seconds()
        if delta == 0 or 0 <= delta <= 30:
            return True
    return False


def _record_rejected_event(
    conn: sqlite3.Connection,
    payload: dict,
    member_id: int | None,
    reason: str,
    occurred_moment: datetime | None = None,
    *,
    commit: bool = True,
) -> None:
    if _recent_rejected_event(
        conn,
        member_id=member_id,
        identifier=_extract_face_identifier(payload),
        reason=reason,
        occurred_moment=occurred_moment or _event_moment_from(payload),
    ):
        return
    record_face_event(conn, payload, member_id, "rejected", reason, commit=commit)


def _face_external_event_id(payload: dict) -> str:
    """Mã lượt quét máy gửi kèm (nếu có) — dùng để chống xử lý trùng một lượt quét."""
    for key in (
        "external_event_id", "externalEventId", "event_id", "eventId",
        "attenId", "atten_id", "attendance_id", "checkin_id",
        "check_in_id", "transaction_id", "transactionId", "uuid",
        "guid", "log_id", "logId", "record_id", "recordId",
    ):
        for value in _record_lookup_all(payload, (key,)):
            if isinstance(value, bool):
                continue
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, (str, int)) and str(value).strip():
                # Mã dài hơn 128 cắt cụt từng va hai lượt khác nhau chỉ
                # khác phần đuôi thành một: băm đuôi như đường DAHAHI.
                cleaned = _clean_scan_code(
                    unicodedata.normalize("NFKC", str(value).strip()))
                if cleaned:
                    return _cap_dahahi_event_id(cleaned)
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
        scoped_id = (
            _cap_dahahi_event_id(f"{event_id}#{identifier}")
            if identifier else event_id
        )
        previous = _face_event_by_external_id(conn, scoped_id)
        if previous is None and scoped_id != event_id:
            previous = _face_event_by_external_id(conn, event_id)
            if previous is not None and identifier and _identity_key(
                    previous["external_member_id"]) not in (
                    "", _identity_key(identifier)):
                # Cùng một hội viên nhưng định danh khác (mã HV lần đầu, mã
                # mặt/SĐT lần retry) vẫn là gửi lại, không xử lý thành lượt
                # mới toggle check-out oan. Khác hội viên mới ghi mã hậu tố.
                try:
                    resolved = resolve_face_member(conn, payload)
                except GymError:
                    resolved = None
                if not (
                    resolved is not None
                    and _safe_id_or_none(previous["member_id"])
                    and int(resolved["id"])
                    == _safe_id_or_none(previous["member_id"])
                ):
                    payload = {**payload, "external_event_id": scoped_id}
                    previous = None
        if previous is not None:
            prev = dict(previous)
            if _variant_key(prev["result"]) == "rejected":
                return {"accepted": False, "action": "rejected", "message": "Lượt quét này đã bị từ chối trước đó", "member": None, "checkin": None}
            prev_member_id = _safe_id_or_none(prev.get("member_id"))
            member = get_member(conn, prev_member_id) if prev_member_id else None
            open_row = None
            if member is not None:
                open_row = _latest_open_checkin(
                    conn, int(member["id"]),
                    _stored_moment(_future_checkin_cutoff_utc()))
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Đã ghi nhận lượt quét này rồi",
                "member": member,
                "checkin": get_checkin(conn, _safe_id_or_none(open_row["id"])) if open_row is not None else None,
            }
    # Máy quét gửi lại cùng một lượt quét nhưng KHÔNG kèm mã sự kiện (mạng
    # chập chờn, retry): không có external_event_id thì cửa sổ trùng 30 giây
    # chỉ đỡ được gửi lại nhanh — gửi lại sau 30 giây sẽ check-out oan hội
    # viên vừa check-in. Nhận ra gửi lại bằng giờ xảy ra của lượt quét
    # (occurred_at): gửi lại mang đúng giờ gốc, lượt quét thật mới mang giờ
    # khác. Không có cả mã sự kiện lẫn giờ thì không phân biệt được với lượt
    # quét thật nên vẫn xử lý như lượt mới.
    occurred_moment = _event_moment_from(payload)
    if not event_id and occurred_moment is not None:
        identifier = _extract_face_identifier(payload)
        # Retry đổi định danh (mã HV -> mã mặt/member_id) vẫn cùng hội viên
        # + cùng giờ xảy ra: tra theo member_id trước, không chỉ chuỗi mã.
        try:
            resolved_member = resolve_face_member(conn, payload)
        except GymError:
            resolved_member = None
        if resolved_member is not None or identifier:
            occurred_instant = _moment_instant(occurred_moment)
            candidates = [
                item for item in rows_to_dicts(conn.execute(
                    "SELECT * FROM face_events").fetchall())
                if _stored_moment(item.get("occurred_at"))
                == occurred_instant
                and (
                    _safe_id_or_none(item.get("member_id"))
                    == int(resolved_member["id"])
                    if resolved_member is not None
                    else _identity_key(item.get("external_member_id"))
                    == _identity_key(identifier))
            ]
            previous = max(
                candidates,
                key=lambda item: _safe_id_or_none(item.get("id")) or 0,
                default=None)
            # Cùng giây nhưng direction ngược lượt trước (vào rồi ra ngay)
            # là lượt thật mới, không phải gửi lại.
            direction = _direction_kind(payload)
            if previous is not None and (
                (direction == "out"
                 and _variant_key(previous["result"]) == "checkin")
                or (direction == "in"
                    and _variant_key(previous["result"]) == "checkout")
            ):
                previous = None
            if previous is not None:
                prev = dict(previous)
                if _variant_key(prev["result"]) == "rejected":
                    return {"accepted": False, "action": "rejected", "message": "Lượt quét này đã bị từ chối trước đó", "member": None, "checkin": None}
                prev_member_id = _safe_id_or_none(prev.get("member_id"))
                member = get_member(conn, prev_member_id) if prev_member_id else None
                open_row = None
                if member is not None:
                    open_row = _latest_open_checkin(
                        conn, int(member["id"]),
                        _stored_moment(_future_checkin_cutoff_utc()))
                return {
                    "accepted": True,
                    "action": "duplicate",
                    "message": "Đã ghi nhận lượt quét này rồi",
                    "member": member,
                    "checkin": get_checkin(conn, _safe_id_or_none(open_row["id"])) if open_row is not None else None,
                }
    if _dahahi_record_failed(payload):
        # Máy báo nhận diện thất bại (status=failed/success=false) mà
        # vẫn kèm mã: điểm danh là ghi lượt cho lượt máy đã từ chối,
        # như đường đồng bộ DAHAHI đã chặn.
        try:
            failed_member = resolve_face_member(conn, payload)
        except GymError:
            failed_member = None
        reason = "Máy quét báo nhận diện thất bại"
        _record_rejected_event(
            conn, payload,
            int(failed_member["id"]) if failed_member else None,
            reason, occurred_moment, commit=False)
        return {"accepted": False, "action": "rejected",
                "message": reason, "member": failed_member,
                "checkin": None}
    try:
        member = resolve_face_member(conn, payload)
    except GymError as exc:
        _record_rejected_event(conn, payload, None, str(exc), occurred_moment, commit=False)
        return {"accepted": False, "action": "rejected", "message": str(exc), "member": None, "checkin": None}
    member_id = int(member["id"])
    scan_image = persist_face_image(_scan_image_value(payload), db_dir_for_conn(conn))
    current_avatar = str(member.get("avatar_path") or "")
    if scan_image and not _avatar_usable(conn, current_avatar):
        # Tăng version để form sửa mở từ trước (avatar trống) không ghi
        # đè mất ảnh vừa nhận từ máy quét.
        conn.execute(
            "UPDATE members SET avatar_path = ?, updated_at = CURRENT_TIMESTAMP,"
            " version = ? WHERE id = ?",
            (scan_image, _member_next_version(conn, member_id), member_id))
    # Giờ sự kiện của máy quét là giờ thật của lượt vào/ra: máy mất mạng
    # gửi bù hôm sau mà ghi giờ lúc nhận thì lượt hôm qua thành hôm nay
    # (streak/buổi/ngày tập lệch), như đường đồng bộ DAHAHI đã xử lý.
    # Đồng hồ máy lệch tương lai quá 10 phút thì dùng giờ hiện tại
    # (record_face_event cũng kẹp giờ ghi nhật ký như vậy); lệch ít thì
    # kẹp về hiện tại để không bị chặn "tương lai" oan.
    now_moment = _now_local()
    if occurred_moment is not None and _moment_instant(occurred_moment) <= _moment_instant(now_moment) + timedelta(minutes=10):
        event_moment = (
            now_moment
            if _moment_instant(occurred_moment) > _moment_instant(now_moment)
            else occurred_moment
        )
    else:
        event_moment = now_moment
    event_text = _event_text_with_offset(event_moment)
    # Đóng mọi lượt quên check-out ngày trước (kể cả lượt cũ nằm sau lượt
    # đang mở hiện tại trong dữ liệu cũ), ân hạn 30 phút theo giờ sự kiện.
    close_stale_open_checkin(
        conn, member_id, event_moment.date(), event_moment=event_moment)
    open_row = _latest_open_checkin(
        conn, member_id,
        _moment_instant(event_moment) + timedelta(minutes=10))
    if open_row is not None:
        open_moment = _stored_moment(open_row.get("checkin_at"))
        open_row = dict(open_row)
        open_row["seconds_ago"] = (
            (_moment_instant(event_moment) - open_moment).total_seconds()
            if open_moment is not None else 0)
    try:
        direction = _direction_kind(payload)
        force_checkout = direction == "out"
        force_checkin = direction == "in"
        if open_row is not None and float(open_row["seconds_ago"] or 0) < -600:
            # Lượt ghi bù xảy ra TRƯỚC lượt đang mở: seconds_ago âm từng
            # lọt cửa sổ trùng 30 giây thành "duplicate" oan, direction ra
            # thì check-out trước giờ vào. Đây là lượt cũ không khớp chuỗi
            # hiện tại, từ chối rõ ràng và giữ nguyên lượt đang mở.
            reason = "Lượt quét trước giờ check-in đang mở"
            _record_rejected_event(conn, payload, member_id, reason, event_moment, commit=False)
            return {
                "accepted": False,
                "action": "rejected",
                "message": reason,
                "member": get_member(conn, member_id),
                "checkin": None,
            }
        if force_checkout and open_row is None:
            # Máy/nút bấm nói rõ là lượt RA mà hội viên chưa vào: không được
            # rơi xuống check_in bên dưới thành điểm danh vào oan.
            _record_rejected_event(
                conn, payload, member_id,
                "Hội viên chưa check-in, không check-out được", event_moment, commit=False,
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
            record_face_event(conn, payload, member_id, "duplicate", commit=False)
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Hội viên đang trong phòng",
                "member": get_member(conn, member_id),
                "checkin": get_checkin(conn, _safe_id_or_none(open_row["id"])),
            }
        if open_row is not None and not force_checkout and float(open_row["seconds_ago"] or 0) < 30:
            record_face_event(conn, payload, member_id, "duplicate", commit=False)
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Vừa điểm danh xong",
                "member": get_member(conn, member_id),
                "checkin": get_checkin(conn, _safe_id_or_none(open_row["id"])),
            }
        if open_row is not None:
            checkin = check_out(conn, _safe_id_or_none(open_row["id"]), event_text, commit=False)
            record_face_event(conn, payload, member_id, "checkout", commit=False)
            return {"accepted": True, "action": "checkout", "message": "Check-out thành công", "member": get_member(conn, member_id), "checkin": checkin}
        checkin = check_in(
            conn,
            {
                "member_id": member_id,
                "source": "face",
                "occurred_at": event_text,
                "device_id": _safe_device_id(conn, _record_lookup(payload, ("device_id", "deviceId"))),
                "match_score": _safe_match_score(_record_lookup(
                    payload,
                    ("match_score", "matchScore", "similarity", "confidence"))),
            },
            commit=False,
        )
        record_face_event(conn, payload, member_id, "checkin", commit=False)
        message = "Check-in thành công"
        if checkin.get("warning"):
            message += f" · {checkin['warning']}"
        return {"accepted": True, "action": "checkin", "message": message, "member": get_member(conn, member_id), "checkin": checkin}
    except GymError as exc:
        _record_rejected_event(conn, payload, member_id, str(exc), event_moment, commit=False)
        return {"accepted": False, "action": "rejected", "message": str(exc), "member": get_member(conn, member_id), "checkin": None}


@_serialized
def delete_face_event(conn: sqlite3.Connection, event_id: int, user_id: int | None = None) -> dict:
    event_id = _parse_int(event_id, "Không tìm thấy lượt quét")
    row = conn.execute(
        "SELECT id, external_member_id, result FROM face_events WHERE id = ?", (event_id,)
    ).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt quét")
    conn.execute("DELETE FROM face_events WHERE id = ?", (event_id,))
    audit(conn, user_id, "delete_face_event",
          f"Xóa lượt quét #{event_id} ({row['external_member_id']}, {row['result']})")
    conn.commit()
    return {"deleted": True, "id": event_id}


def _public_face_event(event: dict) -> dict:
    """Bỏ raw_payload khỏi API: payload máy quét chứa trường lạ tùy ý
    (kể cả dữ liệu máy gửi kèm không liên quan), giao diện chỉ cần ảnh
    vừa quét nên trích sẵn image_url an toàn rồi bỏ phần còn lại."""
    out = dict(event)
    for key in ("id", "member_id", "device_id"):
        if key in out:
            out[key] = _safe_id_or_none(out.get(key))
    if "match_score" in out:
        out["match_score"] = _safe_match_score(out.get("match_score"))
    for key in ("external_member_id", "external_event_id", "reason",
                "member_name", "member_code"):
        if key in out and out[key] is not None:
            out[key] = _clean_visible_text(out[key])
    if "result" in out:
        out["result"] = _variant_key(out["result"])
    if "member_avatar" in out:
        out["member_avatar"] = _clean_avatar_value(
            out["member_avatar"]) or None
    if "occurred_at" in out:
        moment = _stored_moment(out.get("occurred_at"))
        if moment is not None:
            # Về UTC canonical trước _localize_times ở nơi gọi; giờ
            # đã localize (chuỗi địa phương) qua đây lần hai vẫn giữ
            # nguyên vì naive được đọc như UTC rồi localize lại đúng.
            out["occurred_at"] = moment.strftime("%Y-%m-%d %H:%M:%S")
    raw = out.pop("raw_payload", "")
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="ignore")
    image = ""
    try:
        parsed = json.loads(raw or "{}")
    except (TypeError, ValueError):
        parsed = {}
    if isinstance(parsed, dict):
        candidate = _scan_image_value(parsed)
        # raw_payload cũ có thể chứa URL ngoặc/khoảng trắng hoặc data:image
        # hàng trăm KB: poll 2,5 giây trả nguyên văn mãi. Qua cùng kiểm tra
        # như lúc lưu avatar (persist với db_dir None chỉ kiểm tra, không ghi).
        if candidate and len(candidate) <= 200_000:
            image = persist_face_image(candidate, None)
    out["image_url"] = image
    return out


@_read_snapshot
def list_face_events(conn: sqlite3.Connection, since_id: int = 0, limit: int = 50) -> list[dict]:
    try:
        safe_limit = max(1, min(_parse_int(limit or 50), 200))
    except GymError:
        safe_limit = 50
    try:
        since_id = _parse_int(since_id or 0)
    except GymError:
        # since_id khổng lồ là "đã thấy hết", không quay về 0 hiện lại cũ.
        since_id = 10**15 if str(since_id).strip().isdigit() else 0
    # member_id/result/giờ biến thể chèn lúc app đang chạy xét ở
    # Python: JOIN/ORDER BY chuỗi nguyên văn làm hội viên thật thành
    # mặt lạ và mặt lạ biến thể mất khỏi danh sách chờ gắn.
    member_ids = _all_member_ids(conn)
    # Lọc mặt lạ mã vô hình TRƯỚC giới hạn poll: lọc sau LIMIT thì
    # 50 lượt mã vô hình đầu hàng chặn since_id vĩnh viễn, lượt thật
    # phía sau không bao giờ tới được trình duyệt.
    all_events = [
        event for event in rows_to_dicts(conn.execute(
            "SELECT * FROM face_events").fetchall())
        if not (
            _variant_key(event.get("result")) == "rejected"
            and _safe_id_or_none(event.get("member_id"))
            not in member_ids
            and not _clean_visible_text(
                event.get("external_member_id")))
    ]
    for event in all_events:
        event["_moment"] = _stored_moment(event.get("occurred_at"))
        event["_safe_id"] = _safe_id_or_none(event.get("id")) or 0
    if since_id > 0:
        # Poll tăng dần phải trả lượt CŨ nhất chưa thấy trước (id tăng dần):
        # trả mới-nhất-trước kèm LIMIT thì khi hơn 50 lượt mới dồn, phía JS
        # nhảy since_id tới id lớn nhất và mất hẳn đoạn giữa không hiện lại.
        rows = sorted(
            (event for event in all_events
             if event["_safe_id"] > since_id),
            key=lambda event: event["_safe_id"])[:safe_limit]
    else:
        rows = sorted(
            all_events,
            key=lambda event: (
                event["_moment"]
                or datetime.min.replace(tzinfo=timezone.utc),
                event["_safe_id"]),
            reverse=True)[:safe_limit]
        # Mặt lạ chờ gắn phải luôn tới được danh sách chờ gắn: chỉ lấy
        # 50 sự kiện mới nhất thì mặt lạ cũ bị lượt quét mới đẩy ra,
        # chuông vẫn báo mà không gắn/xóa được. Kèm lượt mới nhất của
        # mỗi mã lạ (tối đa 50 mã) sau danh sách chính.
        seen_ids = {event["_safe_id"] for event in rows}
        seen_codes = set()
        extra_rows = []
        unknown = sorted(
            (event for event in all_events
             if _variant_key(event.get("result")) == "rejected"
             and _safe_id_or_none(event.get("member_id"))
             not in member_ids),
            key=lambda event: (
                event["_moment"]
                or datetime.min.replace(tzinfo=timezone.utc),
                event["_safe_id"]),
            reverse=True)
        # Mã đã thuộc hội viên thật (mã HV/mã mặt/SĐT) không phải mặt
        # lạ chờ gắn như chuông đã loại từ vòng 120: hiện ở danh sách
        # chờ gắn thì lễ tân gắn/xóa nhầm lượt của người đã có hồ sơ.
        known_identifiers: set[str] = set()
        active_member_ids: set[int] = set()
        enrollment_rows = []
        # Một query UNION cho hội viên + đăng ký mặt: poll 2,5 giây
        # không thêm hai query riêng (giới hạn query vòng 29).
        for row in conn.execute(
                "SELECT 'member' AS kind, id, code, phone, deleted_at,"
                " NULL AS external_member_id, NULL AS status,"
                " NULL AS member_id FROM members"
                " UNION ALL"
                " SELECT 'enrollment', NULL, NULL, NULL, NULL,"
                " external_member_id, status, member_id"
                " FROM member_face_enrollments").fetchall():
            if row["kind"] == "enrollment":
                enrollment_rows.append(row)
                continue
            if _soft_deleted(row["deleted_at"]):
                continue
            active_member_ids.add(int(row["id"]))
            known_identifiers.update(_face_seen_identifiers(
                _clean_visible_text(row["code"]),
                _clean_visible_text(row["phone"]), ""))
        for row in enrollment_rows:
            if (_safe_id_or_none(row["member_id"])
                    in active_member_ids
                    and _variant_key(row["status"]) == "enrolled"):
                key = _identity_key(row["external_member_id"])
                if key:
                    known_identifiers.add(key)
        for event in unknown[:500]:
            code = _clean_visible_text(
                event.get("external_member_id")).casefold()
            if (not code or code in seen_codes
                    or code in known_identifiers
                    or normalize_phone(code) in known_identifiers):
                continue
            seen_codes.add(code)
            if event["_safe_id"] not in seen_ids:
                extra_rows.append(event)
            if len(seen_codes) >= 50:
                break
        rows = list(rows) + extra_rows
    members = _member_lookup_for_ids(conn, {
        _safe_id_or_none(event.get("member_id")) or 0 for event in rows})
    events = []
    for event in rows:
        event = dict(event)
        event.pop("_moment", None)
        event.pop("_safe_id", None)
        member = members.get(
            _safe_id_or_none(event.get("member_id")) or 0) or {}
        event["member_exists"] = bool(member)
        event["member_name"] = member.get("full_name", "")
        event["member_code"] = member.get("code", "")
        event["member_avatar"] = member.get("avatar_path")
        # Mặt lạ mã vô hình đời cũ hiện dòng trống chờ gắn và lên chuông:
        # không gắn được cho ai nên bỏ khỏi danh sách/poll như mã trống.
        if (_variant_key(event.get("result")) == "rejected"
                and not event["member_exists"]
                and not _clean_visible_text(
                    event.get("external_member_id"))):
            continue
        events.append(_public_face_event(
            _localize_times(event, ("occurred_at",))))
    # Lý do đã lưu tại thời điểm quét là chuẩn; chỉ lượt cũ chưa có reason
    # mới tính lại theo trạng thái hiện tại.
    rejected_mids = sorted({
        int(e["member_id"]) for e in events
        if e["result"] == "rejected" and e.get("member_id") and e.get("member_exists") and not e.get("reason")
    })
    if rejected_mids:
        locked_map = {
            mid: _member_locked_value(member.get("is_locked"))
            for mid, member in _member_lookup_for_ids(
                conn, set(rejected_mids)).items()
        }
        # Cùng một hội viên bị từ chối nhiều lượt trong một lượt poll thì
        # lý do giống nhau: tính một lần, không chạy 5 query cho từng sự kiện.
        reason_cache: dict[int, str] = {}
        for event in events:
            if event["result"] == "rejected" and event.get("member_id") and event.get("member_exists") and not event.get("reason"):
                mid = int(event["member_id"])
                if mid not in reason_cache:
                    reason_cache[mid] = (
                        "Hội viên đang bị tạm khóa" if locked_map.get(mid)
                        else subscription_block_reason(conn, mid)
                    )
                event["reason"] = reason_cache[mid]
    return events


@_read_snapshot
def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    def _value(raw: object) -> str | None:
        if raw is None:
            return None
        if isinstance(raw, (bytes, bytearray)):
            return bytes(raw).decode("utf-8", errors="ignore")
        return str(raw)

    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    value = _value(row["value"]) if row else None
    if value is not None:
        return value
    # Cài đặt đời cũ có thể lưu key khác hoa/thừa khoảng trắng hoặc
    # value NULL ở key chuẩn: không được thành chữ "None" (ngân hàng
    # NONE, secret_set=true giả), mà phải đọc bản key biến thể nếu có.
    # Key biến thể toàn giác/chứa ký tự vô hình (ｖｉｅｔｑｒ＿ｂａｎｋ,
    # vietqr<ZWSP>_account) SQL lower(trim()) không khớp được: chuẩn hóa
    # NFKC + bỏ Cf/Cc ở Python, bảng cài đặt nhỏ nên quét hết không sao.
    def _key_variant(raw: object) -> str:
        if isinstance(raw, (bytes, bytearray)):
            raw = bytes(raw).decode("utf-8", errors="ignore")
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", str(raw or ""))
            if unicodedata.category(ch) not in ("Cf", "Cc")
        ).strip()
        # Key đời cũ dấu chấm/gạch/khoảng trắng/camelCase
        # (vietqr.bank, dahahi-poll-minutes, vietqrBank) là cùng
        # cài đặt với key gạch dưới chuẩn.
        text = re.sub(r"(?<=[a-z0-9])(?=[A-Z][a-z])", "_", text)
        text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
        return re.sub(r"[\s.\-]+", "_", text).strip("_").lower()

    target = _key_variant(key)
    for row in conn.execute(
        "SELECT key, value FROM app_settings"
        " WHERE value IS NOT NULL ORDER BY rowid DESC"
    ).fetchall():
        if _key_variant(row["key"]) == target:
            value = _value(row["value"])
            return default if value is None else value
    return default


def set_setting(conn: sqlite3.Connection, key: str, value: object) -> None:
    if isinstance(value, bool):
        stored = "1" if value else "0"
    elif isinstance(value, (bytes, bytearray)):
        stored = bytes(value).decode("utf-8", errors="ignore")
    else:
        stored = "" if value is None else str(value)
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = CURRENT_TIMESTAMP
        """,
        (key, stored),
    )


VIETQR_SETTING_KEYS = {
    "bank": "vietqr_bank",
    "account": "vietqr_account",
    "account_name": "vietqr_account_name",
    "sepay_token": "vietqr_sepay_token",
}


def _settings_version(conn: sqlite3.Connection, key: str) -> int:
    return max(_safe_version(get_setting(conn, key) or 0), 0)


def _next_settings_version(
        conn: sqlite3.Connection, key: str, current_version: int) -> int:
    # Version cài đặt âm/rác đọc API thành 0; ghi tiếp 1 thì form cũ
    # expected_version=1 ghi đè tài khoản nhận tiền/kết nối máy quét
    # vừa sửa. Version không tin được ghi số mới ngẫu nhiên lớn như
    # tài khoản/sản phẩm; chưa từng có version thì bắt đầu từ 1.
    raw = get_setting(conn, key)
    if raw == "":
        return int(current_version or 0) + 1
    parsed = _safe_version(raw)
    if parsed < 0:
        return (1 << 40) + secrets.randbits(40)
    return parsed + 1


def _vietqr_bank_valid(bank: str) -> bool:
    return bool(re.fullmatch(r"[A-Z0-9]{2,10}", bank or "")
                and re.search(r"[A-Z]", bank or ""))


def _vietqr_account_valid(account: str) -> bool:
    return bool(account and account.isascii() and account.isdigit()
                and len(account) <= 34)


def _normalize_sepay_token(value: object) -> str:
    """Mã SePay lưu cũ toàn giác/chèn ký tự vô hình vẫn là cùng mã:
    chuẩn hóa NFKC + bỏ Cf/Cc để webhook/poll khớp mã ASCII thật."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(ch for ch in text
                   if unicodedata.category(ch) not in ("Cf", "Cc")).strip()


def _sepay_stored_token(conn: sqlite3.Connection) -> str:
    return _normalize_sepay_token(get_setting(conn, "vietqr_sepay_token"))


@_read_snapshot
def get_vietqr_settings(conn: sqlite3.Connection, for_role: str = "") -> dict:
    settings = {name: get_setting(conn, key) for name, key in VIETQR_SETTING_KEYS.items()}
    # Cài đặt cũ có thể lưu ngân hàng chữ thường / số tài khoản có
    # khoảng trắng nhóm số: chuẩn hóa khi đọc để QR sinh được, badge
    # "đã cấu hình" chỉ đúng khi ngân hàng/tài khoản thật sự dùng được.
    # Toàn giác (ＭＢ / １２３４) và nhóm số bằng dấu chấm/gạch ngang cũng
    # là cùng ngân hàng/tài khoản: chuẩn hóa NFKC + bỏ dấu nhóm khi đọc.
    def _strip_invisible(text: str) -> str:
        # Bỏ zero-width thường; ký tự bidi đảo chữ vẫn giữ để
        # configured/QR từ chối như vòng 77.
        return "".join(
            ch for ch in text
            if unicodedata.category(ch) not in ("Cf", "Cc")
            or "\u202a" <= ch <= "\u202e"
            or "\u2066" <= ch <= "\u2069")

    settings["bank"] = _strip_invisible(unicodedata.normalize(
        "NFKC", settings["bank"])).strip().upper()
    account_text = _strip_invisible(unicodedata.normalize(
        "NFKC", settings["account"])).strip()
    # Tài khoản lưu dạng số thực "123456.0": bỏ dấu chấm nhóm số
    # nguyên văn thành 1234560, QR chuyển tiền sai tài khoản.
    float_account = re.fullmatch(r"([0-9]+)\.0", account_text)
    if float_account:
        account_text = float_account.group(1)
    settings["account"] = re.sub(r"[\s.\-]+", "", account_text)
    account_name = unicodedata.normalize(
        "NFKC", settings["account_name"]).strip()
    # Tên chèn ký tự vô hình giữa chữ vẫn là cùng tên tài khoản: bỏ ký
    # tự vô hình để badge "đã cấu hình" khớp QR sinh được. Tên chỉ toàn
    # ký tự vô hình thì giữ nguyên để configured/QR cùng từ chối.
    if _clean_visible_text(account_name):
        account_name = _strip_invisible(account_name).strip()
    settings["account_name"] = account_name
    # Version cho khóa lạc quan: form cài đặt cũ không ghi đè số tài
    # khoản nhận tiền admin khác vừa đổi.
    settings["version"] = _settings_version(conn, "vietqr_version")
    settings["sepay_set"] = bool(_normalize_sepay_token(settings["sepay_token"]))
    settings["sepay_token"] = ""
    # PT bị che số tài khoản nhưng giao diện vẫn cần biết đã cấu hình hay
    # chưa, không thì badge báo "Chưa cấu hình" sai. Tên tài khoản đời cũ
    # chỉ dấu tổ hợp/ký tự vô hình thì QR không dùng được.
    settings["configured"] = (
        _vietqr_bank_valid(settings["bank"])
        and _vietqr_account_valid(settings["account"])
        and len(settings["account_name"]) <= 100
        and not any(unicodedata.category(ch) in ("Cf", "Cc")
                    for ch in settings["account_name"])
        and (not settings["account_name"]
             or bool(_clean_visible_text(settings["account_name"]))))
    if _canonical_role(for_role) == "trainer":
        # PT không xem tài chính: số tài khoản nhận tiền không cần cho PT
        # (nhân viên vẫn xem được để đối chiếu, chỉ admin sửa).
        settings["account"] = ""
        settings["account_name"] = ""
    return settings


@_serialized
def update_vietqr_settings(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    current = get_vietqr_settings(conn)
    _check_version(current, payload, "Cài đặt VietQR")

    def _text_field(name: str, clean_invisible: bool = False) -> str:
        value = payload.get(name, current[name])
        if value is None:
            return ""
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            raise GymError("Cài đặt VietQR không hợp lệ, kiểm tra lại ngân hàng/tài khoản/tên tài khoản")
        # Nhập toàn giác (ｍｂ/１２３４５６) là cùng ngân hàng/tài khoản
        # như đường đọc cài đặt cũ đã chuẩn hóa: NFKC trước khi kiểm tra,
        # không từ chối oan. Ngân hàng/tài khoản bỏ thêm ký tự vô hình;
        # tên tài khoản giữ nguyên để _validate_visible_label vẫn từ
        # chối tên chèn zero-width/bidi/DEL như vòng 62/76. Khoảng trắng
        # nhóm số vẫn bị từ chối như thiết kế cũ.
        text = unicodedata.normalize("NFKC", str(value))
        if clean_invisible:
            text = "".join(
                ch for ch in text
                if unicodedata.category(ch) not in ("Cf", "Cc"))
        return text.strip()

    bank = _text_field("bank", clean_invisible=True).upper()
    account = _text_field("account", clean_invisible=True)
    account_name = _text_field("account_name")
    # Chỉ kiểm tra trường gửi tường minh: sửa từng phần không bị chặn
    # bởi giá trị cũ rác ở trường không liên quan (admin vẫn sửa được
    # trường đó khi gửi kèm, form giao diện gửi đủ mọi trường).
    if "bank" in payload and bank and not (re.fullmatch(r"[A-Z0-9]{2,10}", bank) and re.search(r"[A-Z]", bank)):
        raise GymError("Mã ngân hàng VietQR chỉ gồm chữ cái và chữ số, ví dụ MB, VCB")
    if "account" in payload and account and not (account.isascii() and account.isdigit() and len(account) <= 34):
        raise GymError("Số tài khoản VietQR chỉ gồm chữ số")
    if "account_name" in payload:
        if len(account_name) > 100:
            raise GymError("Tên tài khoản VietQR quá dài hoặc chứa ký tự lạ")
        _validate_visible_label(account_name, "Tên tài khoản VietQR")
        if account_name and not _clean_visible_text(account_name):
            raise GymError("Tên tài khoản VietQR không hợp lệ")
    sepay_token = payload.get("sepay_token")
    # Chuỗi rỗng = form để trống, giữ mã cũ; null tường minh = xóa mã đã
    # lưu (mã lộ mà không có đường xóa thì chỉ còn cách thay mã mới).
    # Toàn khoảng trắng/0/false là dữ liệu rác tường minh, không được
    # bỏ qua lặng lẽ rồi báo đã đổi mã trong nhật ký.
    clear_sepay_token = "sepay_token" in payload and sepay_token is None
    if "sepay_token" in payload and sepay_token is not None and (
            not isinstance(sepay_token, str)
            or (sepay_token != "" and not sepay_token.strip())):
        raise GymError("Mã SePay không hợp lệ")
    if sepay_token:
        # Mã đi vào header Authorization khi hỏi SePay và header webhook
        # khi SePay gọi về: chỉ ASCII in được không khoảng trắng, ký tự
        # có dấu lưu vào là không bao giờ khớp header được nữa.
        if not isinstance(sepay_token, str) or len(sepay_token.strip()) > 512 or any(
            not 33 <= ord(ch) <= 126 for ch in sepay_token.strip()
        ):
            raise GymError("Mã SePay không hợp lệ")
        sepay_token = sepay_token.strip()
    set_setting(conn, "vietqr_bank", bank)
    set_setting(conn, "vietqr_account", account)
    set_setting(conn, "vietqr_account_name", account_name)
    if sepay_token:
        set_setting(conn, "vietqr_sepay_token", sepay_token)
    elif clear_sepay_token:
        set_setting(conn, "vietqr_sepay_token", "")
    # Đổi tài khoản nhận tiền là thao tác nhạy cảm (tiền về nhầm tài khoản
    # là mất): phải ghi nhật ký kèm người đổi. Chỉ ghi 4 số cuối tài khoản,
    # không ghi mã SePay.
    masked = f"••••{account[-4:]}" if len(account) >= 4 else ("••••" if account else "")
    safe_bank = bank if re.fullmatch(r"[A-Z0-9]{2,10}", bank or "") else "—"
    detail = f"Đổi cài đặt VietQR: ngân hàng {safe_bank}"
    if masked:
        detail += f", tài khoản {masked}"
    if sepay_token:
        detail += " (đổi mã SePay)"
    elif clear_sepay_token:
        detail += " (xóa mã SePay)"
    set_setting(conn, "vietqr_version", str(_next_settings_version(
        conn, "vietqr_version", int(current.get("version") or 0))))
    audit(conn, user_id, "update_vietqr_settings", detail)
    result = get_vietqr_settings(conn)
    conn.commit()
    return result


def vietqr_url(conn: sqlite3.Connection, invoice: dict, amount: int) -> str | None:
    settings = get_vietqr_settings(conn)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0 or amount > 10**12:
        return None
    # Cài đặt cũ trong DB có thể là rác từ trước khi có kiểm tra đầu vào:
    # ngân hàng/tài khoản lạ chèn nguyên vào đường dẫn URL QR là vỡ QR
    # hoặc lái sang địa chỉ khác, thà không sinh QR còn hơn sinh QR sai.
    if not _vietqr_bank_valid(settings["bank"]):
        return None
    if not _vietqr_account_valid(settings["account"]):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127
           or unicodedata.category(ch) == "Cf"
           for ch in settings["account_name"]):
        return None
    if len(settings["account_name"]) > 100:
        return None
    if settings["account_name"] and not _clean_visible_text(
            settings["account_name"]):
        return None
    # Không sinh QR cho hóa đơn đã hủy/đã trả đủ (khách quét là tiền về
    # hóa đơn không ghi được), số tiền QR không vượt công nợ còn lại.
    if _invoice_cancelled(invoice.get("status")):
        return None
    if "total_vnd" in invoice:
        debt = invoice_debt(invoice)
        if debt <= 0:
            return None
        amount = min(amount, debt)
    from urllib.parse import quote
    code = _canonical_invoice_code(invoice.get("code"), invoice.get("id"))
    return (
        f"https://img.vietqr.io/image/{settings['bank']}-{settings['account']}-compact2.png"
        f"?amount={amount}&addInfo={quote(code)}&accountName={quote(settings['account_name'])}"
    )


def _sepay_tx_date(value: object) -> str:
    """Thời điểm chuyển tiền của 1 giao dịch SePay, chuẩn hóa về dạng
    YYYY-MM-DD HH:MM:SS giờ VN để đường hỏi SePay và webhook ghi cùng 1
    ghi chú cho cùng 1 giao dịch. Ngày rác trả rỗng (không nhét nguyên văn
    vào ghi chú chống trùng)."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        # Epoch giây/mili-giây (UTC) một số nguồn gửi thay chuỗi giờ.
        if not math.isfinite(value):
            return ""
        seconds = (value / 1_000_000 if abs(value) >= 10**15
                   else value / 1000 if abs(value) >= 10**12 else value)
        if not (946684800 <= seconds < 4102444800):  # ngoài 2000–2100 coi như rác
            return ""
        moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
        return moment.astimezone(timezone(timedelta(hours=7))).strftime("%Y-%m-%d %H:%M:%S")
    if not isinstance(value, str):
        return ""
    raw = unicodedata.normalize("NFKC", value).strip()
    # Epoch dạng chuỗi số (giây/mili-giây) một số nguồn gửi thay số.
    if re.fullmatch(r"[0-9]{10}(?:[0-9]{3}(?:[0-9]{3})?)?", raw):
        return _sepay_tx_date(int(raw))
    def _hour12(hour: str, ampm: str | None) -> str:
        value = int(hour)
        if ampm:
            if ampm.upper() == "PM" and value < 12:
                value += 12
            elif ampm.upper() == "AM" and value == 12:
                value = 0
        return f"{value:02d}"

    # Compact dính liền/có khoảng trắng (20261209210000,
    # 20261209 21:00:00) cũng là cùng thời điểm chuyển.
    compact = re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?"
        r"|(\d{2})(\d{2})(\d{2}))",
        raw)
    if compact:
        raw = (f"{compact.group(1)}-{compact.group(2)}-{compact.group(3)} "
               f"{compact.group(4) or compact.group(7)}:"
               f"{compact.group(5) or compact.group(8)}:"
               f"{compact.group(6) or compact.group(9) or '00'}")
    # Năm/tháng/ngày gạch chéo/chấm/một chữ số (2026/12/9 21:00:00)
    # một số nguồn gửi, giờ 12h kèm AM/PM cũng là cùng thời điểm.
    ymd = re.fullmatch(
        r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})[T ](\d{1,2}):(\d{2})"
        r"(?::(\d{2}))?(?:\s*([AaPp][Mm]))?",
        raw)
    if ymd:
        raw = (f"{ymd.group(1)}-{int(ymd.group(2)):02d}-"
               f"{int(ymd.group(3)):02d} "
               f"{_hour12(ymd.group(4), ymd.group(7))}:{ymd.group(5)}:"
               f"{ymd.group(6) or '00'}")
    # Định dạng VN ngày/tháng/năm kèm giờ (chỉ ngày không giờ vẫn bỏ
    # như dưới: không biết giờ chuyển thật thì mất khóa chống trùng).
    vn = re.fullmatch(
        r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})[T ](\d{1,2}):(\d{2})"
        r"(?::(\d{2}))?(?:\s*([AaPp][Mm]))?",
        raw)
    if vn:
        raw = (f"{vn.group(3)}-{int(vn.group(2)):02d}-"
               f"{int(vn.group(1)):02d} "
               f"{_hour12(vn.group(4), vn.group(7))}:{vn.group(5)}:"
               f"{vn.group(6) or '00'}")
    # Chỉ ngày không giờ thì không biết giờ chuyển thật: ghi thành nửa đêm
    # làm 2 lần chuyển cùng ngày cùng số tiền trùng ghi chú, lần hai mất.
    # Thà coi như không có giờ để đường đếm số lần xuất hiện xử lý.
    if not re.match(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", raw):
        return ""
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is not None:
        # Có offset thì đổi về giờ VN thật; cắt offset như trước làm cùng
        # 1 giao dịch qua poll (Z) và webhook (giờ VN) thành 2 ghi chú
        # khác nhau, ghi tiền 2 lần.
        try:
            moment = moment.astimezone(timezone(timedelta(hours=7))).replace(tzinfo=None)
        except OverflowError:
            return ""
    if not (2000 <= moment.year <= 2100):
        return ""
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _sepay_item_tx_date(item: dict) -> str:
    """Giờ chuyển từ trường đầu tiên đọc được: trường chính rác/rỗng
    không được che giờ hợp lệ ở trường phụ (mất khóa chống trùng)."""
    item = _sepay_canonical_dict(item)
    for key in ("transaction_date", "transactionDate", "transaction_time",
                "transactionTime", "transfer_date", "transferDate",
                "transfer_time", "transferTime", "created_at", "createdAt",
                "paid_at", "paidAt", "payment_date", "paymentDate",
                "value_date", "valueDate", "booking_date", "bookingDate",
                "posted_at", "postedAt", "settled_at", "settledAt",
                "completed_at", "completedAt", "event_time", "eventTime",
                "occurred_at", "occurredAt", "timestamp",
                "date_time", "datetime", "time", "date"):
        tx_date = _sepay_tx_date(item.get(key))
        if tx_date:
            return tx_date
    # Ngày và giờ tách hai trường (date=09-12-2026, time=21:00:00):
    # từng trường riêng không parse được, ghép lại mới có khóa chống trùng.
    for date_key in ("date", "transaction_date", "transfer_date",
                     "payment_date", "value_date"):
        date_value = item.get(date_key)
        if not isinstance(date_value, str):
            continue
        for time_key in ("time", "transaction_time", "transfer_time",
                         "payment_time"):
            time_value = item.get(time_key)
            if not isinstance(time_value, str):
                continue
            tx_date = _sepay_tx_date(
                f"{date_value.strip()} {time_value.strip()}")
            if tx_date:
                return tx_date
    return ""


def _sepay_codes(content: object) -> list[str]:
    """Mã hóa đơn HDxxxxxx trong nội dung chuyển khoản.

    Chấp nhận viết thường và khoảng trắng/gạch giữa HD và số (ngân hàng
    hay chèn), nhưng mã 7 số HD0000012 không được khớp hóa đơn HD000001.
    """
    if isinstance(content, bool) or not isinstance(content, (str, int)):
        return []
    # Nội dung toàn giác (ＨＤ０００００１) hoặc chèn ký tự vô hình giữa
    # HD và số vẫn là cùng mã hóa đơn: chuẩn hóa NFKC + bỏ ký tự định
    # dạng vô hình trước khi khớp.
    text = unicodedata.normalize("NFKC", str(content))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    # Số cũng có thể bị ngân hàng nhóm lại (HD-000-001): nhận 6 chữ số
    # cách nhau bởi dấu phân cách, vẫn chặn mã 7 số dính liền.
    return [
        "HD" + re.sub(r"[^0-9]", "", digits)
        for digits in re.findall(
            r"HD[\s\-._/:]*((?:[0-9][\s\-._/:]*){5}[0-9])(?![0-9])",
            text.upper())
    ]


def _sepay_item_codes(item: dict) -> set[str]:
    """Mã HD gom từ mọi trường nội dung: SePay để nội dung ở content,
    description, transaction_content hoặc trích sẵn vào code — chỉ đọc
    trường đầu tiên không trống thì mã ở trường phụ bị bỏ, tiền về mà
    không ghi. Hai mã khác nhau ở hai trường vẫn là không khớp."""
    item = _sepay_canonical_dict(item)
    codes: set[str] = set()
    for key in ("transaction_content", "transactionContent",
                "transfer_content", "transferContent", "content",
                "addInfo", "add_info", "payment_content", "paymentContent",
                "payment_code", "paymentCode", "order_code", "orderCode",
                "invoice_code", "invoiceCode", "bank_content", "bankContent",
                "description", "memo", "remark", "note", "narrative",
                "message", "code"):
        codes.update(_sepay_codes(item.get(key)))
    return codes


def _sepay_item_refs(item: dict) -> list[str]:
    """Mọi mã định danh giao dịch: id SePay + mã tham chiếu ngân hàng.
    Poll ưu tiên reference_number còn webhook ưu tiên id nên cùng 1 giao
    dịch hai đường cho 2 ghi chú khác nhau — chống trùng phải xét cả hai."""
    item = _sepay_canonical_dict(item)
    refs: list[str] = []
    for key in ("id", "transaction_id", "transactionId",
                "reference_number", "referenceNumber", "referenceCode",
                "reference_code", "reference_id", "referenceId",
                "reference", "uuid", "txn_id", "txnId",
                "external_id", "externalId", "payment_id", "paymentId",
                "transfer_id", "transferId",
                "transaction_code", "transactionCode", "trace_id", "traceId",
                "ft_code", "bank_ref", "bankRef", "unique_id", "uniqueId"):
        ref = _sepay_ref(item.get(key))
        if ref and ref not in refs:
            refs.append(ref)
    return refs


def _sepay_norm_word(value: object) -> str:
    """Chuẩn hóa nhãn trạng thái/hướng: toàn giác, có dấu tiếng Việt,
    khoảng trắng/gạch đều về một dạng để so ("tiền ra" = "tienra")."""
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value).strip().lower()
    text = text.replace("đ", "d")
    text = "".join(ch for ch in unicodedata.normalize("NFD", text)
                   if unicodedata.category(ch) != "Mn")
    return re.sub(r"[\s\-_./]+", "", text)


def _sepay_canonical_key(key: object) -> str:
    text = unicodedata.normalize("NFKC", str(key or ""))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc")).strip()
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z][a-z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"[\s.\-]+", "_", text).strip("_").lower()


_SEPAY_KNOWN_KEYS = frozenset({
    "id", "transaction_id", "transactionId", "reference_number",
    "referenceNumber", "referenceCode", "reference_code", "reference_id",
    "referenceId", "reference", "uuid", "txn_id", "txnId", "external_id",
    "externalId", "payment_id", "paymentId", "transfer_id", "transferId",
    "transaction_code", "transactionCode", "trace_id", "traceId",
    "ft_code", "bank_ref", "bankRef", "unique_id", "uniqueId",
    "transaction_content", "transactionContent", "transfer_content",
    "transferContent", "content", "addInfo", "add_info", "payment_content",
    "paymentContent", "payment_code", "paymentCode", "order_code",
    "orderCode", "invoice_code", "invoiceCode", "bank_content",
    "bankContent", "description", "memo", "remark", "note", "narrative",
    "message", "code", "transaction_date", "transactionDate",
    "transaction_time", "transactionTime", "transfer_date", "transferDate",
    "transfer_time", "transferTime", "created_at", "createdAt", "paid_at",
    "paidAt", "payment_date", "paymentDate", "value_date", "valueDate",
    "booking_date", "bookingDate", "posted_at", "postedAt", "settled_at",
    "settledAt", "completed_at", "completedAt", "event_time", "eventTime",
    "occurred_at", "occurredAt", "timestamp", "date_time", "datetime",
    "time", "date", "payment_time", "status", "transaction_status",
    "transactionStatus", "state", "verify_result", "verifyResult",
    "success", "is_success", "isSuccess", "result", "transferType",
    "transfer_type", "direction", "type", "amount_out", "amountOut",
    "amount_in", "amountIn", "transferAmount", "transfer_amount",
    "amount", "ok", "error", "error_message", "errorMessage",
    "resultCode", "result_code", "detail", "msg", "data", "transactions",
    "transactionList", "transaction_list", "records", "payments", "items",
    "results", "rows", "list", "payload", "response", "transaction",
    "pagination", "meta", "total_pages", "totalPages", "last_page",
    "lastPage", "has_next", "hasNext", "has_next_page", "hasNextPage",
    "has_more", "hasMore", "next_page", "nextPage", "total", "total_count",
    "totalCount", "count", "totalRecords", "total_records", "total_items",
    "totalItems", "links", "next", "rel", "href", "url",
})


def _sepay_canonical_dict(value: object) -> object:
    """Khóa payload biến thể hoa thường/toàn giác/dấu phân cách/
    PascalCase (Content, ａｍｏｕｎｔ＿ｉｎ, reference-number) vẫn là
    cùng trường: so nguyên văn thì tiền về không ghi, envelope lỗi
    toàn giác vẫn ghi tiền. Khóa alias đã biết giữ nguyên để trường
    phụ hợp lệ không bị trường chính rác che mất khi gộp khóa."""
    if isinstance(value, list):
        return [_sepay_canonical_dict(item) for item in value]
    if not isinstance(value, dict):
        return value
    result: dict = {}
    for key, item_value in value.items():
        if key in _SEPAY_KNOWN_KEYS:
            result[key] = _sepay_canonical_dict(item_value)
    for key, item_value in value.items():
        if key in _SEPAY_KNOWN_KEYS:
            continue
        canonical = _sepay_canonical_key(key)
        if not canonical:
            continue
        if canonical not in result or result[canonical] in (None, ""):
            result[canonical] = _sepay_canonical_dict(item_value)
    return result


def _sepay_flatten(item: dict) -> dict:
    """Gộp trường giao dịch lồng trong transaction/data lên tầng ngoài:
    tầng ngoài có số tiền mà mã HD nằm trong lớp lồng thì vẫn khớp."""
    result = _sepay_canonical_dict(item)
    for _ in range(3):
        inner = None
        for key in ("transaction", "data", "payload", "response"):
            if isinstance(result.get(key), dict):
                inner = result[key]
                break
        if inner is None:
            break
        for key, value in inner.items():
            if key not in result or result[key] in (None, ""):
                result[key] = value
        for key in ("transaction", "payload", "response"):
            result.pop(key, None)
        if isinstance(result.get("data"), dict):
            result.pop("data", None)
    return result


def _sepay_item_failed(item: dict) -> bool:
    """Giao dịch chưa thành công (failed/pending/cancelled/reversed...)
    không được ghi thu: tiền chưa về hoặc đã bị hoàn/hủy."""
    item = _sepay_canonical_dict(item)
    for key in ("status", "transaction_status", "transactionStatus",
                "state", "verify_result", "verifyResult",
                "success", "is_success", "isSuccess", "result"):
        value = item.get(key)
        # Trạng thái dạng bool/số 0 (status=false, success=0) cũng là
        # giao dịch chưa thành công, không chỉ dạng chữ.
        if value is False or (
                isinstance(value, (int, float))
                and not isinstance(value, bool) and value == 0):
            return True
        if _sepay_norm_word(value) in {
            "failed", "fail", "error", "cancelled", "canceled", "pending",
            "processing", "reversed", "refunded", "denied", "rejected",
            "void", "voided", "expired", "thatbai", "dangxuly", "dahuy",
            "huy", "hoantien", "choduyet", "chuathanhcong",
            "khongthanhcong", "unsuccessful", "declined",
            "dahoantien", "dahoan", "dangcho", "choxuly", "dangchoduyet",
            "bituchoi", "inprogress", "chargeback", "awaiting",
            "awaitingconfirmation", "onhold", "dispute", "disputed",
            "false", "off", "no",
        }:
            return True
    return False


def _sepay_is_outgoing(item: dict) -> bool:
    """Giao dịch tiền ra không bao giờ được ghi thu cho hóa đơn, kể cả khi
    nội dung chứa mã HD (chủ phòng chuyển tiền đi ghi nội dung đó)."""
    item = _sepay_canonical_dict(item)
    for key in ("transferType", "transfer_type", "direction", "type"):
        if _sepay_norm_word(item.get(key)) in {
            "out", "outgoing", "outbound", "debit", "dr", "db", "chi",
            "chira", "withdrawal", "moneyout", "tienra", "ruttien",
            "chuyenra", "tiendi", "chuyendi", "ghino", "outward",
            "paymentout", "outgoingpayment", "sentout",
        }:
            return True
    # Chỉ có amount_out (không có tiền vào) là giao dịch ra kể cả khi
    # transferAmount vẫn mang số tiền: lấy transferAmount ghi thu là
    # ghi oan khoản chủ phòng đã chi đi.
    amount_out = max(_sepay_amount_value(item.get("amount_out")),
                     _sepay_amount_value(item.get("amountOut")))
    amount_in = max(_sepay_amount_value(item.get("amount_in")),
                    _sepay_amount_value(item.get("amountIn")))
    return amount_out > 0 and amount_in <= 0


def _sepay_ref(value: object) -> str:
    if isinstance(value, bool):
        return ""
    if isinstance(value, float):
        # Mã giao dịch số nguyên gửi dạng 123.0 vẫn là mã 123.
        if not math.isfinite(value) or value != int(value) or abs(value) > 10**18:
            return ""
        value = int(value)
    if not isinstance(value, (str, int)):
        return ""
    # Ký tự điều khiển/vô hình trong mã (123 + zero-width) là cùng một
    # giao dịch với mã sạch: giữ nguyên thì chống trùng không nhận ra.
    ref = "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value))
        if ord(ch) >= 32 and ord(ch) != 127
        and unicodedata.category(ch) != "Cf").strip()
    # Cùng mã giao dịch số, poll gửi "00123" còn webhook gửi 123 là một:
    # giữ nguyên dạng chữ thì chống trùng không nhận ra, ghi tiền 2 lần.
    # Dạng số thực chuỗi "123.0"/"+123"/toàn giác cũng là cùng mã.
    numeric_ref = re.fullmatch(r"\+?([0-9]+)(?:\.0+)?", ref)
    if numeric_ref:
        ref = numeric_ref.group(1).lstrip("0") or "0"
    # Mã placeholder dùng chung mọi giao dịch (0, GUID toàn 0, null...)
    # không phải mã định danh: giữ lại thì khoản thật thứ hai bị chống
    # trùng nuốt mất.
    if ref.lower() in {"0", "null", "none", "-", "n/a", "na"} or \
            re.fullmatch(r"0+(?:-0+)+", ref):
        return ""
    if len(ref) > 128:
        # Cắt cụt 128 ký tự làm hai mã dài khác nhau ở đuôi thành một,
        # khoản thật thứ hai bị coi trùng: giữ tiền tố + băm toàn mã.
        digest = hashlib.sha256(ref.encode("utf-8")).hexdigest()[:27]
        ref = f"{ref[:100]}-{digest}"
    return ref


def _sepay_amount_value(raw: object) -> int:
    """Số tiền SePay: số nguyên/chuỗi số; chuỗi nhóm nghìn kiểu VN
    (300.000 / 300,000) hiểu đúng, bool/inf/nan/khổng lồ trả 0."""
    if isinstance(raw, bool) or raw is None or raw == "":
        return 0
    if isinstance(raw, int):
        return raw if abs(raw) <= 10**12 else 0
    if isinstance(raw, float):
        # Tiền VNĐ nguyên: số lẻ cắt cụt là ghi thiếu tiền khách đã chuyển.
        if not math.isfinite(raw) or abs(raw) > 10**12 or raw != int(raw):
            return 0
        return int(raw)
    if isinstance(raw, str):
        # Số toàn giác (１００００) và đuôi tiền tệ (10.000đ / VND) vẫn
        # là cùng số tiền ngân hàng báo.
        text = re.sub(
            r"\s+", "", unicodedata.normalize("NFKC", raw).strip())
        text = re.sub(r"(?i)^(?:vnđ|vnd|₫|đ)", "", text)
        text = re.sub(r"(?i)(?:vnđ|vnd|₫|đ)$", "", text)
        # Chỉ chữ số ASCII: float() nhận cả "1e6"/"300_000"/chữ số Ả Rập,
        # những dạng đó không phải số tiền ngân hàng gửi.
        grouped = re.fullmatch(r"([+-]?[0-9]{1,3}(?:[.,][0-9]{3})+)[.,]00", text)
        if grouped:
            text = grouped.group(1)
        if re.fullmatch(r"[+-]?[0-9]{1,3}([.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
            return value if abs(value) <= 10**12 else 0
        plain = re.fullmatch(r"([+-]?[0-9]+)(?:[.,]00)?", text)
        if plain:
            value = int(plain.group(1))
            return value if abs(value) <= 10**12 else 0
        return 0
    return 0


def _canonical_sepay_note(value: object) -> str:
    """Ghi chú chống trùng biến thể hoa thường/toàn giác/vô hình/BLOB
    chèn lúc app đang chạy vẫn là cùng khóa: so nguyên văn trong SQL
    thì khoản đã ghi không nhận ra, tiền ghi lần hai."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc") and ord(ch) != 127)
    text = " ".join(text.split())
    match = re.fullmatch(
        r"sepay(?:\s*#\s*(.+?)|\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}))?",
        text, flags=re.IGNORECASE)
    if not match:
        return text
    if match.group(1):
        ref = _sepay_ref(match.group(1))
        return f"SePay #{ref}" if ref else "SePay"
    if match.group(2):
        return f"SePay {match.group(2)}"
    return "SePay"


def _sepay_note(ref: str, tx_date: str) -> str:
    """Ghi chú khoản thu SePay: có mã giao dịch thì theo mã; không có mã
    thì theo thời điểm chuyển (2 lần chuyển cùng số tiền khác thời điểm
    là 2 khoản khác nhau); không có cả 2 thì chỉ còn 'SePay'."""
    if ref:
        return f"SePay #{ref}"
    if tx_date:
        return f"SePay {tx_date}"
    return "SePay"


def _sepay_audit_exists(conn: sqlite3.Connection, details: list[str]) -> bool:
    """Nhật ký khoản chưa khớp biến thể toàn giác/vô hình chèn lúc app
    đang chạy vẫn là cùng dấu vết: so nguyên văn thì gửi lại spam thêm
    dòng hoàn tiền trùng."""
    def _canonical(value: object) -> str:
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode("utf-8", errors="ignore")
        text = unicodedata.normalize("NFKC", str(value or ""))
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch) not in ("Cf", "Cc"))
        return " ".join(text.split())

    wanted = {_canonical(detail) for detail in details}
    return any(
        _canonical(row["detail"]) in wanted
        for row in conn.execute(
            "SELECT detail FROM audit_logs"
            " WHERE action = 'sepay_unmatched'").fetchall())


@_serialized
def _audit_sepay_unmatched(conn: sqlite3.Connection, code: str, amount: int, note: str,
                           reason: str = "đã hủy", alt_notes: tuple[str, ...] = (),
                           occurrence: int = 1) -> None:
    """Tiền QR về hóa đơn đã hủy/đã thanh toán đủ: không ghi vào hóa đơn
    được, nhưng phải để lại nhật ký cho lễ tân biết mà hoàn lại cho khách —
    im lặng là mất tiền của khách. Chống trùng theo ghi chú giao dịch để
    poll/webhook gửi lại không spam nhật ký."""
    # Hai khoản không mã/không giờ trong cùng một lô/danh sách là hai
    # khoản thật khác nhau: đánh số khoản để nhật ký không gộp mất một
    # khoản cần hoàn (gửi lại cùng lô vẫn trùng đúng số khoản đó).
    suffix = f" (khoản {occurrence})" if occurrence > 1 else ""
    details = [
        _audit_text(
            f"SePay nhận {amount:,}đ cho hóa đơn {code} {reason} ({n}){suffix}, cần hoàn lại cho khách".replace(",", "."))
        for n in (note, *alt_notes)
    ]
    if not _sepay_audit_exists(conn, details):
        audit(conn, None, "sepay_unmatched", details[0])


@_serialized
def _audit_sepay_excess(conn: sqlite3.Connection, code: str, excess: int, note: str,
                        alt_notes: tuple[str, ...] = ()) -> None:
    """Khách chuyển thừa hơn công nợ: phần ghi vào hóa đơn bị kẹp theo nợ,
    phần thừa phải có dấu vết để hoàn lại, không mất hút."""
    if excess <= 0:
        return
    details = [
        _audit_text(
            f"SePay nhận thừa {excess:,}đ cho hóa đơn {code} ({n}), cần hoàn lại cho khách".replace(",", "."))
        for n in (note, *alt_notes)
    ]
    if not _sepay_audit_exists(conn, details):
        audit(conn, None, "sepay_unmatched", details[0])


def _sepay_token_current(conn: sqlite3.Connection, token: object) -> bool:
    # Mã cũ lưu thừa khoảng trắng hai đầu vẫn là cùng mã (đường poll đã
    # trim khi hỏi SePay, webhook so nguyên văn thì chặn oan mãi).
    stored = _sepay_stored_token(conn)
    return _token_equals(_normalize_sepay_token(token), stored)


def _sepay_envelope_error(data: dict) -> bool:
    """Envelope SePay báo lỗi mọi biến thể (success/ok/error/code/status/
    resultCode): kèm data mà vẫn ghi tiền là ghi theo phản hồi đã báo lỗi;
    im lặng coi như chưa có tiền thì lễ tân chờ mãi không biết sai mã."""
    data = _sepay_canonical_dict(data)
    for key in ("success", "ok", "isSuccess", "is_success"):
        value = data.get(key)
        if value is False or value == 0 and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if _sepay_norm_word(value) in {
                "false", "0", "error", "failed", "fail", "off", "no"}:
            return True
    for key in ("error", "error_message", "errorMessage"):
        error = data.get(key)
        if isinstance(error, str) and error.strip():
            return True
        if isinstance(error, (dict, list)) and error:
            return True
        if isinstance(error, (int, float)) and not isinstance(error, bool) and error:
            return True
    for key in ("result", "state"):
        if _sepay_norm_word(data.get(key)) in {
                "error", "failed", "fail", "off", "no", "false"}:
            return True
    # Envelope chỉ mang message lỗi (Invalid token...) kèm data cũ vẫn
    # ghi tiền theo phản hồi đã báo lỗi; message thành công/nội dung
    # chuyển khoản mã HD không chứa các cụm này.
    for key in ("message", "detail", "msg"):
        text = _sepay_norm_word(data.get(key))
        if any(marker in text for marker in (
                "invalidtoken", "invalidkey", "unauthorized",
                "unauthenticated", "accessdenied", "thatbai",
                "khongthanhcong")):
            return True
    for key in ("code", "status", "resultCode", "result_code"):
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and value >= 400:
            return True
        if isinstance(value, str):
            text = re.sub(r"[\s\-_]+", "",
                          unicodedata.normalize("NFKC", value).strip().lower())
            if text in {"error", "failed", "fail", "err", "unauthorized",
                        "forbidden", "unauthenticated", "invalidtoken",
                        "invalidkey", "accessdenied"}:
                return True
            if re.fullmatch(r"[0-9]+", text) and int(text) >= 400:
                return True
            prefixed = re.fullmatch(r"(?:e|err)([0-9]{3})", text)
            if prefixed and int(prefixed.group(1)) >= 400:
                return True
    return False


def _sepay_bare_recorded_total(conn: sqlite3.Connection, invoice_id: int) -> int:
    """Tổng tiền khoản SePay không mã/không giờ đã ghi cho hóa đơn.

    Khoản dạng này chỉ phân biệt được bằng lũy kế: tổng tiền các giao
    dịch đã thấy trong danh sách/lô so với tổng đã ghi. Đếm số khoản
    theo số tiền ghi được thì khoản bị kẹp theo nợ (chuyển 300, ghi
    200) làm khoản giống hệt tiếp theo bị coi là trùng.
    """
    # Ghi chú/mã hóa đơn/số tiền biến thể chèn lúc app đang chạy bị
    # SUM/WHERE nguyên văn tính 0/mất khoản: xét giá trị thật ở Python.
    return sum(
        _legacy_stored_int(row["amount_vnd"])
        for row in conn.execute(
            "SELECT invoice_id, amount_vnd, note FROM payments").fetchall()
        if _canonical_sepay_note(row["note"]) == "SePay"
        and _safe_id_or_none(row["invoice_id"]) == invoice_id)


def _sepay_parse_json_text(value: object) -> object:
    """JSON bọc trong chuỗi (double-encoded) bóc một lớp; không phải
    chuỗi JSON thì trả nguyên giá trị."""
    if isinstance(value, str):
        try:
            return json.loads(value.strip().lstrip("\ufeff"))
        except (ValueError, RecursionError):
            return value
    return value


def _sepay_poll_items(data: dict) -> list:
    data = _sepay_canonical_dict(data)
    items = _sepay_parse_json_text(data.get("data"))
    if items is not None and not isinstance(items, (list, dict)):
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    if isinstance(items, dict):
        for key in ("transactions", "transactionList", "transaction_list",
                    "records", "payments", "data", "items", "results",
                    "rows", "list", "content"):
            nested = _sepay_parse_json_text(items.get(key))
            if isinstance(nested, list):
                items = nested
                break
        else:
            # data là một giao dịch đơn lẻ, không phải danh sách.
            if _sepay_item_codes(_sepay_flatten(items)) or _sepay_item_amount(items):
                items = [items]
    if not isinstance(items, list):
        items = None
        for key in ("transactions", "transactionList", "transaction_list",
                    "records", "payments", "results", "items", "rows",
                    "list", "content"):
            nested = _sepay_parse_json_text(data.get(key))
            if isinstance(nested, list):
                items = nested
                break
    if items is None:
        # Tầng ngoài chính là một giao dịch đơn lẻ.
        items = [data] if (_sepay_item_codes(_sepay_flatten(data))
                           or _sepay_item_amount(data)) else []
    if not isinstance(items, list):
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    return items


def _sepay_meta_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return int(value) if math.isfinite(value) else 0
    if isinstance(value, str):
        text = unicodedata.normalize("NFKC", value).strip()
        if re.fullmatch(r"[0-9][0-9., ]*", text):
            return int(re.sub(r"[., ]", "", text))
    return 0


def _sepay_has_next_page(data: dict, page: int, collected: int) -> bool:
    """Còn trang giao dịch nữa không: chỉ lấy trang đầu thì khoản tiền ở
    trang hai (nhiều khoản cùng nội dung) mất hút, lễ tân chờ mãi."""
    data = _sepay_canonical_dict(data)
    metas = [data]
    for key in ("pagination", "meta"):
        if isinstance(data.get(key), dict):
            metas.append(data[key])
    if isinstance(data.get("data"), dict):
        for key in ("pagination", "meta"):
            if isinstance(data["data"].get(key), dict):
                metas.append(data["data"][key])
    for meta in metas:
        for key in ("total_pages", "totalPages", "last_page", "lastPage"):
            if _sepay_meta_int(meta.get(key)) > page:
                return True
        for key in ("has_next", "hasNext", "has_next_page",
                    "hasNextPage", "has_more", "hasMore"):
            value = meta.get(key)
            if value is True or (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool) and value >= 1) or \
                    _sepay_norm_word(value) in {"true", "yes", "on", "1"}:
                return True
        if _sepay_meta_int(meta.get("next_page") or meta.get("nextPage")) > page:
            return True
        for key in ("total", "total_count", "totalCount", "count",
                    "totalRecords", "total_records", "total_items",
                    "totalItems"):
            total = _sepay_meta_int(meta.get(key))
            if total > collected:
                return True
    links = data.get("links")
    if isinstance(links, dict) and links.get("next"):
        return True
    if isinstance(links, list) and any(
            isinstance(link, dict)
            and _sepay_norm_word(link.get("rel")) == "next"
            and (link.get("href") or link.get("url"))
            for link in links):
        return True
    return False


def check_sepay_payment(conn: sqlite3.Connection, invoice_id: int, still_authorized=None) -> dict:
    """Hỏi SePay xem đã có tiền chuyển khoản với nội dung mã hóa đơn chưa; có thì ghi nhận luôn.

    still_authorized: server truyền hàm xét lại phiên/quyền ngay trước khi
    ghi tiền — hỏi SePay qua mạng mất vài giây, tài khoản có thể bị khóa/
    hạ quyền trong lúc đó mà khoản thu vẫn ghi theo quyền cũ.
    """
    token = _sepay_stored_token(conn)
    if not token:
        raise GymError("Chưa cấu hình mã SePay, vào trang Thanh toán để nhập")
    invoice = get_invoice(conn, invoice_id)
    debt = invoice_debt(invoice)
    # Hóa đơn hủy/đã trả đủ có nợ = 0 nhưng vẫn phải hỏi SePay: khách lỡ
    # chuyển vào thì ghi audit sepay_unmatched để hoàn tiền (vòng 21/30),
    # không được trả "đã thanh toán" ngay ở đây.
    base_url = (
        "https://userapi.sepay.vn/v2/transactions?transfer_type=in&per_page=20&transaction_content="
        + urllib.parse.quote(invoice["code"])
    )
    items: list = []
    for page in range(1, 21):
        url = base_url if page == 1 else f"{base_url}&page={page}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                try:
                    raw = resp.read(5_000_001)
                except TypeError:
                    raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise GymError(f"Không hỏi được SePay (mã {exc.code}), kiểm tra lại mã SePay")
        except urllib.error.URLError:
            raise GymError("Không kết nối được SePay, kiểm tra mạng")
        except (TimeoutError, OSError):
            raise GymError("SePay trả lời quá chậm, thử lại sau")
        except ValueError:
            # Mã SePay cũ trong DB chứa ký tự lạ làm header không gửi được.
            raise GymError("Mã SePay không hợp lệ, kiểm tra lại mã SePay")
        if len(raw) > 5_000_000:
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        if raw[:2] == b"\x1f\x8b":
            # Máy chủ nén gzip dù không xin: giải có trần như dữ liệu thô,
            # không để JSON hỏng làm lễ tân chờ tiền mãi.
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                    raw = gz.read(5_000_001)
            except (OSError, EOFError):
                raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
            if len(raw) > 5_000_000:
                raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        elif raw[:1] == b"\x78":
            # Nén deflate (zlib) cũng giải có trần như gzip.
            try:
                raw = zlib.decompressobj().decompress(raw, 5_000_001)
            except zlib.error:
                raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
            if len(raw) > 5_000_000:
                raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        elif raw.strip()[:1] not in (b"{", b"[", b'"', b"\xef", b"\xff", b"\xfe"):
            # Raw deflate không header zlib: thử giải có trần, hỏng thì
            # giữ nguyên để khâu JSON báo dữ liệu lạ như cũ.
            try:
                decoded = zlib.decompressobj(-15).decompress(
                    raw, 5_000_001)
            except zlib.error:
                decoded = b""
            if decoded:
                if len(decoded) > 5_000_000:
                    raise GymError(
                        "SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
                raw = decoded
        try:
            # json.loads(bytes) tự nhận BOM/UTF-16; chuỗi JSON bọc thêm
            # một lớp (double-encoded) bóc tiếp.
            data = _sepay_parse_json_text(json.loads(raw))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        if not isinstance(data, dict):
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        if _sepay_envelope_error(data):
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        page_items = _sepay_poll_items(data)
        items.extend(page_items)
        if not page_items or not _sepay_has_next_page(data, page, len(items)):
            break
    # 2 lần chuyển cùng số tiền, không có mã giao dịch thì lần 2 không được
    # tính trùng với lần 1: có thời điểm chuyển thì phân biệt bằng ghi chú,
    # không có thì đếm số lần xuất hiện trong danh sách SePay trả về so với
    # số khoản đã ghi. Gặp item đã ghi thì xét item sau, không trả về ngay
    # (danh sách cũ-trước mà trả về sớm thì giao dịch mới phía sau mất hút).
    # Một lần hỏi ghi hết các khoản một phần mới thấy, không dừng ở khoản
    # đầu rồi báo như đã trả đủ.
    own_matched = False
    recorded_total = 0
    seen_bare_total = 0
    seen_unmatched: dict[str, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        item = _sepay_flatten(item)
        if _sepay_is_outgoing(item) or _sepay_item_failed(item):
            continue
        amount = _sepay_item_amount(item)
        codes = _sepay_item_codes(item)
        if codes != {invoice["code"]} or amount <= 0:
            continue
        refs = _sepay_item_refs(item)
        ref = refs[0] if refs else ""
        tx_date = _sepay_item_tx_date(item)
        note = _sepay_note(ref, tx_date)
        alt_notes = tuple(_sepay_note(r, tx_date) for r in refs[1:])
        # Kiểm tra trùng + ghi tiền phải nguyên tử dưới 1 khóa: 2 tab cùng
        # hỏi SePay 1 giao dịch thì tab sau phải thấy tab trước đã ghi,
        # không ghi lần 2 và không báo lỗi "vượt công nợ" oan. Chỉ khóa
        # đoạn này, không khóa lúc gọi SePay qua mạng.
        with _write_txn(conn):
            # Mã SePay/quyền tài khoản có thể đã đổi trong lúc hỏi qua
            # mạng: xét lại ngay trước khi ghi tiền.
            if not _sepay_token_current(conn, token):
                raise GymError("Mã SePay đã thay đổi, thử lại sau")
            if still_authorized is not None and not still_authorized():
                raise PermissionError("Chưa đăng nhập")
            fresh_invoice = get_invoice(conn, invoice_id)
            if _invoice_cancelled(fresh_invoice["status"]):
                occurrence = 1
                if not ref and not tx_date:
                    seen_unmatched["cancelled"] = seen_unmatched.get("cancelled", 0) + 1
                    occurrence = seen_unmatched["cancelled"]
                _audit_sepay_unmatched(conn, invoice["code"], amount, note, alt_notes=alt_notes, occurrence=occurrence)
                continue
            fresh_debt = invoice_debt(fresh_invoice)
            if fresh_debt <= 0:
                # Đã trả đủ: giao dịch này đã ghi rồi thì trùng bình thường,
                # chưa ghi (thu tay trả đủ trước, khách vẫn chuyển QR) thì
                # để nhật ký hoàn tiền.
                already = (
                    _sepay_existing_payment(conn, note, invoice_id, amount, ref or tx_date, amount=amount, alt_notes=alt_notes)
                    if (ref or tx_date) else
                    _sepay_existing_payment(conn, note, invoice_id, amount, "", amount=amount)
                )
                if not already:
                    occurrence = 1
                    if not ref and not tx_date:
                        seen_unmatched["paid"] = seen_unmatched.get("paid", 0) + 1
                        occurrence = seen_unmatched["paid"]
                    _audit_sepay_unmatched(conn, invoice["code"], amount, note, reason="đã thanh toán đủ", alt_notes=alt_notes, occurrence=occurrence)
                continue
            pay = min(amount, fresh_debt)
            if ref or tx_date:
                existing = _sepay_existing_payment(conn, note, invoice_id, pay, ref or tx_date, amount=amount, alt_notes=alt_notes)
                if existing:
                    # Mã giao dịch đã ghi cho hóa đơn khác không phải tiền
                    # của hóa đơn này: không báo đã nhận một phần oan.
                    if int(existing["invoice_id"]) == int(invoice_id):
                        own_matched = True
                    continue
            else:
                seen_bare_total += amount
                if seen_bare_total <= _sepay_bare_recorded_total(conn, invoice_id):
                    own_matched = True
                    continue
            record_payment(conn, {"invoice_id": invoice_id, "amount_vnd": pay, "method": "transfer", "note": note}, commit=False)
            audit(conn, None, "sepay_payment", f"SePay tự động thu {pay:,}đ hóa đơn {invoice['code']}".replace(",", "."))
            _audit_sepay_excess(conn, invoice["code"], amount - pay, note, alt_notes=alt_notes)
            recorded_total += pay
            own_matched = True
    fresh_invoice = get_invoice(conn, invoice_id)
    fresh_debt = invoice_debt(fresh_invoice)
    if _invoice_cancelled(fresh_invoice["status"]):
        return {"paid": False, "amount": recorded_total, "invoice": invoice["code"],
                "cancelled": True, "debt_vnd": 0, "fully_paid": False}
    if recorded_total > 0:
        return {"paid": True, "amount": recorded_total, "invoice": invoice["code"],
                "debt_vnd": fresh_debt, "fully_paid": fresh_debt <= 0}
    if own_matched or fresh_debt <= 0:
        return {"paid": True, "amount": 0, "invoice": invoice["code"], "duplicate": True,
                "debt_vnd": fresh_debt, "fully_paid": fresh_debt <= 0}
    return {"paid": False, "invoice": invoice["code"], "amount": 0,
            "debt_vnd": fresh_debt, "fully_paid": False}

def _sepay_amount_in(item: dict) -> int | None:
    """amount_in đọc được thì trả số đó (kể cả 0 tường minh của giao dịch
    ra); rỗng/rác thì trả None để lấy số tiền dự phòng, không để trường
    rác che mất khoản thật ở transferAmount."""
    item = _sepay_canonical_dict(item)
    for key in ("amount_in", "amountIn"):
        raw = item.get(key)
        if raw in (None, ""):
            continue
        value = _sepay_amount_value(raw)
        if value != 0:
            return value
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return value
        if isinstance(raw, str) and re.fullmatch(
                r"[+-]?[0-9][0-9., ]*",
                unicodedata.normalize("NFKC", raw).strip()):
            return value
    return None


def _sepay_item_amount(item: dict) -> int:
    """Số tiền vào của một giao dịch SePay trả về. amount_in = 0 tường
    minh thì chỉ dùng nó — giao dịch ra mà lấy transferAmount là ghi thu
    oan tiền đã chi đi."""
    item = _sepay_canonical_dict(item)
    amount_in = _sepay_amount_in(item)
    if amount_in is not None:
        return amount_in
    amount = _sepay_amount_value(item.get("transferAmount"))
    if amount == 0:
        amount = _sepay_amount_value(item.get("transfer_amount"))
    if amount == 0:
        amount = _sepay_amount_value(item.get("amount"))
    return amount


def _webhook_amount(payload: dict) -> int:
    """Số tiền webhook gửi, cùng luật amount_in như đường poll;
    transferAmount = 0 mà amount có tiền thì lấy amount, không để
    trường 0 che mất khoản thật."""
    payload = _sepay_canonical_dict(payload)
    amount_in = _sepay_amount_in(payload)
    if amount_in is not None:
        return amount_in
    amount = _sepay_amount_value(payload.get("transferAmount"))
    if amount == 0:
        amount = _sepay_amount_value(payload.get("transfer_amount"))
    if amount == 0:
        amount = _sepay_amount_value(payload.get("amount"))
    return amount


def _sepay_tx_utc(tx_date: str) -> str:
    """Thời điểm chuyển (giờ VN do SePay báo, dạng YYYY-MM-DD HH:MM:SS)
    đổi về UTC để so với paid_at trong DB. Không đổi được thì trả rỗng."""
    try:
        naive = datetime.strptime(tx_date, "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return ""
    return naive.replace(tzinfo=timezone(timedelta(hours=7))).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _sepay_existing_payment(conn: sqlite3.Connection, note: str, invoice_id: int, pay: int, ref: str, amount: int | None = None,
                            alt_notes: tuple[str, ...] = ()):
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
    # Ghi chú/mã hóa đơn/số tiền/giờ ghi biến thể chèn lúc app đang
    # chạy bị WHERE nguyên văn bỏ sót: xét giá trị thật ở Python.
    payments = [{
        "id": _safe_id_or_none(row["id"]) or 0,
        "invoice_id": _safe_id_or_none(row["invoice_id"]) or 0,
        "amount_vnd": _legacy_stored_int(row["amount_vnd"]),
        "note": _canonical_sepay_note(row["note"]),
        "paid_at": row["paid_at"],
    } for row in conn.execute(
        "SELECT id, invoice_id, amount_vnd, note, paid_at FROM payments"
        " ORDER BY id").fetchall()]
    if ref:
        notes = {_canonical_sepay_note(n) for n in (note, *alt_notes)}
        # Mã giao dịch ngân hàng chỉ thuộc một khoản tiền: đã ghi cho hóa
        # đơn này mà cùng mã lại khai cho hóa đơn khác thì vẫn là khoản cũ,
        # không ghi lần hai. Ghi chú theo giờ chuyển thì hai khoản khác
        # nhau vẫn có thể trùng giây nên chỉ xét trong cùng hóa đơn.
        global_ref = any(n.startswith("SePay #") for n in notes)
        for payment in payments:
            if payment["note"] in notes and (
                    global_ref or payment["invoice_id"] == invoice_id):
                return payment
        tx_utc = _sepay_tx_utc(ref)
        if tx_utc:
            tx_moment = _stored_moment(tx_utc)
            candidates = [
                payment for payment in payments
                if payment["note"] == "SePay"
                and payment["invoice_id"] == invoice_id
                and payment["amount_vnd"] == amount
                and tx_moment is not None
                and (_stored_moment(payment["paid_at"]) is not None)
                and _stored_moment(payment["paid_at"])
                >= tx_moment - timedelta(minutes=10)]
            return candidates[-1] if candidates else None
        return None
    canonical_note = _canonical_sepay_note(note)
    for payment in payments:
        if (payment["note"] == canonical_note
                and payment["invoice_id"] == invoice_id
                and payment["amount_vnd"] in (pay, amount)):
            return payment
    return None


def apply_sepay_webhook(conn: sqlite3.Connection, payload: dict, token: str | None) -> dict:
    stored = _sepay_stored_token(conn)
    if not stored:
        # Chưa cấu hình mã thì webhook mở cho bất kỳ ai gọi được — phải chặn.
        raise GymError("Chưa cấu hình mã xác thực webhook SePay, vào trang Thanh toán để nhập")
    if not _token_equals(_normalize_sepay_token(token), stored):
        raise GymError("Webhook không đúng mã xác thực")
    # Payload JSON bọc trong chuỗi (double-encoded) vẫn là cùng giao dịch.
    payload = _sepay_canonical_dict(_sepay_parse_json_text(payload))
    if isinstance(payload, dict) and _sepay_envelope_error(payload):
        # Envelope báo lỗi kèm trường giao dịch vẫn ghi tiền là ghi theo
        # phản hồi đã báo lỗi, như đường poll đã chặn.
        return {"ok": False, "reason": "Dữ liệu webhook báo lỗi"}
    if isinstance(payload, dict) and not (
            _sepay_item_codes(payload) or _webhook_amount(payload)):
        # Envelope {"data": [...]} / {"transactions": [...]}: danh sách
        # giao dịch nằm trong lớp ngoài, xử lý theo lô như list trần.
        for key in ("data", "transactions", "transactionList",
                    "transaction_list", "records", "payments", "payload",
                    "response", "items", "results", "rows", "list",
                    "content"):
            nested = _sepay_parse_json_text(payload.get(key))
            if isinstance(nested, list):
                payload = nested
                break
    if isinstance(payload, list):
        # SePay gửi lại theo lô: xử lý từng giao dịch, khoản đã ghi thì bỏ
        # qua, khoản mới thì ghi (như đường hỏi SePay ở vòng 12 đã làm).
        seen_amounts: dict[int, int] = {}
        seen_unmatched: dict[tuple[int, str], int] = {}
        recorded = duplicates = failed = 0
        results = []
        for item in payload:
            item = _sepay_parse_json_text(item)
            if not isinstance(item, dict):
                failed += 1
                results.append({"ok": False, "reason": "Dữ liệu giao dịch không hợp lệ"})
                continue
            res = _apply_sepay_webhook_item(conn, item, seen_amounts, token, seen_unmatched=seen_unmatched)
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
    # Envelope {"data": {...giao dịch...}} / {"transaction": {...}}: bóc
    # lớp ngoài khi tầng ngoài không mang trường giao dịch nào, kể cả
    # lồng hai lớp {"data": {"transaction": {...}}}.
    for _ in range(3):
        if _sepay_item_codes(payload) or _webhook_amount(payload):
            break
        inner = None
        for key in ("data", "transaction", "payload", "response"):
            if isinstance(payload.get(key), dict):
                inner = payload[key]
                break
        if inner is None:
            break
        if _sepay_envelope_error(inner):
            return {"ok": False, "reason": "Dữ liệu webhook báo lỗi"}
        payload = inner
    return _apply_sepay_webhook_item(conn, payload, token=token)


def _apply_sepay_webhook_item(conn: sqlite3.Connection, payload: dict,
                              seen_amounts: dict[int, int] | None = None,
                              token: str | None = None,
                              seen_unmatched: dict | None = None) -> dict:
    """Xử lý 1 giao dịch webhook. seen_amounts chỉ dùng khi xử lý theo lô:
    lũy kế tiền không mã/không ngày đã thấy theo hóa đơn so với tổng đã
    ghi, để 2 lần chuyển cùng số tiền (kể cả khoản hai bị kẹp theo nợ)
    vẫn ghi được cả 2."""
    payload = _sepay_flatten(payload)
    if _sepay_is_outgoing(payload):
        return {"ok": False, "reason": "Giao dịch tiền ra, không ghi thu"}
    if _sepay_item_failed(payload):
        return {"ok": False, "reason": "Giao dịch chưa thành công, không ghi thu"}
    amount = _webhook_amount(payload)
    refs = _sepay_item_refs(payload)
    ref = refs[0] if refs else ""
    tx_date = _sepay_item_tx_date(payload)
    codes = _sepay_item_codes(payload)
    if len(codes) != 1 or amount <= 0:
        return {"ok": False, "reason": "Không khớp mã hóa đơn"}
    code = next(iter(codes))
    # Mã lưu biến thể hoa thường/toàn giác/BLOB chèn lúc app đang chạy
    # tra nguyên văn trong SQL không thấy: xét mã canonical ở Python.
    invoice = None
    for row in conn.execute("SELECT * FROM invoices ORDER BY id").fetchall():
        if _canonical_invoice_code(row["code"], row["id"]) == code:
            invoice = row
            break
    if invoice is None:
        return {"ok": False, "reason": "Không tìm thấy hóa đơn"}
    note = _sepay_note(ref, tx_date)
    alt_notes = tuple(_sepay_note(r, tx_date) for r in refs[1:])

    def _occurrence(reason: str) -> int:
        if ref or tx_date or seen_unmatched is None:
            return 1
        key = (int(invoice["id"]), reason)
        seen_unmatched[key] = seen_unmatched.get(key, 0) + 1
        return seen_unmatched[key]

    if _invoice_cancelled(invoice["status"]):
        with _write_txn(conn):
            if not _sepay_token_current(conn, token):
                return {"ok": False, "reason": "Webhook không đúng mã xác thực"}
            _audit_sepay_unmatched(conn, code, amount, note, alt_notes=alt_notes, occurrence=_occurrence("cancelled"))
        return {"ok": False, "reason": "Hóa đơn đã hủy, tiền cần hoàn lại cho khách"}
    debt = invoice_debt(_normalize_invoice_data(dict(invoice), _invoice_ledger(conn)))
    pay = min(amount, debt)
    if pay <= 0:
        # Tiền về hóa đơn đã trả đủ (thu tay trước): để nhật ký hoàn khách,
        # trừ khi chính giao dịch này đã được ghi rồi.
        with _write_txn(conn):
            if not _sepay_token_current(conn, token):
                return {"ok": False, "reason": "Webhook không đúng mã xác thực"}
            already = (
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, ref or tx_date, amount=amount, alt_notes=alt_notes)
                if (ref or tx_date) else
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, "", amount=amount)
            )
            if already:
                return {"ok": True, "duplicate": True}
            _audit_sepay_unmatched(conn, code, amount, note, reason="đã thanh toán đủ", alt_notes=alt_notes, occurrence=_occurrence("paid"))
        return {"ok": False, "reason": "Hóa đơn đã thanh toán đủ, tiền cần hoàn lại cho khách"}
    # Kiểm tra trùng + ghi tiền phải nguyên tử dưới 1 khóa (xem check_sepay_payment):
    # SePay gửi webhook lại 2 lần cùng lúc thì lần sau phải thấy lần trước đã ghi.
    with _write_txn(conn):
        # Mã xác thực có thể đã đổi sau lần kiểm tra đầu: xét lại trong khóa.
        if not _sepay_token_current(conn, token):
            return {"ok": False, "reason": "Webhook không đúng mã xác thực"}
        fresh = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice["id"],)).fetchone()
        if _invoice_cancelled(fresh["status"]):
            _audit_sepay_unmatched(conn, code, amount, note, alt_notes=alt_notes, occurrence=_occurrence("cancelled"))
            return {"ok": False, "reason": "Hóa đơn đã hủy, tiền cần hoàn lại cho khách"}
        fresh_debt = invoice_debt(_normalize_invoice_data(dict(fresh), _invoice_ledger(conn)))
        if fresh_debt <= 0:
            already = (
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, ref or tx_date, amount=amount, alt_notes=alt_notes)
                if (ref or tx_date) else
                _sepay_existing_payment(conn, note, int(invoice["id"]), amount, "", amount=amount)
            )
            if already:
                return {"ok": True, "duplicate": True}
            _audit_sepay_unmatched(conn, code, amount, note, reason="đã thanh toán đủ", alt_notes=alt_notes, occurrence=_occurrence("paid"))
            return {"ok": False, "reason": "Hóa đơn đã thanh toán đủ, tiền cần hoàn lại cho khách"}
        pay = min(amount, fresh_debt)
        if ref or tx_date:
            existing = _sepay_existing_payment(conn, note, int(invoice["id"]), pay, ref or tx_date, amount=amount, alt_notes=alt_notes)
            if existing:
                return {"ok": True, "duplicate": True}
        elif seen_amounts is not None:
            key = int(invoice["id"])
            seen_amounts[key] = seen_amounts.get(key, 0) + amount
            if seen_amounts[key] <= _sepay_bare_recorded_total(conn, key):
                return {"ok": True, "duplicate": True}
        else:
            existing = _sepay_existing_payment(conn, note, int(invoice["id"]), pay, "", amount=amount)
            if existing:
                return {"ok": True, "duplicate": True}
        try:
            record_payment(conn, {"invoice_id": invoice["id"], "amount_vnd": pay, "method": "transfer", "note": note}, commit=False)
        except GymError as exc:
            return {"ok": False, "reason": str(exc)}
        audit(conn, None, "sepay_payment", f"SePay tự động thu {pay:,}đ hóa đơn {code}".replace(",", "."))
        _audit_sepay_excess(conn, code, amount - pay, note, alt_notes=alt_notes)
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
    "last_attempt_at": "dahahi_last_attempt_at",
    "last_status": "dahahi_last_status",
}


def _dahahi_public_url(value: str) -> str:
    """Domain/API URL cho nhân viên/PT: chỉ scheme + host (+cổng).

    Cài đặt cũ có thể chứa user:password/query token/đường dẫn bí mật;
    nhân viên/PT chỉ cần biết đang nối tới máy nào, admin vẫn xem đầy
    đủ để sửa.
    """
    if not value:
        return ""
    candidate = (
        value if "://" in value
        else f"https:{value}" if value.startswith("//")
        else f"https://{value}")
    try:
        parsed = urllib.parse.urlparse(candidate)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return ""
    if not host:
        return ""
    scheme = parsed.scheme.lower() if parsed.scheme in ("http", "https") else "https"
    # Host IPv6 phải giữ ngoặc vuông, không thì http://::1:8080 là địa
    # chỉ sai và nhân viên không biết máy quét ở đâu.
    display_host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{display_host}" + (f":{port}" if port else "")


def _dahahi_url_for_status(value: str) -> str:
    """URL đồng bộ cho kết quả/trạng thái/lỗi: giữ scheme+host+đường
    dẫn để biết endpoint nào lỗi, bỏ user:password và query/fragment
    của cài đặt đời cũ (có thể chứa token) không lọt cho nhân viên."""
    if not value:
        return ""
    candidate = (
        value if "://" in value
        else f"https:{value}" if value.startswith("//")
        else f"https://{value}")
    try:
        parsed = urllib.parse.urlparse(candidate)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return "[địa chỉ máy quét]"
    if not host:
        return "[địa chỉ máy quét]"
    scheme = parsed.scheme.lower() if parsed.scheme in (
        "http", "https") else "https"
    display_host = f"[{host}]" if ":" in host else host
    return (
        f"{scheme}://{display_host}"
        + (f":{port}" if port else "")
        + (parsed.path or ""))


def _dahahi_public_status(value: str) -> str:
    """Trạng thái đồng bộ cho nhân viên/PT: URL trong thông báo lỗi cũ
    có thể mang credential/query token, rút gọn còn host."""
    # Scheme viết hoa (HTTPS://), scheme-relative (//user:pass@host) và
    # scheme lạ (ftp://) kèm credential cũng phải rút gọn như http
    # thường, không trả nguyên cho nhân viên/PT.
    return re.sub(
        r"(?:[a-z][a-z0-9+.-]*://|//)[^\s'\"]+",
        lambda match: _dahahi_public_url(match.group(0)) or "[địa chỉ máy quét]",
        value or "",
        flags=re.IGNORECASE,
    )


def _clean_dahahi_setting_text(value: object) -> str:
    """Cài đặt lưu cũ/nhập mới toàn giác hoặc chèn ký tự vô hình về
    dạng canonical: domain/key/device nguyên văn biến thể làm đồng bộ
    gọi sai địa chỉ/header hoặc vỡ header HTTP."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc")).strip()


@_read_snapshot
def get_dahahi_settings(conn: sqlite3.Connection, include_secret: bool = False, for_role: str = "") -> dict:
    settings = {name: get_setting(conn, key) for name, key in DAHAHI_SETTING_KEYS.items()}
    for name in ("domain", "api_url", "app_key", "secret_key",
                 "device_code", "last_sync_at", "last_attempt_at",
                 "last_status"):
        settings[name] = _clean_dahahi_setting_text(settings[name])
    # Cài đặt đời cũ/sửa tay enabled="true"/"yes"/"on" từng thành tắt
    # lặng lẽ: poll không chạy, form hiện chưa bật dù đã cấu hình.
    enabled_text = "".join(
        ch for ch in unicodedata.normalize(
            "NFKC", str(settings["enabled"]))
        if unicodedata.category(ch) not in ("Cf", "Cc")
    ).strip().lower()
    # enabled=2 đời cũ là bật như boolean số >=1 ở các đường khác:
    # chỉ nhận đúng "1" thì poll tắt lặng lẽ dù đã cấu hình.
    settings["enabled"] = enabled_text in {
        "1", "true", "yes", "on"} or _legacy_stored_int(enabled_text) >= 1
    # Poll nhóm nghìn "1.000"/toàn giác là 1000 phút: float() đọc
    # thành 1.0 nên máy quét bị hỏi mỗi phút thay vì theo chu kỳ.
    poll_value = _legacy_stored_int(settings["poll_minutes"])
    if not poll_value:
        try:
            poll_value = int(float(unicodedata.normalize(
                "NFKC", str(settings["poll_minutes"] or 10))))
        except (TypeError, ValueError, OverflowError):
            poll_value = 10
    settings["poll_minutes"] = min(max(poll_value, 1), 1440)
    settings["secret_set"] = bool(settings["secret_key"])
    settings["version"] = _settings_version(conn, "dahahi_version")
    if for_role and _canonical_role(for_role) != "admin":
        # App key là thông tin xác thực kết nối máy quét: nhân viên/PT chỉ
        # cần xem trạng thái đồng bộ, không cần cầm key (chỉ admin sửa được).
        settings["app_key"] = ""
        settings["domain"] = _dahahi_public_url(settings["domain"])
        settings["api_url"] = _dahahi_public_url(settings["api_url"])
        settings["last_status"] = _dahahi_public_status(settings["last_status"])
    if not include_secret:
        settings["secret_key"] = ""
    return settings


def _dahahi_url_value(value: object, label: str) -> str:
    # Nhập mới toàn giác về canonical, nhưng ký tự vô hình/bidi vẫn bị
    # chặn ở kiểm tra dưới (vòng 71), không lặng lẽ xóa.
    text = unicodedata.normalize("NFKC", _text_value(value, label))
    if len(text) > 500 or any(
        ord(char) <= 32 or ord(char) == 127 or char in _INVISIBLE_SCAN_CHARS
        for char in text
    ):
        raise GymError(f"{label} không hợp lệ")
    if text:
        # URL chứa user:password/query token là credential nằm trong cài
        # đặt thường: domain được trả cho nhân viên/PT và ghi nhật ký nên
        # không nhận credential trong URL, khóa bí mật có ô riêng.
        if "?" in text or "#" in text:
            raise GymError(f"{label} không hợp lệ")
        candidate = text if "://" in text else f"https://{text}"
        try:
            parsed = urllib.parse.urlparse(candidate)
            hostname = parsed.hostname
            username = parsed.username
            password = parsed.password
            port = parsed.port
        except ValueError as exc:
            # IPv6 hỏng (http://[::1) vỡ ValueError thô thành 500.
            raise GymError(f"{label} không hợp lệ") from exc
        if "://" in text and parsed.scheme not in {"http", "https"}:
            raise GymError(f"{label} không hợp lệ")
        if not hostname or username or password:
            raise GymError(f"{label} không hợp lệ")
        if port is not None and not 1 <= port <= 65535:
            raise GymError(f"{label} không hợp lệ")
        if "://" not in text and re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", text) and not re.match(
            r"^[^/:]+:\d+(/|$)", text
        ):
            # javascript:.../ftp:... không phải địa chỉ máy quét; host:cổng thì được.
            raise GymError(f"{label} không hợp lệ")
        if "://" in text:
            # Chuẩn hóa scheme viết hoa (HTTPS://) ngay khi lưu: đồng bộ
            # chỉ nhận http://, https:// viết thường nên từng prepend
            # thêm https:// thành https://HTTPS://... không gọi được.
            scheme, rest = text.split("://", 1)
            text = f"{scheme.lower()}://{rest}"
    return text


def _dahahi_domain_for_audit(domain: str) -> str:
    """Chỉ ghi host vào nhật ký: đường dẫn/query của domain cũ có thể
    chứa token, nhật ký không phải nơi giữ credential."""
    if not domain:
        return "—"
    candidate = domain if "://" in domain else f"https://{domain}"
    try:
        host = urllib.parse.urlparse(candidate).hostname
    except ValueError:
        host = None
    return host or "—"


def _dahahi_key_value(value: object, label: str, limit: int) -> str:
    text = unicodedata.normalize("NFKC", _text_value(value, label))
    # Key/mã thiết bị đi vào header HTTP và mã sự kiện chống trùng: ký tự
    # vô hình/bidi/không ASCII làm vỡ header hoặc lách chống trùng, chỉ
    # nhận ASCII in được không khoảng trắng như key API thông thường.
    if len(text) > limit or any(not 33 <= ord(char) <= 126 for char in text):
        raise GymError(f"{label} không hợp lệ")
    return text


@_serialized
def update_dahahi_settings(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    if not isinstance(payload, dict):
        raise GymError("Cài đặt DAHAHI không hợp lệ")
    current = get_dahahi_settings(conn, include_secret=True)
    _check_version(current, payload, "Cài đặt DAHAHI")
    # Kiểm tra mọi trường TRƯỚC khi ghi: enabled "false" vẫn bật, list/dict
    # thành chuỗi "['x']", poll_minutes khổng lồ/lẻ, secret có khoảng
    # trắng/xuống dòng (vỡ header), domain javascript: trước đây lưu nguyên.
    enabled = (
        _bool_value(payload["enabled"], "Trạng thái DAHAHI không hợp lệ")
        if "enabled" in payload
        else (1 if current["enabled"] else 0)
    )
    # Chỉ kiểm tra trường gửi tường minh: tắt đồng bộ/đổi chu kỳ không
    # bị chặn bởi domain/key cũ rác ở trường không liên quan.
    domain = (
        _dahahi_url_value(payload["domain"], "Website DAHAHI")
        if "domain" in payload else current["domain"])
    api_url = (
        _dahahi_url_value(payload["api_url"], "API URL DAHAHI")
        if "api_url" in payload else current["api_url"])
    app_key = (
        _dahahi_key_value(payload["app_key"], "App key DAHAHI", 512)
        if "app_key" in payload else current["app_key"])
    # Chuỗi rỗng = form để trống, giữ Secret Key cũ; null = xóa hẳn.
    # Toàn khoảng trắng/0/false là rác tường minh: 0 từng lưu thành
    # Secret Key "0", khoảng trắng bị bỏ qua lặng lẽ.
    clear_secret = "secret_key" in payload and payload.get("secret_key") is None
    raw_secret = payload.get("secret_key", "")
    if "secret_key" in payload and raw_secret is not None and (
            not isinstance(raw_secret, str)
            or (raw_secret != "" and not raw_secret.strip())):
        raise GymError("API Secret Key DAHAHI không hợp lệ")
    secret = _dahahi_key_value(raw_secret or "", "API Secret Key DAHAHI", 512)
    device_code = (
        _dahahi_key_value(payload["device_code"], "Mã thiết bị DAHAHI", 128)
        if "device_code" in payload else current["device_code"])
    raw_poll = payload.get("poll_minutes", current["poll_minutes"])
    if isinstance(raw_poll, str):
        raw_poll = unicodedata.normalize("NFKC", raw_poll)
    poll_minutes = _parse_int(raw_poll, "Chu kỳ đồng bộ không hợp lệ")
    if not 1 <= poll_minutes <= 1440:
        raise GymError("Chu kỳ đồng bộ không hợp lệ")
    set_setting(conn, DAHAHI_SETTING_KEYS["enabled"], str(enabled))
    set_setting(conn, DAHAHI_SETTING_KEYS["domain"], domain)
    set_setting(conn, DAHAHI_SETTING_KEYS["api_url"], api_url)
    set_setting(conn, DAHAHI_SETTING_KEYS["app_key"], app_key)
    if secret:
        set_setting(conn, DAHAHI_SETTING_KEYS["secret_key"], secret)
    elif clear_secret:
        set_setting(conn, DAHAHI_SETTING_KEYS["secret_key"], "")
    set_setting(conn, DAHAHI_SETTING_KEYS["device_code"], device_code)
    set_setting(conn, DAHAHI_SETTING_KEYS["poll_minutes"], poll_minutes)
    # Như VietQR: đổi kết nối máy quét phải ghi nhật ký, không ghi Secret
    # Key và không ghi nguyên domain (đường dẫn/query có thể chứa token).
    safe_device = (
        device_code if device_code and len(device_code) <= 128
        and all(33 <= ord(char) <= 126 for char in device_code) else "—")
    detail = (
        f"Đổi cài đặt DAHAHI: domain {_dahahi_domain_for_audit(domain)},"
        f" thiết bị {safe_device}"
    )
    if secret:
        detail += " (đổi Secret Key)"
    elif clear_secret:
        detail += " (xóa Secret Key)"
    set_setting(conn, "dahahi_version", str(_next_settings_version(
        conn, "dahahi_version", int(current.get("version") or 0))))
    # Admin vừa sửa kết nối/key: poll phải thử lại ngay, không chờ hết
    # chu kỳ (tới 1440 phút) của lượt thử lỗi bằng cài đặt cũ.
    set_setting(conn, DAHAHI_SETTING_KEYS["last_attempt_at"], "")
    audit(conn, user_id, "update_dahahi_settings", detail)
    result = get_dahahi_settings(conn)
    conn.commit()
    return result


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
        if not math.isfinite(timestamp) or timestamp <= 0:
            return None
        # Compact YYYYMMDDHHMMSS/YYYYMMDDHHMM dạng số: chia epoch thì
        # ra năm 1970 rồi bị loại, giờ quét thật thành giờ lúc nhận.
        if timestamp.is_integer() and len(str(int(timestamp))) in (12, 14):
            digits = str(int(timestamp))
            fmt = "%Y%m%d%H%M%S" if len(digits) == 14 else "%Y%m%d%H%M"
            try:
                moment = datetime.strptime(digits, fmt)
            except ValueError:
                moment = None
            if moment is not None and 2000 <= moment.year <= 2100:
                return moment
        # Epoch mili/micro/nano giây: chia dần về giây, một lần chia
        # chưa đủ với micro giây (1,7e15 -> 1,7e12 vẫn ngoài khoảng).
        while timestamp > 10_000_000_000:
            timestamp /= 1000
        # Epoch rác (0, âm, năm 1970) không phải giờ quét thật.
        if not (946_684_800 <= timestamp <= 4_102_444_800):
            return None
        try:
            moment = _local_naive_from_aware(
                datetime.fromtimestamp(timestamp, tz=timezone.utc))
        except (OverflowError, OSError, ValueError):
            return None
        return moment if 2000 <= moment.year <= 2100 else None
    if not isinstance(value, str):
        return None
    # Giờ toàn giác/vô hình là cùng một mốc với dạng thường.
    text = _clean_dahahi_setting_text(value)
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        # Epoch máy gửi dạng chuỗi thập phân/khoa học ("1762063800.0",
        # "1.7620638e9") cũng là giờ thật như epoch số; trước đây không
        # có dấu hai chấm nên bị bỏ.
        return _parse_event_datetime(float(text))
    # Bảng tính xuất "2026-12-09, 10:00:00": dấu phẩy ngăn ngày/giờ
    # không làm lượt quét bù mất giờ thật.
    text = re.sub(r",\s+(?=\d{1,2}:)", " ", text)
    # Hậu tố múi giờ viết tắt (ICT/GMT/UTC+7) và RFC 2822
    # (Wed, 09 Dec 2026 03:00:00 GMT): cắt offset rồi coi giờ tường
    # là giờ địa phương thì lệch instant, bỏ qua thì mất giờ thật.
    tz_match = re.fullmatch(
        r"(.+?)\s+(ICT|GMT|UTC)([+-]\d{1,2}(?::?\d{2})?)?",
        text, re.IGNORECASE)
    if tz_match:
        wall_text = re.sub(
            r"^[A-Za-z]{3,9},\s+", "", tz_match.group(1).strip())
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        suffix = tz_match.group(3)
        if suffix:
            sign = 1 if suffix[0] == "+" else -1
            digits = suffix[1:].replace(":", "")
            hours = int(digits[:2]) if len(digits) > 2 else int(digits)
            minutes = int(digits[2:]) if len(digits) > 2 else 0
            if hours > 23 or minutes >= 60:
                return None
            delta = sign * timedelta(hours=hours, minutes=minutes)
        else:
            delta = (
                timedelta(hours=7)
                if tz_match.group(2).upper() == "ICT"
                else timedelta(0))
        moment = _local_naive_from_aware(
            wall.replace(tzinfo=timezone(delta)))
        return moment if 2000 <= moment.year <= 2100 else None
    if _has_invalid_offset(text):
        return None
    compact = re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})[ T](\d{2})(\d{2})(\d{2})?(?:\.\d+)?",
        text)
    if compact:
        try:
            moment = datetime(
                int(compact.group(1)), int(compact.group(2)),
                int(compact.group(3)), int(compact.group(4)),
                int(compact.group(5)), int(compact.group(6) or 0))
        except ValueError:
            return None
        return moment if 2000 <= moment.year <= 2100 else None
    # Máy ghi nửa đêm cuối ngày là 24:00:00 của ngày hôm trước.
    midnight = re.fullmatch(
        r"(.+?)[ T]24:00(?::00(?:\.0+)?)?", text)
    if midnight:
        day = _safe_parse_date(midnight.group(1))
        if day is None:
            return None
        try:
            moment = datetime(day.year, day.month, day.day) + timedelta(
                days=1)
        except (ValueError, OverflowError):
            return None
        return moment if 2000 <= moment.year <= 2100 else None
    if ":" not in text:
        # Chỉ có ngày (2026-12-09) thì không biết giờ quét, không tự
        # biến thành nửa đêm check-in.
        return None
    # Có offset múi giờ (Z, +00:00, +0000...): đổi về giờ địa phương thật,
    # không cắt offset rồi coi giờ tường là giờ địa phương (lệch 7h với Z).
    offset_match = re.search(
        r"(Z|[+-]\d{2}(?::?\d{2})?(?::\d{2})?)$", text, re.IGNORECASE)
    if offset_match:
        delta = _offset_delta(text)
        wall_text = text[:offset_match.start()].strip()
        if delta is None or not wall_text or re.fullmatch(
                r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", wall_text):
            return None
        # Dạng slash/dd-mm-yyyy kèm offset có giây fromisoformat
        # không đọc: parse giờ tường bằng chính các định dạng máy
        # quét rồi gắn offset thật, không cắt offset.
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        aware = wall.replace(tzinfo=timezone(delta))
        moment = _local_naive_from_aware(aware)
        return moment if 2000 <= moment.year <= 2100 else None
    normalized = re.sub(
        r"^[A-Za-z]{3,9},\s+", "", text.replace("T", " ").strip())
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
        "%d/%m/%Y %H:%M:%S.%f", "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
        "%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
        "%d-%m-%Y %H:%M:%S.%f", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
        # Máy đặt locale 12 giờ: 10:00 PM không parse được thì lượt
        # quét bù bị ghi giờ lúc nhận thay vì giờ thật.
        "%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %I:%M %p",
        "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p",
        "%d-%m-%Y %I:%M:%S %p", "%d-%m-%Y %I:%M %p",
        "%Y/%m/%d %I:%M:%S %p", "%Y/%m/%d %I:%M %p",
        # Ngày dạng chấm dd.mm.yyyy/yyyy.mm.dd của máy đặt locale khác.
        "%d.%m.%Y %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
        "%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
        "%d.%m.%Y %I:%M:%S %p", "%d.%m.%Y %I:%M %p",
        # Tên tháng tiếng Anh (09 Dec 2026 / Dec 09, 2026).
        "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M",
        "%d %B %Y %H:%M:%S", "%d %B %Y %H:%M",
        "%b %d, %Y %H:%M:%S", "%b %d, %Y %H:%M",
        "%B %d, %Y %H:%M:%S", "%B %d, %Y %H:%M",
    ):
        try:
            moment = datetime.strptime(normalized, fmt)
        except ValueError:
            continue
        return moment if 2000 <= moment.year <= 2100 else None
    try:
        moment = datetime.fromisoformat(text).replace(tzinfo=None)
    except ValueError:
        return None
    return moment if 2000 <= moment.year <= 2100 else None

def _dahahi_identifier(record: dict) -> str:
    value = ""
    for key in (
            "employee_code",
            "employeecode",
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
            "person_code",
            "staff_code",
            "face_code",
            "face_id",
            "faceId",
            "member_id",
            "memberId",
            "card_no",
            "card_number",
            "cardNo",
            "badge_id",
            "card_id",
            "user_code",
            "emp_code",
            "member_no",
            "staff_no",
            "person_no",
            "code",
    ):
        for value in _record_lookup_all(record, (key,)):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                # Mã chứa ký tự vô hình/điều khiển không được che mã hợp lệ
                # ở khóa sau (employee_code HV<ZWSP>0001 + member_code
                # đúng); mã toàn giác chuẩn hóa như quét trực tiếp.
                # Placeholder 0/unknown/N/A cũng không che mã thật.
                text = unicodedata.normalize("NFKC", str(value).strip())
                cleaned = _clean_scan_code(text[:1024])
                if cleaned and not _is_placeholder_code(cleaned):
                    return cleaned
    return _extract_face_identifier(record)


def _dahahi_event_time(record: dict) -> datetime | None:
    for key in ("attenTime", "attendance_time", "check_time", "checkTime",
                "event_time", "eventTime", "checkin_time", "check_in_time",
                "scan_time", "auth_time", "verify_time", "punch_time",
                "time", "timestamp", "created_at", "createdAt",
                "datetime", "dateTime", "occurred_at"):
        for value in _record_lookup_all(record, (key,)):
            moment = _parse_event_datetime(value)
            if moment is not None:
                return moment
    # Ngày và giờ tách riêng (date=2026-12-09, time=10:00:00): giờ
    # riêng lẻ không parse được thành mốc, ghép lại mới là giờ quét.
    for date_value in _record_lookup_all(
            record, ("date", "attenDate", "check_date", "attendance_date",
                     "checkin_date", "event_date", "scan_date")):
        if isinstance(date_value, float) and date_value.is_integer():
            date_value = int(date_value)
        if not isinstance(date_value, (str, int)) or isinstance(
                date_value, bool):
            continue
        day = None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y",
                    "%d.%m.%Y", "%Y.%m.%d", "%Y%m%d"):
            try:
                day = datetime.strptime(
                    _clean_dahahi_setting_text(date_value), fmt).date()
                break
            except ValueError:
                continue
        if day is None:
            continue
        for time_value in _record_lookup_all(
                record, ("time", "atten_time", "attenTime", "check_time",
                         "event_time", "checkin_time", "scan_time")):
            if isinstance(time_value, float) and time_value.is_integer():
                time_value = int(time_value)
            if not isinstance(time_value, (str, int)) or isinstance(
                    time_value, bool):
                continue
            time_text = _clean_dahahi_setting_text(time_value)
            if re.fullmatch(r"24:00(?::00(?:\.0+)?)?", time_text):
                # Nửa đêm cuối ngày tách riêng như dạng đầy đủ.
                try:
                    moment = datetime(
                        day.year, day.month, day.day) + timedelta(days=1)
                except (ValueError, OverflowError):
                    continue
                if 2000 <= moment.year <= 2100:
                    return moment
                continue
            for fmt in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M",
                        "%I:%M:%S %p", "%I:%M %p", "%H%M%S", "%H%M"):
                try:
                    clock = datetime.strptime(time_text, fmt).time()
                except ValueError:
                    continue
                moment = datetime.combine(day, clock)
                if 2000 <= moment.year <= 2100:
                    return moment
    return None


def _cap_dahahi_event_id(value: str) -> str:
    # face_events.external_event_id lưu tối đa 128 ký tự (record_face_event
    # cắt): mã dài hơn mà chống trùng tra mã đầy đủ thì không bao giờ khớp,
    # gửi lại cùng attenId vẫn xử lý thành lượt mới. Băm phần đuôi để hai
    # mã dài khác nhau không đụng nhau sau khi cắt.
    if len(value) <= 128:
        return value
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"{value[:64]}:{digest[:63]}"


def _dahahi_record_device(record: dict) -> str:
    """Mã thiết bị ghi trong chính bản ghi: đồng bộ kéo lượt của nhiều
    máy mà attenId chỉ duy nhất trong từng máy, không xét device của
    bản ghi thì lượt máy này bị chống trùng nuốt mất lượt máy kia."""
    for key in ("device_code", "deviceCode", "device_sn", "sn",
                "serial_number", "serialNumber", "device_id", "deviceId",
                "terminal_id", "machine_id", "device_serial",
                "terminal_code", "machine_code"):
        for value in _record_lookup_all(record, (key,)):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                text = unicodedata.normalize(
                    "NFKC", str(value).strip())
                cleaned = _clean_scan_code(text[:128])
                if cleaned and not _is_placeholder_code(cleaned):
                    return cleaned
    return ""


def _dahahi_record_failed(record: dict) -> bool:
    """Máy báo nhận diện thất bại trong chính bản ghi (status=failed,
    verify_result=denied, success=false): vẫn điểm danh theo mã đi kèm
    là ghi lượt vào/ra cho lượt máy đã từ chối."""
    failed_values = {
        "failed", "fail", "denied", "rejected", "unknown", "nomatch",
        "notmatched", "unrecognized", "error", "false", "0", "no", "off",
        "matchfailed", "verificationfailed", "authfailed",
        "recognitionfailed", "unknownface", "noface", "facenotfound",
        "notfound", "invalid", "cancelled", "canceled", "timeout",
        "timedout", "expired", "nofacedetected", "facenotdetected",
        "lowquality", "spoof", "spoofdetected", "livenessfailed",
        "unmatched", "mismatch", "notrecognized",
    }
    # _record_lookup_all lọc bỏ bool nên status/verify_result=false
    # không tới được vòng xét chuỗi bên dưới: xét trực tiếp ở đây.
    failed_keys = {
        "success", "status", "result", "verifyresult", "authresult",
        "recognitionresult", "verifystatus", "matchstatus",
        "recognitionstatus", "authstatus", "facestatus",
        "livenessresult",
    }

    def walk(node: object, depth: int) -> bool:
        if not isinstance(node, dict) or depth > 3:
            return False
        for key, value in node.items():
            norm_key = _norm_record_key(key)
            if norm_key in failed_keys and (
                value is False
                or (isinstance(value, (int, float))
                    and not isinstance(value, bool) and value == 0)
                or (isinstance(value, str)
                    and _strip_diacritics(value.strip())
                    .replace("-", "").replace("_", "").replace(" ", "")
                    in failed_values)
            ):
                return True
        return any(
            walk(value, depth + 1)
            for key, value in node.items()
            if _norm_record_key(key) in {
                "data", "event", "record", "attendance", "result",
                "payload", "item", "log", "body", "response"}
        )

    if walk(record, 0):
        return True
    for key in ("status", "result", "verify_result", "verifyResult",
                "auth_result", "authResult", "recognition_result",
                "verify_status", "match_status", "recognition_status",
                "auth_status", "face_status", "liveness_result"):
        for value in _record_lookup_all(record, (key,)):
            if isinstance(value, str):
                text = (
                    _strip_diacritics(value.strip())
                    .replace("-", "").replace("_", "").replace(" ", ""))
                if text in failed_values:
                    return True
    return False


def _dahahi_event_id(record: dict, identifier: str, event_time: datetime | None, device_code: str, use_record_device: bool = True) -> str:
    # Device/mã sự kiện chứa ký tự vô hình từng lách _clean_scan_code ở
    # record_face_event: face_events lưu external_event_id rỗng nên chống
    # trùng tra mã đầy đủ không bao giờ khớp. Mã bẩn coi như không có,
    # xét tiếp khóa sau / mã tổng hợp sạch.
    device_code = _clean_scan_code(str(device_code or "").strip())
    if use_record_device:
        device_code = _dahahi_record_device(record) or device_code
    for key in ("attenId", "atten_id", "attendance_id", "checkin_id",
                "event_id", "log_id", "record_id", "transaction_id",
                "punch_id", "scan_id", "access_id", "face_event_id",
                "attendance_record_id",
                "uuid", "guid", "id"):
        # Xét mọi ứng viên cùng khóa: attenId=0 placeholder ở tầng
        # ngoài không che mã thật lồng trong data.
        for value in _record_lookup_all(record, (key,)):
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if not (isinstance(value, (str, int))
                    and not isinstance(value, bool)):
                continue
            raw = str(value).strip()
            cleaned = _clean_scan_code(raw)
            if raw and not cleaned:
                # Mã bẩn vẫn là một lượt cố định: băm nguyên văn để gửi
                # lại nhận ra chống trùng, không lưu ký tự vô hình.
                cleaned = "bad:" + hashlib.sha256(
                    raw.encode("utf-8")).hexdigest()[:32]
            if cleaned.lower() in {
                # Placeholder dùng chung mọi lượt (attenId=0, GUID toàn
                # 0): dùng làm mã chống trùng thì lượt thật sau bị nuốt.
                "0", "-1", "null", "none", "nil",
                "00000000-0000-0000-0000-000000000000",
            }:
                continue
            if cleaned:
                return _cap_dahahi_event_id(
                    f"dahahi:{device_code}:{cleaned}"
                    if device_code else f"dahahi:{cleaned}"
                )
    time_text = event_time.isoformat(sep=" ") if event_time else ""
    if event_time is not None and event_time.fold:
        # Giờ lặp DST lần hai cùng giờ tường với lần đầu: không kèm fold
        # thì hai lượt thật cùng direction bị chống trùng nuốt mất một.
        time_text += "#fold1"
    # Vào/ra cùng một giây khác direction là hai lượt thật: mã tổng hợp
    # không kèm direction thì lượt ra bị chống trùng nuốt mất.
    direction = _direction_kind(record)
    return _cap_dahahi_event_id(f"dahahi:{device_code}:{identifier}:{time_text}:{direction}")


def _dahahi_image(record: dict) -> str:
    value = _scan_image_value(record)
    if not value:
        return ""
    if value.startswith(("http://", "https://", "data:image/")):
        return value
    if len(value) > 100 and all(char.isalnum() or char in "+/=" for char in value[:200]):
        return f"data:image/jpeg;base64,{value}"
    return ""


def import_dahahi_records(
    conn: sqlite3.Connection, records: list[dict], device_code: str = "",
    user_id: int | None = None, *, settings_snapshot=None,
    still_authorized=None,
) -> dict:
    # Mỗi lượt một giao dịch ghi riêng (commit từng lượt như trước để
    # phần đã nhập không mất khi lượt sau lỗi), nhưng xét lại đóng cửa/
    # cài đặt/phiên ngay trong khóa của từng lượt: commit lượt trước nhả
    # khóa SQLite, bản app kia đóng cửa/đổi Secret Key/hạ quyền chen vào
    # giữa lô thì các lượt còn lại không được nhập tiếp theo trạng thái cũ.
    normalized: list[tuple[datetime, dict, str, str, str]] = []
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
        normalized.append((
            event_time, record, identifier,
            _dahahi_event_id(record, identifier, event_time, device_code),
            # Mã theo cách cũ (chỉ device cài đặt) để lượt đã nhập trước
            # khi xét device của bản ghi không bị nhập lại toggle oan.
            _dahahi_event_id(
                record, identifier, event_time, device_code,
                use_record_device=False),
        ))
    # Xếp theo instant UTC: giờ tường giờ lặp DST xếp ngược thứ tự thật
    # (01:50-04:00 vào trước 01:10-05:00 ra nhưng tường lớn hơn).
    normalized.sort(key=lambda item: _utc_text_of_local(item[0]))
    summary = {"total": len(normalized), "checkin": 0, "checkout": 0, "duplicate": 0, "rejected": invalid, "skipped": 0}
    for event_time, record, identifier, event_id, legacy_event_id in normalized:
        with _write_txn(conn):
            if settings_snapshot is not None and not _dahahi_settings_unchanged(conn, settings_snapshot):
                raise _DahahiSettingsChanged(
                    "Cài đặt DAHAHI đã thay đổi trong lúc đồng bộ, hãy đồng bộ lại")
            if still_authorized is not None and not still_authorized():
                raise PermissionError("Chưa đăng nhập")
            occurred_at = _event_text_with_offset(event_time)
            payload = dict(record)
            payload.update({"external_member_id": identifier, "external_event_id": event_id, "occurred_at": occurred_at, "source": "dahahi"})
            is_future = (
                _moment_instant(event_time)
                > _moment_instant(_now_local()) + timedelta(minutes=10))
            if is_future:
                # Đồng hồ máy lệch tương lai: check-in đã bị chặn ngày tương
                # lai nhưng check-out thì đóng lượt với giờ ra tương lai. Vẫn
                # ghi mã sự kiện để đồng bộ lại không ghi rejected trùng mỗi
                # lần; khi giờ đã tới, dòng rejected này được gỡ để xử lý thật
                # (xem exists bên dưới) nên mã không bị đốt.
                record_face_event(
                    conn, payload, None, "rejected",
                    "Thời gian điểm danh ở tương lai", commit=False,
                )
                summary["rejected"] += 1
                continue
            # Mã sự kiện/mã người/result/reason biến thể chèn lúc app
            # đang chạy xét theo giá trị thật như quét trực tiếp: tra
            # nguyên văn thì retry nhập lại toggle/trừ buổi lần hai,
            # rejected tương lai biến thể không gỡ được khi giờ tới.
            def _same_person(row) -> bool:
                return _identity_key(
                    row.get("external_member_id")) in (
                    "", _identity_key(identifier))

            def _future_rejected(row) -> bool:
                return (
                    _variant_key(row.get("result")) == "rejected"
                    and _clean_visible_text(row.get("reason"))
                    == "Thời gian điểm danh ở tương lai")

            exists = _face_event_by_external_id(conn, event_id)
            if exists is not None and not _same_person(exists):
                # Mã sự kiện trùng khác người: xử lý lượt này dưới mã kèm hậu
                # tố thay vì bỏ qua lặng lẽ như bản trùng.
                event_id = _cap_dahahi_event_id(f"{event_id}#{identifier}")
                payload["external_event_id"] = event_id
                exists = _face_event_by_external_id(conn, event_id)
            if exists is None and legacy_event_id != event_id:
                legacy = _face_event_by_external_id(
                    conn, legacy_event_id)
                if legacy is not None and _same_person(legacy):
                    if _future_rejected(legacy):
                        conn.execute(
                            "DELETE FROM face_events WHERE id = ?",
                            (int(legacy["id"]),))
                    else:
                        # Đã nhập bằng mã cũ trước khi xét device bản ghi.
                        summary["skipped"] += 1
                        continue
            if exists is not None and _future_rejected(exists):
                # Lượt từng bị từ chối vì đồng hồ máy lệch tương lai, nay giờ
                # đã tới: gỡ dòng rejected cũ rồi xử lý thật, không skipped.
                conn.execute(
                    "DELETE FROM face_events WHERE id = ?",
                    (int(exists["id"]),))
                exists = None
            if exists is not None:
                summary["skipped"] += 1
                continue
            if _dahahi_record_failed(record):
                try:
                    failed_member_id = int(
                        resolve_face_member(conn, payload)["id"])
                except GymError:
                    failed_member_id = None
                record_face_event(
                    conn, payload, failed_member_id, "rejected",
                    "Máy quét báo nhận diện thất bại", commit=False)
                summary["rejected"] += 1
                continue
            try:
                member = resolve_face_member(conn, payload)
            except GymError as exc:
                _record_rejected_event(conn, payload, None, str(exc), event_time, commit=False)
                summary["rejected"] += 1
                continue
            member_id = int(member["id"])
            image = persist_face_image(_dahahi_image(record), db_dir_for_conn(conn))
            current_avatar = str(member.get("avatar_path") or "")
            if image and not _avatar_usable(conn, current_avatar):
                conn.execute(
                    "UPDATE members SET avatar_path = ?, updated_at = CURRENT_TIMESTAMP,"
                    " version = ? WHERE id = ?",
                    (image, _member_next_version(conn, member_id), member_id))
            # Đóng mọi lượt quên check-out ngày trước như quét trực tiếp, kể
            # cả lượt cũ nằm sau lượt đang mở hiện tại trong dữ liệu cũ.
            close_stale_open_checkin(
                conn, member_id, event_time.date(), event_moment=event_time)
            # Lượt mở biến thể xét theo giá trị thật như quét trực
            # tiếp: SQL nguyên văn bỏ sót lượt BLOB/toàn giác/
            # checkout_at 'false'/giờ dd-mm-yyyy nên lượt ra thành
            # rejected hoặc check-in mới trừ buổi lần hai.
            open_row = _latest_open_checkin(
                conn, member_id,
                _moment_instant(event_time) + timedelta(minutes=10))
            if open_row is not None:
                open_row = dict(open_row)
                open_moment = _stored_moment(
                    open_row.get("checkin_at"))
                open_row["seconds_ago"] = (
                    (_moment_instant(event_time) - open_moment)
                    .total_seconds()
                    if open_moment is not None else 0)
            direction = _direction_kind(record)
            force_checkout = direction == "out"
            force_checkin = direction == "in"
            try:
                if open_row is not None and float(open_row["seconds_ago"] or 0) < -600:
                    # Bản ghi đồng bộ muộn xảy ra trước lượt đang mở: không
                    # duplicate/check-out ngược giờ như quét trực tiếp.
                    _record_rejected_event(
                        conn, payload, member_id,
                        "Lượt quét trước giờ check-in đang mở", event_time,
                        commit=False,
                    )
                    summary["rejected"] += 1
                elif force_checkout and open_row is None:
                    # Đồng bộ nói rõ lượt RA mà chưa vào: rejected, không
                    # toggle thành điểm danh vào oan như quét thường.
                    _record_rejected_event(
                        conn, payload, member_id,
                        "Hội viên chưa check-in, không check-out được", event_time,
                        commit=False,
                    )
                    summary["rejected"] += 1
                elif force_checkin and open_row is not None:
                    record_face_event(conn, payload, member_id, "duplicate", commit=False)
                    summary["duplicate"] += 1
                elif open_row is not None and not force_checkout and float(open_row["seconds_ago"] or 0) < 30:
                    record_face_event(conn, payload, member_id, "duplicate", commit=False)
                    summary["duplicate"] += 1
                elif open_row is not None:
                    check_out(
                        conn, _safe_id_or_none(open_row["id"]),
                        occurred_at, commit=False)
                    record_face_event(conn, payload, member_id, "checkout", commit=False)
                    summary["checkout"] += 1
                else:
                    check_in(conn, {"member_id": member_id, "source": "face", "occurred_at": occurred_at, "note": "DAHAHI"}, commit=False)
                    record_face_event(conn, payload, member_id, "checkin", commit=False)
                    summary["checkin"] += 1
            except GymError as exc:
                _record_rejected_event(conn, payload, member_id, str(exc), event_time, commit=False)
                summary["rejected"] += 1
    if user_id is not None:
        with _write_txn(conn, allow_closing=True):
            if still_authorized is not None and not still_authorized():
                raise PermissionError("Chưa đăng nhập")
            audit(conn, user_id, "import_dahahi",
                  f"Nhập dữ liệu DAHAHI thủ công: {summary['total']} lượt, "
                  f"{summary['rejected']} lỗi")
    return summary


_DAHAHI_LIST_KEYS = (
    "data", "items", "records", "list", "rows", "events", "content",
    "attenlist", "attendance", "attendances", "attendance_list",
    "attendance_logs", "attendance_records", "checkins", "checkin_list",
    "checkin_logs", "logs", "punch_logs", "scan_logs", "face_logs",
    "access_logs", "entries", "history",
    "result", "results", "payload", "response", "body",
    "response_data", "result_data", "data_list", "record_list",
)


def _dahahi_norm_key(key: object) -> str:
    """Khóa JSON chuẩn hóa bỏ _/-: attendanceList, attendance_list và
    attendance-list là cùng một khóa chứa danh sách lượt quét."""
    return _norm_record_key(key)


def _dahahi_norm_value(value: object) -> str:
    """Giá trị envelope/metadata toàn giác/vô hình về dạng thường để so
    (success="ｆａｌｓｅ" vẫn là envelope lỗi)."""
    return _clean_dahahi_setting_text(value).lower()


def _dahahi_flag_false(value: object) -> bool:
    if value is False:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value == 0
    return isinstance(value, str) and _dahahi_norm_value(value) in {
        "false", "0", "no", "off", "fail", "failed", "error",
        "unauthorized", "forbidden", "denied",
    }


def _dahahi_code_error(value: object) -> bool:
    if isinstance(value, bool) or value in (None, ""):
        return False
    if isinstance(value, (int, float)):
        # code kiểu HTTP 201/204 cũng là thành công, không riêng 200.
        return int(value) != 0 and not 200 <= int(value) <= 299
    if isinstance(value, str):
        text = _clean_dahahi_setting_text(value)
        if text.lstrip("-").isdigit():
            return int(text) != 0 and not 200 <= int(text) <= 299
        lowered = text.lower()
        if lowered in {
            "err", "error", "fail", "failed", "failure",
            "unauthorized", "forbidden", "denied",
        }:
            return True
        match = re.fullmatch(
            r"(?:e|err|auth|error)[-_]?(\d{3})|(\d{3})[-_].*", lowered)
        if match:
            return int(match.group(1) or match.group(2)) >= 400
        return bool(re.fullmatch(r"err[-_]?\d+", lowered))
    return False


def _dahahi_envelope_error(data: dict) -> bool:
    """Envelope báo lỗi kèm danh sách: nhập dữ liệu của envelope lỗi là
    ghi lượt quét từ phản hồi đã bị máy chủ từ chối. Chỉ xét khi có khóa
    chứa danh sách để bản ghi đơn lẻ có trường code=mã hội viên không bị
    hiểu nhầm. Biến thể success=0/"0", ok=false, error="...", status=401,
    code="ERR", resultCode khác 0/200 cũng là envelope lỗi."""
    lowered = {_dahahi_norm_key(key): value for key, value in data.items()}
    if not any(
        _dahahi_norm_key(key) in lowered for key in _DAHAHI_LIST_KEYS
    ):
        return False
    if any(
        _dahahi_flag_false(lowered.get(key))
        for key in ("success", "ok", "issuccess", "successful")
    ):
        return True
    # error_message/errorMessage có nội dung cũng là envelope lỗi như
    # error; error=[]/{} là danh sách lỗi rỗng, không chặn đồng bộ.
    for error_key in ("error", "errors", "errormessage", "errormsg",
                      "errmsg"):
        error = lowered.get(error_key)
        if isinstance(error, (list, tuple, set, dict)):
            if any(item not in (None, "", 0, False)
                   for item in (error.values()
                                if isinstance(error, dict) else error)):
                return True
        elif error not in (None, "", 0, False):
            return True
    # message/msg/detail chỉ là envelope lỗi khi nội dung nói rõ lỗi:
    # message="Success"/"OK" là envelope thành công thường gặp.
    for message_key in ("message", "msg", "detail"):
        message = lowered.get(message_key)
        if isinstance(message, str):
            text = _strip_diacritics(
                _clean_dahahi_setting_text(message)).lower()
            if any(phrase in text for phrase in (
                    "invalid", "unauthorized", "unauthorised",
                    "forbidden", "denied", "error", "failed",
                    "failure", "not found", "khong hop le",
                    "khong co quyen", "loi xac thuc")):
                return True
    # result/state/outcome="failed"/"error" kèm data vẫn là phản hồi
    # bị máy chủ từ chối, không nhập lượt quét trong đó.
    # pending/processing/partial là phản hồi chưa hoàn tất: nhập phần
    # đã có rồi đẩy mốc là mất phần còn lại.
    pending_values = {
        "pending", "processing", "queued", "inprogress", "in_progress",
        "partial", "partialsuccess", "partial_success",
    }
    for state_key in ("result", "state", "outcome", "success", "ok"):
        state = lowered.get(state_key)
        if isinstance(state, str) and _dahahi_norm_value(state) in (
                pending_values):
            return True
    for state_key in ("result", "state", "outcome"):
        state = lowered.get(state_key)
        if _dahahi_flag_false(state):
            return True
        if isinstance(state, str) and _dahahi_norm_value(state) in {
            "error", "fail", "failed", "failure",
            "unauthorized", "forbidden", "denied",
        }:
            return True
    status = lowered.get("status")
    if _dahahi_flag_false(status):
        return True
    if isinstance(status, str) and _dahahi_norm_value(status) in {
        "error", "fail", "failed", "failure",
        "unauthorized", "forbidden", "denied", "not_found", "not found",
        "notfound",
    } | pending_values:
        return True
    if isinstance(status, (int, float)) and not isinstance(status, bool) and status >= 400:
        return True
    if isinstance(status, str) and _clean_dahahi_setting_text(status).isdigit() and int(_clean_dahahi_setting_text(status)) >= 400:
        return True
    return any(
        _dahahi_code_error(lowered.get(key))
        for key in ("code", "resultcode", "result_code", "errorcode", "error_code")
    )


def _extract_dahahi_records_detailed(
    data: object, depth: int = 0
) -> tuple[list[dict] | None, int]:
    """(records, junk): records None = JSON không đúng dạng danh sách lượt
    quét (chuỗi/null/số, envelope lỗi, khóa data không phải danh sách):
    đồng bộ phải báo lỗi chứ không báo thành công 0 lượt rồi đẩy mốc
    last_sync qua mất dữ liệu. junk = số phần tử không phải dict lẫn trong
    danh sách, đếm vào lỗi thay vì bỏ im lặng."""
    if depth > 20:
        # Envelope lồng hàng nghìn tầng (data.data.data...) không được vỡ
        # RecursionError giữa đồng bộ.
        return None, 0
    if isinstance(data, list):
        records = [item for item in data if isinstance(item, dict)]
        junk = len(data) - len(records)
        # Danh sách toàn phần tử lạ không phải "không có lượt quét mới".
        return (records, junk) if records or not data else (None, junk)
    if isinstance(data, dict):
        if not data:
            return [], 0
        if _dahahi_envelope_error(data):
            return None, 0
        lowered = {
            _dahahi_norm_key(key): value for key, value in data.items()}
        saw_list_key = False
        saw_scalar_list_key = False
        saw_malformed_list_key = False
        junk = 0
        for key in _DAHAHI_LIST_KEYS:
            norm_key = _dahahi_norm_key(key)
            if norm_key not in lowered:
                continue
            value = lowered[norm_key]
            if key in ("payload", "response", "body") and not isinstance(
                    value, (list, dict)):
                # payload/response/body dạng scalar là metadata đi kèm,
                # không phải khóa danh sách hỏng che mất data rỗng thật.
                continue
            saw_list_key = True
            if isinstance(value, list):
                records = [item for item in value if isinstance(item, dict)]
                junk += len(value) - len(records)
                if records:
                    return records, junk
                # data rỗng/toàn rác không được che mất records/list đi kèm.
                continue
            if isinstance(value, dict):
                nested, nested_junk = _extract_dahahi_records_detailed(
                    value, depth + 1)
                junk += nested_junk
                if nested:
                    return nested, junk
                if nested is None:
                    saw_malformed_list_key = True
                continue
            # Khóa danh sách dạng scalar (data="ok", content="...") không
            # được che danh sách hợp lệ ở khóa sau / bản ghi đơn lẻ.
            saw_scalar_list_key = True
        # Một bản ghi đơn lẻ ở tầng ngoài cùng (kể cả khi kèm khóa danh
        # sách dạng scalar như content="..."; data=[] rỗng thật thì không
        # biến metadata tầng ngoài thành lượt quét).
        if (
            (not saw_list_key or saw_scalar_list_key)
            and _dahahi_identifier(data)
            and _dahahi_event_time(data) is not None
        ):
            return [data], 0
        if saw_list_key:
            # Có khóa danh sách nhưng mọi danh sách đều rỗng/toàn rác:
            # toàn rác/scalar/lồng hỏng là sai dạng, rỗng thật là không
            # có lượt mới.
            if junk or saw_scalar_list_key or saw_malformed_list_key:
                return None, junk
            return [], 0
        # Dict chỉ chứa metadata phân trang kèm danh sách rỗng đã xử lý ở
        # trên; dict lạ khác coi như sai dạng.
        if any(key in lowered for key in ("total", "totalcount", "count", "page")):
            return [], 0
        return None, 0
    return None, 0


def _extract_dahahi_records(data: object) -> list[dict] | None:
    return _extract_dahahi_records_detailed(data)[0]


def _dahahi_number(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(int(value), 0) if math.isfinite(value) else 0
    if isinstance(value, str):
        text = _clean_dahahi_setting_text(value)
        # Total nghìn kiểu Việt "1.000"/"1 000" không phải số thập
        # phân 1,0: đọc thành 1 thì tưởng đã lấy hết, đẩy mốc mất
        # 999 bản ghi còn lại. "3.0" vẫn là float như vòng 56.
        if re.fullmatch(r"\d{1,3}([., ]\d{3})+", text):
            text = re.sub(r"[., ]", "", text)
        try:
            return max(int(float(text)), 0) if text else 0
        except ValueError:
            return 0
    return 0


def _dahahi_page_info(data: object, depth: int = 0) -> dict:
    """Thông tin phân trang ở mọi dạng envelope hay gặp: total ở tầng
    ngoài hoặc lồng trong data/result/pagination/meta, total_pages,
    has_next/has_more. Thiếu thông tin thì không phân trang và đẩy
    last_sync qua mất các trang sau."""
    info = {"total": 0, "total_pages": 0, "has_next": False}
    if not isinstance(data, dict) or depth > 3:
        return info
    lowered = {_dahahi_norm_key(key): value for key, value in data.items()}
    for key in ("total", "totalcount", "totalrecords", "totalitems",
                "recordcount", "count", "totalelements", "recordtotal",
                "grandtotal", "totalrows", "rowcount"):
        if key in lowered:
            info["total"] = _dahahi_number(lowered[key])
            break
    for key in ("totalpages", "totalpage", "pagecount", "pages",
                "lastpage"):
        if key in lowered:
            info["total_pages"] = _dahahi_number(lowered[key])
            break
    for key in ("hasnext", "hasmore", "hasnextpage", "hasmorepage"):
        value = lowered.get(key)
        if value is True or (
            isinstance(value, (int, float))
            and not isinstance(value, bool) and value != 0
        ) or (
            isinstance(value, str)
            and _dahahi_norm_value(value) in {
                "true", "1", "yes", "on", "y", "t"}
        ):
            info["has_next"] = True
    # Phân trang cursor/link: chưa biết tham số cursor của máy chủ nên
    # không tự đi theo URL lạ (mang theo Secret Key), nhưng phải coi là
    # chưa lấy hết để không đẩy last_sync qua phần còn lại. Cursor dạng
    # số và links.next dạng {href: ...} (HAL) cũng là còn trang.
    for key in ("next", "nexturl", "nextcursor", "nextpage",
                "nextpageurl", "nextlink"):
        value = lowered.get(key)
        if (isinstance(value, str) and value.strip()) or (
            isinstance(value, (int, float))
            and not isinstance(value, bool) and value != 0
        ):
            info["has_next"] = True
    links = lowered.get("links")
    if isinstance(links, dict):
        next_link = {str(k).lower(): v for k, v in links.items()}.get("next")
        if isinstance(next_link, str) and next_link.strip():
            info["has_next"] = True
        elif isinstance(next_link, dict):
            href = {str(k).lower(): v for k, v in next_link.items()}
            if any(isinstance(href.get(k), str) and href[k].strip()
                   for k in ("href", "url")):
                info["has_next"] = True
    for key in ("data", "result", "pagination", "meta", "pageinfo",
                "links", "payload", "response", "page", "paging",
                "pager", "paginationinfo", "body"):
        nested = lowered.get(key)
        if isinstance(nested, dict):
            nested_info = _dahahi_page_info(nested, depth + 1)
            info["total"] = info["total"] or nested_info["total"]
            info["total_pages"] = info["total_pages"] or nested_info["total_pages"]
            info["has_next"] = info["has_next"] or nested_info["has_next"]
    return info


def _dahahi_total(data: object, depth: int = 0) -> int:
    return _dahahi_page_info(data, depth)["total"]


class _DahahiRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Redirect sang host khác không được mang theo Secret Key/App key
    trong header; chỉ cho redirect cùng host (kể cả nâng http -> https)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old = urllib.parse.urlparse(req.full_url)
        new = urllib.parse.urlparse(newurl)

        def effective_port(parsed) -> int:
            if parsed.port:
                return parsed.port
            return 443 if parsed.scheme == "https" else 80

        # Cùng host nhưng khác cổng là dịch vụ khác trên cùng máy:
        # Secret Key không được mang sang. Chỉ cho nâng http:80 ->
        # https:443 như redirect chuẩn.
        port_ok = effective_port(old) == effective_port(new) or (
            old.scheme == "http" and new.scheme == "https"
            and effective_port(old) == 80 and effective_port(new) == 443)
        if (
            new.scheme not in {"http", "https"}
            or (old.hostname or "").lower() != (new.hostname or "").lower()
            or (old.scheme == "https" and new.scheme == "http")
            or not port_ok
        ):
            raise urllib.error.HTTPError(
                newurl, code, "DAHAHI chuyển hướng sang địa chỉ khác",
                headers, fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_dahahi_json(url: str, headers: dict, params: dict) -> object:
    full_url = url
    if params:
        full_url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    # Đường dẫn/query chứa Unicode/khoảng trắng (cài đặt cũ) phải mã hóa
    # phần trăm, host Unicode đổi IDNA, nếu không http.client vỡ ASCII.
    parsed = urllib.parse.urlsplit(full_url)
    host = parsed.hostname or ""
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        host_ascii = host
    netloc = f"[{host_ascii}]" if ":" in host_ascii else host_ascii
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"
    if parsed.username:
        auth = urllib.parse.quote(parsed.username, safe="")
        if parsed.password:
            auth += ":" + urllib.parse.quote(parsed.password, safe="")
        netloc = f"{auth}@{netloc}"
    full_url = urllib.parse.urlunsplit((
        parsed.scheme.lower(),
        netloc,
        urllib.parse.quote(parsed.path, safe="/%:@!$&'()*+,;=~._-"),
        urllib.parse.quote(parsed.query, safe="=&%+;:@/?~._-"),
        "",
    ))
    request_headers = {"Accept-Encoding": "gzip, deflate", **headers}
    request = urllib.request.Request(
        full_url, headers=request_headers, method="GET")
    opener = urllib.request.build_opener(_DahahiRedirectHandler())
    with opener.open(request, timeout=15) as response:
        raw = response.read(5_000_001)
        if len(raw) > 5_000_000:
            raise ValueError("Dữ liệu DAHAHI trả về quá lớn")
        encoding = ""
        charset = ""
        response_headers = getattr(response, "headers", None)
        if response_headers is not None:
            try:
                encoding = str(
                    response_headers.get("Content-Encoding", "") or "")
                content_type = str(
                    response_headers.get("Content-Type", "") or "")
                match = re.search(
                    r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", content_type,
                    re.IGNORECASE)
                charset = match.group(1) if match else ""
            except Exception:
                encoding = ""
                charset = ""
        if "gzip" in encoding.lower():
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                    raw = gz.read(5_000_001)
            except (OSError, EOFError) as exc:
                raise ValueError("Dữ liệu DAHAHI trả về không đúng dạng") from exc
            if len(raw) > 5_000_000:
                raise ValueError("Dữ liệu DAHAHI trả về quá lớn")
        elif "deflate" in encoding.lower():
            try:
                raw = zlib.decompressobj().decompress(raw, 5_000_001)
            except zlib.error:
                # Một số máy chủ gửi raw deflate không zlib wrapper.
                try:
                    raw = zlib.decompressobj(
                        -zlib.MAX_WBITS).decompress(raw, 5_000_001)
                except zlib.error as exc:
                    raise ValueError(
                        "Dữ liệu DAHAHI trả về không đúng dạng") from exc
            if len(raw) > 5_000_000:
                raise ValueError("Dữ liệu DAHAHI trả về quá lớn")
    try:
        # Máy chủ trả charset=utf-16 mà cứ decode utf-8 thì JSON hỏng
        # dù dữ liệu đúng; charset lạ/không đọc được mới về utf-8-sig.
        try:
            text = raw.decode(charset or "utf-8-sig")
        except (UnicodeDecodeError, LookupError):
            text = raw.decode("utf-8-sig")
        data = json.loads(text or "{}")
        for _ in range(4):
            if not (isinstance(data, str)
                    and data.strip()[:1] in {"{", "[", '"'}):
                break
            # JSON bọc trong chuỗi (double-encoded, có khi hai lớp)
            # là dạng envelope hay gặp ở API cũ, bóc thay vì báo sai.
            data = json.loads(data)
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        raise ValueError("Dữ liệu DAHAHI trả về không đúng dạng") from exc
    stack = [(data, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > 100:
            raise ValueError("Dữ liệu DAHAHI trả về không đúng dạng")
        if isinstance(node, dict):
            stack.extend((value, depth + 1) for value in node.values())
        elif isinstance(node, list):
            stack.extend((value, depth + 1) for value in node)
    return data


# Chỉ một lượt đồng bộ DAHAHI chạy tại một thời điểm trong tiến trình:
# vòng poll tự động + bấm đồng bộ tay cùng lúc trước đây cùng tải/cùng
# nhập, trạng thái + mốc last_sync ghi đè lẫn nhau.
_DAHAHI_SYNC_LOCK = threading.Lock()


class _DahahiSettingsChanged(GymError):
    pass


def _dahahi_snapshot(settings: dict) -> tuple:
    return tuple(settings.get(key) for key in (
        "enabled", "domain", "api_url", "app_key", "secret_key", "device_code"))


def _dahahi_settings_unchanged(conn: sqlite3.Connection, snapshot: tuple) -> bool:
    return _dahahi_snapshot(get_dahahi_settings(conn, include_secret=True)) == snapshot


def _parse_dahahi_sync_moment(value: object) -> datetime | None:
    """Mốc last_sync/last_attempt dạng cũ: khoảng trắng hoặc T, có/không
    phần lẻ giây, hoặc chỉ ngày. So chuỗi nguyên văn thì mốc dạng T
    ("2026-12-09T...") luôn lớn hơn mốc mới dạng khoảng trắng cùng
    ngày, mốc không bao giờ tiến."""
    text = _clean_dahahi_setting_text(value)
    if not text:
        return None
    for fmt in (
        "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d",
        # Mốc lưu cũ/sửa tay dạng dd-mm-yyyy, yyyy/mm/dd, chấm, AM/PM:
        # không parse được thì coi mốc rác, lấy lại từ hôm qua mãi.
        "%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M",
        "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
        "%d.%m.%Y %H:%M:%S", "%Y.%m.%d %H:%M:%S",
        "%Y-%m-%d %I:%M:%S %p", "%Y-%m-%d %I:%M %p",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    # Mốc kèm offset (last_attempt ghi kèm offset để qua giờ lặp DST
    # không mất fold): giữ nguyên aware, nơi so sánh đổi về instant.
    iso = re.sub(r"[Zz]$", "+00:00", text)
    iso = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", iso)
    iso = re.sub(r"([+-]\d{2})$", r"\1:00", iso)
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _sync_moment_instant(moment: datetime) -> datetime:
    """Instant UTC của mốc đồng bộ: naive là giờ tường địa phương,
    aware tôn trọng offset (giờ lặp DST không so giờ tường)."""
    return moment.astimezone(timezone.utc)


def _advance_dahahi_last_sync(
    conn: sqlite3.Connection, window_to: str, force: bool = False
) -> None:
    # Mốc đồng bộ chỉ tiến, không lùi: lượt đồng bộ cũ (khác tiến trình)
    # hoàn tất sau không được kéo mốc về trước làm lấy lại dữ liệu cũ.
    # force khi mốc cũ rác/ở tương lai: so chuỗi với "garbage!!" hoặc mốc
    # tương lai thì window_to không bao giờ lớn hơn, mốc kẹt vĩnh viễn.
    if _shop_closed(conn):
        return
    existing = get_setting(conn, DAHAHI_SETTING_KEYS["last_sync_at"])
    existing_moment = _parse_dahahi_sync_moment(existing)
    window_moment = _parse_dahahi_sync_moment(window_to)
    if (
        force or not existing or existing_moment is None
        or (window_moment is not None
            and _sync_moment_instant(window_moment)
            > _sync_moment_instant(existing_moment))
        or (window_moment is None and window_to > existing)
    ):
        set_setting(conn, DAHAHI_SETTING_KEYS["last_sync_at"], window_to)


def dahahi_sync_due(settings: dict, now: datetime | None = None) -> bool:
    """Vòng poll tự động có tới hạn đồng bộ không.

    Mốc last_sync ở tương lai phải tới hạn ngay để đồng bộ tự sửa mốc
    (trước đây poll chờ tới tương lai + poll_minutes nên không bao giờ
    chạy). Lượt thử gần nhất (kể cả lỗi/chưa lấy hết, last_sync không
    tiến) cũng phải cách poll_minutes: trước đây poll thử lại mỗi 30
    giây, dội máy chủ DAHAHI khi mạng/key hỏng."""
    if not settings.get("enabled"):
        return False
    if not (settings.get("domain") or settings.get("api_url")):
        return False
    now = now or datetime.now()
    try:
        poll_minutes = min(max(int(settings.get("poll_minutes") or 10), 1), 1440)
    except (TypeError, ValueError):
        poll_minutes = 10
    now_instant = _sync_moment_instant(now)
    attempt = str(settings.get("last_attempt_at") or "")
    if attempt:
        parsed_attempt = _parse_dahahi_sync_moment(attempt)
        if parsed_attempt is not None:
            attempt_instant = _sync_moment_instant(parsed_attempt)
            if (
                attempt_instant <= now_instant
                < attempt_instant + timedelta(minutes=poll_minutes)
            ):
                return False
    last_sync = str(settings.get("last_sync_at") or "")
    if not last_sync:
        return True
    parsed_last = _parse_dahahi_sync_moment(last_sync)
    if parsed_last is None:
        return True
    last_instant = _sync_moment_instant(parsed_last)
    if last_instant > now_instant:
        return True
    return last_instant + timedelta(minutes=poll_minutes) <= now_instant


def _dahahi_with_scheme(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    match = re.match(r"(https?)://", text, re.IGNORECASE)
    if match:
        return f"{match.group(1).lower()}://{text[match.end():]}"
    return f"https://{text}"


def _finish_dahahi_sync(
        conn: sqlite3.Connection, snapshot: object, window_to: str,
        status: str, *, advance: bool, force: bool = False,
        still_authorized=None) -> None:
    """Đẩy mốc + ghi trạng thái dưới khóa ghi xuyên tiến trình, xét lại
    đóng cửa/cài đặt ngay trong khóa: kiểm tra rồi ghi rời nhau thì bản
    app kia đóng cửa/đổi cài đặt chen vào giữa vẫn bị ghi đè. Đang đóng
    cửa thì bỏ qua cả hai, lần sau đồng bộ lại (chống trùng đỡ)."""
    try:
        with _write_txn(conn):
            if still_authorized is not None and not still_authorized():
                raise PermissionError("Chưa đăng nhập")
            if not _dahahi_settings_unchanged(conn, snapshot):
                return
            if advance:
                _advance_dahahi_last_sync(conn, window_to, force=force)
            set_setting(conn, DAHAHI_SETTING_KEYS["last_status"], status)
    except GymError:
        pass


def sync_dahahi(conn: sqlite3.Connection, fetcher=None, user_id: int | None = None,
                still_authorized=None) -> dict:
    if not _DAHAHI_SYNC_LOCK.acquire(blocking=False):
        raise GymError("Đang đồng bộ DAHAHI, thử lại sau")
    try:
        try:
            with _write_txn(conn):
                set_setting(
                    conn, DAHAHI_SETTING_KEYS["last_attempt_at"],
                    # Kèm offset: giờ lặp DST ghi naive thì poll xét
                    # chu kỳ theo giờ tường, thử lại dồn dập/lệch 1 giờ.
                    _event_text_with_offset(_now_local()),
                )
        except GymError:
            pass
        result = _sync_dahahi_once(conn, fetcher, still_authorized=still_authorized)
        if user_id is not None:
            with _write_txn(conn, allow_closing=True):
                if still_authorized is not None and not still_authorized():
                    raise PermissionError("Chưa đăng nhập")
                audit(conn, user_id, "sync_dahahi",
                      f"Đồng bộ DAHAHI thủ công: {result.get('total', 0)} lượt, "
                      f"{result.get('rejected', 0)} lỗi")
        return result
    finally:
        _DAHAHI_SYNC_LOCK.release()


def _sync_dahahi_once(conn: sqlite3.Connection, fetcher=None,
                      still_authorized=None) -> dict:
    if _CLOSING_EVENT.is_set() or _shop_closed(conn):
        raise GymError("Đang đóng cửa, không đồng bộ DAHAHI")
    settings = get_dahahi_settings(conn, include_secret=True)
    snapshot = _dahahi_snapshot(settings)
    domain = settings["domain"].strip().rstrip("/")
    api_url = settings["api_url"].strip()
    if not domain and not api_url:
        raise GymError("Chưa nhập website DAHAHI hoặc API URL")
    if not settings["secret_key"]:
        raise GymError("Chưa nhập API Secret Key DAHAHI")
    domain = _dahahi_with_scheme(domain)
    api_url = _dahahi_with_scheme(api_url)
    urls = [api_url] if api_url else [f"{domain}{path}" for path in ("/api/attendance", "/api/attendances", "/api/checkin", "/api/timekeeping", "/api/logs")]
    # Mốc cuối cửa sổ lấy dữ liệu: last_sync ghi mốc này, không ghi giờ
    # hoàn tất — lượt quét phát sinh trong lúc đang đồng bộ (sau "to")
    # mà mốc nhảy qua thì lần sau không bao giờ lấy lại được.
    window_now = datetime.now()
    window_to = window_now.strftime("%Y-%m-%d %H:%M:%S")
    last_sync = settings["last_sync_at"]
    reset_last_sync = False
    if last_sync:
        parsed_last = _parse_dahahi_sync_moment(last_sync)
        if parsed_last is None or (
            _sync_moment_instant(parsed_last)
            > _sync_moment_instant(window_now)
        ):
            # Mốc rác (dữ liệu cũ/sửa tay) hoặc ở tương lai (đồng hồ máy
            # lùi): cửa sổ from>to không lấy được gì và mốc không bao giờ
            # tự sửa. Lấy lại từ hôm qua như lần đồng bộ đầu, bản đã nhập
            # được chống trùng bỏ qua.
            reset_last_sync = True
            last_sync = ""
        elif parsed_last is not None:
            # Gửi mốc dạng canonical thay vì nguyên văn biến thể
            # (dd-mm-yyyy/toàn giác) máy chủ có thể không hiểu.
            moment = parsed_last
            if moment.tzinfo is not None:
                moment = _local_naive_from_aware(moment)
            last_sync = (
                moment.strftime("%Y-%m-%d %H:%M:%S")
                if ":" in _clean_dahahi_setting_text(
                    settings["last_sync_at"])
                else moment.date().isoformat())
    if not last_sync:
        last_sync = (today() - timedelta(days=1)).isoformat()
    params = {
        "device_code": settings["device_code"],
        "deviceId": settings["device_code"],
        "from": last_sync,
        "to": window_to,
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
    partial_errors: list[str] = []
    malformed_errors: list[str] = []
    last_empty: tuple[str, dict] | None = None
    for url in urls:
        current_records = 0
        try:
            data = fetcher(url, headers, params) if fetcher else _fetch_dahahi_json(url, headers, params)
            records, junk = _extract_dahahi_records_detailed(data)
            if records is None:
                errors.append(f"{_dahahi_url_for_status(url)}: dữ liệu trả về không đúng dạng danh sách lượt quét")
                if api_url:
                    break
                # Endpoint đoán trả danh sách toàn rác/envelope lỗi là
                # dấu hiệu đường đúng có dữ liệu hỏng: endpoint khác
                # rỗng không được biến thành thành công đẩy mốc qua.
                malformed_errors.append(errors[-1])
                continue
            current_records = len(records)
            # API phân trang: total/total_pages/has_next cho biết còn
            # trang sau thì lấy tiếp, không đẩy mốc last_sync qua mất
            # phần chưa lấy. Trang cuối ít bản ghi hơn các trang trước
            # vẫn đủ khi đã lấy tới total_pages/has_next=false.
            info = _dahahi_page_info(data)
            page = 1
            # page_size phải giữ nguyên kích thước trang đầu: tăng theo
            # số bản ghi đã lấy thì máy chủ nhảy qua một đoạn (trang 3
            # size 4 bắt đầu ở bản ghi 9, mất bản ghi 5-8 mãi).
            initial_page_size = max(len(records) + junk, 1)
            while page < 20 and not (
                info["total"] and len(records) + junk >= info["total"]
            ) and (
                info["total"] > len(records) + junk
                or (info["total_pages"] and page < info["total_pages"])
                or info["has_next"]
            ):
                page_params = {**params, "page": page + 1, "page_size": initial_page_size}
                page_data = (
                    fetcher(url, headers, page_params)
                    if fetcher
                    else _fetch_dahahi_json(url, headers, page_params)
                )
                page_records, page_junk = _extract_dahahi_records_detailed(page_data)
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
                current_records = len(records)
                junk += page_junk
                page += 1
                page_info = _dahahi_page_info(page_data)
                info["total"] = max(info["total"], page_info["total"])
                info["total_pages"] = max(info["total_pages"], page_info["total_pages"])
                info["has_next"] = page_info["has_next"]
            # total đã đủ thì has_next/total_pages cũ còn sót không làm
            # đồng bộ báo chưa lấy hết mãi và không bao giờ đẩy mốc.
            total_reached = bool(
                info["total"] and len(records) + junk >= info["total"])
            incomplete = not total_reached and (
                info["total"] > len(records) + junk
                or bool(info["total_pages"] and page < info["total_pages"])
                or info["has_next"]
            )
            # Tải qua mạng mất thời gian: admin đổi Secret Key/thiết bị
            # giữa chừng thì dữ liệu tải bằng cài đặt cũ không được nhập.
            if not _dahahi_settings_unchanged(conn, snapshot):
                raise _DahahiSettingsChanged(
                    "Cài đặt DAHAHI đã thay đổi trong lúc đồng bộ, hãy đồng bộ lại")
            result = import_dahahi_records(
                conn, records, settings["device_code"],
                settings_snapshot=snapshot,
                still_authorized=still_authorized)
            if junk:
                # Phần tử rác lẫn trong danh sách: đếm vào lỗi, không bỏ
                # im lặng báo lỗi 0.
                result = {**result, "rejected": result["rejected"] + junk}
            if result["total"] == 0 and not api_url and (
                incomplete or partial_errors or malformed_errors
            ):
                # Endpoint này/endpoint trước có dữ liệu nhưng chưa lấy
                # hết: thử đường còn lại, nhưng không được kết luận rỗng
                # thành công rồi đẩy last_sync qua phần chưa lấy (kể cả
                # khi đường rỗng là endpoint đoán cuối cùng).
                if incomplete:
                    message = f"{_dahahi_url_for_status(url)}: chưa lấy hết dữ liệu DAHAHI"
                    partial_errors.append(message)
                    errors.append(message)
                if url != urls[-1]:
                    continue
                break
            if result["total"] == 0 and not api_url and url != urls[-1]:
                if result["rejected"] == 0:
                    # Endpoint đoán trúng trả 200 nhưng rỗng: có thể đoán
                    # sai đường dẫn, thử endpoint tiếp theo thay vì báo
                    # thành công 0 lượt. Bản ghi invalid (rejected > 0) là
                    # endpoint đúng có dữ liệu hỏng, báo đúng lỗi đó.
                    last_empty = (url, result)
                    continue
            status = f"Đã đồng bộ {result['total']} lượt: vào {result['checkin']}, ra {result['checkout']}, bỏ qua {result['skipped']}, lỗi {result['rejected']}"
            if incomplete:
                # Phân trang chưa lấy hết (quá 20 trang/trang sau rỗng):
                # không đẩy last_sync qua phần chưa lấy, lần sau lấy lại
                # (bản đã nhập được chống trùng bỏ qua).
                status += " (chưa lấy hết dữ liệu, sẽ đồng bộ lại)"
            _finish_dahahi_sync(
                conn, snapshot, window_to, status,
                advance=not incomplete, force=reset_last_sync,
                still_authorized=still_authorized)
            return {"ok": True, "url": _dahahi_url_for_status(url), "status": status, **result}
        except (_DahahiSettingsChanged, PermissionError):
            raise
        except urllib.error.HTTPError as exc:
            errors.append(f"{_dahahi_url_for_status(url)}: HTTP {exc.code}")
            if current_records:
                # Đã tải được một phần rồi lỗi phân trang: đường còn lại
                # rỗng không được biến thành thành công 0 lượt đẩy mốc.
                partial_errors.append(errors[-1])
            # Endpoint đoán: máy chủ đã phản hồi (kể cả 500) thì thử đường
            # còn lại; API URL cố định thì lỗi ngay như cũ.
            if api_url:
                break
        except Exception as exc:
            errors.append(f"{_dahahi_url_for_status(url)}: "
                              f"{_dahahi_public_status(str(exc))}")
            if current_records:
                partial_errors.append(errors[-1])
            # Endpoint đoán trả HTML (lỗi JSON) hoặc lỗi mạng ở một đường
            # dẫn: thử đường còn lại như HTTPError. API URL cố định, lỗi
            # nghiệp vụ/DB lúc nhập thì dừng ngay như cũ.
            if api_url or isinstance(exc, (GymError, sqlite3.Error)):
                break
    if last_empty is not None and not partial_errors and not malformed_errors:
        # Mọi endpoint đều trả rỗng: đúng là không có lượt quét mới.
        url, result = last_empty
        status = f"Đã đồng bộ {result['total']} lượt: vào {result['checkin']}, ra {result['checkout']}, bỏ qua {result['skipped']}, lỗi {result['rejected']}"
        _finish_dahahi_sync(
            conn, snapshot, window_to, status,
            advance=True, force=reset_last_sync,
            still_authorized=still_authorized)
        return {"ok": True, "url": _dahahi_url_for_status(url), "status": status, **result}
    status = "Không đồng bộ được DAHAHI: " + "; ".join(errors)
    # Cài đặt đã đổi giữa lúc tải: trạng thái lỗi của cài đặt cũ không
    # ghi đè trạng thái của cài đặt mới.
    _finish_dahahi_sync(
        conn, snapshot, window_to, status, advance=False,
        still_authorized=still_authorized)
    raise GymError(status)


def audit(conn: sqlite3.Connection, user_id: int | None, action: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_logs(user_id, action, detail) VALUES (?, ?, ?)",
        (user_id, _audit_text(action, 64), _audit_text(detail)))


def _check_version(current: dict, payload: dict, label: str) -> None:
    """Khóa lạc quan: form gửi kèm version lúc mở; nếu đã có người sửa trước
    (version đã tăng) thì chặn, không ghi đè lặng lẽ."""
    expected = payload.get("expected_version")
    if expected in (None, ""):
        return
    expected_int = _safe_version(expected)
    if expected_int < 0:
        raise GymError("Phiên bản dữ liệu không hợp lệ, tải lại trang rồi sửa tiếp")
    if expected_int != max(_safe_version(current.get("version")), 0):
        raise GymError(f"{label} đã được người khác sửa, tải lại trang rồi sửa tiếp")


def _strip_trainer_member(member: dict) -> dict:
    # Giao diện PT hiện tên/mã/điện thoại/email/gói; địa chỉ, ngày sinh
    # và ghi chú riêng không hiện ở đâu cho PT nên không trả qua API.
    return {**member, "debt_vnd": 0, "address": "", "birth_date": None, "note": ""}


def strip_member_list_financials(members: list[dict], role: str) -> list[dict]:
    """PT chỉ xem hội viên để dạy, không xem được công nợ."""
    if _canonical_role(role) != "trainer":
        return members
    return [_strip_trainer_member(m) for m in members]


def strip_member_detail_financials(detail: dict, role: str) -> dict:
    """PT mở hồ sơ chỉ xem lịch tập, không xem được hóa đơn/thanh toán/bán hàng."""
    if _canonical_role(role) != "trainer":
        return detail
    out = dict(detail)
    out["invoices"] = []
    out["payments"] = []
    out["sales"] = []
    out["member"] = _strip_trainer_member(dict(detail.get("member") or {}))
    return out


def strip_dashboard_financials(dashboard_data: dict, role: str) -> dict:
    """PT không xem tài chính: tổng quan trả về doanh thu bằng 0 với vai trò PT."""
    if _canonical_role(role) != "trainer":
        return dashboard_data
    out = dict(dashboard_data)
    for key in ("revenue_today_vnd", "revenue_month_vnd", "revenue_year_vnd"):
        out[key] = 0
    # Thẻ tồn kho giao diện đã ẩn với PT và chuông PT không có mục tồn
    # kho: API cũng không trả tên/tồn sản phẩm cho PT.
    out["low_stock_products"] = []
    for key in ("expiring_soon", "trials", "birthdays"):
        out[key] = [
            {**item, "phone": ""} for item in dashboard_data.get(key, [])
        ]
    return out


def strip_trainer_financials(trainers: list[dict], role: str) -> list[dict]:
    """PT xem lịch dạy nhưng không xem hoa hồng của mình hay PT khác."""
    if _canonical_role(role) != "trainer":
        return trainers
    return [{**t, "commission_percent": 0, "commission_total_vnd": 0} for t in trainers]


def strip_pt_session_financials(sessions: list[dict], role: str) -> list[dict]:
    if _canonical_role(role) != "trainer":
        return sessions
    return [{**s, "price_vnd": 0, "commission_vnd": 0} for s in sessions]


@_read_snapshot
def list_audit_logs(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    limit = _parse_int(limit, "Giới hạn nhật ký không hợp lệ")
    if not 1 <= limit <= 10000:
        raise GymError("Giới hạn nhật ký không hợp lệ")
    rows = rows_to_dicts(conn.execute(
        """
        SELECT a.*, u.username FROM audit_logs a LEFT JOIN users u ON u.id = a.user_id
        ORDER BY a.id DESC LIMIT ?
        """, (limit,)
    ).fetchall())
    # Dòng nhật ký đời cũ chưa qua audit() làm sạch tập trung: API admin
    # vẫn chỉ trả một dòng an toàn, không trả nguyên văn xuống dòng/bidi
    # hoặc chi tiết khổng lồ cho giao diện.
    # user_id BLOB/toàn giác không JOIN được users.id: tra người làm
    # theo mã đã chuẩn hóa, không hiện "Hệ thống" cho thao tác có người.
    usernames = {
        _safe_id_or_none(user["id"]): _variant_text(user["username"])
        for user in conn.execute("SELECT id, username FROM users")
    }
    for row in rows:
        row["id"] = _safe_id_or_none(row.get("id"))
        row["user_id"] = _safe_id_or_none(row.get("user_id"))
        row["action"] = _variant_text(
            _audit_text(row.get("action"), 64)).replace(" ", "_")
        row["detail"] = _variant_text(_audit_text(row.get("detail")))
        username = row.get("username")
        if username is None:
            username = usernames.get(row["user_id"])
        row["username"] = (
            _variant_text(_audit_text(username, 128))
            if username is not None else None)
        row["created_at"] = _canonical_utc_text(row.get("created_at"))
    return rows


def _subscription_freeze_windows(
        conn: sqlite3.Connection, subscription: dict
) -> list[tuple[date, date]]:
    windows = set(_freeze_windows_by_subscription(conn).get(
        _safe_id_or_none(subscription.get("id")) or 0, []))
    start = _safe_parse_date(subscription.get("frozen_from"))
    end = _safe_parse_date(subscription.get("frozen_until"))
    if start is not None and end is not None and end >= start:
        windows.add((start, end))
    return sorted(windows)

def _overlap_days(
    windows: list[tuple[date, date]], start: date, end: date
) -> int:
    if end < start:
        return 0
    merged: list[tuple[date, date]] = []
    for window_start, window_end in sorted(windows):
        clipped = (max(window_start, start), min(window_end, end))
        if clipped[1] < clipped[0]:
            continue
        if merged and (
                merged[-1][1] == date.max
                or clipped[0] <= merged[-1][1] + timedelta(days=1)):
            merged[-1] = (merged[-1][0], max(merged[-1][1], clipped[1]))
        else:
            merged.append(clipped)
    return sum((window_end - window_start).days + 1 for window_start, window_end in merged)


def _subscription_value_parts(
    conn: sqlite3.Connection, subscription: dict
) -> tuple[int, int]:
    """(giá trị đã dùng, giá trị còn lại) theo giá sau khuyến mại.

    Giá trị tính trên tổng giá trừ khuyến mại, gồm cả credit đổi gói
    (discount_vnd = khuyến mại + credit): tính trên giá ròng đã trừ
    credit thì đổi gói lần hai trừ thiếu đúng phần credit lần một.
    Làm tròn nửa lên như preview, phần còn lại suy từ phần đã dùng để
    đã dùng + còn lại luôn bằng giá trị gói.
    Ngày bảo lưu không tính là ngày đã dùng và cũng không phình mẫu số;
    gói xếp hàng chưa bắt đầu còn nguyên giá trị; gói đã hết hạn ngày thì
    buổi chưa dùng cũng hết giá trị hoàn/credit."""
    invoices = _invoices_for_subscriptions(
        conn, [_safe_id_or_none(subscription.get("id")) or 0])
    invoice = max(invoices, key=lambda item: item["id"], default=None)
    if invoice is None:
        return 0, 0
    net_price = max(
        _legacy_stored_int(invoice.get("total_vnd"))
        - _legacy_stored_int(invoice.get("discount_vnd"))
        + _legacy_stored_int(invoice.get("credit_vnd")),
        0,
    )
    start = _safe_parse_date(subscription.get("start_date"))
    end = _safe_parse_date(subscription.get("end_date"))
    if start is None or end is None:
        raise GymError("Ngày tháng không hợp lệ")
    if end < today():
        return net_price, 0
    sessions_total, sessions_used = _safe_sessions(subscription)
    if sessions_total is not None:
        total, used = sessions_total, sessions_used
        used_value = _round_half_up(net_price * used, total)
        return used_value, net_price - used_value
    total_days = max((end - start).days + 1, 1)
    windows = _subscription_freeze_windows(conn, subscription)
    effective_days = max(total_days - _overlap_days(windows, start, end), 1)
    if today() < start:
        used_days = 0
    else:
        elapsed = min((today() - start).days + 1, total_days)
        frozen_elapsed = _overlap_days(windows, start, min(today(), end))
        used_days = min(max(elapsed - frozen_elapsed, 0), effective_days)
    used_value = _round_half_up(net_price * used_days, effective_days)
    # Credit đổi gói tính phần còn lại gồm cả hôm nay (đổi ngay ngày đăng
    # ký thì trừ đủ giá trị), trong khi hoàn khi hủy tính hôm nay đã dùng.
    frozen_today = _overlap_days(windows, today(), today()) > 0
    used_before_today = used_days if frozen_today or today() < start else max(used_days - 1, 0)
    remaining_value = net_price - _round_half_up(
        net_price * used_before_today, effective_days
    )
    return used_value, min(max(remaining_value, 0), net_price)


def subscription_used_value(conn: sqlite3.Connection, subscription: dict) -> int:
    return _subscription_value_parts(conn, subscription)[0]


def _subscription_remaining_value(
    conn: sqlite3.Connection, subscription: dict
) -> int:
    return _subscription_value_parts(conn, subscription)[1]


def _shift_invoice_due(
        conn: sqlite3.Connection, subscription_id: int,
        delta_days: int, not_before: date) -> None:
    for invoice in _invoices_for_subscriptions(conn, [subscription_id]):
        due = _safe_parse_date(invoice.get("due_date"))
        if due is None or due < not_before or _invoice_cancelled(
                invoice.get("status")):
            continue
        try:
            shifted_due = due + timedelta(days=delta_days)
        except OverflowError as exc:
            raise GymError("Thời hạn gói tập không hợp lệ") from exc
        conn.execute(
            "UPDATE invoices SET due_date = ? WHERE id = ?",
            (shifted_due.isoformat(), invoice["id"]))


def _shift_overlapping_queued(conn: sqlite3.Connection, member_id: int, exclude_id: int, current_end: date) -> None:
    """Bảo lưu kéo dài ngày kết thúc gói hiện tại: gói xếp hàng phía sau
    (gia hạn đã mua) phải dời theo để không chồng chéo 2 gói cùng chạy.
    Chỉ dời gói tương lai bị chồng, giữ nguyên thời lượng; gói ở xa
    không bị động vào."""
    rows = sorted(
        (item for item in _subscription_rows(conn, {member_id})
         if item["id"] != exclude_id and item["status"] == "active"
         and (_safe_parse_date(item.get("start_date")) or date.min) > today()
         and _safe_parse_date(item.get("end_date")) is not None),
        key=lambda item: (_safe_parse_date(item["start_date"]), item["id"]))
    cur_end = current_end
    for row in rows:
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        if start > cur_end:
            continue
        try:
            delta = (cur_end + timedelta(days=1) - start).days
            new_start = start + timedelta(days=delta)
            new_end = end + timedelta(days=delta)
        except OverflowError as exc:
            raise GymError("Thời hạn gói tập không hợp lệ") from exc
        conn.execute(
            "UPDATE subscriptions SET start_date = ?, end_date = ?,"
            " queue_shift_days = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (new_start.isoformat(), new_end.isoformat(),
             _safe_queue_shift(row["queue_shift_days"]) + delta, row["id"]),
        )
        # Hạn thu dời theo cùng số ngày gói bị dời (giữ khoảng ân hạn sau
        # ngày bắt đầu), trừ hóa đơn đã quá hạn từ trước (due_date trước
        # ngày bắt đầu cũ): bảo lưu không tha quá hạn.
        _shift_invoice_due(conn, row["id"], delta, start)
        cur_end = new_end


def _adjust_queued_after_change(
    conn: sqlite3.Connection, member_id: int, exclude_id: int,
    new_end: date, original_end: date,
) -> None:
    """Đổi gói: chuỗi xếp hàng phía sau đi theo thời lượng gói mới.

    Gói mới dài hơn thì chuỗi dời ra sau (không chồng chéo); gói mới
    ngắn hơn thì chuỗi nối tiếp kéo về ngay sau gói mới, không để hở
    quãng trống bằng phần thời lượng đã cắt. Gói tương lai ở xa có
    quãng trống chủ ý thì giữ nguyên, trừ phần đã bị dời trước đó
    (queue_shift_days) được trả về vị trí gốc."""
    _shift_overlapping_queued(conn, member_id, exclude_id, new_end)
    rows = sorted(
        (item for item in _subscription_rows(conn, {member_id})
         if item["id"] != exclude_id and item["status"] == "active"
         and (_safe_parse_date(item.get("start_date")) or date.min) > new_end
         and _safe_parse_date(item.get("end_date")) is not None),
        key=lambda item: (_safe_parse_date(item["start_date"]), item["id"]))
    prev_pulled_end = new_end
    prev_original_end = original_end
    chain = True
    for row in rows:
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        gap = (start - prev_pulled_end).days - 1
        contiguous_original = (
            prev_original_end < date.max
            and start == prev_original_end + timedelta(days=1))
        shifted = _safe_queue_shift(row["queue_shift_days"])
        if gap <= 0:
            back = 0
        elif chain and contiguous_original:
            back = gap
        elif shifted > 0:
            back = min(shifted, gap)
        else:
            back = 0
        if back:
            conn.execute(
                "UPDATE subscriptions SET start_date = ?, end_date = ?,"
                " queue_shift_days = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (
                    (start - timedelta(days=back)).isoformat(),
                    (end - timedelta(days=back)).isoformat(),
                    max(shifted - back, 0),
                    row["id"],
                ),
            )
            _shift_invoice_due(conn, row["id"], -back, start)
        chain = bool(back or contiguous_original)
        prev_pulled_end = max(prev_pulled_end, end - timedelta(days=back))
        prev_original_end = end


def _shift_contiguous_queued_back(
    conn: sqlite3.Connection, member_id: int, exclude_id: int, old_end: date, remaining: int
) -> None:
    """Mở bảo lưu sớm/chuyển gói đang bảo lưu: chuỗi xếp hàng phía sau
    dời ngược lại, không để hở quãng trống không có gói nào chạy.

    Gói bị bảo lưu dời đi bao nhiêu (queue_shift_days) thì dời ngược
    bấy nhiêu, kể cả khi gói giữa chuỗi đã bị hủy/chuyển nhượng —
    gói phía sau vẫn về đúng ngày gốc. Gói mua lúc đang bảo lưu (chưa
    bị dời lần nào) nối tiếp chuỗi thì dời ngược theo gói trước nó.
    Gói tương lai ở xa có quãng trống chủ ý thì giữ nguyên."""
    if old_end >= date.max:
        return
    expected_start = old_end + timedelta(days=1)
    rows = sorted(
        (item for item in _subscription_rows(conn, {member_id})
         if item["id"] != exclude_id
         and item["status"] in {"active", "cancelled", "changed"}
         and (_safe_parse_date(item.get("start_date")) or date.min)
         >= expected_start
         and _safe_parse_date(item.get("end_date")) is not None),
        key=lambda item: (
            _safe_parse_date(item["start_date"]),
            0 if item["status"] == "active" else 1,
            item["id"]))
    prev_end = old_end
    prev_back = remaining
    chain = True
    for row in rows:
        start = parse_date(row["start_date"])
        end = parse_date(row["end_date"])
        contiguous = (
            prev_end < date.max
            and start == prev_end + timedelta(days=1))
        if row["status"] != "active":
            # Gói giữa chuỗi đã hủy/đổi vẫn giữ vị trí trong chuỗi để
            # gói phía sau mua lúc bảo lưu còn nhận ra là nối tiếp.
            if chain and contiguous:
                prev_end = end
            continue
        shifted = _safe_queue_shift(row["queue_shift_days"])
        if shifted > 0:
            back = min(remaining, shifted)
            chain = True
        elif chain and contiguous:
            back = prev_back
        else:
            back = 0
            chain = False
        if back:
            conn.execute(
                "UPDATE subscriptions SET start_date = ?, end_date = ?,"
                " queue_shift_days = ?,"
                " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (
                    (start - timedelta(days=back)).isoformat(),
                    (end - timedelta(days=back)).isoformat(),
                    max(shifted - back, 0),
                    row["id"],
                ),
            )
            # Hạn thu đã dời theo lúc bảo lưu thì dời ngược cùng số ngày
            # (giữ khoảng ân hạn sau ngày bắt đầu); hóa đơn quá hạn từ
            # trước (due trước ngày bắt đầu cũ) giữ nguyên.
            _shift_invoice_due(conn, row["id"], -back, start)
        prev_end = end
        prev_back = back if chain else 0


def _current_freeze_window(
        subscription: dict,
        conn: sqlite3.Connection | None = None) -> tuple[date, date] | None:
    """Cửa sổ bảo lưu thật sự phủ hôm nay, gồm cả cửa sổ chỉ còn nằm
    trong lịch sử subscription_freezes (cột trên gói bị mất/ghi đè):
    trạng thái/check-in đã xét lịch sử nên mở/bảo lưu tiếp/hủy/chuyển
    cũng phải xét cùng một nguồn, không thì bảo lưu cộng hạn hai lần
    hoặc không mở được. Ngày rác/tương lai chưa bắt đầu không tính."""
    candidates: list[tuple[date, date]] = []
    frozen_until = _safe_parse_date(subscription.get("frozen_until"))
    if frozen_until is not None and frozen_until >= today():
        frozen_from_raw = subscription.get("frozen_from")
        frozen_from = (
            _safe_parse_date(frozen_from_raw) if frozen_from_raw else today())
        if frozen_from is not None and frozen_from <= today():
            candidates.append((frozen_from, frozen_until))
    if conn is not None and _safe_id_or_none(subscription.get("id")):
        candidates.extend(
            window for window in _subscription_freeze_windows(
                conn, subscription)
            if window[0] <= today() <= window[1])
    if not candidates:
        return None
    return max(candidates, key=lambda window: window[1])


def _current_freeze_until(
        subscription: dict,
        conn: sqlite3.Connection | None = None) -> date | None:
    window = _current_freeze_window(subscription, conn)
    return window[1] if window else None


def _fill_current_freeze(
        conn: sqlite3.Connection, subscription: dict) -> dict:
    """Hiện cửa sổ bảo lưu hiện tại từ lịch sử lên bản ghi trả API:
    giao diện chỉ đọc frozen_from/frozen_until trên gói."""
    window = _current_freeze_window(subscription, conn)
    if window is not None:
        subscription["frozen_from"] = window[0].isoformat()
        subscription["frozen_until"] = window[1].isoformat()
    return subscription


def _record_freeze_window(
    conn: sqlite3.Connection, subscription_id: int, member_id: int,
    frozen_from: str, frozen_until: str,
) -> None:
    """Ghi một cửa sổ bảo lưu vào lịch sử (không trùng cửa sổ đã có).

    subscriptions chỉ giữ cửa sổ mới nhất: bảo lưu lần hai ghi đè lần
    một làm streak/at-risk mất ngày nghỉ có phép cũ."""
    start = _safe_parse_date(frozen_from)
    end = _safe_parse_date(frozen_until)
    if start is None or end is None or end < start:
        return
    frozen_from, frozen_until = start.isoformat(), end.isoformat()
    if (start, end) in _freeze_windows_by_subscription(conn).get(
            subscription_id, []):
        return
    conn.execute(
        "INSERT INTO subscription_freezes"
        "(subscription_id, member_id, frozen_from, frozen_until)"
        " VALUES (?, ?, ?, ?)",
        (subscription_id, member_id, frozen_from, frozen_until),
    )


def _close_freeze_window(conn: sqlite3.Connection, subscription_id: int, new_until: str) -> None:
    """Mở bảo lưu sớm/hủy gói đang bảo lưu: cửa sổ đang chạy trong lịch
    sử cũng kết thúc hôm qua như cột frozen_until trên subscriptions."""
    candidates = []
    for row in conn.execute("SELECT * FROM subscription_freezes").fetchall():
        if _safe_id_or_none(row["subscription_id"]) != subscription_id:
            continue
        start = _safe_parse_date(row["frozen_from"])
        end = _safe_parse_date(row["frozen_until"])
        if start is not None and end is not None and start <= today() <= end:
            candidates.append((start, _safe_id_or_none(row["id"]) or 0))
    if candidates:
        conn.execute(
            "UPDATE subscription_freezes SET frozen_until = ? WHERE id = ?",
            (new_until, max(candidates)[1]),
        )

def _freeze_windows(conn: sqlite3.Connection, member_ids: list[int]) -> dict[int, list[tuple[date, date]]]:
    """Mọi cửa sổ bảo lưu của các hội viên: lịch sử + cột cũ trên gói
    (dữ liệu trước vòng 34 chưa kịp backfill), đã khử trùng."""
    if not member_ids:
        return {}
    wanted = set(member_ids)
    windows: dict[int, set[tuple[date, date]]] = {}
    for row in conn.execute(
            "SELECT member_id, frozen_from, frozen_until"
            " FROM subscription_freezes").fetchall():
        member_id = _safe_id_or_none(row["member_id"]) or 0
        start = _safe_parse_date(row["frozen_from"])
        end = _safe_parse_date(row["frozen_until"])
        if member_id in wanted and start and end and end >= start:
            windows.setdefault(member_id, set()).add((start, end))
    for item in _subscription_rows(conn, wanted):
        start = _safe_parse_date(item.get("frozen_from"))
        end = _safe_parse_date(item.get("frozen_until"))
        if start and end and end >= start:
            windows.setdefault(item["member_id"], set()).add((start, end))
    return {member_id: sorted(items) for member_id, items in windows.items()}

def _reason_text(payload: dict) -> str:
    reason = _text_value(payload.get("reason", ""), "Lý do")
    if len(reason) > 1000:
        raise GymError("Lý do không hợp lệ")
    _validate_money_text(reason, "Lý do")
    return reason


@_serialized
def freeze_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    reason = _reason_text(payload)
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] != "active":
        raise GymError("Chỉ bảo lưu được gói đang hoạt động")
    if parse_date(subscription["start_date"]) > today():
        raise GymError("Gói chưa bắt đầu, chưa cần bảo lưu")
    if parse_date(subscription["end_date"]) < today():
        raise GymError("Gói đã hết hạn, không bảo lưu được")
    _sessions_total, _sessions_used = _safe_sessions(subscription)
    if _sessions_total is not None and _sessions_used >= _sessions_total:
        # Hết buổi thì bảo lưu chỉ kéo dài hạn vô ích (buổi không hồi
        # lại) và đẩy gia hạn xếp hàng ra xa thêm đúng số ngày bảo lưu.
        raise GymError("Gói đã hết buổi tập, không bảo lưu được")
    if _current_freeze_until(subscription, conn) is not None:
        raise GymError("Gói đang trong thời gian bảo lưu")
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    if _due_open_checkins(conn, int(subscription["member_id"])):
        raise GymError("Hội viên đang trong phòng tập, check-out trước khi bảo lưu")
    days = _parse_int(payload.get("days", 0) or 0, "Số ngày bảo lưu không hợp lệ")
    if days <= 0:
        raise GymError("Số ngày bảo lưu phải lớn hơn 0")
    try:
        frozen_until = today() + timedelta(days=days - 1)
        new_end = parse_date(subscription["end_date"]) + timedelta(days=days)
    except OverflowError as exc:
        raise GymError("Số ngày bảo lưu không hợp lệ") from exc
    # Cửa sổ cũ (dữ liệu trước vòng 34 chỉ nằm trên subscriptions) phải
    # vào lịch sử trước khi bị ghi đè bởi cửa sổ mới.
    if subscription.get("frozen_from") and subscription.get("frozen_until"):
        _record_freeze_window(
            conn, subscription_id, int(subscription["member_id"]),
            subscription["frozen_from"], subscription["frozen_until"],
        )
    conn.execute(
        "UPDATE subscriptions SET member_id = ?, plan_id = ?, status = 'active',"
        " start_date = ?, frozen_from = ?, frozen_until = ?, end_date = ?,"
        " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (subscription["member_id"], subscription["plan_id"],
         subscription["start_date"], today().isoformat(),
         frozen_until.isoformat(), new_end.isoformat(), subscription_id),
    )
    _record_freeze_window(
        conn, subscription_id, int(subscription["member_id"]),
        today().isoformat(), frozen_until.isoformat(),
    )
    _shift_overlapping_queued(conn, int(subscription["member_id"]), subscription_id, new_end)
    audit(conn, user_id, "freeze_subscription", f"Gói #{subscription_id} bảo lưu {days} ngày: {reason}")
    result = get_subscription(conn, subscription_id)
    conn.commit()
    return result


@_serialized
def resume_subscription(conn: sqlite3.Connection, subscription_id: int, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] != "active":
        raise GymError("Gói đã hủy/đổi, không mở bảo lưu được")
    if parse_date(subscription["start_date"]) > today():
        raise GymError("Gói chưa bắt đầu, chưa cần mở bảo lưu")
    frozen_until = _current_freeze_until(subscription, conn)
    if frozen_until is None:
        raise GymError("Gói không đang bảo lưu")
    remaining = (frozen_until - today()).days + 1
    old_end = parse_date(subscription["end_date"])
    # Cửa sổ đời cũ vượt cả ngày hết hạn: trừ đủ phần còn lại tạo
    # khoảng ngày ngược (hết hạn trước ngày bắt đầu). Kẹp để mở bảo
    # lưu hôm nay thì gói còn ít nhất hôm nay.
    remaining = min(remaining, max((old_end - today()).days, 0))
    new_end = old_end - timedelta(days=remaining)
    _shift_contiguous_queued_back(
        conn, int(subscription["member_id"]), subscription_id, old_end, remaining
    )
    # Giữ lại cửa sổ đã bảo lưu (frozen_from..hôm qua) thay vì xóa trắng:
    # ngày bảo lưu là nghỉ có phép, streak Ngày đi tập không đứt vì nó.
    conn.execute(
        "UPDATE subscriptions SET member_id = ?, plan_id = ?, status = 'active',"
        " start_date = ?, frozen_until = ?, end_date = ?,"
        " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (subscription["member_id"], subscription["plan_id"],
         subscription["start_date"],
         (today() - timedelta(days=1)).isoformat(), new_end.isoformat(),
         subscription_id),
    )
    _close_freeze_window(conn, subscription_id, (today() - timedelta(days=1)).isoformat())
    audit(conn, user_id, "resume_subscription", f"Gói #{subscription_id} mở bảo lưu sớm, trừ {remaining} ngày")
    result = get_subscription(conn, subscription_id)
    conn.commit()
    return result


@_serialized
def cancel_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    reason = _reason_text(payload)
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã kết thúc")
    # Lượt quên check-out hôm trước đóng cuối ngày hôm qua, không ghi giờ
    # ra là lúc hủy hôm nay; lượt đang trong phòng thật vẫn đóng ngay.
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    # Đóng mọi lượt mở thuộc gói (dữ liệu cũ có thể sót nhiều lượt):
    # chỉ đóng lượt mới nhất thì lượt còn lại giữ người trong phòng
    # và chặn check-in sau dù gói đã hủy.
    for open_row in sorted(
            _due_open_checkins(
                conn, int(subscription["member_id"]),
                int(subscription_id)),
            key=lambda item: _safe_id_or_none(item.get("id")) or 0):
        check_out(
            conn, int(_safe_id_or_none(open_row.get("id")) or 0),
            commit=False)
    invoices = _invoices_for_subscriptions(conn, [subscription_id])
    invoice = max(invoices, key=lambda item: item["id"], default=None)
    refund_amount = 0
    if invoice is not None and not _invoice_cancelled(invoice["status"]):
        # Hóa đơn hiện tại đã hủy là đã quyết toán: hủy gói không hoàn
        # tiền lần hai trên cùng hóa đơn.
        # Chuỗi đổi gói: gói hiện tại + các gói cũ status changed mà nó
        # thay thế. Credit gói cũ nằm trong discount_vnd hóa đơn mới nên
        # hủy gói mới mà chỉ hoàn tiền đã trả trên hóa đơn mới là mất
        # phần credit đã trả ở hóa đơn cũ; ngược lại hoàn cả credit khi
        # hóa đơn cũ chưa trả là chi tiền mặt chưa từng thu.
        chain_ids = _changed_chain_ids(conn, subscription)
        chain_invoices = _invoices_for_subscriptions(conn, chain_ids)
        # Hóa đơn gói hiện tại trước, rồi gói cũ gần nhất ngược về đầu chuỗi.
        chain_invoices.sort(
            key=lambda item: (chain_ids.index(item["subscription_id"]), -item["id"])
        )
        gross_value = max(
            _legacy_stored_int(invoice.get("total_vnd"))
            - _legacy_stored_int(invoice.get("discount_vnd"))
            + _legacy_stored_int(invoice.get("credit_vnd")),
            0,
        )
        used_value = subscription_used_value(conn, subscription)
        unused_value = max(gross_value - used_value, 0)
        # Phần chưa dùng trước hết trừ công nợ còn lại của cả chuỗi
        # (hóa đơn mới + hóa đơn gói cũ chưa trả), phần thừa mới hoàn
        # tiền mặt: tổng giữ lại đúng giá trị đã dùng của chuỗi.
        debts = {int(item["id"]): invoice_debt(item) for item in chain_invoices}
        debt_wipe_total = min(unused_value, sum(debts.values()))
        refund_amount = unused_value - debt_wipe_total
        wipe_left = debt_wipe_total
        refund_left = refund_amount
        for item in chain_invoices:
            item_id = int(item["id"])
            wipe = min(wipe_left, debts[item_id])
            wipe_left -= wipe
            # Hóa đơn cũ trong chuỗi đã hủy không nhận phân bổ hoàn tiền
            # nữa: phần paid_vnd còn lại là tiền giữ lại đã quyết toán.
            refund_part = 0 if _invoice_cancelled(item.get("status")) else min(refund_left, _legacy_stored_int(item.get("paid_vnd")))
            refund_left -= refund_part
            new_paid = _legacy_stored_int(item.get("paid_vnd")) - refund_part
            new_discount = _legacy_stored_int(item.get("discount_vnd"))
            new_cancel_wipe = _legacy_stored_int(item.get("cancel_wipe_vnd"))
            note = item.get("note") or ""
            if refund_part > 0 or (wipe > 0 and wipe >= debts[item_id]):
                status = "cancelled"
            # Hóa đơn chuỗi đã trả đủ (nợ 0, không wipe/hoàn ở lượt hủy
            # này) giữ trạng thái paid: đánh dấu cancelled oan thì lượt
            # hủy gói đã đổi sau đó không phân bổ hoàn credit vào được.
            elif wipe > 0:
                # Trừ một phần công nợ: tăng giảm giá để công nợ còn
                # lại đúng phần đã dùng chưa trả, ghi chú rõ lý do. Hủy
                # thẳng hóa đơn ở đây là tha luôn phần đã dùng chưa trả
                # (gói thường chưa trả đồng nào hủy xong nợ về 0), trái
                # nguyên tắc chuỗi đổi gói vòng 53.
                new_discount += wipe
                # Tách phần giảm nợ khỏi giảm giá khuyến mại/credit để
                # biên nhận không báo phần này là giảm giá.
                new_cancel_wipe += wipe
                net = _legacy_stored_int(item.get("total_vnd")) - new_discount
                status = (
                    "paid" if new_paid >= net
                    else "partial" if new_paid > 0
                    else "unpaid"
                )
                wipe_note = f"Hủy gói: giảm công nợ {wipe:,}đ".replace(",", ".")
                note = f"{note}; {wipe_note}" if note else wipe_note
            else:
                status = item["status"]
            conn.execute(
                "UPDATE invoices SET paid_vnd = ?, discount_vnd = ?,"
                " cancel_wipe_vnd = ?, status = ?, note = ? WHERE id = ?",
                (new_paid, new_discount, new_cancel_wipe, status, note, item_id),
            )
            if refund_part > 0:
                conn.execute(
                    "INSERT INTO refunds(invoice_id, member_id, amount_vnd, reason, created_by) VALUES (?, ?, ?, ?, ?)",
                    (item_id, subscription["member_id"], refund_part, reason, user_id),
                )
        # Hoàn tiền không bao giờ vượt tổng tiền mặt đã trả của chuỗi
        # (phần chưa dùng trừ hết công nợ trước), nên refund_left về 0;
        # dữ liệu cũ lệch thì chỉ ghi hoàn phần phân bổ được.
        refund_amount -= refund_left
    # Giữ lại cửa sổ đã bảo lưu nếu gói đang bảo lưu (frozen_until về hôm
    # qua thay vì xóa trắng) để streak Ngày đi tập không đứt oan.
    frozen_until = subscription.get("frozen_until")
    current_frozen_until = _current_freeze_until(subscription, conn)
    currently_frozen = current_frozen_until is not None
    if currently_frozen:
        # Hủy gói đang bảo lưu như mở bảo lưu/chuyển nhượng: chuỗi xếp
        # hàng đã bị bảo lưu dời ra sau phải về vị trí gốc, không giữ
        # độ trễ bảo lưu vĩnh viễn sau khi gói hiện tại đã hủy.
        _shift_contiguous_queued_back(
            conn, int(subscription["member_id"]), int(subscription_id),
            parse_date(subscription["end_date"]),
            (current_frozen_until - today()).days + 1,
        )
    new_frozen_until = (
        (today() - timedelta(days=1)).isoformat()
        if currently_frozen
        else frozen_until
    )
    conn.execute(
        "UPDATE subscriptions SET status = 'cancelled', frozen_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (new_frozen_until, subscription_id),
    )
    if currently_frozen:
        _close_freeze_window(conn, subscription_id, new_frozen_until)
    audit(conn, user_id, "cancel_subscription", f"Gói #{subscription_id} hủy, hoàn {refund_amount}đ: {reason}")
    result = get_subscription(conn, subscription_id)
    conn.commit()
    result["refund_vnd"] = refund_amount
    return result


@_serialized
def transfer_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] != "active":
        raise GymError("Chỉ chuyển nhượng được gói đang hoạt động")
    if parse_date(subscription["end_date"]) < today():
        raise GymError("Gói đã hết hạn, không chuyển nhượng được")
    _sessions_total, _sessions_used = _safe_sessions(subscription)
    if _sessions_total is not None and _sessions_used >= _sessions_total:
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
    if _due_open_checkins(
            conn, int(subscription["member_id"]), int(subscription_id)):
        raise GymError("Hội viên cũ đang trong phòng tập, check-out trước khi chuyển nhượng")
    # Gói xếp hàng bị bảo lưu của người bán dời ngày: người mua không gánh
    # độ trễ đó, gói quay về ngày bắt đầu gốc khi chuyển nhượng.
    queue_shift = _safe_queue_shift(subscription.get("queue_shift_days"))
    effective_start = parse_date(subscription["start_date"])
    effective_end = parse_date(subscription["end_date"])
    if queue_shift > 0 and effective_start > today():
        restored_start = effective_start - timedelta(days=queue_shift)
        restored_end = effective_end - timedelta(days=queue_shift)
        if restored_start < today():
            # Bảo lưu dài đã trôi qua phần lớn: ngày gốc của gói xếp
            # hàng nằm trong quá khứ, khôi phục nguyên văn là người
            # mua nhận gói đã hết hạn/mất ngày chưa từng tập. Giữ
            # nguyên thời lượng, bắt đầu từ hôm nay.
            delay = (today() - restored_start).days
            restored_start += timedelta(days=delay)
            restored_end += timedelta(days=delay)
        # Hạn thu chỉ dời ngược đúng phần ngày bắt đầu thật sự kéo về.
        queue_shift = (effective_start - restored_start).days
        effective_start, effective_end = restored_start, restored_end
    else:
        queue_shift = 0
    # Chặn theo chồng chéo ngày thật: gói xếp hàng tương lai không chồng
    # gói hiện tại của người nhận thì chuyển được; ngược lại gói hiện tại
    # chồng gói xếp hàng của người nhận thì không (2 gói cùng chạy).
    overlap = any(
        item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.max)
        <= effective_end
        and (_safe_parse_date(item.get("end_date")) or date.min)
        >= effective_start
        for item in _subscription_rows(conn, {target_id}))
    if overlap:
        raise GymError("Hội viên nhận đang có gói chồng thời gian với gói chuyển nhượng")
    # Lịch PT giờ/status/mã biến thể so chuỗi SQL nguyên văn không
    # thấy là sắp tới như xóa hội viên vòng 125: xét giá trị thật.
    now_text = _local_now_text()

    def _future_schedule(value: object) -> bool:
        try:
            text = _schedule_text(value, "Thời gian lịch")
        except GymError:
            day = _safe_parse_date(value)
            text = day.isoformat() + " 00:00:00" if day else ""
        return bool(text) and text >= now_text

    future_pt = any(
        _safe_id_or_none(row["member_id"])
        == int(subscription["member_id"])
        and _variant_key(row["status"]) == "scheduled"
        and _future_schedule(row["scheduled_at"])
        for row in conn.execute("SELECT * FROM pt_sessions").fetchall())
    if future_pt:
        raise GymError("Hội viên cũ còn lịch PT sắp tới, hủy lịch PT trước khi chuyển nhượng")
    # Chuyển gói đang bảo lưu: chuỗi xếp hàng của người bán đã bị bảo lưu
    # dời ra sau; gói hiện tại không còn của người bán nữa nên chuỗi quay
    # về vị trí gốc ngay, không chờ người mua mở bảo lưu.
    frozen_until = _current_freeze_until(subscription, conn)
    if frozen_until is not None:
        remaining = (frozen_until - today()).days + 1
        _shift_contiguous_queued_back(
            conn,
            int(subscription["member_id"]),
            int(subscription["id"]),
            parse_date(subscription["end_date"]),
            remaining,
        )
    # Cửa sổ bảo lưu chia theo ngày chuyển nhượng: phần đã qua là nghỉ có
    # phép của người bán, phần từ hôm nay là của người mua. Trước đây lịch
    # sử vẫn thuộc người bán còn cột trên gói thuộc người mua nên cả hai
    # cùng được trừ ngày vắng cho cùng một quãng (streak/at-risk lệch).
    seller_id = int(subscription["member_id"])
    column_from = subscription.get("frozen_from")
    column_until = subscription.get("frozen_until")
    if column_from and column_until:
        _record_freeze_window(
            conn, subscription_id, seller_id, column_from, column_until)
    new_frozen_from = column_from
    new_frozen_until = column_until
    freeze_rows = sorted(
        (dict(row) for row in conn.execute(
            "SELECT * FROM subscription_freezes").fetchall()
         if _safe_id_or_none(row["subscription_id"]) == subscription_id),
        key=lambda row: (
            _safe_parse_date(row.get("frozen_from")) or date.max,
            _safe_id_or_none(row.get("id")) or 0))
    for row in freeze_rows:
        window_from = _safe_parse_date(row.get("frozen_from"))
        window_until = _safe_parse_date(row.get("frozen_until"))
        if window_from is None or window_until is None:
            continue
        row = {**row, "id": _safe_id_or_none(row.get("id")) or 0}
        if window_until < today():
            continue
        if window_from > today():
            conn.execute(
                "UPDATE subscription_freezes SET member_id = ? WHERE id = ?",
                (target_id, row["id"]),
            )
        elif window_from < today():
            conn.execute(
                "UPDATE subscription_freezes SET frozen_until = ? WHERE id = ?",
                ((today() - timedelta(days=1)).isoformat(), row["id"]),
            )
            _record_freeze_window(
                conn, subscription_id, target_id,
                today().isoformat(), window_until.isoformat())
        else:
            conn.execute(
                "UPDATE subscription_freezes SET member_id = ? WHERE id = ?",
                (target_id, row["id"]),
            )
    if column_until:
        parsed_until = _safe_parse_date(column_until)
        if parsed_until is None:
            new_frozen_from = None
            new_frozen_until = None
        elif parsed_until < today():
            # Cột cửa sổ đã qua đã nằm trong lịch sử của người bán; giữ
            # trên gói thì _freeze_windows gán luôn cho người mua.
            new_frozen_from = None
            new_frozen_until = None
        elif parsed_until is not None:
            try:
                parsed_from = parse_date(column_from) if column_from else today()
            except GymError:
                parsed_from = today()
            new_frozen_from = max(parsed_from, today()).isoformat()
            new_frozen_until = parsed_until.isoformat()
    conn.execute(
        "UPDATE subscriptions SET member_id = ?, status = 'active',"
        " start_date = ?, end_date = ?, frozen_from = ?, frozen_until = ?,"
        " queue_shift_days = 0, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (
            target_id,
            effective_start.isoformat(),
            effective_end.isoformat(),
            new_frozen_from,
            new_frozen_until,
            subscription_id,
        ),
    )
    if queue_shift:
        _shift_invoice_due(
            conn, subscription_id, -queue_shift,
            parse_date(subscription["start_date"]))
    # Hóa đơn chuỗi đổi gói đi theo gói: credit gói cũ nằm trong hóa đơn
    # gói mới nên hóa đơn gói cũ (status changed) là một phần nghĩa vụ
    # của gói chuyển nhượng. Để lại ở người bán thì người mua hủy gói
    # sẽ giảm nợ/hoàn tiền chạm hóa đơn người bán, còn người bán vẫn
    # mang nợ của gói không còn là của mình.
    chain_ids = _changed_chain_ids(conn, subscription)
    for invoice in _invoices_for_subscriptions(conn, chain_ids):
        conn.execute(
            "UPDATE invoices SET member_id = ? WHERE id = ?",
            (target_id, invoice["id"]),
        )
    audit(conn, user_id, "transfer_subscription", f"Gói #{subscription_id} chuyển từ hội viên {subscription['member_id']} sang {target_id}")
    result = get_subscription(conn, subscription_id)
    conn.commit()
    return result


@_serialized
def create_expense(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    category = _text_value(payload.get("category", ""), "Danh mục chi phí")
    note = _text_value(payload.get("note", ""), "Ghi chú")
    # Danh mục gộp khoảng trắng + chuẩn hóa tương thích như tên sản
    # phẩm: "Điện   nước"/toàn giác và "Điện nước" là một khoản chi,
    # để nguyên thì bảng chi phí hiện hai dòng trông giống hệt nhau.
    # Kiểm tra ký tự điều khiển TRƯỚC khi gộp khoảng trắng, không thì
    # xuống dòng bị gộp thành khoảng trắng và lọt qua kiểm tra.
    _validate_money_text(category, "Danh mục chi phí")
    category = " ".join(unicodedata.normalize("NFKC", category).split())
    _validate_visible_label(category, "Danh mục chi phí")
    # Đo độ dài SAU chuẩn hóa/gộp khoảng trắng: ligature "ﬁ" nở
    # thành "fi" qua trần vẫn lọt nếu đo gốc, còn khoảng trắng thừa
    # gộp lại ngắn bị báo quá dài oan (vòng 129).
    if len(category) > 100:
        raise GymError("Danh mục chi phí quá dài (tối đa 100 ký tự)")
    if category and not any(ch.isalnum() for ch in category):
        raise GymError("Danh mục chi phí không hợp lệ")
    _validate_money_text(note, "Ghi chú", allow_newline=True)
    if len(unicodedata.normalize("NFKC", note)) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")
    if any(ch in _INVISIBLE_SCAN_CHARS for ch in note):
        raise GymError("Ghi chú không hợp lệ")
    amount = _parse_int(payload.get("amount_vnd", 0), "Số tiền chi phí không hợp lệ")
    if not category:
        raise GymError("Chi phí cần danh mục")
    if amount <= 0:
        raise GymError("Số tiền chi phí phải lớn hơn 0")
    if amount > 10**12:
        raise GymError("Số tiền chi phí quá lớn")
    spent_on_date = parse_date(payload.get("spent_on"))
    if spent_on_date < date(2000, 1, 1):
        # Gõ nhầm năm (0206 thay 2026) cũng biến mất khỏi báo cáo kỳ hiện
        # tại như ngày tương lai; chi phí thật của phòng không cũ vậy.
        raise GymError("Ngày chi không hợp lệ")
    if spent_on_date > today():
        # Gõ nhầm năm (2027 thay 2026) thì chi phí biến mất khỏi báo cáo kỳ
        # hiện tại, lợi nhuận hiện thừa mà không ai biết. Chi phí đã chi
        # thật không nằm ở tương lai.
        raise GymError("Ngày chi không được ở tương lai")
    spent_on = spent_on_date.isoformat()
    cur = conn.execute(
        "INSERT INTO expenses(spent_on, category, amount_vnd, note) VALUES (?, ?, ?, ?)",
        (spent_on, category, amount, note),
    )
    audit(conn, user_id, "create_expense", f"{category}: {amount}đ")
    result = _normalize_expense_data(dict(conn.execute(
        "SELECT * FROM expenses WHERE id = ?",
        (int(cur.lastrowid),)).fetchone()))
    conn.commit()
    return result


def list_expenses(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> list[dict]:
    # Lọc một phía cũng phải có tác dụng: trước đây thiếu một đầu là trả
    # toàn bộ chi phí, bảng chi phí trong báo cáo hiện cả kỳ khác.
    start = parse_date(date_from) if date_from else None
    end = parse_date(date_to) if date_to else None
    if start and end and end < start:
        # Kỳ ngược im lặng trả rỗng như không có chi phí, trong khi báo
        # cáo cùng kỳ đó báo lỗi rõ.
        raise GymError("Ngày kết thúc phải sau ngày bắt đầu")
    # Ngày/số tiền biến thể chèn lúc app đang chạy (dd-mm-yyyy, toàn
    # giác, BLOB, nhóm nghìn) bị lọc SQL nguyên văn loại khỏi kỳ:
    # chuẩn hóa trong Python rồi mới lọc/sắp xếp. Ngày hỏng thật
    # (2026-02-30) chỉ hiện ở danh sách không lọc để xóa dữ liệu hỏng.
    data = [
        _normalize_expense_data(item)
        for item in rows_to_dicts(
            conn.execute("SELECT * FROM expenses").fetchall())
    ]
    if start or end:
        kept = []
        for item in data:
            spent = _safe_parse_date(item.get("spent_on"))
            if spent is None:
                continue
            if start and spent < start:
                continue
            if end and spent > end:
                continue
            kept.append(item)
        data = kept
    data.sort(
        key=lambda item: (
            _safe_parse_date(item.get("spent_on")) or date.min,
            item["id"]),
        reverse=True)
    return data


@_serialized
def delete_expense(conn: sqlite3.Connection, expense_id: int, user_id: int | None = None) -> dict:
    expense_id = _parse_int(expense_id, "Không tìm thấy chi phí")
    row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy chi phí")
    expense = _normalize_expense_data(dict(row))
    conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    # Nhật ký giữ snapshot: chỉ ghi mã thì xóa xong không biết khoản nào,
    # bao nhiêu tiền đã biến khỏi lợi nhuận. Snapshot phải là giá trị
    # thật đã chuẩn hóa, không phải 0đ/ngày nguyên văn biến thể.
    audit(
        conn, user_id, "delete_expense",
        f"Chi phí #{expense_id} {expense['category']}: "
        f"{expense['amount_vnd']:,}đ ngày {expense['spent_on']}".replace(",", "."),
    )
    conn.commit()
    return {"ok": True}


@_read_snapshot
def report_summary(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> dict:
    start = parse_date(date_from) if date_from else today().replace(day=1)
    end = parse_date(date_to) if date_to else today()
    if end < start:
        raise GymError("Ngày kết thúc báo cáo phải sau ngày bắt đầu")
    cutoff = _future_checkin_cutoff_utc()
    cutoff_moment = _stored_moment(cutoff)
    # Tiền/hóa đơn/gói/hội viên/lượt vào biến thể chèn lúc app đang
    # chạy xét theo giá trị thật trong Python: SUM/date()/JOIN SQL
    # nguyên văn làm doanh thu về 0, theo gói/phương thức mất dòng,
    # giờ cao điểm/hội viên mới/at-risk mất người thật (vòng 120).
    payment_events = [
        event for event in _money_events(conn, "payments", "paid_at")
        if _event_in_period(event, start, end, cutoff_moment)]
    refund_events = [
        event for event in _money_events(conn, "refunds", "created_at")
        if _event_in_period(event, start, end, cutoff_moment)]
    revenue = sum(event["amount_vnd"] for event in payment_events)
    refunds = sum(event["amount_vnd"] for event in refund_events)
    expense_rows = [
        item for item in list_expenses(
            conn, start.isoformat(), end.isoformat())
        if str(item.get("spent_on") or "") <= today().isoformat()
    ]
    expenses = sum(item["amount_vnd"] for item in expense_rows)
    subscriptions = _subscription_candidates(conn)
    subscriptions_by_id = {item["id"]: item for item in subscriptions}
    # Tên gói thô: snapshot + tên gói đều vô hình thì "Không rõ gói",
    # không tự sinh "{tháng} tháng" như danh sách gói (vòng 90).
    plan_names = {
        _safe_id_or_none(row["id"]): _clean_visible_text(row["name"])
        for row in conn.execute("SELECT id, name FROM plans").fetchall()
        if _safe_id_or_none(row["id"])}
    pay_by_invoice: dict[int, int] = {}
    for event in payment_events:
        if event["invoice_id"]:
            pay_by_invoice[event["invoice_id"]] = (
                pay_by_invoice.get(event["invoice_id"], 0)
                + event["amount_vnd"])
    refund_by_invoice: dict[int, int] = {}
    for event in refund_events:
        if event["invoice_id"]:
            refund_by_invoice[event["invoice_id"]] = (
                refund_by_invoice.get(event["invoice_id"], 0)
                + event["amount_vnd"])
    # Doanh thu theo gói = tiền đã thu thật trong kỳ TRỪ hoàn tiền
    # trong kỳ; gói có hóa đơn phát hành trong kỳ nhưng chưa trả vẫn
    # hiện doanh thu 0; hóa đơn đã hủy vẫn tính phần tiền giữ lại.
    by_plan_map: dict[str, dict] = {}
    for row in conn.execute("SELECT * FROM invoices").fetchall():
        invoice = _normalize_invoice_data(dict(row))
        issued_moment = _stored_moment_or_date(invoice.get("issued_at"))
        issued_in_period = (
            issued_moment is not None
            and start <= issued_moment.astimezone().date() <= end
            and (cutoff_moment is None or issued_moment <= cutoff_moment))
        if not issued_in_period \
                and invoice["id"] not in pay_by_invoice \
                and invoice["id"] not in refund_by_invoice:
            continue
        subscription = subscriptions_by_id.get(
            invoice.get("subscription_id") or 0) or {}
        plan_name = (
            _clean_visible_text(subscription.get("plan_name_snapshot"))
            or plan_names.get(subscription.get("plan_id") or 0)
            or "Không rõ gói")
        bucket = by_plan_map.setdefault(plan_name, {
            "plan_name": plan_name, "invoices": 0, "revenue_vnd": 0})
        bucket["invoices"] += 1
        bucket["revenue_vnd"] += (
            pay_by_invoice.get(invoice["id"], 0)
            - refund_by_invoice.get(invoice["id"], 0))
    by_plan_rows = sorted(
        by_plan_map.values(),
        key=lambda row: (-row["revenue_vnd"], row["plan_name"]))
    by_method_map: dict[str, dict] = {}
    for event in payment_events:
        method = _canonical_method(event.get("method"))
        method = _clean_visible_text(method) or "Không rõ"
        bucket = by_method_map.setdefault(
            method, {"method": method, "total_count": 0, "total_vnd": 0})
        bucket["total_count"] += 1
        bucket["total_vnd"] += event["amount_vnd"]
    by_method = sorted(by_method_map.values(), key=lambda r: r["method"])
    members_by_id: dict[int, dict] = {}
    new_members = 0
    for row in conn.execute("SELECT * FROM members").fetchall():
        item = dict(row)
        member_id = _safe_id_or_none(item.get("id"))
        if not member_id:
            continue
        item["id"] = member_id
        members_by_id[member_id] = item
        created_moment = _stored_moment_or_date(item.get("created_at"))
        if not _soft_deleted(item.get("deleted_at")) \
                and created_moment is not None \
                and start <= created_moment.astimezone().date() <= end \
                and (cutoff_moment is None
                     or created_moment <= cutoff_moment):
            new_members += 1
    peak_map: dict[int, int] = {}
    checkin_total = 0
    inside_now = 0
    last_checkin_by_member: dict[int, datetime] = {}
    for row in conn.execute("SELECT * FROM checkins").fetchall():
        item = dict(row)
        if _variant_key(item.get("result")) != "accepted":
            continue
        moment = _stored_moment_or_date(item.get("checkin_at"))
        if moment is None or (
                cutoff_moment is not None and moment > cutoff_moment):
            continue
        member_id = _safe_id_or_none(item.get("member_id"))
        if member_id:
            previous = last_checkin_by_member.get(member_id)
            if previous is None or moment > previous:
                last_checkin_by_member[member_id] = moment
            member = members_by_id.get(member_id)
            if member is not None \
                    and not _soft_deleted(member.get("deleted_at")) \
                    and _is_open_checkout(item.get("checkout_at")):
                inside_now += 1
        local_moment = moment.astimezone()
        if start <= local_moment.date() <= end:
            checkin_total += 1
            peak_map[local_moment.hour] = (
                peak_map.get(local_moment.hour, 0) + 1)
    peak_hours = [{"hour": hour, "total": peak_map[hour]}
                  for hour in sorted(peak_map)]
    # At-risk: chỉ người hôm nay thật sự tập được (gói đang chạy,
    # còn buổi, không bảo lưu) mà vắng 14+ ngày sau khi trừ bảo lưu.
    freeze_history = [
        dict(row) for row in conn.execute(
            "SELECT subscription_id, member_id, frozen_from, frozen_until"
            " FROM subscription_freezes").fetchall()]
    windows_by_subscription: dict[int, list[tuple[date, date]]] = {}
    windows_by_member: dict[int, set[tuple[date, date]]] = {}
    for row in freeze_history:
        frozen_from = _safe_parse_date(row.get("frozen_from"))
        frozen_until = _safe_parse_date(row.get("frozen_until"))
        if frozen_from is None or frozen_until is None \
                or frozen_until < frozen_from:
            continue
        subscription_id = _safe_id_or_none(row.get("subscription_id"))
        if subscription_id:
            windows_by_subscription.setdefault(
                subscription_id, []).append((frozen_from, frozen_until))
        member_id = _safe_id_or_none(row.get("member_id"))
        if member_id:
            windows_by_member.setdefault(member_id, set()).add(
                (frozen_from, frozen_until))
    subscriptions_by_member: dict[int, list[dict]] = {}
    for item in subscriptions:
        subscriptions_by_member.setdefault(
            item["member_id"], []).append(item)
        frozen_from = _safe_parse_date(item.get("frozen_from"))
        frozen_until = _safe_parse_date(item.get("frozen_until"))
        if frozen_from is not None and frozen_until is not None \
                and frozen_until >= frozen_from:
            windows_by_member.setdefault(item["member_id"], set()).add(
                (frozen_from, frozen_until))
    at_risk_rows = []
    for member_id, member in members_by_id.items():
        if _soft_deleted(member.get("deleted_at")) \
                or _member_locked_value(member.get("is_locked", 0)):
            continue
        member_subscriptions = subscriptions_by_member.get(member_id, [])
        active_subscriptions = [
            item for item in member_subscriptions
            if item["status"] == "active"
            and _safe_parse_date(item.get("start_date")) is not None
            and _safe_parse_date(item.get("end_date")) is not None
            and _safe_parse_date(item["end_date"]) >= today()]
        if not active_subscriptions:
            continue
        covering = [
            item for item in active_subscriptions
            if _safe_parse_date(item["start_date"]) <= today()]
        usable = [
            item for item in covering
            if (item.get("sessions_total") is None
                or item.get("sessions_used", 0) < item["sessions_total"])
            and not _subscription_frozen_on(
                item, today(), windows_by_subscription)]
        if not usable:
            continue
        min_start = min(
            _safe_parse_date(item["start_date"])
            for item in active_subscriptions)
        if min_start > today() - timedelta(days=14):
            continue
        last_moment = last_checkin_by_member.get(member_id)
        if last_moment is not None \
                and last_moment.astimezone().date() \
                > today() - timedelta(days=14):
            continue
        absence_start = (
            last_moment.astimezone().date()
            if last_moment is not None else min_start)
        absent_days = (today() - absence_start).days
        overlaps = []
        for frozen_from, frozen_until in windows_by_member.get(
                member_id, set()):
            overlap_start = max(frozen_from, absence_start)
            overlap_end = min(frozen_until, today())
            if overlap_end >= overlap_start:
                overlaps.append((overlap_start, overlap_end))
        excused = 0
        merged_end = None
        for overlap_start, overlap_end in sorted(overlaps):
            if merged_end is None \
                    or overlap_start > merged_end + timedelta(days=1):
                excused += (overlap_end - overlap_start).days + 1
                merged_end = overlap_end
            elif overlap_end > merged_end:
                excused += (overlap_end - merged_end).days
                merged_end = overlap_end
        if absent_days - excused < 14:
            continue
        avatar = member.get("avatar_path")
        if isinstance(avatar, (bytes, bytearray)):
            avatar = bytes(avatar).decode("utf-8", errors="ignore")
        at_risk_rows.append({
            "id": member_id,
            "full_name": _visible_label_or(
                member.get("full_name"), "Hội viên không tên"),
            "code": _clean_visible_text(member.get("code")),
            "phone": _clean_visible_text(member.get("phone")),
            "avatar_path": avatar,
            "last_checkin": (
                last_moment.strftime("%Y-%m-%d %H:%M:%S")
                if last_moment is not None else None),
            "end_date": max(
                _safe_parse_date(item["end_date"])
                for item in covering).isoformat(),
            "_sort_moment": last_moment,
        })
    at_risk_rows.sort(key=lambda item: (
        item["_sort_moment"] is not None,
        item["_sort_moment"] or datetime.min.replace(
            tzinfo=timezone.utc),
        item["id"]))
    for item in at_risk_rows:
        item.pop("_sort_moment", None)
    pos_revenue = _pos_revenue_vnd(conn, start, end, cutoff)
    net_revenue = int(revenue) + int(pos_revenue) - int(refunds)
    # Tiền mồ côi (hóa đơn đã mất/NULL) vẫn phải vào dòng Không rõ
    # gói để theo gói + bán hàng khớp tổng doanh thu.
    orphan_revenue = (int(revenue) - int(refunds)) - sum(
        row["revenue_vnd"] for row in by_plan_rows)
    if orphan_revenue:
        for row in by_plan_rows:
            if row["plan_name"] == "Không rõ gói":
                row["revenue_vnd"] += orphan_revenue
                break
        else:
            by_plan_rows.append({
                "plan_name": "Không rõ gói", "invoices": 0,
                "revenue_vnd": orphan_revenue})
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
        "checkins": int(checkin_total),
        "inside_now": int(inside_now),
        "by_plan": by_plan_rows,
        "by_method": by_method,
        "peak_hours": peak_hours,
        "at_risk": [_localize_times(item, ("last_checkin",)) for item in at_risk_rows],
        "expenses": expense_rows,
    }


def _schedule_text(value: object, label: str) -> str:
    """Giờ lịch PT/lớp nhập tay về chuỗi giờ địa phương canonical:
    dạng biến thể dd-mm-yyyy/AM-PM/toàn giác không lưu nguyên văn làm
    so sánh lịch sắp tới/đã qua sai."""
    if value in (None, ""):
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise GymError(f"{label} không hợp lệ")
    text = unicodedata.normalize("NFKC", str(value)).strip()
    iso = re.fullmatch(
        r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2}):(\d{2})"
        r"(?::(\d{2}))?", text)
    if iso:
        try:
            moment = datetime(
                int(iso.group(1)), int(iso.group(2)), int(iso.group(3)),
                int(iso.group(4)), int(iso.group(5)),
                int(iso.group(6) or 0))
        except ValueError as exc:
            raise GymError(f"{label} không hợp lệ") from exc
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    moment = _parse_event_datetime(value)
    if moment is None:
        raise GymError(f"{label} không hợp lệ")
    return moment.strftime("%Y-%m-%d %H:%M:%S")


@_serialized
def create_trainer(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    name = unicodedata.normalize(
        "NFKC", _text_value(payload.get("full_name", ""), "Họ tên PT"))
    if not name or not any(ch.isalnum() for ch in name):
        raise GymError("PT cần họ tên")
    _validate_visible_label(name, "Họ tên PT")
    if len(name) > 100:
        raise GymError("Họ tên PT quá dài (tối đa 100 ký tự)")
    phone = unicodedata.normalize(
        "NFKC", _text_value(payload.get("phone", ""), "Số điện thoại PT"))
    specialty = unicodedata.normalize(
        "NFKC", _text_value(payload.get("specialty", ""), "Chuyên môn PT"))
    for label, value, limit in (
            ("Số điện thoại PT", phone, 30),
            ("Chuyên môn PT", specialty, 100)):
        if value:
            _validate_visible_label(value, label)
        if len(value) > limit:
            raise GymError(f"{label} quá dài")
    commission = _parse_int(
        payload.get("commission_percent", 0) or 0,
        "Hoa hồng PT không hợp lệ")
    if commission < 0 or commission > 100:
        raise GymError("Hoa hồng PT phải từ 0 đến 100%")
    raw_user_id = payload.get("user_id")
    trainer_user_id = None
    if raw_user_id not in (None, ""):
        trainer_user_id = _parse_int(raw_user_id, "Tài khoản PT không hợp lệ")
        if conn.execute(
                "SELECT id FROM users WHERE id = ?",
                (trainer_user_id,)).fetchone() is None:
            raise GymError("Không tìm thấy tài khoản PT")
    cur = conn.execute(
        "INSERT INTO trainers(user_id, full_name, phone, specialty, commission_percent) VALUES (?, ?, ?, ?, ?)",
        (trainer_user_id, name, phone, specialty, commission),
    )
    audit(conn, user_id, "create_trainer", name)
    result = _public_trainer(dict(conn.execute(
        "SELECT * FROM trainers WHERE id = ?",
        (int(cur.lastrowid),)).fetchone()))
    conn.commit()
    return result


def _public_trainer(raw: dict) -> dict:
    data = dict(raw)
    for key in ("id", "user_id"):
        if key in data:
            data[key] = _safe_id_or_none(data.get(key))
    for key in ("full_name", "phone", "specialty"):
        if key in data:
            data[key] = _variant_text(data.get(key))
    if "commission_percent" in data:
        # Hoa hồng >100% chèn lúc chạy không tính vượt giá buổi.
        data["commission_percent"] = min(_legacy_stored_int(
            data.get("commission_percent")), 100)
    if "is_active" in data:
        data["is_active"] = _legacy_active_value(data.get("is_active"))
    if "deleted_at" in data and not _soft_deleted(data.get("deleted_at")):
        data["deleted_at"] = None
    for key in ("created_at", "updated_at", "deleted_at"):
        if key in data and data.get(key) is not None:
            data[key] = _canonical_utc_text(data.get(key))
    return data


@_read_snapshot
def list_trainers(conn: sqlite3.Connection) -> list[dict]:
    trainer_rows = conn.execute("SELECT * FROM trainers").fetchall()
    sessions: dict[int, dict] = {}
    for row in conn.execute(
            "SELECT trainer_id, status, commission_vnd, price_vnd"
            " FROM pt_sessions").fetchall():
        trainer_id = _safe_id_or_none(row["trainer_id"])
        if trainer_id is None:
            continue
        entry = sessions.setdefault(trainer_id, {
            "sessions_total": 0, "commission_total_vnd": 0})
        entry["sessions_total"] += 1
        if _variant_key(row["status"]) == "completed":
            commission = _legacy_stored_int(row["commission_vnd"])
            price = _legacy_stored_int(row["price_vnd"])
            entry["commission_total_vnd"] += (
                min(commission, price) if price > 0 else commission)
    trainers = []
    for row in trainer_rows:
        if _soft_deleted(row["deleted_at"]):
            continue
        item = _public_trainer(dict(row))
        entry = sessions.get(item.get("id") or 0) or {}
        item["sessions_total"] = int(entry.get("sessions_total") or 0)
        item["commission_total_vnd"] = int(
            entry.get("commission_total_vnd") or 0)
        trainers.append(item)
    trainers.sort(key=lambda item: item.get("full_name", "").casefold())
    return trainers


@_serialized
def delete_trainer(conn: sqlite3.Connection, trainer_id: int, user_id: int | None = None) -> dict:
    trainer_id = _parse_int(trainer_id, "Không tìm thấy PT")
    row = conn.execute(
        "SELECT deleted_at FROM trainers WHERE id = ?",
        (trainer_id,)).fetchone()
    if row is None or _soft_deleted(row["deleted_at"]):
        raise GymError("Không tìm thấy PT")
    future = any(
        _safe_id_or_none(item["trainer_id"]) == trainer_id
        and _variant_key(item["status"]) == "scheduled"
        and _canonical_schedule_text(item["scheduled_at"])
        >= _local_now_text()
        for item in conn.execute(
            "SELECT trainer_id, status, scheduled_at"
            " FROM pt_sessions").fetchall())
    if future:
        raise GymError("PT còn lịch dạy sắp tới, hủy hoặc chuyển lịch trước khi xóa")
    conn.execute("UPDATE trainers SET deleted_at = CURRENT_TIMESTAMP WHERE id = ?", (trainer_id,))
    audit(conn, user_id, "delete_trainer", f"PT #{trainer_id}")
    conn.commit()
    return {"ok": True}


@_serialized
def create_pt_session(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    trainer_id = _parse_int(payload.get("trainer_id", 0), "Không tìm thấy PT")
    member_id = _parse_int(payload.get("member_id", 0), "Không tìm thấy hội viên")
    trainer = conn.execute("SELECT * FROM trainers WHERE id = ?", (trainer_id,)).fetchone()
    if trainer is None or _soft_deleted(trainer["deleted_at"]):
        raise GymError("Không tìm thấy PT")
    if not _legacy_active_value(trainer["is_active"]):
        raise GymError("PT đang tạm nghỉ, không xếp lịch mới được")
    member = get_member(conn, member_id)
    scheduled_at = _schedule_text(
        payload.get("scheduled_at", ""), "Thời gian buổi PT")
    if not scheduled_at:
        raise GymError("Buổi PT cần thời gian")
    session_day = parse_date(scheduled_at[:10])
    if scheduled_at[:16] < datetime.now().strftime("%Y-%m-%d %H:%M"):
        raise GymError("Không đặt lịch PT vào thời gian đã qua")
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    covering = any(
        item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.max)
        <= session_day
        <= (_safe_parse_date(item.get("end_date")) or date.min)
        for item in _subscription_rows(conn, {member_id}))
    if not covering and not _trial_active(
            conn, member_id, member.get("trial_until"),
            session_day.isoformat()):
        raise GymError(subscription_block_reason(conn, member_id, session_day))
    scheduled_moment = datetime.fromisoformat(scheduled_at)
    for item in conn.execute(
            "SELECT trainer_id, status, scheduled_at"
            " FROM pt_sessions").fetchall():
        if _safe_id_or_none(item["trainer_id"]) != trainer_id:
            continue
        if _variant_key(item["status"]) != "scheduled":
            continue
        other_text = _canonical_schedule_text(item["scheduled_at"])
        try:
            other = datetime.fromisoformat(other_text)
        except ValueError:
            other = None
        if other is not None and abs(
                (scheduled_moment - other).total_seconds()) < 3600:
            raise GymError("PT đã có lịch dạy trong vòng 60 phút quanh giờ này")
    price = _parse_int(payload.get("price_vnd", 0) or 0, "Giá buổi PT không hợp lệ")
    if price < 0:
        raise GymError("Giá buổi PT không hợp lệ")
    note = unicodedata.normalize(
        "NFKC", _text_value(payload.get("note", ""), "Ghi chú buổi PT"))[:1000]
    _validate_money_text(note, "Ghi chú buổi PT", allow_newline=True)
    cur = conn.execute(
        "INSERT INTO pt_sessions(trainer_id, member_id, scheduled_at, price_vnd, note) VALUES (?, ?, ?, ?, ?)",
        (trainer_id, member_id, scheduled_at, price, note),
    )
    audit(conn, user_id, "create_pt_session", f"PT {trainer_id} - hội viên {member_id} lúc {scheduled_at}")
    result = get_pt_session(conn, int(cur.lastrowid))
    conn.commit()
    return result


def _public_pt_session(conn: sqlite3.Connection, raw: dict) -> dict:
    item = dict(raw)
    for key in ("id", "trainer_id", "member_id"):
        if key in item:
            item[key] = _safe_id_or_none(item.get(key))
    for key in ("price_vnd", "commission_vnd"):
        if key in item:
            item[key] = _legacy_stored_int(item.get(key))
    if "status" in item:
        item["status"] = _variant_key(item.get("status"))
    if "commission_vnd" in item and (item.get("price_vnd") or 0) > 0:
        item["commission_vnd"] = min(
            item["commission_vnd"], item["price_vnd"])
    if "scheduled_at" in item:
        item["scheduled_at"] = _canonical_schedule_text(
            item.get("scheduled_at"))
    if "note" in item:
        item["note"] = _variant_text(item.get("note"))
    for key in ("created_at", "updated_at"):
        if key in item and item.get(key) is not None:
            item[key] = _canonical_utc_text(item.get(key))
    trainer = conn.execute(
        "SELECT full_name FROM trainers WHERE id = ?",
        (item.get("trainer_id"),)).fetchone() if item.get("trainer_id") else None
    member = _member_lookup_for_ids(
        conn, {item.get("member_id") or 0}).get(item.get("member_id") or 0) or {}
    item["trainer_name"] = _variant_text(
        trainer["full_name"]) if trainer else ""
    item["member_name"] = _clean_visible_text(member.get("full_name"))
    item["member_code"] = _clean_visible_text(member.get("code"))
    item["member_avatar"] = _clean_avatar_value(
        member.get("avatar_path")) or None
    return item


@_read_snapshot
def get_pt_session(conn: sqlite3.Connection, session_id: int) -> dict:
    session_id = _parse_int(session_id, "Không tìm thấy buổi PT")
    row = conn.execute(
        "SELECT * FROM pt_sessions WHERE id = ?", (session_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy buổi PT")
    return _public_pt_session(conn, dict(row))


@_read_snapshot
def list_pt_sessions(conn: sqlite3.Connection) -> list[dict]:
    items = [
        _public_pt_session(conn, dict(row))
        for row in conn.execute("SELECT * FROM pt_sessions").fetchall()
    ]
    items.sort(
        key=lambda item: (
            _variant_text(item.get("scheduled_at")),
            item.get("id") or 0),
        reverse=True)
    return items


@_serialized
def update_pt_session_status(conn: sqlite3.Connection, session_id: int, payload: dict, user_id: int | None = None) -> dict:
    status = _variant_key(payload.get("status", ""))
    if status not in {"scheduled", "completed", "cancelled", "no_show"}:
        raise GymError("Trạng thái buổi PT không hợp lệ")
    session = get_pt_session(conn, session_id)
    if session["status"] == "completed" and status == "cancelled":
        raise GymError("Buổi PT đã hoàn thành không hủy được, hoa hồng đã ghi nhận")
    commission = 0
    if status == "completed":
        trainer = conn.execute(
            "SELECT commission_percent FROM trainers WHERE id = ?",
            (session["trainer_id"],)).fetchone()
        percent = min(_legacy_stored_int(
            trainer["commission_percent"]), 100) if trainer else 0
        commission = round(int(session["price_vnd"]) * percent / 100)
    conn.execute(
        "UPDATE pt_sessions SET status = ?, commission_vnd = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (status, commission, session_id),
    )
    audit(conn, user_id, "update_pt_session", f"Buổi PT #{session_id}: {status}")
    result = get_pt_session(conn, session_id)
    conn.commit()
    return result


def _username_value(value: object) -> str:
    username = unicodedata.normalize(
        "NFKC", _text_value(value, "Tên đăng nhập"))
    _validate_visible_label(username, "Tên đăng nhập")
    if not username or not any(ch.isalnum() for ch in username) \
            or any(ch.isspace() for ch in username):
        raise GymError("Tên đăng nhập không hợp lệ")
    if len(username) > 100:
        raise GymError("Tên đăng nhập quá dài (tối đa 100 ký tự)")
    return username


def _full_name_value(value: object) -> str:
    full_name = unicodedata.normalize(
        "NFKC", _text_value(value, "Họ tên"))
    if full_name:
        _validate_visible_label(full_name, "Họ tên")
        if not any(ch.isalnum() for ch in full_name):
            raise GymError("Họ tên không hợp lệ")
        if len(full_name) > 100:
            raise GymError("Họ tên quá dài (tối đa 100 ký tự)")
    return full_name


def _password_value(value: object) -> str:
    if not isinstance(value, str):
        raise GymError("Mật khẩu không hợp lệ")
    if any(unicodedata.category(ch) == "Cs" for ch in value):
        raise GymError("Mật khẩu không hợp lệ")
    if len(value) < 6:
        raise GymError("Mật khẩu phải từ 6 ký tự")
    if len(value) > 1000:
        raise GymError("Mật khẩu quá dài")
    return value


@_read_snapshot
def list_users(conn: sqlite3.Connection) -> list[dict]:
    users = [
        _public_user(dict(row))
        for row in conn.execute("SELECT * FROM users ORDER BY id").fetchall()
    ]
    for user in users:
        user.pop("password_hash", None)
        user.pop("session_version", None)
    return users


@_serialized
def create_user(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    from app.db import hash_password

    username = _username_value(payload.get("username", ""))
    password = _password_value(payload.get("password", ""))
    full_name = _full_name_value(payload.get("full_name", ""))
    role = _canonical_role(payload.get("role", "staff"))
    if not role:
        raise GymError("Vai trò không hợp lệ")
    is_active = (
        _bool_value(payload.get("is_active"), "Trạng thái tài khoản không hợp lệ")
        if "is_active" in payload else 1)
    # Tên đăng nhập không phân biệt hoa thường/biến thể toàn giác/vô
    # hình: "Admin"/"ａｄｍｉｎ" là cùng tài khoản nhìn thấy.
    if any(
            _identity_key(row["username"]) == _identity_key(username)
            for row in conn.execute("SELECT username FROM users").fetchall()):
        raise GymError("Tên đăng nhập đã tồn tại")
    try:
        cur = conn.execute(
            "INSERT INTO users(username, password_hash, full_name, role, is_active) VALUES (?, ?, ?, ?, ?)",
            (username, hash_password(password), full_name, role, is_active),
        )
    except sqlite3.IntegrityError as exc:
        raise GymError("Tên đăng nhập đã tồn tại") from exc
    audit(conn, user_id, "create_user", f"{username} ({role})")
    result = _public_user(dict(conn.execute(
        "SELECT * FROM users WHERE id = ?",
        (int(cur.lastrowid),)).fetchone()))
    conn.commit()
    return result


@_serialized
def update_user(conn: sqlite3.Connection, target_id: int, payload: dict, user_id: int | None = None) -> dict:
    from app.db import hash_password

    target_id = _parse_int(target_id, "Không tìm thấy tài khoản")
    row = conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy tài khoản")
    _check_version(dict(row), payload, "Tài khoản")
    if "username" in payload:
        sent_username = _username_value(payload.get("username"))
        if _identity_key(sent_username) != _identity_key(row["username"]):
            raise GymError("Không đổi được tên đăng nhập")
    current_role = _canonical_role(row["role"])
    current_active = 1 if _user_is_active(row["is_active"]) else 0
    role = (
        _canonical_role(_text_value(payload.get("role"), "Vai trò"))
        if "role" in payload else current_role)
    if not role:
        raise GymError("Vai trò không hợp lệ")
    full_name = (
        _full_name_value(payload.get("full_name"))
        if "full_name" in payload else _variant_text(row["full_name"]))
    # Kiểm tra mật khẩu TRƯỚC lệnh UPDATE đầu tiên: trước đây kiểm tra sau
    # nên đổi tên + mật khẩu ngắn thì lỗi ném ra nhưng UPDATE đã chạy (chỉ
    # nhờ rollback của API mới không lưu — gọi trực tiếp là lưu mất).
    # Để trống là không đổi như form; False/null/số/list gửi tường minh
    # là dữ liệu rác, không bỏ qua lặng lẽ rồi tăng version như đã sửa.
    password = (
        _password_value(payload["password"])
        if "password" in payload and payload.get("password") != ""
        else "")
    is_active = (
        _bool_value(payload.get("is_active"), "Trạng thái tài khoản không hợp lệ")
        if "is_active" in payload else current_active)
    if target_id == user_id and not is_active:
        raise GymError("Không tự khóa tài khoản đang đăng nhập")
    if current_role == "admin" and (role != "admin" or not is_active):
        # Đếm theo cùng chuẩn đăng nhập: admin đời cũ ' Admin '/is_active
        # 'yes'/2 vẫn là quản trị viên đang dùng, SQL so nguyên văn từng
        # chặn oan hoặc cho hạ quản trị viên cuối cùng.
        other_admins = sum(
            1 for other in conn.execute(
                "SELECT role, is_active FROM users WHERE id != ?",
                (target_id,)).fetchall()
            if _canonical_role(other["role"]) == "admin"
            and _user_is_active(other["is_active"]))
        if other_admins == 0:
            raise GymError("Không thể hạ quyền/khóa quản trị viên cuối cùng")
    # Đổi quyền/khóa/mật khẩu thì phiên đang đăng nhập phải hết hiệu lực ngay.
    # session_version rác sửa về số an toàn nhưng tăng một nấc: token cũ
    # bị đá vì version rác không được sống lại sau khi admin sửa họ tên.
    raw_session_version = (
        row["session_version"] if "session_version" in row.keys() else 0)
    if _safe_version(raw_session_version) < 0:
        # Version rác/âm: ghi số mới ngẫu nhiên lớn, không ghi lại 0/1
        # làm token cũ ở các version nhỏ đó sống lại (vòng 117).
        session_version = (1 << 40) + secrets.randbits(40)
    else:
        session_version = _safe_version(raw_session_version)
        if (
            role != current_role
            or is_active != current_active
            or password
        ):
            session_version += 1
    raw_version = row["version"] if "version" in row.keys() else 0
    # Version tài khoản âm/rác ghi lại 1 thì form cũ
    # expected_version=1 lọt khóa lạc quan và ghi đè vai trò/trạng
    # thái vừa sửa; ghi số mới ngẫu nhiên lớn như session_version.
    version = (
        (1 << 40) + secrets.randbits(40)
        if _safe_version(raw_version) < 0
        else _safe_version(raw_version) + 1)
    conn.execute(
        "UPDATE users SET full_name = ?, role = ?, is_active = ?,"
        " session_version = ?, version = ?,"
        " updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (full_name, role, is_active, session_version, version, target_id),
    )
    if password:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(password), target_id))
    username = _variant_text(row["username"])
    audit(
        conn, user_id, "update_user",
        f"Tài khoản {username} #{target_id}: {current_role} -> {role},"
        f" active={is_active}"
        + (", đổi mật khẩu" if password else ""))
    result = _public_user(dict(conn.execute(
        "SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()))
    conn.commit()
    return result


def _public_user(raw: dict) -> dict:
    """Tài khoản trả API/token: role/is_active/version canonical, chữ
    BLOB/toàn giác/vô hình về dạng nhìn thấy (vòng 87/102).

    Chỉ trả trường tài khoản đã biết: cột thừa đời cũ trong users
    (password_plain/legacy_secret...) không được lọt nguyên văn qua
    danh sách tài khoản, đăng nhập hay token chỉ vì SELECT *."""
    data = {
        key: raw[key]
        for key in (
            "id", "username", "full_name", "role", "is_active",
            "version", "created_at", "updated_at")
        if key in raw
    }
    if "id" in data:
        data["id"] = _safe_id_or_none(data.get("id"))
    for key in ("username", "full_name"):
        if key in data:
            data[key] = _variant_text(data.get(key))
    if "role" in data:
        data["role"] = _canonical_role(data.get("role"))
    if "is_active" in data:
        data["is_active"] = 1 if _user_is_active(data.get("is_active")) else 0
    if "version" in data:
        data["version"] = max(_safe_version(data.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in data and data.get(key) is not None:
            data[key] = _canonical_utc_text(data.get(key))
    return data


@_read_snapshot
def get_notifications(conn: sqlite3.Connection, role: str = "") -> list[dict]:
    """Chuông thông báo: gom các việc cần chú ý từ dữ liệu hiện có.

    PT không xem tài chính nên chuông của PT không có mục công nợ (kèm số
    tiền) và sắp hết hàng; các mục hết hạn/tập thử/mặt mới vẫn hiện.
    """
    members = list_members(conn)
    data = dashboard(conn, members)
    items: list[dict] = []
    for item in data.get("expiring_soon", []):
        bonus = _safe_nonnegative_int(item.get("bonus_days_applied"))
        detail = f"{item['plan_name']} · hết hạn {item['end_date']}"
        if bonus:
            detail += f" · gồm +{bonus} ngày khuyến mại"
        items.append({"kind": "expiring", "title": f"{item['member_name']} sắp hết hạn",
                      "detail": detail, "member_id": item["member_id"], "page": "members"})
    for member in members:
        if member.get("status") == "locked":
            continue
        sub = member.get("active_subscription") or {}
        total = sub.get("sessions_total")
        if total is not None:
            left = max(int(total) - int(sub.get("sessions_used") or 0), 0)
            if 0 < left <= 2:
                bonus = _safe_nonnegative_int(sub.get("bonus_days_applied"))
                detail = f"Còn {left}/{total} buổi tập"
                if bonus:
                    detail += f" · gói có +{bonus} ngày khuyến mại"
                items.append({"kind": "sessions", "title": f"{member['full_name']} sắp hết buổi tập",
                              "detail": detail, "member_id": member["id"], "page": "members"})
    for member in members if _canonical_role(role) != "trainer" else []:
        if int(member.get("debt_vnd") or 0) > 0:
            items.append({"kind": "debt", "title": f"{member['full_name']} còn nợ {int(member['debt_vnd']):,}đ".replace(",", "."),
                          "detail": "Bấm để thu tiền", "member_id": member["id"], "page": "payments"})
    for item in data.get("trials", []):
        items.append({"kind": "trial", "title": f"{item['full_name']} đang tập thử",
                      "detail": f"Tập thử đến {item['trial_until']}", "member_id": item["id"], "page": "members"})
    # Chuông phải liệt kê đủ sản phẩm sắp hết: dashboard chỉ lấy 10 dòng
    # để hiển thị thẻ tổng quan, dùng lại danh sách đó thì sản phẩm thứ
    # 11 trở đi không bao giờ lên chuông.
    low_stock_all = (_low_stock_products(conn)
                     if _canonical_role(role) != "trainer" else [])
    for item in low_stock_all:
        items.append({"kind": "stock", "title": f"{item['name']} sắp hết hàng",
                      "detail": f"Còn {item['stock']} trong kho", "member_id": None, "page": "pos"})
    member_ids = _all_member_ids(conn)
    # Lượt rejected mồ côi nhưng mã đã gắn cho hội viên (hoặc là mã
    # hội viên/SĐT của họ) không phải mặt lạ; lượt ghi giờ tương lai
    # xa cũng chưa lên chuông (vòng 120).
    known_identifiers: set[str] = set()
    for member in members:
        known_identifiers.update(_face_seen_identifiers(
            _clean_visible_text(member.get("code")),
            _clean_visible_text(member.get("phone")),
            _clean_visible_text(member.get("face_external_id"))))
    cutoff_moment = _stored_moment(_future_checkin_cutoff_utc())
    unknown_codes = set()
    for row in conn.execute(
            "SELECT member_id, external_member_id, result, occurred_at"
            " FROM face_events").fetchall():
        if _variant_key(row["result"]) != "rejected" \
                or _safe_id_or_none(row["member_id"]) in member_ids:
            continue
        code = _clean_visible_text(row["external_member_id"]).casefold()
        if not code or code in known_identifiers \
                or normalize_phone(code) in known_identifiers:
            continue
        moment = _stored_moment_or_date(row["occurred_at"])
        if moment is not None and cutoff_moment is not None \
                and moment > cutoff_moment:
            continue
        unknown_codes.add(code)
    unknown = len(unknown_codes)
    if unknown:
        items.append({"kind": "face", "title": f"{unknown} mặt mới chưa gắn hội viên",
                      "detail": "Vào trang Điểm danh để gắn", "member_id": None, "page": "checkins"})
    return items


@_read_snapshot
def dashboard(conn: sqlite3.Connection, members: list[dict] | None = None) -> dict:
    # Chuông thông báo đã có sẵn danh sách hội viên thì dùng lại, tránh
    # list_members (9 query + dựng 2000 hồ sơ) chạy 3 lần cho một lần chuông.
    if members is None:
        members = list_members(conn)
    day = today().isoformat()
    cutoff = _future_checkin_cutoff_utc()
    month_prefix = today().strftime("%Y-%m")
    year_prefix = today().strftime("%Y")
    cutoff_moment = _stored_moment(cutoff)
    # Doanh thu = tiền đã thu thật trừ hoàn tiền, xét số tiền/giờ
    # biến thể runtime trong Python một lần quét mỗi bảng; SUM/date()
    # SQL nguyên văn làm doanh thu hôm nay/tháng/năm về 0 (vòng 120).
    # Tháng/năm tính tới hôm nay: khoản ngày tương lai chưa vào.
    payment_events = _money_events(conn, "payments", "paid_at")
    refund_events = _money_events(conn, "refunds", "created_at")
    sale_events = []
    for row in conn.execute("SELECT total_vnd, created_at FROM sales"):
        moment = _stored_moment_or_date(row["created_at"])
        sale_events.append({
            "amount_vnd": _legacy_stored_int(row["total_vnd"]),
            "moment": moment,
            "local_day": (
                moment.astimezone().date() if moment is not None else None),
        })

    def revenue_between(start_day: date, end_day: date) -> int:
        return (
            sum(event["amount_vnd"] for event in payment_events
                if _event_in_period(
                    event, start_day, end_day, cutoff_moment))
            + sum(event["amount_vnd"] for event in sale_events
                  if _event_in_period(
                      event, start_day, end_day, cutoff_moment))
            - sum(event["amount_vnd"] for event in refund_events
                  if _event_in_period(
                      event, start_day, end_day, cutoff_moment)))

    revenue_today = revenue_between(today(), today())
    revenue_month = revenue_between(today().replace(day=1), today())
    revenue_year = revenue_between(
        today().replace(month=1, day=1), today())
    # Lượt biến thể chèn lúc app đang chạy: một lần quét checkins
    # dùng chung cho đếm hôm nay/trong phòng/danh sách, số đếm và
    # danh sách không lệch nhau vì JOIN/date() nguyên văn.
    dashboard_items = _normalized_checkin_items(conn, rows_to_dicts(
        conn.execute("SELECT * FROM checkins").fetchall()))
    accepted_items = [
        item for item in dashboard_items
        if item.get("result") == "accepted"
        and item["_member_exists"] and not item["_member_deleted"]
        and item["_in_moment"] is not None
        and (cutoff_moment is None or item["_in_moment"] <= cutoff_moment)
    ]
    checkins_today = sum(
        1 for item in accepted_items
        if item["_in_moment"].astimezone().date().isoformat() == day)
    # Sắp hết hạn/gói phổ biến xét status/ngày/mã/deleted biến thể
    # runtime theo giá trị thật: JOIN/lower(trim()) SQL nguyên văn
    # làm gói active toàn giác mất khỏi nhắc hết hạn/chuông và gói
    # deleted_at='false' mất khỏi gói phổ biến (vòng 120).
    subscriptions = _subscription_candidates(conn)
    plan_rows = []
    plan_names = {}
    for row in conn.execute("SELECT * FROM plans").fetchall():
        raw_plan = dict(row)
        plan = _normalize_plan_data(dict(row))
        plan_rows.append(plan)
        if plan["id"]:
            plan_names[plan["id"]] = _clean_visible_text(
                raw_plan.get("name"))
    members_by_id = {
        _safe_id_or_none(item.get("id")): item for item in members
        if _safe_id_or_none(item.get("id"))}
    expiring_candidates = []
    for item in subscriptions:
        if item["status"] != "active":
            continue
        start_day = _safe_parse_date(item.get("start_date"))
        end_day = _safe_parse_date(item.get("end_date"))
        if start_day is None or end_day is None \
                or start_day > today() \
                or not (today() <= end_day <= today() + timedelta(days=30)):
            continue
        member = members_by_id.get(item["member_id"])
        if member is None \
                or _soft_deleted(member.get("deleted_at")) \
                or _member_locked_value(member.get("is_locked", 0)):
            continue
        has_next = any(
            other["member_id"] == item["member_id"]
            and other["status"] == "active"
            and _safe_parse_date(other.get("start_date")) is not None
            and _safe_parse_date(other.get("end_date")) is not None
            and end_day < _safe_parse_date(other["start_date"])
            <= end_day + timedelta(days=1)
            for other in subscriptions)
        if has_next:
            continue
        expiring_candidates.append((end_day, item["id"], item, member))
    expiring = []
    seen_members = set()
    for end_day, _sub_id, subscription, member in sorted(
            expiring_candidates, key=lambda row: (row[0], row[1])):
        # Hai gói cách quãng cùng hết hạn trong 30 ngày: một hội viên
        # chỉ một dòng nhắc (gói hết hạn sớm nhất).
        if subscription["member_id"] in seen_members:
            continue
        seen_members.add(subscription["member_id"])
        item = dict(subscription)
        item["member_name"] = _visible_label_or(
            member.get("full_name"), "Hội viên không tên")
        item["member_code"] = _clean_visible_text(member.get("code"))
        item["member_avatar"] = member.get("avatar_path")
        item["phone"] = _clean_visible_text(member.get("phone"))
        item["plan_name"] = (
            _clean_visible_text(item.get("plan_name_snapshot"))
            or plan_names.get(item.get("plan_id") or 0)
            or "Không rõ gói")
        days_left = (end_day - today()).days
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
    # Gói phổ biến đếm lượt đăng ký còn hiệu lực lịch sử
    # (active/expired); đã hủy/đổi không còn là lượt của gói này.
    popular_counts: dict[int, int] = {}
    for item in subscriptions:
        if item["status"] in {"cancelled", "changed"}:
            continue
        popular_counts[item["plan_id"]] = (
            popular_counts.get(item["plan_id"], 0) + 1)
    popular_plans = []
    for plan in plan_rows:
        if plan["deleted_at"] is not None:
            continue
        popular_plans.append({
            "id": plan["id"],
            "name": plan_names.get(plan["id"]) or "Không rõ gói",
            "total": popular_counts.get(plan["id"], 0),
        })
    popular_plans.sort(key=lambda row: (-row["total"], row["name"]))
    popular_plans = popular_plans[:5]
    inside_items = [
        item for item in accepted_items if item["checkout_at"] is None]
    inside_now = len(inside_items)
    # Danh sách người trong phòng phải đi cùng số đếm của server: giao
    # diện lấy từ state.checkins (đã lọc theo ô tìm kiếm + giới hạn 300
    # dòng) thì số hiện 1 mà danh sách trống khi đang gõ tìm kiếm.
    inside_list = [
        _strip_checkin_hidden(dict(item))
        for item in sorted(
            inside_items,
            key=lambda item: (item["_in_moment"], item.get("id") or 0),
        )[:6]]
    recent_checkins_today = [
        _strip_checkin_hidden(dict(item))
        for item in sorted(
            (item for item in accepted_items
             if item["_in_moment"].astimezone().date().isoformat() == day),
            key=lambda item: (item["_in_moment"], item.get("id") or 0),
            reverse=True,
        )[:5]]
    for item in inside_list + recent_checkins_today:
        item["plan_name"] = _visible_label_or(item.get("plan_name"), "Không rõ gói")
    pt_today = sum(
        1 for row in conn.execute(
            "SELECT status, scheduled_at FROM pt_sessions").fetchall()
        if _variant_key(row["status"]) == "scheduled"
        and _canonical_schedule_text(row["scheduled_at"])[:10] == day)
    trials = []
    for item in members:
        trial_until = item.get("trial_until")
        # Chỉ liệt kê người thật sự đang tập thử: đã bắt đầu gói (dù bảo
        # lưu/hết buổi/đã hủy) thì tập thử đã bị thay thế (xem _trial_active),
        # active_subscription trống không có nghĩa là đang tập thử.
        if not trial_until or item.get("status") != "trial":
            continue
        trial_day = _safe_parse_date(trial_until)
        if trial_day is None:
            continue
        days_left = (trial_day - today()).days
        if days_left >= -7:
            trials.append({"id": item["id"], "full_name": item["full_name"], "code": item["code"], "phone": item["phone"], "avatar_path": item["avatar_path"], "trial_until": trial_until, "days_left": days_left})
    trials.sort(key=lambda item: item["trial_until"])
    birthdays = []
    for item in members:
        if not item.get("birth_date"):
            continue
        born = _safe_parse_date(item["birth_date"])
        if born is None or born > today() or born < date(1900, 1, 1):
            # Dữ liệu cũ sai định dạng/tương lai: bỏ qua, không báo
            # sinh nhật hôm nay cho người chưa sinh.
            continue
        upcoming = _next_birthday(born, today().year)
        if upcoming < today():
            upcoming = _next_birthday(born, today().year + 1)
        in_days = (upcoming - today()).days
        if in_days <= 7:
            birthdays.append({"id": item["id"], "full_name": item["full_name"], "code": item["code"], "phone": item["phone"], "avatar_path": item["avatar_path"], "birthday": upcoming.isoformat(), "in_days": in_days})
    birthdays.sort(key=lambda item: item["in_days"])
    low_stock = _low_stock_products(conn)[:10]
    classes_today = [
        item for item in _class_session_items(conn)
        if item["starts_at"][:10] == day]
    # Chương trình gắn gói đã xóa/ngừng bán không đăng ký được nữa:
    # giữ trên tổng quan là chiếm chỗ top 3 của chương trình dùng được
    # (nút Áp dụng đã ẩn phía giao diện từ vòng 67).
    active_promotions = [
        p for p in list_promotions(conn, active_only=True)
        if not p.get("usage_exhausted") and p.get("plan_usable", True)
    ]
    return {
        "inside_now": int(inside_now),
        "inside_list": inside_list,
        "recent_checkins_today": recent_checkins_today,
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
            if item.get("created_at")
            and _local_date_of(str(item["created_at"]))[:7] == month_prefix
            and (
                (_stored_moment(str(item["created_at"])) is not None
                 and _stored_moment(str(item["created_at"])).strftime("%Y-%m-%d %H:%M:%S") <= cutoff)
                or (_stored_moment(str(item["created_at"])) is None
                    and _local_date_of(str(item["created_at"])) <= day)
            )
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
        "active_promotions": active_promotions,
        "popular_plans": popular_plans,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }


@_serialized
def create_class_session(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    title = unicodedata.normalize(
        "NFKC", _text_value(payload.get("title", ""), "Tên lớp học"))
    if title:
        _validate_visible_label(title, "Tên lớp học")
        if not any(ch.isalnum() for ch in title):
            raise GymError("Tên lớp học không hợp lệ")
        if len(title) > 100:
            raise GymError("Tên lớp học quá dài (tối đa 100 ký tự)")
    starts_at = _schedule_text(payload.get("starts_at"), "Thời gian lớp học") \
        if str(payload.get("starts_at", "")).strip() else ""
    capacity = _parse_int(payload.get("capacity") or 20, "Sức chứa lớp không hợp lệ")
    if not title or not starts_at:
        raise GymError("Lớp học cần tên lớp và thời gian bắt đầu")
    if capacity < 1:
        raise GymError("Sức chứa lớp phải lớn hơn 0")
    note = unicodedata.normalize(
        "NFKC", _text_value(payload.get("note", ""), "Ghi chú lớp học"))[:1000]
    _validate_money_text(note, "Ghi chú lớp học", allow_newline=True)
    trainer_id = _parse_int(payload["trainer_id"], "Không tìm thấy huấn luyện viên") if payload.get("trainer_id") else None
    if trainer_id:
        row = conn.execute(
            "SELECT * FROM trainers WHERE id = ?", (trainer_id,)).fetchone()
        if row is None or _soft_deleted(row["deleted_at"]):
            raise GymError("Không tìm thấy huấn luyện viên")
        if not _legacy_active_value(row["is_active"]):
            raise GymError("PT đang tạm nghỉ, không xếp lịch mới được")
    cur = conn.execute(
        "INSERT INTO class_sessions(title, trainer_id, starts_at, capacity, note) VALUES (?, ?, ?, ?, ?)",
        (title, trainer_id, starts_at, capacity, note),
    )
    audit(conn, user_id, "create_class_session", f"Lớp {title} lúc {starts_at}")
    result = get_class_session(conn, int(cur.lastrowid))
    conn.commit()
    return result


def _class_booking_items(
        conn: sqlite3.Connection, session_id: int) -> list[dict]:
    """Đặt chỗ của một lớp xét mã/status biến thể runtime: JOIN nguyên
    văn làm đặt chỗ BLOB/toàn giác mất khỏi hồ sơ và đếm sức chứa."""
    rows = [
        dict(row) for row in conn.execute(
            "SELECT * FROM class_bookings").fetchall()
        if _safe_id_or_none(row["session_id"]) == session_id
        and _variant_key(row["status"]) != "cancelled"
    ]
    members = _member_lookup_for_ids(conn, {
        _safe_id_or_none(row.get("member_id")) or 0 for row in rows})
    items = []
    for row in rows:
        member_id = _safe_id_or_none(row.get("member_id"))
        member = members.get(member_id or 0) or {}
        items.append({
            "id": _safe_id_or_none(row.get("id")),
            "session_id": session_id,
            "member_id": member_id,
            "status": _variant_key(row.get("status")),
            "created_at": _canonical_utc_text(row.get("created_at")),
            "updated_at": _canonical_utc_text(row.get("updated_at")),
            "member_name": _clean_visible_text(member.get("full_name")),
            "member_code": _clean_visible_text(member.get("code")),
            "member_avatar": _clean_avatar_value(
                member.get("avatar_path")) or None,
        })
    items.sort(key=lambda item: (
        item["status"] == "waitlist", item["id"] or 0))
    return items


def _public_class_session(
        conn: sqlite3.Connection, raw: dict,
        bookings: list[dict] | None = None) -> dict:
    data = dict(raw)
    data["id"] = _safe_id_or_none(data.get("id"))
    data["trainer_id"] = _safe_id_or_none(data.get("trainer_id"))
    data["title"] = _visible_label_or(data.get("title"), "Lớp không tên")
    data["starts_at"] = _canonical_schedule_text(data.get("starts_at"))
    data["capacity"] = _legacy_stored_int(data.get("capacity"))
    data["note"] = _clean_visible_text(data.get("note"))
    for key in ("created_at", "updated_at"):
        if key in data and data.get(key) is not None:
            data[key] = _canonical_utc_text(data.get(key))
    trainer_name = data.get("trainer_name")
    if not _clean_visible_text(trainer_name) and data["trainer_id"]:
        trainer = conn.execute(
            "SELECT full_name FROM trainers WHERE id = ?",
            (data["trainer_id"],)).fetchone()
        trainer_name = trainer["full_name"] if trainer else ""
    data["trainer_name"] = _visible_label_or(trainer_name, "PT không tên") \
        if data["trainer_id"] else _clean_visible_text(trainer_name)
    if bookings is None:
        bookings = _class_booking_items(conn, data["id"] or 0)
    data["booked_count"] = sum(
        1 for item in bookings if item["status"] == "booked")
    data["waitlist_count"] = sum(
        1 for item in bookings if item["status"] == "waitlist")
    return data


def _class_session_items(conn: sqlite3.Connection) -> list[dict]:
    items = [
        _public_class_session(conn, dict(row))
        for row in conn.execute("SELECT * FROM class_sessions").fetchall()
    ]
    items.sort(key=lambda item: (item["starts_at"], item["id"] or 0))
    return items


@_read_snapshot
def get_class_session(conn: sqlite3.Connection, session_id: int) -> dict:
    session_id = _parse_int(session_id, "Không tìm thấy lớp học")
    row = conn.execute(
        "SELECT * FROM class_sessions WHERE id = ?",
        (session_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lớp học")
    bookings = _class_booking_items(conn, session_id)
    data = _public_class_session(conn, dict(row), bookings)
    data["bookings"] = bookings
    return data


@_read_snapshot
def list_class_sessions(conn: sqlite3.Connection) -> list[dict]:
    # starts_at là giờ địa phương: giữ lớp từ hôm qua, xét ngày đã
    # canonical để lớp dd-mm-yyyy tương lai không biến mất.
    since = (today() - timedelta(days=1)).isoformat()
    return [
        item for item in _class_session_items(conn)
        if item["starts_at"][:10] >= since
    ]


@_serialized
def book_class(conn: sqlite3.Connection, session_id: int, member_id: int, user_id: int | None = None) -> dict:
    session_id = _parse_int(session_id, "Không tìm thấy lớp học")
    member_id = _parse_int(member_id, "Không tìm thấy hội viên")
    session = get_class_session(conn, session_id)
    member = get_member(conn, member_id)
    if member["is_locked"]:
        raise GymError("Hội viên đang bị tạm khóa")
    if str(session["starts_at"])[:16] < datetime.now().strftime("%Y-%m-%d %H:%M"):
        raise GymError("Lớp học đã qua, không đặt chỗ được")
    session_day = parse_date(str(session["starts_at"])[:10])
    trial_covers = _trial_active(
        conn, member_id, member.get("trial_until"),
        session_day.isoformat())
    if active_subscription(conn, member_id, session_day) is None and not trial_covers:
        raise GymError(subscription_block_reason(conn, member_id, session_day))
    duplicate = any(
        _safe_id_or_none(row["session_id"]) == session_id
        and _safe_id_or_none(row["member_id"]) == member_id
        and _variant_key(row["status"]) != "cancelled"
        for row in conn.execute(
            "SELECT session_id, member_id, status"
            " FROM class_bookings").fetchall())
    if duplicate:
        raise GymError("Hội viên đã đặt chỗ lớp này")
    booked_count = int(session["booked_count"] or 0)
    status = "booked" if booked_count < int(session["capacity"]) else "waitlist"
    cur = conn.execute(
        "INSERT INTO class_bookings(session_id, member_id, status) VALUES (?, ?, ?)",
        (session_id, member_id, status),
    )
    audit(conn, user_id, "book_class", f"Hội viên #{member_id} đặt chỗ lớp #{session_id} ({status})")
    conn.commit()
    return {"id": int(cur.lastrowid), "session_id": session_id, "member_id": member_id, "status": status}


@_serialized
def cancel_class_booking(conn: sqlite3.Connection, booking_id: int, user_id: int | None = None) -> dict:
    booking_id = _parse_int(booking_id, "Không tìm thấy lượt đặt chỗ")
    row = conn.execute("SELECT * FROM class_bookings WHERE id = ?", (booking_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy lượt đặt chỗ")
    if _variant_key(row["status"]) == "cancelled":
        raise GymError("Lượt đặt chỗ đã hủy")
    was_booked = _variant_key(row["status"]) == "booked"
    session_id = _safe_id_or_none(row["session_id"])
    member_id = _safe_id_or_none(row["member_id"])
    conn.execute("UPDATE class_bookings SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (booking_id,))
    promoted = None
    if was_booked and session_id:
        session = get_class_session(conn, session_id)
        session_day = parse_date(str(session["starts_at"])[:10])
        waiting_rows = [
            item for item in conn.execute(
                "SELECT * FROM class_bookings ORDER BY id").fetchall()
            if _safe_id_or_none(item["session_id"]) == session_id
            and _variant_key(item["status"]) == "waitlist"
        ]
        for waiting in waiting_rows:
            waiting_member_id = _safe_id_or_none(waiting["member_id"])
            if not waiting_member_id:
                continue
            try:
                candidate = get_member(conn, waiting_member_id)
            except GymError:
                continue
            trial_covers = _trial_active(
                conn, waiting_member_id,
                candidate.get("trial_until"), session_day.isoformat())
            if candidate["is_locked"] or (active_subscription(conn, waiting_member_id, session_day) is None and not trial_covers):
                continue
            conn.execute("UPDATE class_bookings SET status = 'booked', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (waiting["id"],))
            promoted = waiting_member_id
            break
    audit(conn, user_id, "cancel_class_booking",
          f"Hủy đặt chỗ #{booking_id} lớp #{session_id} hội viên #{member_id}")
    conn.commit()
    return {"id": booking_id, "status": "cancelled", "promoted_member_id": promoted}

def _validate_product_name(name: object) -> str:
    # Gộp khoảng trắng thừa + chuẩn hóa tương thích: "Nước  suối",
    # "Nước suối" và dạng toàn giác là một sản phẩm ở dropdown bán
    # hàng, để hai dòng chỉ khác khoảng trắng/hoa thường/dạng chữ thì
    # lễ tân bán nhầm dòng khác giá/tồn.
    raw_name = _text_value(name, "Tên sản phẩm")
    _validate_visible_label(raw_name, "Tên sản phẩm")
    clean_name = " ".join(
        unicodedata.normalize("NFKC", raw_name).split())
    if not clean_name:
        raise GymError("Sản phẩm cần tên")
    if not any(ch.isalnum() for ch in clean_name):
        raise GymError("Tên sản phẩm không hợp lệ")
    if len(clean_name) > 100:
        raise GymError("Tên sản phẩm quá dài (tối đa 100 ký tự)")
    return clean_name


def _validate_product_values(
    name: object, price: int, stock: int, current: dict | None = None
) -> str:
    clean_name = _validate_product_name(name)
    # Tồn/giá hiện tại vượt trần nhập (hủy đơn hoàn kho qua trần, dữ liệu
    # cũ) vẫn sửa được tên/trường khác; chỉ chặn đặt giá trị mới vượt trần.
    price_cap_ok = current is not None and price == _safe_nonnegative_int(
        current["price_vnd"])
    stock_cap_ok = current is not None and stock == _safe_nonnegative_int(
        current["stock"])
    if price <= 0 or (price > 10**12 and not price_cap_ok):
        raise GymError("Giá bán phải lớn hơn 0 và không quá lớn")
    if stock < 0 or (stock > 10**6 and not stock_cap_ok):
        raise GymError("Tồn kho không được âm và không quá lớn")
    return clean_name


def _check_product_name_free(
    conn: sqlite3.Connection, name: str, exclude_id: int | None = None
) -> None:
    for row in conn.execute("SELECT * FROM products").fetchall():
        if _soft_deleted(row["deleted_at"]):
            continue
        if exclude_id is not None and _safe_id_or_none(row["id"]) == exclude_id:
            continue
        # Tên đời cũ chứa ký tự vô hình/BLOB: so nguyên văn thì tạo
        # trùng dòng trông giống hệt nhau khác giá/tồn. Tên chỉ ký
        # tự vô hình làm sạch thành rỗng, không khớp nhãn dự phòng
        # "Sản phẩm không tên" của sản phẩm thật (vòng 129).
        existing = _clean_visible_text(row["name"]).casefold()
        if existing and existing == name.casefold():
            raise GymError(
                "Đã có sản phẩm cùng tên, hãy sửa sản phẩm cũ thay vì tạo trùng"
            )


def _product_dict(row: sqlite3.Row | dict) -> dict:
    """Sản phẩm đời cũ qua API: is_active 'false' truthy nên vẫn bán
    được, 'yes'/2 bị lọc sắp hết hàng bỏ sót; giá/tồn/version dạng
    chữ toàn giác/nhóm nghìn hiện 0 hoặc làm JS so sánh trượt; tên
    chỉ ký tự vô hình hiện dòng trống ở bảng/dropdown."""
    item = dict(row)
    item["id"] = _safe_id_or_none(item.get("id")) or 0
    item["name"] = _visible_label_or(item.get("name"), "Sản phẩm không tên")
    item["price_vnd"] = _legacy_stored_int(item.get("price_vnd"))
    item["stock"] = _legacy_stored_int(item.get("stock"))
    item["is_active"] = _legacy_active_value(item.get("is_active"))
    # deleted_at 'false'/vô hình/BLOB rỗng chèn lúc app đang chạy là
    # chưa xóa như hội viên/gói; lọc IS NULL nguyên văn thì sản phẩm
    # thành ma: không bán/sửa/xóa được mà vẫn tạo trùng tên được.
    item["deleted_at"] = (
        _variant_text(item.get("deleted_at"))
        if _soft_deleted(item.get("deleted_at")) else None)
    if "version" in item:
        item["version"] = max(_safe_version(item.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in item:
            moment = _stored_moment(item.get(key))
            item[key] = (
                moment.strftime("%Y-%m-%d %H:%M:%S")
                if moment is not None
                else _variant_text(item.get(key)) or None)
    return item


def _product_next_version(conn: sqlite3.Connection, product_id: int) -> int:
    """Version kế tiếp của sản phẩm theo giá trị thô đã lưu.

    Version âm/rác đọc qua API thành 0; ghi tiếp 1 thì form cũ mở ở
    version 1 (trước khi version hỏng) lọt khóa lạc quan và ghi đè
    tồn vừa bán. Version không tin được ghi số mới ngẫu nhiên lớn
    như session_version tài khoản vòng 117 (vòng 129)."""
    row = conn.execute(
        "SELECT version FROM products WHERE id = ?",
        (product_id,)).fetchone()
    raw_version = row["version"] if row is not None else None
    if _safe_version(raw_version) < 0:
        return (1 << 40) + secrets.randbits(40)
    return _safe_version(raw_version) + 1


def _low_stock_products(conn: sqlite3.Connection) -> list[dict]:
    items = [
        item for item in (
            _product_dict(row) for row in conn.execute(
                "SELECT * FROM products").fetchall())
        if item["deleted_at"] is None
    ]
    items = [
        item for item in items
        if item["is_active"] and item["stock"] <= 5]
    items.sort(key=lambda item: (item["stock"], item["name"]))
    return items


@_serialized
def create_product(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    price = _parse_int(payload.get("price_vnd", 0), "Giá bán không hợp lệ")
    stock = _parse_int(payload.get("stock", 0), "Tồn kho không hợp lệ")
    name = _validate_product_values(payload.get("name", ""), price, stock)
    _check_product_name_free(conn, name)
    # is_active bị bỏ qua thì sản phẩm ngưng bán không mở lại được và tạo
    # mới gửi false vẫn bán bình thường.
    is_active = _bool_value(payload.get("is_active", True), "Trạng thái bán không hợp lệ")
    cur = conn.execute(
        "INSERT INTO products(name, price_vnd, stock, is_active) VALUES (?, ?, ?, ?)",
        (name, price, stock, is_active),
    )
    audit(conn, user_id, "create_product", f"{name}: {price:,}đ, tồn {stock}".replace(",", "."))
    result = get_product(conn, int(cur.lastrowid))
    conn.commit()
    return result


def get_product(conn: sqlite3.Connection, product_id: int) -> dict:
    # bool True == id 1: sửa/xóa sản phẩm bằng True là đụng sản phẩm #1 thật.
    product_id = _parse_int(product_id, "Không tìm thấy sản phẩm")
    row = conn.execute(
        "SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    if row is None or _soft_deleted(row["deleted_at"]):
        raise GymError("Không tìm thấy sản phẩm")
    return _product_dict(row)


def list_products(conn: sqlite3.Connection) -> list[dict]:
    items = [
        item for item in (
            _product_dict(row) for row in conn.execute(
                "SELECT * FROM products").fetchall())
        if item["deleted_at"] is None
    ]
    items.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    return items


@_serialized
def update_product(conn: sqlite3.Connection, product_id: int, payload: dict, user_id: int | None = None) -> dict:
    current = get_product(conn, product_id)
    # Form sửa mở từ trước khi quầy khác bán hàng giữ tồn cũ: lưu là
    # hàng đã bán sống lại. Khóa lạc quan như hội viên/gói/khuyến mại.
    _check_version(current, payload, "Sản phẩm")
    # Sửa từng phần: trường không gửi/gửi null giữ nguyên dòng gốc, kể
    # cả giá/tồn đời cũ dạng chữ — đổi tên thôi không được bị trường
    # rác khác chặn (như khuyến mại CK3), và null không xóa trường.
    if payload.get("price_vnd") is not None:
        price = _parse_int(payload["price_vnd"], "Giá bán không hợp lệ")
        # Form sửa luôn gửi lại giá/tồn đang thấy: giá cũ vượt trần
        # nhập giữ nguyên phải sửa được tên/tắt bán, chỉ chặn đặt
        # giá trị mới vượt trần (vòng 129, như _validate_product_values).
        if price <= 0 or (
                price > 10**12 and price != current["price_vnd"]):
            raise GymError("Giá bán phải lớn hơn 0 và không quá lớn")
    else:
        price = current["price_vnd"]
    if payload.get("stock") is not None:
        stock = _parse_int(payload["stock"], "Tồn kho không hợp lệ")
        if stock < 0 or (stock > 10**6 and stock != current["stock"]):
            raise GymError("Tồn kho không được âm và không quá lớn")
    else:
        stock = current["stock"]
    if payload.get("name") is not None:
        name = _validate_product_name(payload["name"])
        _check_product_name_free(conn, name, exclude_id=int(current["id"]))
    else:
        name = current["name"]
    is_active = (
        _bool_value(payload["is_active"], "Trạng thái bán không hợp lệ")
        if payload.get("is_active") is not None
        else _legacy_active_value(current["is_active"]))
    # version/tồn/giá biến thể: version = version + 1 trong SQL ép
    # chữ toàn giác thành 0 rồi +1, khóa lạc quan reset về 1. Ghi
    # giá trị đã chuẩn hóa +1 và xóa deleted_at 'false' còn sót.
    conn.execute(
        "UPDATE products SET name = ?, price_vnd = ?, stock = ?, is_active = ?, "
        "deleted_at = NULL, version = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (name, price, stock, is_active,
         _product_next_version(conn, int(current["id"])),
         current["id"]),
    )
    audit(
        conn, user_id, "update_product",
        f"{current['name']} -> {name}: {_safe_nonnegative_int(price):,}đ, "
        f"tồn {current['stock']} -> {stock}".replace(",", "."),
    )
    result = get_product(conn, current["id"])
    conn.commit()
    return result


@_serialized
def delete_product(conn: sqlite3.Connection, product_id: int, user_id: int | None = None) -> dict:
    product = get_product(conn, product_id)
    conn.execute(
        "UPDATE products SET deleted_at = CURRENT_TIMESTAMP, version = ? "
        "WHERE id = ?",
        (_product_next_version(conn, int(product["id"])), product["id"]))
    audit(conn, user_id, "delete_product", f"{product['name']} (tồn {product['stock']})")
    conn.commit()
    return {"id": product["id"], "deleted": True}


@_serialized
def create_sale(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    product = get_product(conn, _parse_int(payload.get("product_id"), "Sản phẩm không hợp lệ"))
    if not product["is_active"]:
        raise GymError("Sản phẩm đang ngừng bán")
    price_vnd = _safe_nonnegative_int(product["price_vnd"])
    stock = _safe_nonnegative_int(product["stock"])
    if price_vnd <= 0:
        # Giá cũ bằng 0/âm lọt qua dữ liệu đời trước: bán là trừ kho
        # miễn phí hoặc vỡ CHECK thành tiền, phải sửa giá trước.
        raise GymError("Giá sản phẩm không hợp lệ, sửa giá trước khi bán")
    if payload.get("expected_price_vnd") is not None:
        expected_price = _parse_int(
            payload.get("expected_price_vnd"), "Giá sản phẩm không hợp lệ")
        if expected_price != price_vnd:
            raise GymError(
                "Giá sản phẩm vừa thay đổi, bấm Làm mới rồi bán lại")
    quantity = _parse_int(payload.get("quantity", 1), "Số lượng bán không hợp lệ")
    # Phương thức biến thể hoa/toàn giác/zero-width là cùng tiền mặt/
    # chuyển khoản như thu tiền hóa đơn vòng 98, không từ chối oan.
    method = _canonical_method(
        _text_value(payload.get("method", "cash"), "Phương thức thanh toán"))
    if quantity < 1 or quantity > 10**6:
        raise GymError("Số lượng bán không hợp lệ")
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán không hợp lệ")
    if stock < quantity:
        raise GymError(f"Sản phẩm chỉ còn {stock} trong kho")
    raw_member_id = payload.get("member_id")
    member_id = None
    if raw_member_id not in (None, ""):
        # False/0 không phải khách lẻ: ép thành None là bán mất tên
        # hội viên lặng lẽ, lịch sử mua hàng không còn đối chiếu được.
        member_id = _parse_int(raw_member_id, "Hội viên không hợp lệ")
        get_member(conn, member_id)
    total = price_vnd * quantity
    if total > 10**15:
        # Thành tiền khổng lồ vỡ OverflowError SQLite SAU khi đã trừ kho,
        # tồn kho đã trừ lén được commit sau đó ghi mất hàng. Chặn trước.
        raise GymError("Thành tiền bán hàng quá lớn")
    # Trừ kho trong khóa ghi + BEGIN IMMEDIATE của @_serialized: đọc
    # tồn đã chuẩn hóa rồi ghi tồn mới, không để SQL ép tồn chữ toàn
    # giác/nhóm nghìn thành âm. Hai quầy cùng bán vẫn chỉ một lượt
    # trừ được vì lượt sau đọc lại tồn sau khi lượt trước commit.
    conn.execute(
        "UPDATE products SET stock = ?, deleted_at = NULL, version = ?, "
        "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (stock - quantity,
         _product_next_version(conn, int(product["id"])), product["id"]),
    )
    try:
        cur = conn.execute(
            "INSERT INTO sales(product_id, member_id, quantity, product_name_snapshot, total_vnd, method, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (product["id"], member_id, quantity, product["name"], total, method, user_id),
        )
    except Exception:
        conn.rollback()
        raise
    if user_id is not None:
        audit(conn, user_id, "create_sale", f"Bán {quantity}x {product['name']} {total:,}đ".replace(",", "."))
    conn.commit()
    return {"id": int(cur.lastrowid), "product_id": product["id"], "member_id": member_id, "quantity": quantity, "total_vnd": total, "method": method}


@_serialized
def delete_payment(conn: sqlite3.Connection, payment_id: int, user_id: int | None = None) -> dict:
    # bool True == id 1: xóa phiếu thu bằng True là xóa nhầm phiếu #1 thật.
    payment_id = _parse_int(payment_id, "Không tìm thấy giao dịch thanh toán")
    row = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy giao dịch thanh toán")
    payment = _normalize_payment_data(dict(row))
    invoice_id = payment.get("invoice_id")
    invoice_row = (
        conn.execute("SELECT * FROM invoices WHERE id = ?",
                     (invoice_id,)).fetchone()
        if invoice_id else None)
    invoice = (
        _normalize_invoice_data(dict(invoice_row), _invoice_ledger(conn))
        if invoice_row is not None else None)
    if invoice is not None and _invoice_cancelled(invoice["status"]):
        # Hoàn tiền lúc hủy gói đã tính trên phiếu thu này: xóa phiếu thì
        # doanh thu còn khoản hoàn trừ một mình, lợi nhuận âm oan.
        raise GymError("Hóa đơn đã hủy, không xóa phiếu thu được")
    if invoice is not None and any(
            _safe_id_or_none(refund["invoice_id"]) == invoice_id
            and _legacy_stored_int(refund["amount_vnd"]) > 0
            for refund in conn.execute(
                "SELECT invoice_id, amount_vnd FROM refunds").fetchall()):
        # Hóa đơn chưa hủy hẳn nhưng đã có hoàn tiền (hủy một phần đời
        # cũ/hoàn tay): xóa phiếu thu thì khoản hoàn trừ một mình vào
        # doanh thu âm và paid_vnd tính lại không trừ hoàn tiền nữa.
        raise GymError("Hóa đơn đã có hoàn tiền, không xóa phiếu thu được")
    conn.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
    if invoice is not None and not _invoice_cancelled(invoice["status"]):
        paid = _invoice_ledger(conn).get(invoice_id, (0, None))[0]
        net = invoice["total_vnd"] - invoice["discount_vnd"]
        status = "paid" if paid >= net else "partial" if paid > 0 else "unpaid"
        conn.execute(
            "UPDATE invoices SET paid_vnd = ?, status = ? WHERE id = ?",
            (paid, status, invoice_id))
    # Nhật ký giữ snapshot hóa đơn/hội viên: chỉ ghi mã phiếu + số tiền
    # thì xóa xong không biết khoản của ai, hóa đơn nào đã biến mất.
    invoice_label = ""
    if invoice is not None:
        member_row = conn.execute(
            "SELECT full_name FROM members WHERE id = ?",
            (invoice.get("member_id"),),
        ).fetchone()
        member_name = _clean_visible_text(
            member_row["full_name"] if member_row else "")
        invoice_label = f" hóa đơn {invoice['code']} của {member_name}"
    audit(
        conn, user_id, "delete_payment",
        f"Xóa giao dịch thanh toán #{payment_id}{invoice_label}"
        f" số tiền {payment['amount_vnd']:,}đ".replace(",", "."),
    )
    conn.commit()
    return {"deleted": True, "id": payment_id}


@_serialized
def cancel_sale(conn: sqlite3.Connection, sale_id: int, user_id: int | None = None) -> dict:
    # Khóa ghi: 2 quầy cùng hủy 1 đơn thì chỉ 1 lượt hoàn kho, lượt còn
    # lại báo không tìm thấy thay vì hoàn kho gấp đôi/gấp nhiều lần.
    sale_id = _parse_int(sale_id, "Không tìm thấy hóa đơn bán hàng")
    row = conn.execute("SELECT * FROM sales WHERE id = ?", (sale_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn bán hàng")
    # Mã sản phẩm đời cũ BLOB/toàn giác chưa mở lại DB: tra nguyên văn
    # không thấy sản phẩm, hủy đơn xóa mất lượt bán mà không hoàn kho.
    product_id = _safe_id_or_none(row["product_id"])
    product_row = conn.execute(
        "SELECT * FROM products WHERE id = ?",
        (product_id,),
    ).fetchone() if product_id is not None else None
    product = _product_dict(product_row) if product_row is not None else None
    # Số lượng/thành tiền đời cũ dạng chữ toàn giác: int() thẳng vỡ
    # thô sau khi đã hoàn kho một phần. Số lượng rác/âm/0 chèn lúc
    # app đang chạy về 1 như migration mở DB (CHECK quantity > 0):
    # đơn bán thật ít nhất 1, hủy mà hoàn 0 là mất hàng (vòng 129).
    quantity = max(_legacy_stored_int(row["quantity"]), 1)
    total_vnd = _legacy_stored_int(row["total_vnd"])
    restored = ""
    merge_target = None

    def name_key(value: object) -> str:
        # Tên chỉ ký tự vô hình làm sạch thành rỗng: không dùng nhãn
        # dự phòng hiển thị làm khóa gộp tồn sang sản phẩm khác
        # mang đúng tên "Sản phẩm không tên" (vòng 129).
        return _clean_visible_text(value).casefold()

    if product and product["deleted_at"] is not None:
        # Đã tạo lại sản phẩm cùng tên sau khi xóa dòng cũ: khôi phục
        # dòng cũ là hai sản phẩm trùng tên khác giá/tồn cùng bán.
        # Hoàn kho gộp vào dòng đang dùng, dòng cũ giữ nguyên đã xóa.
        # Tên toàn giác/chứa ký tự vô hình là cùng một sản phẩm; dòng
        # đang bán thật ('yes'/2) thắng dòng ngưng bán đời cũ 'false'
        # (sắp xếp SQL is_active DESC đặt TEXT 'false' lên đầu).
        wanted = name_key(product_row["name"])
        candidates = [
            candidate for raw_candidate in conn.execute(
                "SELECT * FROM products").fetchall()
            if wanted
            and name_key(raw_candidate["name"]) == wanted
            for candidate in (_product_dict(raw_candidate),)
            if candidate["deleted_at"] is None
            and candidate["id"] != product_id
        ]
        candidates.sort(key=lambda candidate: (
            -candidate["is_active"], candidate["id"]))
        merge_target = candidates[0] if candidates else None
    if merge_target is not None:
        # Tồn đời cũ dạng chữ toàn giác: stock = stock + ? trong SQL
        # ép chữ lạ thành 0 rồi cộng, mất tồn hiện có.
        conn.execute(
            "UPDATE products SET stock = ?, deleted_at = NULL, version = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (merge_target["stock"] + quantity,
             _product_next_version(conn, int(merge_target["id"])),
             merge_target["id"]),
        )
        restored = " (gộp tồn vào sản phẩm cùng tên đang dùng)"
    elif product is not None:
        # Sản phẩm đã xóa mềm sau khi bán: hoàn kho vào dòng đã xóa thì
        # hàng biến mất khỏi mọi danh sách. Khôi phục cùng lúc hoàn kho.
        conn.execute(
            "UPDATE products SET stock = ?, deleted_at = NULL, version = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (product["stock"] + quantity,
             _product_next_version(conn, int(product_id)),
             product_id),
        )
        restored = (
            " (khôi phục sản phẩm đã xóa)"
            if product["deleted_at"] is not None else "")
    conn.execute("DELETE FROM sales WHERE id = ?", (sale_id,))
    product_name = (
        _clean_visible_text(row["product_name_snapshot"])
        or _clean_visible_text(product["name"] if product else "")
        or "Sản phẩm đã xóa"
    )
    audit(
        conn, user_id, "cancel_sale",
        f"Hủy bán hàng #{sale_id} {product_name} x{quantity} "
        f"{total_vnd:,}đ, hoàn {quantity} vào kho{restored}".replace(",", "."),
    )
    conn.commit()
    return {"deleted": True, "id": sale_id}


def _sale_rows(rows: list[sqlite3.Row | dict]) -> list[dict]:
    """Đơn bán đời cũ qua API: mã liên kết/số lượng/thành tiền dạng
    BLOB/toàn giác làm JSON vỡ bytes và JS so sánh trượt; snapshot
    chỉ ký tự vô hình thắng tên sản phẩm thật thành dòng trống;
    phương thức/giờ/mã hội viên biến thể hiện nguyên văn."""
    data = rows_to_dicts(rows)  # type: ignore[arg-type]
    for item in data:
        for id_key in ("id", "product_id", "member_id", "created_by"):
            if id_key in item:
                value = _safe_id_or_none(item.get(id_key))
                item[id_key] = value if value and value > 0 else None
        # Số lượng rác/âm/0 hiện x1 như migration/hủy đơn vòng 129,
        # không hiện đơn bán x0.
        item["quantity"] = max(_legacy_stored_int(item.get("quantity")), 1)
        item["total_vnd"] = _legacy_stored_int(item.get("total_vnd"))
        item["method"] = _canonical_method(item.get("method"))
        item["product_name"] = (
            _clean_visible_text(item.get("product_name_snapshot"))
            or _clean_visible_text(item.pop("product_current_name", None))
            or "Sản phẩm đã xóa")
        item["product_name_snapshot"] = _clean_visible_text(
            item.get("product_name_snapshot")) or None
        if "member_name" in item and item.get("member_name") is not None:
            item["member_name"] = _visible_label_or(
                item.get("member_name"), "Hội viên không tên")
        if "member_code" in item:
            item["member_code"] = _clean_visible_text(
                item.get("member_code")) or None
        if "member_avatar" in item:
            item["member_avatar"] = _variant_text(
                item.get("member_avatar")) or None
        if "member_deleted" in item:
            item["member_deleted"] = _soft_deleted(
                item.get("member_deleted"))
        if "created_at" in item:
            moment = _stored_moment(item.get("created_at"))
            item["created_at"] = (
                moment.strftime("%Y-%m-%d %H:%M:%S")
                if moment is not None
                else _variant_text(item.get("created_at")) or None)
    return data


def _enrich_sale_rows(
    conn: sqlite3.Connection, rows: list[sqlite3.Row | dict]
) -> list[dict]:
    """Tên sản phẩm/hội viên của đơn bán tra theo mã đã chuẩn hóa:
    JOIN SQL nguyên văn mất tên khi product_id/member_id đời cũ là
    BLOB/toàn giác chèn lúc app đang chạy, deleted_at 'false' còn
    bị coi hội viên đã xóa."""
    data = rows_to_dicts(rows)  # type: ignore[arg-type]
    if not data:
        return []
    product_ids = sorted({
        value for item in data
        if (value := _safe_id_or_none(item.get("product_id")))
        and value > 0})
    member_ids = sorted({
        value for item in data
        if (value := _safe_id_or_none(item.get("member_id")))
        and value > 0})
    products = {}
    if product_ids:
        marks = ",".join("?" for _ in product_ids)
        products = {
            item["id"]: item for item in (
                _product_dict(row) for row in conn.execute(
                    f"SELECT * FROM products WHERE id IN ({marks})",
                    product_ids).fetchall())
            if item["id"]
        }
    members = {}
    if member_ids:
        marks = ",".join("?" for _ in member_ids)
        for row in conn.execute(
                "SELECT id, full_name, code, avatar_path, deleted_at"
                f" FROM members WHERE id IN ({marks})",
                member_ids).fetchall():
            member_id = _safe_id_or_none(row["id"])
            if member_id:
                members[member_id] = row
    for item in data:
        product = products.get(_safe_id_or_none(item.get("product_id")))
        if product is not None:
            item["product_current_name"] = product["name"]
        member = members.get(_safe_id_or_none(item.get("member_id")))
        if member is not None:
            item["member_name"] = member["full_name"]
            item["member_code"] = member["code"]
            item["member_avatar"] = member["avatar_path"]
            item["member_deleted"] = _soft_deleted(member["deleted_at"])
        elif "member_deleted" not in item:
            item["member_deleted"] = False
    return _sale_rows(data)


@_read_snapshot
def list_sales(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM sales ORDER BY id DESC LIMIT 100").fetchall()
    return _enrich_sale_rows(conn, rows)


@_serialized
def add_measurement(conn: sqlite3.Connection, member_id: int, payload: dict, user_id: int | None = None) -> dict:
    get_member(conn, member_id)
    measured_day = parse_date(
        _text_value(payload.get("measured_on"), "Ngày đo") or today().isoformat())
    if measured_day < date(2000, 1, 1):
        raise GymError("Ngày đo không hợp lệ")
    if measured_day > today():
        raise GymError("Ngày đo không được ở tương lai")
    # Lưu dạng ISO duy nhất: dạng "20261209" parse được nhưng lưu nguyên
    # thì sắp xếp/hiển thị lịch sử chỉ số lệch với các dòng còn lại.
    measured_on = measured_day.isoformat()
    weight = payload.get("weight_kg")
    height = payload.get("height_cm")
    body_fat = payload.get("body_fat_percent")
    if weight in ("", None) and height in ("", None) and body_fat in ("", None):
        raise GymError("Cần nhập ít nhất một chỉ số")
    note = _text_value(payload.get("note", ""), "Ghi chú")
    if len(note) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS for ch in note):
        raise GymError("Ghi chú không hợp lệ")
    def _measurement_number(label: str, value: object) -> float:
        # float() nhận cả "1_0" (=10), "1e2" (=100), "nan"/"inf": chỉ số
        # gõ tay chỉ nhận thập phân thường, phẩy thập phân kiểu Việt
        # ("70,5") đổi thành chấm.
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise GymError(f"{label} không hợp lệ")
        if isinstance(value, str):
            text = unicodedata.normalize("NFKC", value).strip()
            if not re.fullmatch(
                    r"([0-9]+([.,][0-9]*)?|[.,][0-9]+)", text):
                raise GymError(f"{label} không hợp lệ")
            return float(text.replace(",", "."))
        return float(value)

    parsed: dict[str, float | None] = {}
    for key, label, value, floor, cap in (
        ("weight_kg", "Cân nặng", weight, 1, 500),
        ("height_cm", "Chiều cao", height, 50, 300),
        ("body_fat_percent", "Mỡ cơ thể", body_fat, 0, 100),
    ):
        if value in ("", None):
            parsed[key] = None
            continue
        num = _measurement_number(label, value)
        if not math.isfinite(num) or num < floor or num <= 0 or num > cap:
            raise GymError(f"{label} không hợp lệ")
        parsed[key] = num
    cur = conn.execute(
        "INSERT INTO member_measurements(member_id, measured_on, weight_kg, height_cm, body_fat_percent, note) VALUES (?, ?, ?, ?, ?, ?)",
        (member_id, measured_on, parsed["weight_kg"], parsed["height_cm"], parsed["body_fat_percent"], note),
    )
    audit(conn, user_id, "add_measurement", f"Nhập chỉ số hội viên #{member_id} ngày {measured_on}")
    conn.commit()
    return {"id": int(cur.lastrowid), "member_id": member_id}


def list_measurements(conn: sqlite3.Connection, member_id: int) -> list[dict]:
    if isinstance(member_id, bool) or not isinstance(member_id, int) or abs(member_id) > 10**15:
        raise GymError("Không tìm thấy hội viên")
    rows = [
        row for row in conn.execute(
            "SELECT * FROM member_measurements").fetchall()
        if _safe_id_or_none(row["member_id"]) == member_id
    ]
    data = rows_to_dicts(rows)
    for item in data:
        item["member_id"] = member_id
        # Chỉ số đời cũ dạng chữ rác/inf/âm: float() vỡ hoặc BMI vô lý
        # (inf/âm) làm sập hồ sơ. Số không hợp lệ hiện trống, BMI trống.
        for key, floor, cap in (("weight_kg", 1, 500), ("height_cm", 50, 300),
                                ("body_fat_percent", 0, 100)):
            raw = item.get(key)
            if isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw).decode("utf-8", errors="ignore")
            if isinstance(raw, str):
                raw = unicodedata.normalize("NFKC", raw).strip().replace(
                    ",", ".")
                if not re.fullmatch(
                        r"([0-9]+(\.[0-9]*)?|\.[0-9]+)", raw):
                    raw = None
            try:
                num = float(raw) if raw is not None else None
            except (TypeError, ValueError):
                num = None
            item[key] = num if num is not None and math.isfinite(num) \
                and floor <= num <= cap and num > 0 else None
        if item.get("weight_kg") and item.get("height_cm"):
            item["bmi"] = round(item["weight_kg"] / ((item["height_cm"] / 100) ** 2), 1)
        else:
            item["bmi"] = None
        raw_note = item.get("note")
        if isinstance(raw_note, (bytes, bytearray)):
            raw_note = bytes(raw_note).decode("utf-8", errors="ignore")
        item["note"] = "".join(
            ch for ch in unicodedata.normalize(
                "NFKC", str(raw_note or ""))
            if unicodedata.category(ch) not in ("Cf", "Cs")
            and (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127)
        measured = _safe_parse_date(item.get("measured_on"))
        if measured is not None:
            item["measured_on"] = measured.isoformat()
        if "created_at" in item:
            item["created_at"] = (
                _canonical_utc_text(item.get("created_at")) or None)
    # Ngày đo rác/tương lai đời cũ xếp đầu theo chuỗi làm hồ sơ hiện
    # chỉ số "mới nhất" sai và chênh lệch cân nặng lệch: dòng hợp lệ
    # tới hôm nay trước, mới nhất trước; trần 100 dòng như các mục
    # hồ sơ khác để lịch sử dài không phình payload.
    def sort_key(item: dict):
        measured = _safe_parse_date(item.get("measured_on"))
        valid = measured is not None and measured <= today()
        return (0 if valid else 1,
                -(measured.toordinal() if measured else 0),
                -int(item.get("id") or 0))
    data.sort(key=sort_key)
    return data[:100]
