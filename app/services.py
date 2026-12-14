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


# Filler vô hình (Hangul filler/braille blank, vòng 219): hiện như
# khoảng trắng nên mã/trạng thái/khóa chèn filler trông giống hệt bản
# thường mà so nguyên văn coi là khác (vòng 220, đường quét mặt).
_FILLER_MARKS = {"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"}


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
    # Chữ số thập phân Unicode khác (Ả Rập ٠٩٠...) về ASCII như
    # normalize_phone: gõ SĐT dạng đó phải khớp số lưu dạng thường.
    digit_text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in unicodedata.normalize("NFKC", str(text or "")))
    decomposed = unicodedata.normalize("NFD", digit_text)
    stripped = "".join(
        ch for ch in decomposed
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in {"Mn", "Me", "Cf"}
        and (ord(ch) >= 32 or ch.isspace()) and ord(ch) != 127)
    replacements = {
        "đ": "d", "Đ": "d", "ß": "ss", "ẞ": "ss", "æ": "ae",
        "Æ": "ae", "œ": "oe", "Œ": "oe", "ø": "o", "Ø": "o",
        "ł": "l", "Ł": "l", "þ": "th", "Þ": "th", "ð": "d",
        "Ð": "d", "ŋ": "n", "Ŋ": "n",
        # Chữ Latinh gạch/i không chấm không tách dấu bằng NFD:
        # Işık/Ħenrik/Ŧom gõ isik/henrik/tom phải ra đúng người.
        "ı": "i", "ħ": "h", "Ħ": "h", "ŧ": "t", "Ŧ": "t",
        "ƒ": "f", "ɍ": "r", "ƀ": "b", "ƚ": "l", "ƭ": "t",
        "ĸ": "k",
        # Chữ móc/gạch khác cũng không tách dấu bằng NFD: Ǥan/Ɗuc/
        # Ɓao/Ƴen/Ƶa gõ gan/duc/bao/yen/za phải ra đúng người.
        "ǥ": "g", "Ǥ": "g", "ɗ": "d", "Ɗ": "d", "ɓ": "b",
        "Ɓ": "b", "ƴ": "y", "Ƴ": "y", "ƶ": "z", "Ƶ": "z",
        "ɖ": "d", "ʈ": "t", "ɲ": "n", "ƙ": "k", "ʂ": "s",
        "ʐ": "z", "ɕ": "c", "ʑ": "z", "ⱦ": "t", "Ʀ": "r",
        "Ƨ": "s", "ƨ": "s", "Ʊ": "u", "ʊ": "u", "Ʋ": "v",
        "ʋ": "v",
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
    # Chỉ mã mặt enrolled mới nhất của mỗi hội viên là mã đang sống
    # (như hồ sơ hiện): dòng enrolled cũ còn sót đời trước tìm ra
    # người bằng mã đã đổi, trong khi quét mã cũ không còn nhận.
    face_codes = {
        member_id: [external]
        for member_id, external in _canonical_enrolled_face_codes(conn).items()
        if external
    }
    haystacks: dict[int, str] = {}
    for row in conn.execute(
        "SELECT id, full_name, phone, code, email, deleted_at FROM members"
    ).fetchall():
        if not include_deleted and _soft_deleted(row["deleted_at"]):
            continue
        # SĐT đời cũ dạng +84 có dấu cách (trùng số nên migration giữ
        # nguyên) vẫn phải tìm được bằng dạng 090... như SĐT đã chuẩn hóa.
        display_code = _member_display_code(row["id"], row["code"])
        display_name = (
            _clean_member_label(row["full_name"])
            or f"Hội viên {display_code}")
        parts = [display_name, row["phone"],
                 normalize_phone(row["phone"] or ""), display_code,
                 row["email"] or ""]
        parts.extend(face_codes.get(int(row["id"]), []))
        stripped_parts = [_strip_diacritics(part) for part in parts]
        # Mã/tên có dấu gạch (HV-001, Jean-Luc) gõ liền (hv001,
        # jeanluc) hoặc gạch dưới/chấm/gạch chéo (HV_001, HV.001,
        # HV/001), tên có dấu nháy (O'Brien gõ obrien) vẫn là cùng
        # người: thêm dạng gọn bỏ khoảng
        # trắng/gạch của từng phần riêng, không gộp xuyên trường để
        # tránh khớp oan qua ranh giới trường.
        compact_parts = [
            re.sub(r"[\s\-_./'’`#:;,()]+", "", part)
            for part in stripped_parts]
        stripped_parts.extend(compact_parts)
        haystacks[int(row["id"])] = " ".join(stripped_parts)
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
    # Mã ngăn gạch ngang/gạch chéo (hv-2, hv/2) là một mã, không phải
    # hai từ rời: tách thành "hv" + "2" thì hội viên HV0001 có số 2
    # trong SĐT cũng khớp oan. Gộp chữ-số ngăn bởi -// thành một
    # token mã để so theo giá trị số như dạng gõ liền hv2; tên ngăn
    # gạch (jean-luc) là chữ-chữ nên không bị gộp. Dấu ngăn khác
    # (hv:2, hv#2, hv;2, hv,2, hv(2), hv[2]) cũng là một mã như vậy
    # (vòng 211), tên ngăn dấu câu (nguyen:duc) vẫn là hai từ.
    # Dấu ngăn còn lại (hv=2, hv~2, hv*2, hv&2, hv!2, hv?2, hv\\2,
    # hv+2, hv$2, hv'2, gạch dài/chấm giữa dán từ Word hv–2/hv·2)
    # cũng là một mã như vậy (vòng 226); không gộp khi sau số là @
    # để email alias an+2@gmail.com vẫn khớp nguyên văn.
    stripped_query = re.sub(
        r"\b([a-z]+)[-/:#;,|()\[\]{}<>=~*&!?\\$^`'\"+\u2013\u2014\u00b7\u2022\u2011]+([0-9]+)\b(?![@])",
        r"\1\2", _strip_diacritics(query))
    raw_tokens = re.findall(
        r"[a-z0-9@._%+]+|[^\W\d_]+", stripped_query, re.UNICODE)
    tokens = [token.strip("@.-") for token in raw_tokens]
    tokens = [token for token in tokens if token]
    if not tokens:
        # Truy vấn chỉ gồm dấu câu ("\", "-") vẫn tìm nguyên văn trong tên.
        literal = stripped_query.strip()
        return bool(literal) and literal in haystack
    query_digits = normalize_phone(query)
    phone_query = len(query_digits) >= 9 and query_digits in haystack

    def token_matches(token: str) -> bool:
        if token in haystack:
            return True
        # Mã gõ gạch dưới/chấm (HV_001, HV.001) khớp mã lưu gạch ngang
        # (HV-001) qua dạng gọn trong haystack.
        compact_token = re.sub(r"[._]+", "", token)
        if len(compact_token) >= 2 and compact_token in haystack:
            return True
        # Mã gõ liền bỏ số 0 đầu (hv1/hv001 so với mã lưu HV0001):
        # so theo chữ cái + giá trị số, không theo chuỗi con, để
        # "hv1" không khớp oan SĐT "0901234567" hay mã HV0002. Mã
        # ngăn bằng dấu chấm (hv.001) xét trên dạng đã bỏ dấu chấm.
        code_match = re.fullmatch(r"([a-z]+)0*([0-9]+)", compact_token)
        if code_match:
            letters, number = code_match.group(1), int(code_match.group(2))
            for found in re.finditer(r"([a-z]+)0*([0-9]+)", haystack):
                if (found.group(1) == letters
                        and int(found.group(2)) == number):
                    return True
        # SĐT gõ chấm/gạch dưới/gạch chéo nhóm số (0901.234.567,
        # 0901_234_567, 0901/234/567) là cách gõ quen thuộc: token
        # chứa dấu ngăn không nằm nguyên văn trong haystack nên phải
        # so theo dãy số đã chuẩn hóa như dạng dấu cách/gạch.
        if re.fullmatch(r"\+?[0-9][0-9._/()\-]*", token):
            digits = normalize_phone(token)
            if len(digits) >= 4 and digits in haystack:
                return True
        # "+84901234567"/"+84" đứng riêng: đổi về dạng 0... để khớp SĐT.
        if token.startswith("+84") and token[3:].isdigit():
            # +84 kèm số 0 đầu (+840901234567) là cùng số với 0901234567.
            return normalize_phone(token) in haystack
        # 0084 tách riêng bằng dấu cách/gạch/ngoặc là cùng đầu số
        # quốc tế với +84: normalize_phone cả truy vấn đã khớp SĐT
        # trong haystack nhưng token 0084 nguyên văn không nằm đó.
        if token in {"+84", "84", "0084"} and phone_query:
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
    # Dấu tổ hợp chèn vào ngày (2026-12-12\u0301, De\u0301c) là cùng
    # ngày với dạng thường như trạng thái vòng 215: NFKC gộp dấu vào
    # chữ/số đứng trước nên phải tách NFD rồi bỏ Mn/Me, không thì
    # hạn gói dạng đó thành ngày rác, gói mất hiệu lực. Dấu ngăn
    # gạch dài/chấm giữa dán từ Word (12–12–2026, 12·12·2026) cũng
    # là dấu ngăn ngày như gạch thường (vòng 216).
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
    thành giờ 73 rồi loại ở mọi đường; tách theo dấu ':' thì giờ là
    phần trước dấu đầu tiên, còn dạng dính số thì độ dài lẻ là giờ
    1 chữ số, độ dài chẵn là giờ 2 chữ số."""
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


def _has_invalid_offset(text: str) -> bool:
    return bool(re.search(
        r"([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", text)
    ) and _offset_delta(text) is None


_ENGLISH_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_ENGLISH_MONTH_PATTERN = (
    r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|"
    r"Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t\.?|tember)?|Oct(?:ober)?|"
    r"Nov(?:ember)?|Dec(?:ember)?)")

# Tên múi không mơ hồ như đường SePay đã nhận (vòng 182/197): máy quét/
# bảng tính ghi EST/JST/WIB... mà đường sự kiện/hồ sơ không đọc thì lượt
# quét mất giờ thật. BST/IST mơ hồ nhiều nước nên không đoán.
# Offset tinh bang phut: NPT +05:45/ACST +09:30 khong tron gio.
# Ten mui con lai SePay da nhan vong 212 (MSK/TRT/EAT/SAST/WET/WEST/
# PKT/NPT/AWST/ACST/AEST/AEDT/NZST/NZDT/AKST/AKDT/HST): duong quet/
# ho so chua nhan thi luot quet kem ten mui do mat gio that.
_ZONE_NAME_OFFSETS = {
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
_ZONE_NAME_PATTERN = (
    r"(?:CEST|CET|EEST|EET|EST|EDT|CST|CDT|MST|MDT|PST|PDT|"
    r"WITA|WIB|WIT|SGT|HKT|JST|KST|WEST|WET|SAST|MSK|TRT|EAT|"
    r"PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST)")


def _strip_weekday_prefix(text: str) -> str:
    """Tien to thu trong tuan (Wed,/Wednesday/Wed, Thu Tu/Chu Nhat/T4)
    khong mang ngay/gio: bang tinh/may quet ghi kem thi ho so/SePay
    tra rac, migration doc ISO kem thu thanh UTC con runtime doc gio
    tuong. Bo tien to roi doc nhu dang khong thu (gio tuong)."""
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
    """Ngày tuần ISO thuần '2026-W50-3'/'2026W503' -> ngày thật.

    Migration từng đọc qua fromisoformat thành nửa đêm UTC còn runtime
    không đọc: bản ghi chèn lúc app đang chạy biến mất, mở lại app mới
    hiện và lệch chuẩn nửa đêm địa phương của ngày thuần."""
    match = re.fullmatch(r"(\d{4})-?[Ww](\d{2})(?:-?(\d))?", text)
    if not match:
        return None
    try:
        return date.fromisocalendar(
            int(match.group(1)), int(match.group(2)),
            int(match.group(3) or 1))
    except ValueError:
        return None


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
        text = _clean_datetime_text(value)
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
    tiền tố 'ngày') về ISO. Tiền tố 'ngày' cũng bỏ để ngày tên tháng
    tiếng Anh sau nó ('ngày 09 Dec 2026') đọc được như dạng không
    tiền tố. Chỉ nhận đủ ngày/tháng/năm 4 chữ số: thiếu ngày, năm
    2 chữ số vẫn là rác, không tự đoán."""
    text = re.sub(r"^(?:ng[aà]y)\s+", "", text, flags=re.IGNORECASE)
    return re.sub(
        r"^(\d{1,2})\s+th[aá]ng\s+(\d{1,2})\s+n[aă]m\s+(\d{4})\b",
        lambda m: (
            f"{int(m.group(3)):04d}-{int(m.group(2)):02d}-"
            f"{int(m.group(1)):02d}"),
        text, flags=re.IGNORECASE)


def _month_name_to_iso(text: str) -> str:
    """Tên tháng tiếng Anh ('09 Dec 2026', 'Dec 09, 2026', cả viết
    tắt 'Sept.'/'Sept') về ISO để strptime %b không kén dạng.

    Ngày thứ tự ('9th Dec 2026'/'Dec 9th, 2026', SePay đã nhận từ
    vòng 197) và tên tháng gạch nối/chéo/chấm ('09-Dec-2026',
    '09/Dec/2026', '2026-Dec-09') cũng là cùng ngày: không đổi thì
    ngày sinh/giờ quét dạng đó mất khỏi hồ sơ/lịch sử."""
    sep = r"[\s\-/.,]+"
    text = re.sub(
        rf"^(\d{{1,2}})(?:st|nd|rd|th)?{sep}{_ENGLISH_MONTH_PATTERN}"
        rf"{sep}(\d{{4}})\b",
        lambda m: (
            f"{m.group(3)}-"
            f"{_ENGLISH_MONTH_NAMES[m.group(2)[:3].lower()]:02d}-"
            f"{int(m.group(1)):02d}"),
        text, flags=re.IGNORECASE)
    text = re.sub(
        rf"^{_ENGLISH_MONTH_PATTERN}{sep}(\d{{1,2}})(?:st|nd|rd|th)?"
        rf"{sep}(\d{{4}})\b",
        lambda m: (
            f"{m.group(3)}-"
            f"{_ENGLISH_MONTH_NAMES[m.group(1)[:3].lower()]:02d}-"
            f"{int(m.group(2)):02d}"),
        text, flags=re.IGNORECASE)
    return re.sub(
        rf"^(\d{{4}}){sep}{_ENGLISH_MONTH_PATTERN}{sep}"
        rf"(\d{{1,2}})(?:st|nd|rd|th)?\b",
        lambda m: (
            f"{m.group(1)}-"
            f"{_ENGLISH_MONTH_NAMES[m.group(2)[:3].lower()]:02d}-"
            f"{int(m.group(3)):02d}"),
        text, flags=re.IGNORECASE)


def _safe_parse_date(value: object) -> date | None:
    """Ngày thuần ISO thật trong DB; dạng rác đời cũ trả None thay vì
    để so chuỗi biến '9999-99-99' thành hạn vô hạn hoặc làm sập trang."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, float):
        return _epoch_date_value(value)
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    text = _clean_datetime_text(value)
    week_day = _iso_week_date(text)
    if week_day is not None:
        return week_day
    ordinal_day = _iso_ordinal_date(text)
    if ordinal_day is not None:
        return ordinal_day
    epoch_day = _epoch_date_value(value)
    if epoch_day is not None:
        return epoch_day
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


def _member_date_value(value: object) -> date | None:
    """Ngày hồ sơ (sinh/tập thử/đo) dạng Việt, kèm giờ thật hoặc tên
    tháng là cùng một ngày với ISO: chỉ nhận ISO thì nhập tay
    09/12/1990 bị từ chối, còn dữ liệu cũ dạng đó mất khỏi sinh nhật
    tổng quan và hạn tập thử."""
    parsed = _safe_parse_date(value)
    if parsed is not None:
        return parsed
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    if not isinstance(value, str):
        return None
    text = _strip_weekday_prefix(_clean_datetime_text(value))
    # Chu thich IANA (Asia/Bangkok) mang mui that: doi thanh hau to
    # truoc khi bo chu thich khong so, khong thi mat mui (vong 229).
    text = re.sub(
        r"\s*\((" + _IANA_ZONE_PATTERN + r")\)\s*$", r" \1", text)
    # Chu thich cuoi khong so (UTC)/(MSK) nhu event/SePay da bo:
    # ho so tra None thi ngay sinh/han kem chu thich mat khoi ho so.
    # Chu thich co so (GMT+7) van la rac da khoa vong 169/191.
    comment = re.search(r"\s*\(([^()]*)\)\s*$", text)
    if comment and not re.search(r"\d", comment.group(1)):
        text = text[:comment.start()].strip()
    text = _normalize_time_notation(_month_name_to_iso(
        _vietnamese_date_iso(text)))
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
        return _member_date_value(wall)
    parsed = _safe_parse_date(text)
    if parsed is not None:
        return parsed
    # Đuôi giờ thật: hai chấm, chỉ-giờ rút gọn ('2026-12-09 22',
    # migration đọc được qua fromisoformat còn hồ sơ trả None) hoặc
    # compact ('2026-12-09 100000' như _legacy_date_value đã nhận).
    tail = re.search(
        r"(?:[T ]|,\s*)(?:(\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2})(?:[.,]\d+)?)?|(\d{2})(\d{2})(\d{2})?"
        r"(?:\.\d+)?|(\d{1,2}))"
        r"\s*([AaPp][Mm])?"
        # Hậu tố múi giờ tên kèm offset số (GMT+7/GMT+7:30/GMT+7:30:15),
        # vùng UT trần và tên múi EST/JST/WIB... cũng là giờ thật như
        # UTC+7/ICT: chỉ nhận GMT trần thì ngày kèm giờ đó mất khỏi
        # hồ sơ/báo cáo, trong khi SePay đã nhận từ vòng 182/197.
        r"\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?"
        r"|[Ii][Cc][Tt]|[Gg][Mm][Tt](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?"
        r"|[Uu][Tt](?:[Cc](?:[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?)?"
        rf"|{_ZONE_NAME_PATTERN})?$",
        text, re.IGNORECASE)
    if not tail:
        return None
    hour = int(tail.group(1) or tail.group(4) or tail.group(7))
    minute = int(tail.group(2) or tail.group(5) or 0)
    second = int(tail.group(3) or tail.group(6) or 0)
    ampm = tail.group(8)
    offset = tail.group(9) or ""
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
    # Offset số nằm sau tên múi (GMT+24:00/GMT+7:60) cũng phải hợp lệ:
    # đuôi nhóm trên chỉ khớp cú pháp, không kiểm tra giờ/phút.
    zone_offset = re.search(
        r"([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", offset)
    if zone_offset and _split_offset_body(
            zone_offset.group(1)[1:]) is None:
        return None
    return _safe_parse_date(text[:tail.start()])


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
    iana = _extract_iana_zone(text)
    if iana is False:
        return None
    if iana:
        wall_text, zone, offset = iana
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        return _iana_instant(wall, zone, offset)
    if _normalize_time_notation(text) != text and re.search(
            r"(?<=[\sT,])\d{1,2}(?:[hH]|\s*(?:gi[o\u1edd]|gio)\b)"
            r"|(?<=\s)(?:l[u\u00fa]c|luc)\s+\d"
            r"|(?<=[\sT,])\d{1,2}\.\d{2}(?:\.\d{2})?(?=$|\s|[+-])"
            r"|rưỡi|ruoi|kém|kem", text,
            flags=re.IGNORECASE):
        # Giờ kiểu Việt '10h30' là giờ tường địa phương: chuẩn hóa
        # thành hai chấm rồi để fromisoformat đọc ISO naive thành UTC
        # thì lệch cả múi so với migration (vòng 199).
        parsed = _parse_event_datetime(text)
        return parsed.astimezone(timezone.utc) if parsed else None
    if ":" not in text:
        # ISO chỉ-giờ naive ('2026-12-09 22') là UTC như ISO đầy đủ
        # và như migration fromisoformat đã đọc; đọc giờ tường thì
        # restart app giờ nhảy cả múi. Kèm offset/Z thì instant rõ.
        hour_only_iso = re.fullmatch(
            r"(\d{4})-(\d{1,2})-(\d{1,2})[ T](\d{1,2})"
            r"([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?", text)
        if hour_only_iso and not hour_only_iso.group(5):
            try:
                day = date(
                    int(hour_only_iso.group(1)),
                    int(hour_only_iso.group(2)),
                    int(hour_only_iso.group(3)))
                hour = int(hour_only_iso.group(4))
                if hour == 24:
                    day += timedelta(days=1)
                    hour = 0
                if hour > 24:
                    return None
            except (ValueError, OverflowError):
                return None
            return datetime(
                day.year, day.month, day.day, hour, tzinfo=timezone.utc)
        # Ordinal kem gio/chi-gio la ISO naive = UTC nhu tuan ISO:
        # doc qua event thi thanh gio tuong lech ca mui (vong 229).
        ordinal_text, ordinal_invalid = _ordinal_prefix_iso(text)
        if ordinal_invalid:
            return None
        if ordinal_text != text:
            return _stored_moment(ordinal_text)
        # Dạng kèm giờ không hai chấm (chỉ-giờ tên tháng/slash,
        # compact kèm offset '20261209T100000+07', epoch) là instant/
        # giờ tường thật: xét trước ngày thuần, không thì
        # _member_date_value trích ngày rồi trả nửa đêm mất giờ.
        parsed = _parse_event_datetime(text)
        if parsed is not None:
            return parsed.astimezone(timezone.utc)
        # Ngày thuần ở cột *_at chèn lúc app đang chạy là nửa đêm địa
        # phương như chuẩn hóa khi mở DB/báo cáo: trả None thì hồ sơ
        # hiện khoản thu/lượt vào tương lai và lượt mở ngày thuần
        # không bao giờ tự đóng.
        # Ngày thuần tên tháng (11 Dec 2026) cũng là nửa đêm địa
        # phương như ISO/dd-mm-yyyy: _safe_parse_date không đọc tên
        # tháng nên tiền/lượt vào/hội viên mới dạng này mất khỏi
        # báo cáo/dashboard (vòng 150).
        day = _member_date_value(text)
        if day is not None:
            return datetime(
                day.year, day.month, day.day).astimezone(timezone.utc)
        return None
    # Compact ngày + giờ hai chấm là giờ tường địa phương như chuẩn
    # hóa khi mở DB; fromisoformat đọc naive thành UTC làm restart
    # app giờ lượt vào nhảy 7 tiếng.
    if re.match(r"\d{8}(?:[ T]|,\s*)\d{1,2}:", text):
        parsed = _parse_event_datetime(text)
        if parsed is not None:
            return parsed.astimezone(timezone.utc)
        return None
    # ISO một chữ số/dấu phẩy ngăn ngày-giờ vẫn là ISO naive = UTC
    # như chuẩn hóa khi mở DB: pad ngày và bỏ dấu phẩy để
    # fromisoformat đọc được thay vì rơi xuống giờ tường/rác.
    # Tuần ISO kèm giờ ('2026-W50-3 10:00:00') là ISO naive = UTC
    # như ngày ISO; đổi tiền tố tuần về ngày ISO để pad/fromisoformat
    # đọc được, migration cũng vậy (trước đây migration trả None).
    week_prefix = re.match(r"^(\d{4}-?[Ww]\d{2}(?:-?\d)?)(?=[ T])", text)
    iso = text
    if week_prefix:
        week_day = _iso_week_date(week_prefix.group(1))
        if week_day is not None:
            iso = week_day.isoformat() + text[week_prefix.end():]
    iso, ordinal_invalid = _ordinal_prefix_iso(iso)
    if ordinal_invalid:
        return None
    iso = re.sub(
        r"^(\d{4})-(\d{1,2})-(\d{1,2})(?=[ T,])",
        lambda m: (
            f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"),
        iso)
    iso = re.sub(r"^(\d{4}-\d{2}-\d{2}),\s*", r"\1 ", iso)
    # Giờ/phút/giây ISO một chữ số ('2026-12-09 0:00:00', '10:0:0')
    # vẫn là ISO naive = UTC như migration: fromisoformat từ chối
    # nên fallback giờ tường làm mốc lệch cả múi sau restart.
    iso = re.sub(
        r"^(\d{4}-\d{2}-\d{2})[ T](\d{1,2})"
        r"(?::(\d{1,2})(?::(\d{1,2}))?)?(?=$|[.,]|[+-]|[Zz]|\s)",
        lambda m: (
            f"{m.group(1)} {int(m.group(2)):02d}:"
            f"{int(m.group(3) or 0):02d}:{int(m.group(4) or 0):02d}"),
        iso)
    iso = re.sub(r"[Zz]$", "+00:00", iso)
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
    # ISO 24:00 ở cột đã lưu là UTC như CURRENT_TIMESTAMP, không phải
    # giờ tường địa phương: fromisoformat ném ValueError với giờ 24
    # nên fallback _parse_event_datetime coi là giờ tường, làm mốc
    # đọc lúc app đang chạy lệch 7 tiếng so với dòng đã chuẩn hóa
    # khi mở DB thành 2026-12-10 00:00:00 (vòng 124). Chỉ dạng ISO
    # thuần mới là UTC; slash/tên tháng vẫn là giờ tường (vòng 94).
    midnight_iso = re.fullmatch(
        r"(\d{4})-(\d{1,2})-(\d{1,2})[ T]24:00"
        r"(?::00(?:[.,]\d+)?)?", text)
    if midnight_iso:
        try:
            day = date(
                int(midnight_iso.group(1)), int(midnight_iso.group(2)),
                int(midnight_iso.group(3))) + timedelta(days=1)
        except (ValueError, OverflowError):
            return None
        return datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    try:
        moment = datetime.fromisoformat(iso)
    except ValueError:
        # Dạng tường địa phương đời cũ (AM/PM, dd-mm-yyyy, slash,
        # compact, tên tháng, hậu tố ICT/UTC) chèn lúc app đang
        # chạy: đọc như giờ máy quét rồi đổi về UTC, khớp chuẩn hóa
        # khi mở DB. ISO naive thật đã qua fromisoformat ở trên nên
        # không bị đọc lại thành giờ tường.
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
    day = _member_date_value(value)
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
        # Đuôi giờ rác (2026-12-11 25:99:99) không cắt thành ngày
        # hợp lệ: tổng quan từng tính hội viên mới trong khi báo
        # cáo không tính (vòng 150).
        day = _member_date_value(timestamp)
        return day.isoformat() if day is not None else ""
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
    # Ngày đăng ký/kỳ báo cáo dạng Việt/tên tháng là cùng ngày với
    # ISO như _member_date_value đã nhận; chỉ ISO thì nhập tay
    # 09/12/2026 báo lỗi oan.
    parsed = _member_date_value(value)
    if parsed is None:
        raise GymError("Ngày tháng không hợp lệ")
    return parsed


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


def _fold_unit_text(value: object) -> str:
    """Chữ số kèm đơn vị về dạng so khớp: bỏ dấu thanh, đ->d, chữ số
    Unicode về ASCII, filler/vô hình bỏ hẳn."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        ch for ch in text
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in {"Cf", "Zl", "Zp", "Cs"})
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in {"Mn", "Me"})
    text = text.replace("đ", "d").replace("Đ", "D").strip().lower()
    return " ".join(text.split())


def _unit_int(value: object, units: dict[str, int], message: str) -> int:
    """Số kèm đơn vị đúng trường (giá 300k/300.000đ/1,5tr, thời hạn
    3 tháng/1 năm, buổi 12 buổi, bảo lưu 7 ngày/1 tuần) là cùng số
    với dạng trần như chỉ số cơ thể vòng 230: từ chối thì nhập tay/
    dán từ bảng tính báo lỗi oan. Đơn vị sai trường vẫn chặn, số lẻ
    không ra nguyên (3,5 tháng) vẫn chặn."""
    if not isinstance(value, (str, bytes, bytearray)):
        return _parse_int(value, message)
    raw = (bytes(value).decode("utf-8", errors="ignore")
           if isinstance(value, (bytes, bytearray)) else value)
    if any(unicodedata.category(ch) == "Nd" and not ch.isascii()
           for ch in raw):
        # Chữ số toàn giác/Ả Rập nhập mới vẫn chặn như _parse_int
        # vòng 66, NFKC không lặng lẽ đổi thành số ASCII.
        raise GymError(message)
    text = _fold_unit_text(value)
    factor = 1
    for unit in sorted(units, key=len, reverse=True):
        if text.endswith(unit):
            factor = units[unit]
            text = text[: -len(unit)].strip()
            break
    else:
        if re.search(r"[a-z]", text):
            raise GymError(message)
    if re.fullmatch(r"[+-]?[0-9]+", text):
        number = int(text) * factor
    elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
        number = int(re.sub(r"[.,]", "", text)) * factor
    elif re.fullmatch(r"[+-]?[0-9]+[.,][0-9]+", text):
        scaled = float(text.replace(",", ".")) * factor
        if not scaled.is_integer():
            raise GymError(message)
        number = int(scaled)
    else:
        raise GymError(message)
    if abs(number) > 10**15:
        raise GymError(message)
    return number


_PRICE_UNITS = {"d": 1, "vnd": 1, "dong": 1, "₫": 1, "k": 1000,
                "nghin": 1000, "ngan": 1000, "tr": 1000000,
                "trieu": 1000000}
_MONTH_UNITS = {"thang": 1, "month": 1, "months": 1, "nam": 12,
                "year": 12, "years": 12}
_SESSION_UNITS = {"buoi": 1, "session": 1, "sessions": 1, "luot": 1}
_DAY_UNITS = {"ngay": 1, "day": 1, "days": 1, "tuan": 7, "week": 7,
              "weeks": 7}


def _money_input_int(value: object, message: str) -> int:
    """Số tiền nhập mới: kèm đơn vị đúng trường (100k/100.000đ/
    0,1tr) đọc đúng giá trị như giá gói vòng 231; số trần vẫn chặt
    như _parse_int vòng 173 (nhóm nghìn 300.000/thập phân 100000.00/
    chữ số Ả Rập bị chặn rõ, không lặng lẽ thành số khác)."""
    if isinstance(value, (str, bytes, bytearray)):
        folded = _fold_unit_text(value)
        if any(folded.endswith(unit) and len(folded) > len(unit)
               for unit in _PRICE_UNITS):
            return _unit_int(value, _PRICE_UNITS, message)
    return _parse_int(value, message)


def _optional_sessions(value: object) -> int | None:
    """Số buổi trống/'không giới hạn'/'∞' là không giới hạn như để
    trống; số kèm đơn vị buổi đọc đúng số (vòng 231)."""
    if value in (None, ""):
        return None
    if isinstance(value, (str, bytes, bytearray)) and _fold_unit_text(
            value) in {"khong gioi han", "khong han che", "vo han",
                       "unlimited", "∞"}:
        return None
    return _unit_int(value, _SESSION_UNITS, "Số nhập không hợp lệ")


def _bool_value(value: object, message: str = "Giá trị đúng/sai không hợp lệ") -> int:
    """Checkbox giao diện gửi bool thật; API có thể gửi "true"/"false"/"on".
    Chuỗi "false" trước đây truthy nên khóa/bật oan."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        # is_active dạng số 2 là cùng giá trị đang bán với dữ liệu cũ
        # và giao diện legacyBool: chỉ nhận 0/1 thì gói đang bán nhập
        # lại qua API bị từ chối oan (vòng 141).
        if value != value or value in (float("inf"), float("-inf")):
            raise GymError(message)
        return 1 if value >= 1 else 0
    if isinstance(value, str):
        lowered = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in _variant_key(value))
        # Bật/mở tiếng Việt (kể cả không dấu) là bật như JS legacyBool
        # và cài đặt DAHAHI vòng 211: nhập is_locked/is_active 'bật'
        # bị từ chối còn 'tắt' không nhận là lệch giao diện/settings.
        if lowered in {"true", "on", "1", "yes", "enabled", "active",
                       "bật", "bat", "mở", "mo", "đang bật", "dang bat", "đang bat",
                       # is_active gói ghi chữ tiếng Việt ('đang bán'/
                       # 'mở bán') là đang bán như nhãn giao diện:
                       # đọc thành ngưng bán thì gói còn bán đăng ký
                       # không được (vòng 216).
                       "đang ban", "dang ban", "mo ban",
                       "đang mo ban", "dang mo ban",
                       # is_active khuyến mại ghi chữ tiếng Việt
                       # ('đang chạy'/'đang áp dụng' như nhãn trạng
                       # thái giao diện) là đang chạy: đọc thành tắt
                       # thì chương trình còn hạn không tự áp dụng
                       # (vòng 217).
                       "đang chay", "dang chay", "đang ap dung",
                       "dang ap dung", "đang dien ra", "dang dien ra",
                       "đang hoat đong", "dang hoat dong",
                       # is_active sản phẩm 'còn bán'/'đang kinh
                       # doanh' là đang bán (vòng 219).
                       "con ban", "đang kinh doanh",
                       "dang kinh doanh",
                       # Nhãn mở bán mới ('đang mở'/'còn mở bán'/
                       # 'hoạt động') là đang bán (vòng 231).
                       "đang mo", "dang mo", "con mo ban",
                       "hoat đong", "hoat dong",
                       # Khuyến mại 'còn hiệu lực'/'đang mở chương
                       # trình' là đang chạy (vòng 232).
                       "con hieu luc", "đang con hieu luc",
                       "dang con hieu luc", "đang mo chuong trinh",
                       "dang mo chuong trinh"}:
            return 1
        if lowered in {"false", "off", "0", "no", "",
                       "disabled", "inactive", "tắt", "tat",
                       "ngung ban", "đong ban", "dong ban",
                       "đa ket thuc", "da ket thuc", "ngung chay",
                       "tam dung", "đa tat", "da tat",
                       "ngung ap dung",
                       # Ngưng bán sản phẩm ghi 'tạm ngưng'/'dừng
                       # bán'/'không bán' là tắt (vòng 219).
                       "tam ngung", "tam ngung ban", "tam dung ban",
                       "dung ban", "khong ban",
                       "ngung kinh doanh",
                       # Ngưng bán ghi 'tạm khóa'/'đã khóa'/'hết
                       # bán'/'không còn bán' là tắt (vòng 231);
                       # is_locked đã chặn 'tạm khóa' ở hàm riêng.
                       "tam khoa", "đa khoa", "da khoa",
                       "het ban", "khong con ban",
                       # Tắt khuyến mại ghi 'hết hiệu lực'/'tạm tắt'/
                       # 'chưa bật'/'đã dừng'/'chưa kích hoạt' là tắt
                       # (vòng 232).
                       "het hieu luc", "tam tat", "chua bat",
                       "đa dung", "da dung", "chua kich hoat"}:
            return 0
        if re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?", lowered):
            return 1 if float(lowered) >= 1 else 0
    raise GymError(message)


def _canonical_payload(payload: dict, fields: tuple[str, ...],
                       aliases: dict[str, str] | None = None) -> dict:
    """Khóa payload biến thể (camelCase/toàn giác/dấu phân cách) về
    khóa chuẩn cho các trường được liệt kê.

    Gửi thẳng API bằng planId/priceVnd từng bị bỏ qua lặng lẽ: sửa gói
    báo thành công mà không đổi gì, gia hạn lặng lẽ dùng gói cũ,
    promotionId=null vẫn tự áp dụng khuyến mại. Khóa chuẩn tường minh
    thắng khóa biến thể. Trường nội bộ (extra_discount_vnd,
    registration_date) không nằm trong danh sách nên alias của chúng
    không bao giờ thành trường thật."""
    if not isinstance(payload, dict):
        return payload
    result = dict(payload)

    def norm(key: object) -> str:
        # NFD trước: NFKC gộp dấu tổ hợp vào chữ đứng trước (e +
        # U+0301 thành é) nên bỏ Mn/Me sau NFKC không còn gì để bỏ.
        # Tách dấu rồi bỏ mới nhận ra khóa biến thể "ba\u0301nk".
        text = unicodedata.normalize("NFD", str(key))
        text = "".join(
            ch for ch in text
            if unicodedata.category(ch) not in ("Cf", "Cc", "Mn", "Me"))
        text = unicodedata.normalize("NFKC", text)
        # Dấu ngăn chéo/hai chấm (bank/code, api:url) cũng là cùng
        # khóa như gạch dưới/gạch ngang: chỉ giữ chữ/số thuần như
        # key cài đặt đời cũ và loại xuất CSV đã chuẩn hóa.
        return re.sub(r"[^a-z0-9]", "", text.lower())

    wanted = {norm(field): field for field in fields}
    for alias, field in (aliases or {}).items():
        wanted.setdefault(norm(alias), field)
    for key, value in payload.items():
        field = wanted.get(norm(key))
        if field is not None and field not in result:
            result[field] = value
    return result


def _unwrap_settings_payload(payload: dict) -> dict:
    """Payload cài đặt bọc {"settings": {...}} / {"data": {...}} gửi
    thẳng API từng bị bỏ qua lặng lẽ: báo đã lưu, tăng version mà
    không đổi gì (vòng 226). Khóa ở tầng ngoài thắng khóa trong bọc."""
    if not isinstance(payload, dict):
        return payload
    merged: dict = {}
    for wrapper in ("settings", "data"):
        inner = payload.get(wrapper)
        if isinstance(inner, dict):
            merged.update(inner)
    if not merged:
        return payload
    merged.update({key: value for key, value in payload.items()
                   if key not in ("settings", "data")})
    return merged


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
    # Filler vô hình (Hangul filler/braille blank) hiện như khoảng
    # trắng: giữ nguyên thì tên/danh mục chèn filler trông giống hệt
    # bản thường mà khóa trùng coi là khác (vòng 219).
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and ch not in {"\u115f", "\u1160", "\u3164", "\uffa0", "\u2800"}
        and unicodedata.category(ch) not in {"Cf", "Zl", "Zp"} else " "
        for ch in _strip_invisible_mn(
            unicodedata.normalize("NFKC", str(value or "")))
    )
    text = " ".join(text.split())
    return text if any(ch.isalnum() for ch in text) else ""


def _clean_member_label(value: object) -> str:
    """Giới tính/địa chỉ ký hiệu (♂/♀/🏠) là chữ nhìn thấy thật như
    JS cleanLegacyText giữ nguyên: _clean_visible_text đòi chữ/số
    nên lưu/hiện thành rỗng lặng lẽ, mở form sửa là mất giới tính.
    Chỉ dấu tổ hợp/dấu câu placeholder (---) vẫn về rỗng."""
    cleaned = _clean_visible_text(value)
    if cleaned:
        return cleaned
    text = " ".join(_variant_text(value).split())
    if any(unicodedata.category(ch).startswith("S") for ch in text):
        return text
    return ""


def _visible_note_text(value: object) -> str:
    """Ghi chú chỉ dấu tổ hợp vô hình là ghi chú trống: giữ nguyên
    thì hồ sơ hiện dòng trống, form sửa gửi lại mãi không xóa được.
    Emoji/chữ thật vẫn giữ nguyên như cũ."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = "".join(
        ch for ch in unicodedata.normalize("NFKC", str(value or ""))
        if unicodedata.category(ch) not in {"Cf", "Cs"}
        and ch not in _FILLER_MARKS
        and (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127
    ).strip()
    if not any(not ch.isspace()
               and unicodedata.category(ch) not in {"Mn", "Me"}
               for ch in text):
        return ""
    return text


def _clean_email_value(value: object) -> str:
    """Email dán từ web/thư: mailto:, ngoặc <>, khoảng trắng quanh @,
    filler/zero-width chèn giữa là cùng một địa chỉ như dạng sạch;
    giữ nguyên thì bị từ chối oan hoặc hồ sơ hiện địa chỉ có khoảng
    trắng không gửi lại được (vòng 230)."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = "".join(
        ch for ch in text
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in {"Cf", "Cs", "Mn", "Me"})
    # Chỉ bỏ khoảng trắng quanh @/hai đầu (dán từ web): khoảng trắng
    # giữa phần tên (a b@c.d) vẫn là email rác như cũ.
    text = re.sub(r"\s*@\s*", "@", text.strip())
    if text.lower().startswith("mailto:"):
        text = text[len("mailto:"):]
    text = text.strip("<>[]()\"'")
    return text.rstrip(".,;:")


def _visible_label_or(value: object, fallback: str) -> str:
    # Nhãn chỉ ký hiệu/emoji (tên gói ⭐) là nhãn nhìn thấy thật như
    # JS cleanLegacyText giữ nguyên: _clean_visible_text đòi chữ/số
    # nên rơi về nhãn dự phòng, mất tên thật (vòng 216).
    return _strip_invisible_marks(_clean_member_label(value)) or fallback


def _strip_invisible_marks(text: str) -> str:
    """Lược dấu vô hình còn sót sau _clean_visible_text: Cf (soft
    hyphen, Arabic letter mark, function application...) và Mn vô
    hình (variation selector, combining grapheme joiner). Để nguyên
    thì tên sản phẩm/danh mục/phương thức chèn các dấu này trông
    giống hệt bản thường mà khóa trùng tên/gộp dòng coi là khác
    (vòng 204)."""
    return "".join(
        ch for ch in text
        if unicodedata.category(ch) != "Cf"
        and ch not in {"\u034f", "\u17b4", "\u17b5", "\u180e",
                       "\u115f", "\u1160", "\u3164", "\uffa0",
                       "\u2800"}
        and not 0xFE00 <= ord(ch) <= 0xFE0F
        and not 0xE0100 <= ord(ch) <= 0xE01EF)


def _is_invisible_mark(ch: str) -> bool:
    """Dấu Mn vô hình (variation selector, combining grapheme joiner):
    không hiện chữ nào nên mã/trạng thái chèn chúng trông giống hệt
    bản thường mà so nguyên văn coi là khác (vòng 205)."""
    return (
        ch in {"\u034f", "\u17b4", "\u17b5"}
        or 0xFE00 <= ord(ch) <= 0xFE0F
        or 0xE0100 <= ord(ch) <= 0xE01EF)


def _strip_invisible_mn(text: str) -> str:
    return "".join(ch for ch in text if not _is_invisible_mark(ch))


def _visible_name_key(value: object) -> str:
    """Khóa so tên nhìn thấy: lược dấu vô hình hẳn (không đổi thành
    khoảng trắng như _clean_visible_text, soft hyphen giữa hai chữ
    không phải khoảng trắng) rồi gộp khoảng trắng + hạ chữ. Tên chỉ
    dấu vô hình khóa rỗng, không khớp nhãn dự phòng hiển thị."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = _strip_invisible_marks(
        unicodedata.normalize("NFKC", str(value or "")))
    text = " ".join(
        "".join(
            ch if ord(ch) >= 32 and ord(ch) != 127
            and unicodedata.category(ch) not in {"Zl", "Zp"} else " "
            for ch in text).split())
    # Tên chỉ ký hiệu (⭐) là tên nhìn thấy thật: khóa rỗng thì hủy
    # đơn không gộp tồn sang dòng cùng tên ký hiệu đang bán mà khôi
    # phục dòng cũ thành hai dòng trùng tên (vòng 219). Placeholder
    # dấu câu (---) vẫn khóa rỗng.
    return text.casefold() if any(
        ch.isalnum() or unicodedata.category(ch).startswith("S")
        for ch in text) else ""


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
    text = _strip_invisible_mn(
        unicodedata.normalize("NFKC", str(value or "")))
    return "".join(
        ch for ch in text
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in {"Cf", "Zl", "Zp"}
        and ord(ch) >= 32 and ord(ch) != 127).strip()


def _variant_key(value: object) -> str:
    # Trạng thái enum chèn dấu tổ hợp (act\u0301ive/enro\u0301lled/
    # sched\u0301uled/fa\u0301lse) là cùng trạng thái với dạng thường
    # như JS cleanLegacyKey vòng 211 và _canonical_word vòng 192:
    # NFKC gộp dấu vào chữ đứng trước nên phải tách NFD rồi bỏ Mn/Me,
    # không thì gói đang tập thành hết hạn, xóa được hội viên còn gói,
    # mã mặt enrolled không nhận, deleted_at 'fa\u0301lse' thành đã xóa.
    # Chỉ khóa so sánh bỏ dấu; chữ hiển thị (_variant_text) giữ nguyên.
    text = unicodedata.normalize("NFD", _variant_text(value))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Mn", "Me"))
    return " ".join(text.split()).casefold()


def _member_display_code(member_id: object, code: object) -> str:
    """Mã hội viên hiển thị: mã đời cũ rỗng/vô hình hiện HV theo id ở
    hồ sơ/danh sách, nên tìm kiếm/quét/chặn trùng cũng phải nhận đúng
    mã hiển thị đó, không để người khác lấy mất mã đang hiện."""
    text = _variant_text(code)
    if text:
        return text
    safe_id = _safe_id_or_none(member_id)
    return f"HV{safe_id:04d}" if safe_id else ""


def _checkin_source_value(value: object) -> str:
    """Nguồn điểm danh dấu phân cách (face-scan/face_scan/manual_entry)
    là cùng nguồn với face/manual: nhập mới bị từ chối còn dữ liệu cũ
    hiện/count thành thủ công nếu chỉ so nguyên văn (vòng 145)."""
    key = _variant_key(value)
    compact = re.sub(r"[\s_\-./]+", "", key).replace("đ", "d")
    # Nhãn tiếng Việt/nhãn ghép máy khác ghi (quét mặt/tại quầy/thủ
    # công/điểm danh tay/manual-checkin) là cùng nguồn như nhãn
    # phương thức vòng 219: nhập mới bị từ chối, dữ liệu cũ hiện
    # nguyên văn/tính thành thủ công (vòng 220).
    if compact in {"face", "facescan", "scanface", "quetmat",
                   "quetkhuonmat", "facecheckin", "faceattendance"}:
        return "face"
    if compact in {"manual", "manualentry", "taiquay", "thucong",
                   "diemdanhtay", "checkintay", "manualcheckin",
                   "manualattendance"}:
        return "manual"
    return key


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


def _canonical_word(value: object) -> str:
    # Chuẩn hóa một từ vai trò/thiết bị: dấu tổ hợp (tra\u0301iner)
    # là cùng từ với dạng thường như toàn giác đã về chuẩn — NFD rồi
    # bỏ dấu tổ hợp trước khi casefold, nếu không "tráiner" !=
    # "trainer" và cảnh báo nợ lọt qua điểm danh
    # tay/quét mặt khi for_role mang dấu tổ hợp (vòng 192).
    text = unicodedata.normalize("NFD", _variant_text(value))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Mn", "Me"))
    return " ".join(unicodedata.normalize("NFKC", text).split()).casefold()


def _canonical_role(value: object) -> str:
    # Vai trò chỉ là ba từ ASCII: dấu tổ hợp (tra\u0301iner) là cùng vai
    # trò với dạng thường như toàn giác đã về chuẩn — NFD rồi bỏ dấu
    # tổ hợp trước khi casefold, để bộ lọc tài chính theo vai trò
    # không bị lách bằng vai trò biến thể. Không đụng _variant_text
    # (tên tiếng Việt vẫn giữ dấu).
    role = _canonical_word(value)
    return role if role in {"admin", "staff", "trainer"} else ""


def _enum_label_key(value: object) -> str:
    # Nhãn giao diện tiếng Việt (đã liên hệ/khách tiềm năng) là cùng
    # enum với dạng Anh như nhãn gói/khuyến mại vòng 216-217:
    # _variant_key giữ chữ đ nên phải bỏ dấu đầy đủ như
    # _strip_diacritics, dấu ngăn _/-/. cũng là khoảng trắng.
    return " ".join(re.sub(
        r"[^a-z0-9]+", " ", _strip_diacritics(value)).split())


def _member_kind(value: object) -> str:
    """Hồ sơ khách vé ngày chưa đăng ký gói là 'lead', còn lại là hội
    viên chính thức. Giá trị lạ đời cũ coi là hội viên để không giấu
    hồ sơ thật khỏi danh sách hội viên."""
    return "lead" if _enum_label_key(value) in {
        "lead", "potential", "potential customer", "customer lead",
        "khach ve ngay", "khach tiem nang", "khach hang tiem nang",
        "tiem nang", "khach ve", "khach chua dang ky",
        "khach chua dang ky goi", "chua dang ky", "chua dang ky goi",
        "day ticket", "day ticket customer"} else "member"


def _is_lead_values(kind: object, converted_at: object = None) -> bool:
    # Đã chuyển đổi thành hội viên (converted_at thật) mà member_kind
    # đời cũ còn 'lead' thì là hội viên chính thức: xét kind trần thì
    # người biến mất khỏi danh sách hội viên/chăm sóc vé ngày (230).
    return (_member_kind(kind) == "lead"
            and not _canonical_utc_text(converted_at))


def _lead_status_value(value: object) -> str | None:
    status = _enum_label_key(value)
    if status in {"contacted", "da lien he", "lien he roi", "da goi",
                  "da tu van"}:
        return "contacted"
    if status in {"not interested", "khong quan tam",
                  "khong co nhu cau", "tu choi"}:
        return "not_interested"
    if status in {"", "chua lien he", "chua goi", "new", "pending",
                  "not contacted"}:
        return ""
    return None


def _lead_status(value: object) -> str:
    return _lead_status_value(value) or ""


def _invoice_kind(value: object) -> str:
    key = " ".join(
        _variant_key(value).replace("_", " ").replace("-", " ").split())
    # Vé tập ngày/day pass/dayticket là cùng loại vé ngày: đọc
    # thành gói tháng thì doanh thu vé ngày tách sai mục (233).
    return "day_ticket" if key in {
        "day ticket", "ve ngay", "ve tap ngay", "ve ngay tap",
        "day pass", "dayticket"} else "subscription"


def _role_restricted(role: object) -> bool:
    """Vai trò được xem tài chính chỉ admin/staff (và nội bộ không
    khai vai trò): PT và vai trò lạ tường minh đều bị lọc như PT,
    không fail-open thành nhân viên ở tầng service (vòng 222)."""
    canonical = _canonical_role(role)
    if canonical:
        return canonical == "trainer"
    return bool(_variant_text(role))


def _user_is_active(value: object) -> bool:
    # is_active tài khoản dạng chuỗi số '2'/'２'/BLOB/'1.0' là cùng
    # giá trị đang dùng với số 2 như gói/sản phẩm và JS legacyBool:
    # chỉ nhận '1' thì tài khoản bị khóa oan, quản trị viên dự phòng
    # cũng không được tính khi hạ quyền quản trị viên còn lại.
    return bool(_legacy_active_value(value))


def _member_locked_value(value: object) -> int:
    """is_locked đời cũ ngoài 0/1 ('false'/2/'yes') về 0/1 như migration
    mở DB, để sửa hồ sơ từng phần không vỡ _bool_value. Dạng chữ số
    toàn giác/BLOB ('２'/b'2'/'2.0') là cùng giá trị khóa với số 2
    như is_active tài khoản/gói và giao diện legacyBool: chỉ nhận
    '1' thì hội viên đã khóa vẫn quét vào tập được."""
    if value is None:
        return 0
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, (int, float)):
        return 1 if value >= 1 else 0
    # is_locked đời cũ ghi chữ tiếng Việt ('khóa'/'tạm khóa'/'locked')
    # là đang khóa: _legacy_active_value chỉ biết bật/tắt nên đọc
    # thành chưa khóa, hội viên đã khóa vẫn quét vào tập được và
    # checkbox form sửa không tick. 'mở khóa'/'unlocked' là chưa khóa
    # (khác 'mở' trần = bật khóa như legacyBool).
    folded = _strip_diacritics(value).strip()
    folded = " ".join(folded.split())
    if folded in {"khoa", "locked", "lock", "tam khoa", "dang khoa"}:
        return 1
    if folded in {"mo khoa", "unlocked", "unlock", "khong khoa"}:
        return 0
    return _legacy_active_value(value)


def _locked_bool_value(value: object) -> int:
    """is_locked nhập mới dạng chữ tiếng Việt như dữ liệu đời cũ:
    'khóa'/'tạm khóa'/'locked' là khóa, 'mở khóa' là mở; còn lại
    theo _bool_value (bật/tắt/true/false...)."""
    if isinstance(value, str):
        folded = " ".join(_strip_diacritics(value).split())
        if folded in {"khoa", "locked", "lock", "tam khoa", "dang khoa"}:
            return 1
        if folded in {"mo khoa", "unlocked", "unlock", "khong khoa"}:
            return 0
    return _bool_value(value)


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
        # Chữ số thập phân Unicode khác (Ả Rập ٢) là cùng mã như
        # SĐT/tiền đời cũ: NFKC không đổi chúng nên mã mặt gắn
        # member_id dạng đó không tìm được người.
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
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
    ra, quét mặt mở lượt mới trừ buổi lần hai. Giờ ra ghi ở tương lai
    xa (dữ liệu cũ/đồng hồ lệch) cũng chưa phải đã ra như hồ sơ đã
    xét: dashboard/báo cáo đếm đã về trong khi hồ sơ còn lượt mở."""
    if not _soft_deleted(value):
        return True
    moment = _stored_moment_or_date(value)
    return (moment is not None
            and moment > datetime.now(timezone.utc)
            + timedelta(minutes=10))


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
    # Lượt mở "mới nhất" theo giờ vào, không theo id: lượt ghi bù giờ
    # sớm hơn chèn sau có id lớn hơn từng che lượt vào thật vừa rồi,
    # cửa sổ chống trùng 30 giây tính theo lượt cũ nên quét lại sau
    # 20 giây thành check-out oan (vòng 205).
    return max(
        candidates,
        key=lambda item: (
            _stored_moment(item.get("checkin_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            _safe_id_or_none(item.get("id")) or 0))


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
    result = {}
    for row in conn.execute(
            "SELECT id, full_name, code, avatar_path, deleted_at,"
            f" is_locked FROM members WHERE id IN ({placeholders})",
            tuple(ids)).fetchall():
        item = dict(row)
        item["code"] = _member_display_code(item["id"], item.get("code"))
        item["full_name"] = (
            _clean_visible_text(item.get("full_name"))
            or f"Hội viên {item['code']}")
        result[int(row["id"])] = item
    return result


def _all_member_ids(conn: sqlite3.Connection) -> set[int]:
    return {
        int(row[0]) for row in conn.execute(
            "SELECT id FROM members").fetchall()
    }


def _clean_avatar_value(value: object) -> str:
    """Avatar còn hiện được như hồ sơ/persist_face_image đã nhận:
    BMP, data URI kèm charset, base64 có khoảng trắng và tên file
    /faces/ bắt đầu bằng -/. hoặc chứa %/+ không bị bỏ ở lượt
    check-in/mặt/PT trong khi hồ sơ vẫn hiện; URL chứa credential
    và %2e%2e%2f leo thư mục vẫn bị loại như persist."""
    text = _variant_text(value)
    # Tiền tố /FACES/ hoa đời cũ là cùng thư mục faces như optimize
    # vòng 208 đã nhận: giữ nguyên hoa thì route /faces/ không phục
    # vụ, hồ sơ vỡ ảnh; chuẩn hóa về /faces/ như persist_face_image.
    if re.fullmatch(r"/faces/[^\s/\\\"'<>`][^\s/\\\"'<>`]*", text,
                    re.IGNORECASE) \
            and ".." not in text \
            and not re.search(r"%(?:2e|2f|5c)", text, re.IGNORECASE):
        return "/faces/" + text[len("/faces/"):]
    if re.fullmatch(r"https?://[^\s\"'<>\\`]+", text, re.IGNORECASE):
        authority = re.split(r"[/?#]", text.split("://", 1)[1], 1)[0]
        if authority and "@" not in authority:
            return text
        return ""
    if re.fullmatch(
            r"data:image/(?:png|jpe?g|webp|gif|bmp)"
            r"(?:;[^;,]*)*;base64,[A-Za-z0-9+/=\s]+",
            text, re.IGNORECASE):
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
                plans[pid] = _clean_member_label(row["name"])
    # Lượt vào bằng vé ngày không gắn gói: nhãn theo vé còn hiệu lực
    # đúng ngày vào (ghi chú tay khác vẫn nhận ra là vé ngày).
    ticket_days = set()
    if any(not _safe_id_or_none(item.get("subscription_id"))
           and _clean_visible_text(item.get("note")) != "Vé ngày"
           for item in items):
        try:
            ticket_rows = conn.execute(
                "SELECT member_id, valid_date, status, deleted_at"
                " FROM day_tickets").fetchall()
        except sqlite3.Error:
            ticket_rows = []
        for row in ticket_rows:
            if _day_ticket_cancelled(row["status"]) \
                    or _soft_deleted(row["deleted_at"]):
                continue
            mid = _safe_id_or_none(row["member_id"])
            parsed_day = _member_date_value(row["valid_date"])
            if mid and parsed_day is not None:
                ticket_days.add((mid, parsed_day.isoformat()))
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
            _clean_member_label(sub.get("plan_name_snapshot"))
            or plans.get(_safe_id_or_none(sub.get("plan_id")) or 0, "")
            or ("Vé ngày" if _clean_visible_text(
                item.get("note")) == "Vé ngày" or (
                    (moment := _stored_moment(item.get("checkin_at")))
                    is not None and (
                        _safe_id_or_none(item.get("member_id")),
                        moment.astimezone().date().isoformat(),
                    ) in ticket_days) else ""))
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
        # Chữ số thập phân Unicode khác (Ả Rập ٣) là cùng version
        # như toàn giác/giao diện legacyNumber đã đọc: đọc về -1
        # thì version cài đặt hiện 0, form gửi expected dạng đó bị
        # chặn oan và lần ghi sau nhảy số ngẫu nhiên lớn.
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        # Version ghi kèm tiền tố (v3/#3/version 3) là cùng version
        # 3: coi rác thì sửa gói báo phiên bản không hợp lệ và
        # version đời cũ đọc thành 0 (vòng 231).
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


def _next_version(conn: sqlite3.Connection, table: str, row_id: int) -> int:
    """Version kế tiếp của gói/khuyến mại theo giá trị thô đã lưu.

    Version âm/rác đọc qua API thành 0; ghi tiếp 1 thì form cũ mở ở
    version 1 (trước khi version hỏng) lọt khóa lạc quan và ghi đè
    bản sửa mới, như sản phẩm vòng 129. Bảng chỉ do code nội bộ chọn."""
    assert table in {"plans", "promotions"}
    row = conn.execute(
        f"SELECT version FROM {table} WHERE id = ?", (row_id,)).fetchone()
    raw_version = row["version"] if row is not None else None
    if _safe_version(raw_version) < 0:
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
    text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in _variant_key(value))
    # 'enabled'/'active' là cùng trạng thái đang dùng như _bool_value
    # đường nhập mới và JS legacyBool: chỉ nhận true/yes/on thì tài
    # khoản/gói lưu dạng này bị khóa/ngưng bán oan (vòng 147).
    if text in {"1", "true", "yes", "on", "enabled", "active",
                "bật", "bat", "mở", "mo", "đang bật", "dang bat", "đang bat",
                "đang ban", "dang ban", "mo ban",
                "đang mo ban", "dang mo ban",
                "đang chay", "dang chay", "đang ap dung",
                "dang ap dung", "đang dien ra", "dang dien ra",
                "đang hoat đong", "dang hoat dong",
                "con ban", "đang kinh doanh", "dang kinh doanh",
                # Nhãn mở bán mới như _bool_value vòng 231.
                "đang mo", "dang mo", "con mo ban",
                "hoat đong", "hoat dong",
                "con hieu luc", "đang con hieu luc",
                "dang con hieu luc", "đang mo chuong trinh",
                "dang mo chuong trinh"}:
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
        # Chữ số thập phân Unicode khác (Ả Rập ٣٠٠٠٠٠) là cùng số
        # tiền như SĐT vòng 136: NFKC không đổi chúng, lọc [0-9]
        # nguyên văn thì tiền đã lưu thành 0 mất công nợ.
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        # Số đời cũ lưu kèm đơn vị (giá 300k/300.000đ, thời hạn
        # 3thang, buổi 12buoi) là cùng giá trị như nhập mới vòng
        # 231: đọc 0 thì gói còn bán đăng ký không được.
        folded = text.replace("đ", "d").replace("Đ", "D").lower()
        folded = "".join(
            ch for ch in unicodedata.normalize("NFD", folded)
            if unicodedata.category(ch) not in {"Mn", "Me"})
        factor = 1
        for unit, unit_factor in (
                ("phantram", 1), ("trieu", 1000000),
                ("nghin", 1000), ("ngan", 1000), ("thang", 1),
                ("buoi", 1),
                ("ngay", 1), ("tuan", 7), ("suat", 1),
                ("luot", 1), ("dong", 1), ("vnd", 1),
                ("tr", 1000000), ("k", 1000), ("%", 1), ("₫", 1),
                ("d", 1)):
            if folded.endswith(unit):
                factor = unit_factor
                folded = folded[: -len(unit)]
                break
        text = folded
        if re.fullmatch(r"[+-]?[0-9]+", text):
            number = int(text) * factor
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            number = int(re.sub(r"[.,]", "", text)) * factor
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            number = int(re.sub(r"[.,]", "", text.rsplit(
                "." if text.rfind(".") > text.rfind(",") else ",",
                1)[0])) * factor
        elif re.fullmatch(r"[+-]?[0-9]+[.,][0-9]+", text):
            scaled = float(text.replace(",", ".")) * factor
            if not scaled.is_integer():
                return 0
            number = int(scaled)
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
    if key in {"cash", "tienmat", "cashpayment", "cod",
               "cashondelivery", "thanhtoantienmat",
               "tienmattaiquay", "tratienmat",
               # Nộp/thu tiền mặt, tiền mặt tại phòng, trả/thanh
               # toán bằng tiền mặt (vòng 233).
               "noptienmat", "thutienmat", "tienmattaiphong",
               "trabangtienmat", "thanhtoanbangtienmat"}:
        return "cash"
    # Nhãn giao diện 'Chuyển khoản (quét QR)'/'quét QR'/'chuyển khoản
    # ngân hàng' là cùng phương thức chuyển khoản (vòng 218).
    # 'CK' là chữ giao diện tự dùng cho chuyển khoản; nhãn thanh
    # toán/quét mã QR/internet banking thường gặp cũng là chuyển
    # khoản, từ chối/tách dòng là sai (vòng 219).
    if key in {"transfer", "chuyenkhoan", "banktransfer",
               "vietqr", "qr", "qrcode", "sepay",
               "transferpayment", "paymenttransfer",
               "chuyenkhoanquetqr", "quetqr", "chuyenkhoannganhang",
               "ck", "thanhtoanchuyenkhoan",
               "chuyenkhoanquanganhang", "quetmaqr", "maqr",
               "chuyenkhoanqr", "thanhtoanqr", "internetbanking",
               "mobilebanking",
               # Chuyển tiền, trả/thanh toán bằng chuyển khoản,
               # chuyển khoản/quét VietQR, banking/e-banking,
               # chuyển khoản qua app ngân hàng (vòng 233).
               "chuyentien", "trachuyenkhoan",
               "thanhtoanbangchuyenkhoan", "chuyenkhoanvietqr",
               "quetvietqr", "banking", "ebanking",
               "chuyenkhoanquaappnganhang"}:
        return "transfer"
    # Phương thức lạ chèn dấu Mn vô hình (Momo + variation selector)
    # trông giống hệt bản thường: lược để báo cáo theo phương thức
    # không tách dòng giống hệt nhau (vòng 204).
    return _strip_invisible_marks(_clean_visible_text(value))


def _invoice_status(value: object) -> str:
    """Status hóa đơn biến thể hoa/toàn giác/vô hình/BLOB chèn lúc app
    đang chạy vẫn là status thật; so nguyên văn thì hóa đơn đã hủy
    vẫn thu tiền/xóa phiếu/sinh QR được."""
    status = _variant_key(value)
    # 'canceled' một chữ l là cùng trạng thái đã hủy: so nguyên văn
    # thì hóa đơn đã hủy vẫn thu tiền/xóa phiếu/sinh QR được.
    if status in {"canceled", "void", "voided"}:
        return "cancelled"
    # Status đời cũ ghi tiếng Việt như nhãn giao diện ('đã hủy'/'đã
    # thanh toán'/'chưa thanh toán'/'thanh toán một phần',
    # _variant_key đã bỏ dấu thanh): giữ nguyên thì hóa đơn đã hủy
    # còn nợ, thu tiếp/xóa phiếu/sinh QR được (vòng 218).
    vietnamese = {
        "đa huy": "cancelled", "da huy": "cancelled",
        "đa thanh toan": "paid", "da thanh toan": "paid",
        "chua thanh toan": "unpaid",
        "thanh toan mot phan": "partial",
        # Đã hủy hóa đơn/hủy rồi là đã hủy; đã trả (đủ)/chưa trả/
        # trả một phần là cùng nhãn thanh toán (vòng 233).
        "đa huy hoa đon": "cancelled", "da huy hoa don": "cancelled",
        "huy roi": "cancelled",
        "đa tra đu": "paid", "da tra du": "paid",
        "đa tra": "paid", "da tra": "paid",
        "chua tra": "unpaid",
        "tra mot phan": "partial",
    }
    return vietnamese.get(status, status)


def _invoice_cancelled(status: object) -> bool:
    return _invoice_status(status) == "cancelled"


def _day_ticket_cancelled(status: object) -> bool:
    """Vé ngày status đời cũ 'canceled'/'đã hủy' là đã hủy như hóa
    đơn/gói: chỉ nhận 'cancelled' thì vé hủy vẫn vào được, vẫn đếm
    vào báo cáo/dashboard và hiện ở trang Vé ngày (vòng 225)."""
    return _invoice_status(status) == "cancelled"


def _canonical_invoice_code(value: object, invoice_id: object = 0) -> str:
    """Mã hóa đơn biến thể hoa thường/toàn giác/gạch nhóm/BLOB chèn lúc
    app đang chạy vẫn là mã HD chuẩn: giữ nguyên văn thì QR ghi nội
    dung chữ thường, poll so mã hoa không khớp và webhook tra mã chuẩn
    không tìm thấy hóa đơn, tiền về mà không ghi được. Chữ số thập
    phân Unicode (Ả Rập/Devanagari) là cùng mã như migration mở DB
    vòng 148: bỏ qua thì runtime rơi về mã theo id, mở lại app mã lại
    đổi. Mã từ HD1000000 (7+ số, đầu khác 0) là mã thật của hóa đơn
    id lớn; mã 7 số có 0 dẫn đầu (HD0000012) vẫn sai dạng, không cắt
    thành HD000001."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    # Dấu tổ hợp chèn vào mã (H\u0301D000781) và viết HĐ000781 là
    # cùng mã HD chuẩn (vòng 218): NFKC gộp dấu vào chữ đứng trước
    # nên phải tách NFKD rồi bỏ Mn/Me, không thì rơi về mã theo id.
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in text
        if unicodedata.category(ch) not in {"Cf", "Mn", "Me"})
    text = text.replace("đ", "d").replace("Đ", "D")
    match = re.search(
        r"HD[\s\-._/:]*((?:[0-9][\s\-._/:]*){5}[0-9]"
        r"|[1-9](?:[\s\-._/:]*[0-9]){6,})(?![0-9])",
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
    # 'canceled' một chữ l là cùng trạng thái đã hủy như hóa đơn
    # vòng 143: giữ nguyên thì gói đã hủy gia hạn/đổi tiếp được và
    # hủy lại hoàn tiền lần hai.
    if status == "canceled":
        return "cancelled"
    # Status đời cũ ghi tiếng Việt như nhãn giao diện ('đang tập'/
    # 'đã hủy'/'đã đổi'/'hết hạn', _variant_key đã bỏ dấu thanh):
    # giữ nguyên thì gói đang tập mất hiệu lực, gói đã hủy gia hạn
    # tiếp được và hủy lại hoàn tiền lần hai (vòng 216).
    vietnamese = {
        "đang tap": "active", "dang tap": "active",
        "đang hoat đong": "active", "dang hoat dong": "active",
        "đa huy": "cancelled", "da huy": "cancelled",
        "đa đoi": "changed", "da doi": "changed",
        "đa đoi goi": "changed", "da doi goi": "changed",
        "het han": "expired",
        # Nhãn mới vòng 231: còn hạn/chưa hết hạn/đang còn hạn là
        # đang tập, đã hết hạn/quá hạn là hết hạn, đã hủy gói/hủy
        # rồi là đã hủy, đã đổi rồi là đã đổi.
        "con han": "active", "chua het han": "active",
        "đang con han": "active", "dang con han": "active",
        "con hieu luc": "active", "đang hieu luc": "active",
        "dang hieu luc": "active",
        "đa het han": "expired", "da het han": "expired",
        "qua han": "expired", "đa qua han": "expired",
        "da qua han": "expired",
        "đa huy goi": "cancelled", "da huy goi": "cancelled",
        "huy roi": "cancelled", "đa huy roi": "cancelled",
        "da huy roi": "cancelled",
        "đa đoi roi": "changed", "da doi roi": "changed",
    }
    if status in vietnamese:
        return vietnamese[status]
    return status if status in {
        "active", "expired", "changed", "cancelled"} else status


def _stored_date_text(value: object) -> str | None:
    # Ngày tên tháng/kèm giờ thật là cùng ngày với ISO như hồ sơ/
    # khuyến mại vòng 140/142: chỉ nhận ISO thì hạn thu dạng đó
    # hiện nguyên văn và không báo quá hạn dù migration đã nhận.
    parsed = _member_date_value(value)
    if parsed is not None:
        return parsed.isoformat()
    return _variant_text(value) or None


def _clean_multiline_text(value: object) -> str:
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = "".join(
        ch if ch not in _FILLER_MARKS else " "
        for ch in unicodedata.normalize("NFKC", str(value or ""))
        if unicodedata.category(ch) not in {"Cf", "Cs", "Zl", "Zp"}
        and (ord(ch) >= 32 or ch in "\n\t") and ord(ch) != 127
    ).strip()
    # Mô tả/ghi chú chỉ emoji/ký hiệu là chữ nhìn thấy thật như nhãn
    # hội viên vòng 215: đòi chữ/số thì mô tả gói 🏋️ lưu xong đọc
    # lại thành rỗng. Placeholder ---/chỉ dấu tổ hợp vẫn về rỗng.
    return text if any(
        ch.isalnum() or unicodedata.category(ch).startswith("S")
        for ch in text) else ""


def _normalize_expense_data(data: dict) -> dict:
    """Chi phí biến thể chèn lúc app đang chạy về giá trị thật như
    migration mở DB: ngày dd-mm-yyyy/toàn giác/BLOB không mất khỏi
    lọc kỳ/báo cáo, số tiền nhóm nghìn/toàn giác/âm không tính sai
    lợi nhuận, danh mục/ghi chú vô hình/bidi không hiện dòng trống."""
    data["id"] = _safe_id_or_none(data.get("id")) or 0
    data["spent_on"] = _stored_date_text(data.get("spent_on"))
    data["category"] = _strip_invisible_marks(_visible_label_or(
        data.get("category"), "Chi phí không tên"))
    data["amount_vnd"] = _legacy_stored_int(data.get("amount_vnd"))
    data["note"] = _clean_multiline_text(data.get("note"))
    if "created_at" in data:
        moment = _stored_moment(data.get("created_at"))
        data["created_at"] = (
            moment.strftime("%Y-%m-%d %H:%M:%S") if moment is not None
            else _variant_text(data.get("created_at")) or None)
    # Chỉ trả trường chi phí đã biết: cột thừa đời cũ trong expenses
    # không lọt nguyên văn qua báo cáo/API (vòng 150).
    return {key: data.get(key) for key in (
        "id", "spent_on", "category", "amount_vnd", "note",
        "created_at") if key in data}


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
    try:
        rows = conn.execute(
            f"SELECT t.*, i.invoice_kind AS _invoice_kind FROM {table} t"
            " LEFT JOIN invoices i ON i.id = t.invoice_id").fetchall()
    except sqlite3.Error:
        rows = conn.execute(f"SELECT * FROM {table}").fetchall()
    kind_map: dict[int, object] | None = None
    for row in rows:
        item = dict(row)
        moment = _stored_moment_or_date(item.get(time_column))
        invoice_id = _safe_id_or_none(item.get("invoice_id"))
        kind_raw = item.get("_invoice_kind")
        if kind_raw is None and invoice_id \
                and not isinstance(item.get("invoice_id"), int):
            # invoice_id toàn giác/Ả Rập/BLOB chèn lúc app đang chạy
            # không JOIN được invoices.id: loại hóa đơn về mặc định
            # gói tháng, tách doanh thu vé ngày mất ở báo cáo/
            # dashboard dù theo gói vẫn đúng (vòng 225).
            if kind_map is None:
                try:
                    kind_map = {
                        _safe_id_or_none(r["id"]): r["invoice_kind"]
                        for r in conn.execute(
                            "SELECT id, invoice_kind FROM invoices")
                        .fetchall()
                        if _safe_id_or_none(r["id"])}
                except sqlite3.Error:
                    kind_map = {}
            kind_raw = kind_map.get(invoice_id)
        events.append({
            "invoice_id": invoice_id,
            "invoice_kind": _invoice_kind(kind_raw),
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
    data["name"] = _clean_member_label(data.get("name")) or f"{months} tháng"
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
    # Chỉ trả trường gói đã biết: cột thừa đời cũ trong plans không
    # lọt nguyên văn qua API (vòng 177).
    return {key: data.get(key) for key in (
        "id", "duration_months", "name", "description", "price_vnd",
        "session_limit", "is_active", "deleted_at", "version",
        "created_at", "updated_at") if key in data}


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
    data["invoice_kind"] = _invoice_kind(data.get("invoice_kind"))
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
        # Snapshot chỉ ký hiệu (⭐) là tên thật như tên gói vòng 216:
        # _clean_visible_text đòi chữ/số nên biên nhận mất tên.
        data["promotion_name_snapshot"] = _clean_member_label(
            data.get("promotion_name_snapshot"))
    # Chỉ trả trường hóa đơn đã biết: cột thừa đời cũ trong invoices
    # không lọt nguyên văn qua API (vòng 177).
    return {key: data.get(key) for key in (
        "id", "member_id", "subscription_id", "promotion_id",
        "promotion_name_snapshot", "total_vnd", "discount_vnd",
        "credit_vnd", "cancel_wipe_vnd", "paid_vnd", "status",
        "invoice_kind", "issued_at", "note", "due_date", "code",
        "last_paid_at")
        if key in data}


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
    # Chỉ trả trường phiếu thu đã biết: cột thừa đời cũ trong payments
    # không lọt nguyên văn qua API (vòng 177). Các trường dẫn xuất
    # (member_id/invoice_code/...) do list_payments gắn thêm sau.
    return {key: data.get(key) for key in (
        "id", "invoice_id", "received_by", "amount_vnd", "method",
        "note", "paid_at") if key in data}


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
        # Trần riêng từng loại: xoay tên bịa lấp đầy 20 dòng
        # login_failed trong 5 phút thì lần khóa tài khoản thật sau
        # đó cũng bị nuốt, admin không thấy tài khoản nào bị khóa
        # (vòng 207). login_locked tự nó đã thưa theo từng tài khoản.
        recent = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE action = ? "
            "AND created_at >= datetime('now', '-5 minutes')",
            (action,),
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
        conn: sqlite3.Connection, key: str,
        now: float) -> tuple[list[float], bool, float]:
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (_login_failure_db_key(key),)).fetchone()
    except sqlite3.Error:
        return [], False, 0.0
    if row is None:
        return [], False, 0.0
    try:
        parsed = json.loads(str(row[0] or "[]"))
    except (TypeError, ValueError):
        return [], False, 0.0
    reported = False
    cleared_at = 0.0
    stamps = parsed
    if isinstance(parsed, dict):
        stamps = parsed.get("stamps")
        reported = parsed.get("reported") is True
        raw_cleared = parsed.get("cleared_at")
        if (isinstance(raw_cleared, (int, float))
                and not isinstance(raw_cleared, bool)
                and math.isfinite(float(raw_cleared))):
            cleared_at = float(raw_cleared)
    clean = [
        stamp for stamp in _login_failure_stamps(stamps, now)
        if stamp > cleared_at
    ]
    return clean, reported, cleared_at


def _store_db_login_failures(
        conn: sqlite3.Connection, key: str, stamps: list[float],
        reported: bool, cleared_at: float = 0.0) -> None:
    db_key = _login_failure_db_key(key)
    if not stamps and not reported and not cleared_at:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (db_key,))
        return
    # cleared_at là mốc đăng nhập đúng gần nhất: giữ lại (kể cả khi sổ
    # trống) để bộ nhớ lần sai cũ của bản app khác không hồi sinh đủ
    # 5 lần sau khi bản này đã đăng nhập đúng và xóa sổ trong DB.
    set_setting(conn, db_key, json.dumps(
        {"stamps": stamps, "reported": reported,
         "cleared_at": cleared_at}))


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
        raw_cleared = parsed.get("cleared_at") if isinstance(parsed, dict) else None
        cleared_at = (
            float(raw_cleared)
            if isinstance(raw_cleared, (int, float))
            and not isinstance(raw_cleared, bool)
            and math.isfinite(float(raw_cleared)) else 0.0)
        clean = [stamp for stamp in clean if stamp > cleared_at]
        if clean:
            live.append((max(clean), db_key))
        elif cleared_at and -60 <= now - cleared_at < 300:
            # Mốc đăng nhập đúng còn trong cửa sổ khóa tạm: xóa sớm thì
            # bộ nhớ cũ của bản app khác hồi sinh lần sai đã được xóa.
            live.append((cleared_at, db_key))
        else:
            conn.execute(
                "DELETE FROM app_settings WHERE key = ?", (db_key,))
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
    db_failures, db_reported, db_cleared_at = _db_login_failure_state(
        conn, key, now)
    with _LOGIN_LOCK:
        if len(_login_failures) > 5000:
            # Tên bịa xoay vòng làm bảng phình vô hạn: dọn mục đã hết hạn.
            for stale in [k for k, stamps in _login_failures.items()
                          if not _login_failure_stamps(stamps, now)]:
                _login_failures.pop(stale, None)
                _login_lockout_reported.discard(stale)
        memory_failures = [
            stamp for stamp in _login_failure_stamps(
                _login_failures.get(key, []), now)
            if stamp > db_cleared_at
        ]
        # Cùng một lần sai được ghi cả bộ nhớ lẫn DB (hai bản sao của
        # cùng một sổ): lấy bản dài hơn, không hợp nhất theo mốc thời
        # gian vì nhiều lần sai trong cùng một giây là nhiều lần thật.
        failures = (
            memory_failures if len(memory_failures) >= len(db_failures)
            else db_failures)
        was_locked = (
            key in _login_lockout_reported or db_reported
        ) and not (db_cleared_at and not failures)
        locked = len(failures) >= 5
        report_lock = locked and not was_locked
        if report_lock:
            _login_lockout_reported.add(key)
    if locked:
        if report_lock:
            # Đóng cửa chen sau lúc xét cờ đầu hàm: không ghi audit
            # khóa tạm sau sao lưu đóng cửa, vẫn báo khóa tạm.
            try:
                with _write_txn(conn):
                    current, _reported, current_cleared_at = (
                        _db_login_failure_state(conn, key, now))
                    live_failures = [
                        stamp for stamp in failures
                        if stamp > current_cleared_at
                    ]
                    if current or live_failures:
                        _store_db_login_failures(
                            conn, key,
                            current if len(current) >= len(live_failures)
                            else live_failures,
                            True, cleared_at=current_cleared_at)
                        # Bao khoa tinh theo state tuoi trong khoa ghi: hai
                        # ban app cung cham nguong thi ban sau doc thay
                        # reported=True la khong bao them (vong 183).
                        if not _reported:
                            _audit_login_failure(
                                conn, "login_locked",
                                f"Tài khoản {audit_name} bị khóa tạm 5 phút do đăng nhập sai nhiều lần",
                                commit=False)
            except GymError as exc:
                if "Đang đóng cửa" not in str(exc):
                    raise
                # Chưa ghi được audit khóa: bỏ cờ đã-báo trong bộ nhớ
                # để mở cửa lại, lần khóa còn hiệu lực vẫn báo được.
                with _LOGIN_LOCK:
                    _login_lockout_reported.discard(key)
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
        # Đóng cửa chen lúc kiểm tra mật khẩu (PBKDF2 ngoài khóa):
        # không ghi sổ đếm/audit sau sao lưu đóng cửa, vẫn báo sai
        # mật khẩu như cũ (allow_closing từng ghi sau đóng cửa).
        try:
            with _write_txn(conn):
                db_current, db_reported_now, db_cleared_now = (
                    _db_login_failure_state(conn, key, now))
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
                    memory_current = [
                        stamp for stamp in _login_failure_stamps(
                            _login_failures.get(key, []), now)
                        if stamp > db_cleared_now
                    ]
                    current = list(
                        memory_current
                        if len(memory_current) >= len(db_current)
                        else db_current)
                    # Đợt khóa trước đã hết hạn: cờ đã-báo-khóa phải tắt để
                    # lần khóa sau vẫn ghi nhật ký.
                    # Co reported chi giu khi khoa tam dang co hieu luc (du
                    # 5 moc): het han mot phan thi khoa cu da het, dot khoa
                    # sau la dot moi phai bao lai (vong 183).
                    reported = (
                        (key in _login_lockout_reported or db_reported_now)
                        and len(current) >= 5
                    ) if current else False
                    if not current:
                        _login_lockout_reported.discard(key)
                        reported = False
                    current.append(now)
                    _login_failures[key] = current
                _prune_db_login_failures(conn, now, key)
                _store_db_login_failures(
                    conn, key, current, reported, cleared_at=db_cleared_now)
                _audit_login_failure(
                    conn, "login_failed", f"Đăng nhập sai: {audit_name}",
                    commit=False)
        except GymError as exc:
            if "Đang đóng cửa" not in str(exc):
                raise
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
        _prune_db_login_failures(conn, now, key)
        # Doc lai state tuoi trong khoa ghi: hai ban app dang nhap dung
        # cung luc sau mot lan khoa thi ban sau thay reported=False la
        # khong bao mo khoa them (vong 183).
        _fresh_state = _db_login_failure_state(conn, key, now)
        _fresh_reported = _fresh_state[1]
        # cleared_at chỉ tiến, không lùi: lượt đăng nhập đúng bắt đầu
        # sớm (now cũ) ghi đè mốc xóa mới hơn của lượt song song thì
        # lần sai nằm giữa hai mốc hồi sinh vào sổ.
        _store_db_login_failures(
            conn, key, [], False,
            cleared_at=max(now, _fresh_state[2]))
        if was_locked and _fresh_reported:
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
        # Ngày bắt đầu gói đã chuyển nhượng đọc bằng _member_date_value
        # như vòng chính qua _subscription_rows: _safe_parse_date chỉ
        # đọc ISO/slash/dd-mm-yyyy nên ngày đời cũ dạng tên tháng/Việt
        # ("10 Dec 2026"/"10 tháng 12 năm 2026") thành None, người bán
        # được cấp tập thử lại dù gói đã bắt đầu (tập thử hồi sinh).
        # Ngày thật sự rác vẫn là None nên không tính đã bắt đầu.
        start = _member_date_value(row["start_date"]) if row else None
        if row is None or (start is not None
                           and start.isoformat() <= day_text):
            return True
    return False


def _trial_active(conn: sqlite3.Connection, member_id: int, trial_until: object, day_text: str) -> bool:
    """Tập thử chỉ còn hiệu lực khi chưa từng bắt đầu gói nào: đã đăng ký
    gói (dù đang bảo lưu, hết buổi hay đã hủy) thì tập thử bị thay thế,
    không được hồi sinh để vào tập miễn phí qua mặt gói. Gói xếp hàng
    chưa bắt đầu thì tập thử vẫn dùng được tới ngày gói bắt đầu."""
    trial_day = _member_date_value(trial_until)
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
    # Còn gói khác tập được hôm nay thì hội viên đang tập, không phải
    # đang bảo lưu chỉ vì một gói phụ đang bảo lưu (vòng 210, cùng
    # luật at-risk/sắp hết hạn vòng 195).
    if any(
            item["status"] == "active"
            and (_safe_parse_date(item.get("start_date")) or date.max) <= day
            and (_safe_parse_date(item.get("end_date")) or date.min) >= day
            and not _subscription_frozen_on(item, day, windows)
            and (item["sessions_total"] is None
                 or item["sessions_used"] < item["sessions_total"])
            for item in candidates):
        return "active"
    if any(
            item["status"] == "active"
            and (_safe_parse_date(item.get("start_date")) or date.max) <= day
            and (_safe_parse_date(item.get("end_date")) or date.min) >= day
            and _subscription_frozen_on(item, day, windows)
            for item in candidates):
        return "frozen"
    trial_until = member["trial_until"] if "trial_until" in member.keys() else None
    if _trial_active(conn, member_id, trial_until, day.isoformat()):
        return "trial"
    upcoming = any(
        item["status"] == "active"
        and (_safe_parse_date(item.get("start_date")) or date.min) > day
        and _safe_parse_date(item.get("end_date")) is not None
        for item in candidates)
    if upcoming:
        return "pending"
    # Khách vé ngày chưa đăng ký gói không phải "hết hạn": trạng thái
    # riêng để không lên nhắc hết hạn/thống kê hội viên hết hạn. Đã
    # chuyển đổi/gói sắp bắt đầu thì là hội viên (vòng 230).
    if "member_kind" in member.keys() and _is_lead_values(
            member["member_kind"],
            member["converted_at"] if "converted_at" in member.keys()
            else None):
        return "lead"
    return "expired"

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


def _canonical_enrolled_face_codes(
        conn: sqlite3.Connection) -> dict[int, str]:
    """Mã mặt đang sống của từng hội viên: dòng enrolled mới nhất.

    DB đời cũ có thể còn nhiều dòng enrolled cho một người (đổi mã
    lúc app cũ chỉ ghi dòng mới): hồ sơ hiện mã mới nhất nên mã cũ
    không được quét/tìm/chặn người khác lấy nữa. Dòng mới nhất rỗng
    cũng thắng dòng cũ có mã như get_face_external_id đã đọc."""
    result: dict[int, str] = {}
    for row in conn.execute(
            "SELECT member_id, external_member_id, status"
            " FROM member_face_enrollments ORDER BY id DESC").fetchall():
        if _variant_key(row["status"]) != "enrolled":
            continue
        member_id = _safe_id_or_none(row["member_id"])
        if member_id and member_id not in result:
            result[member_id] = _variant_text(row["external_member_id"])
    return result


def _validate_face_code(external: str) -> None:
    # Ký tự điều khiển (xuống dòng/NUL/tab) trong mã mặt không bao giờ
    # khớp lượt quét thật và vỡ hiển thị/nhật ký.
    # Ký tự vô hình/đảo chiều trong mã mặt: lượt quét thật chứa chúng bị
    # _clean_scan_code coi như không có mã, mã đã đăng ký không bao giờ
    # khớp được, hồ sơ chờ quét mặt vĩnh viễn.
    # Mã placeholder (unknown/0/N/A/---...) lượt quét bỏ qua như
    # không có mã: đăng ký được là hồ sơ chờ quét mặt vĩnh viễn.
    if external and _is_placeholder_code(external):
        raise GymError("Mã mặt không hợp lệ")
    if any(ord(ch) < 32 or ord(ch) == 127
           or unicodedata.category(ch) in {"Cf", "Cs"}
           or ch in _FILLER_MARKS
           or _is_invisible_mark(ch) for ch in external):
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
        # Mã mặt chữ số Ả Rập lưu dạng ASCII như toàn giác: máy quét
        # gửi FACE123 phải khớp mã đã đăng ký FACE١٢٣.
        external = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in external)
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
        cur = conn.execute(
            """
            INSERT INTO member_face_enrollments(member_id, external_member_id, status, enrolled_at)
            VALUES (?, ?, 'enrolled', CURRENT_TIMESTAMP)
            """,
            (member_id, external),
        )
        chosen_id = int(cur.lastrowid)
    else:
        chosen_id = int(row["id"])
        conn.execute(
            """
            UPDATE member_face_enrollments
            SET external_member_id = ?, status = 'enrolled', enrolled_at = CURRENT_TIMESTAMP,
                member_id = ?
            WHERE id = ?
            """,
            (external, member_id, chosen_id),
        )
    # Dòng enrolled cũ còn sót của chính hội viên này phải tắt hẳn:
    # để nguyên thì mã cũ vẫn là mã đang sống ở đường đọc chưa
    # canonical và hồi sinh khi dòng mới bị tắt tay.
    for other in conn.execute(
            "SELECT id, member_id, status FROM member_face_enrollments"
            " WHERE member_id = ? OR typeof(member_id) <> 'integer'",
            (member_id,)).fetchall():
        if int(other["id"]) == chosen_id:
            continue
        if _safe_id_or_none(other["member_id"]) != member_id:
            continue
        if _variant_key(other["status"]) == "enrolled":
            conn.execute(
                "UPDATE member_face_enrollments"
                " SET status = 'disabled', member_id = ? WHERE id = ?",
                (member_id, int(other["id"])))
    if commit:
        conn.commit()


def _avatar_usable(conn: sqlite3.Connection, avatar: str) -> bool:
    """Ảnh hồ sơ còn dùng được không: /faces/ mà file đã mất (dọn ổ, chuyển
    máy) thì prefix vẫn "đẹp" nên ảnh quét mới không bao giờ thay vào,
    hồ sơ/toast vỡ ảnh vĩnh viễn."""
    if avatar.lower().startswith(("http://", "https://")):
        # URL credential/gạch ngược persist/_clean_avatar_value đã
        # loại: coi là dùng được thì ảnh quét mới không thay vào,
        # hồ sơ giữ URL lộ credential vĩnh viễn.
        return bool(_clean_avatar_value(avatar))
    if avatar.lower().startswith("data:image/"):
        return bool(_clean_avatar_value(avatar))
    if avatar.lower().startswith("/faces/"):
        # Query/fragment và tên URL-encoded (x.jpg?v=1, face%20a.jpg)
        # hồ sơ/JS/migration đều hiện được khi file thật còn đó: xét
        # nguyên văn thì tạo hội viên bỏ mất avatar, ảnh quét mới
        # thay oan ảnh cũ còn dùng được.
        import urllib.parse
        name = urllib.parse.unquote(
            avatar[len("/faces/"):].split("?", 1)[0].split("#", 1)[0])
        if not name or "/" in name or "\\" in name or ".." in name:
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
            # Gói xếp hàng chưa bắt đầu: ngày còn lại không vượt tổng
            # số ngày của gói (41/31 ngày là số vô nghĩa với khách).
            sub["days_remaining"] = min(
                max((end_day - today()).days + 1, 0), sub["total_days"])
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
            # Ngày gói đời cũ dạng tên tháng/kèm giờ thật là cùng một
            # ngày với ISO: giữ nguyên văn thì bảo lưu/đổi/hủy parse
            # ngày vỡ và gói mất khỏi trạng thái đang tập.
            parsed_day = _member_date_value(data.get(key))
            data[key] = (
                parsed_day.isoformat() if parsed_day is not None
                else _stored_date_text(data.get(key)))
    data["bonus_days_applied"] = min(
        _legacy_stored_int(data.get("bonus_days_applied")), 36500)
    # Ngày tặng tay lưu riêng khỏi ngày tặng khuyến mại.
    data["manual_bonus_days"] = min(
        _legacy_stored_int(data.get("manual_bonus_days")), 36500)
    data["queue_shift_days"] = _safe_queue_shift(
        data.get("queue_shift_days"))
    plan_data = _normalize_plan_data(dict(plan)) if plan else None
    plan_snapshot = _clean_member_label(data.get("plan_name_snapshot"))
    data["plan_name_snapshot"] = plan_snapshot
    data["plan_name"] = (
        _clean_member_label(data.get("plan_name"))
        or plan_snapshot
        or (plan_data["name"] if plan_data else "Không rõ gói"))
    if plan_data is not None:
        data["plan_price_vnd"] = plan_data["price_vnd"]
    promotion_snapshot = _clean_member_label(
        data.get("promotion_name_snapshot"))
    data["promotion_name_snapshot"] = promotion_snapshot
    data["promotion_name"] = (
        _clean_member_label(data.get("promotion_name"))
        or promotion_snapshot
        or _clean_member_label(promotion.get("name") if promotion else "")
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
    # Chỉ trả trường đăng ký đã biết + trường dẫn xuất: cột thừa đời
    # cũ trong subscriptions không lọt qua dashboard/API (vòng 150).
    known = (
        "id", "member_id", "plan_id", "promotion_id",
        "promotion_name_snapshot", "plan_name_snapshot",
        "missed_promotions_snapshot", "bonus_from_subscription_id",
        "start_date", "end_date", "sessions_total", "sessions_used",
        "bonus_days_applied", "manual_bonus_days", "queue_shift_days", "frozen_from",
        "frozen_until", "status", "renewed_from_id", "created_at",
        "updated_at", "plan_name", "plan_price_vnd", "promotion_name",
        "member_code", "member_name", "member_avatar",
        "missed_promotions", "member_deleted")
    return _decorate_subscription(
        {key: data[key] for key in known if key in data})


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
        start = _member_date_value(row["frozen_from"])
        end = _member_date_value(row["frozen_until"])
        if subscription_id and start and end and end >= start:
            windows.setdefault(subscription_id, set()).add((start, end))
    return {key: sorted(value) for key, value in windows.items()}


def _subscription_frozen_on(
        subscription: dict, day: date,
        windows_by_subscription: dict[int, list[tuple[date, date]]] | None = None,
        conn: sqlite3.Connection | None = None) -> bool:
    frozen_from = _member_date_value(subscription.get("frozen_from"))
    frozen_until = _member_date_value(subscription.get("frozen_until"))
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
    # Mã chèn dấu tổ hợp/chữ số Unicode là cùng mã như khóa quét
    # mặt _identity_key/JS faceCodeKey: so strip/lower nguyên văn
    # thì mã đã gắn thành mặt lạ ở chuông, mặt lạ cùng mã đếm hai
    # lần và hồ sơ báo chờ quét mặt dù đã quét (vòng 225).
    identifiers = {_identity_key(code),
                   _identity_key(face_external_id)}
    digits = normalize_phone(phone or "")
    if digits:
        identifiers.add(digits)
        identifiers.add(digits[1:] if digits.startswith("0") else digits)
        identifiers.add("+84" + (digits[1:] if digits.startswith("0") else digits))
    return {item for item in identifiers if item}


def _event_identifier_matches(external: object, identifiers: set[str]) -> bool:
    text = _identity_key(external)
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
    data["full_name"] = _clean_member_label(
        data.get("full_name")) or f"Hội viên {code}"
    phone = _variant_text(data.get("phone"))
    data["phone"] = normalize_phone(phone) or phone
    data["email"] = (_clean_email_value(data.get("email"))
                     or _clean_visible_text(data.get("email")))
    for key in ("gender", "address"):
        data[key] = _clean_member_label(data.get(key))
    data["note"] = _visible_note_text(data.get("note"))
    # Chỉ lọc scheme lạ: /faces/ mất file vẫn giữ nguyên hồ sơ cũ để
    # đường sửa avatar rác không xóa mất ảnh đã lưu (vòng 65).
    data["avatar_path"] = persist_face_image(
        _variant_text(data.get("avatar_path")), None)
    born = _member_date_value(data.get("birth_date"))
    data["birth_date"] = (
        born.isoformat()
        if born is not None and date(1900, 1, 1) <= born <= today()
        else (_variant_text(data.get("birth_date")) or None))
    trial = _member_date_value(data.get("trial_until"))
    data["trial_until"] = (
        trial.isoformat()
        if trial is not None and trial <= today() + timedelta(days=30)
        else None)
    data["is_locked"] = _member_locked_value(data.get("is_locked"))
    data["converted_at"] = _canonical_utc_text(data.get("converted_at"))
    data["member_kind"] = (
        "lead" if _is_lead_values(
            data.get("member_kind"), data.get("converted_at"))
        else "member")
    data["lead_status"] = _lead_status(data.get("lead_status"))
    data["deleted_at"] = (
        _canonical_utc_text(data.get("deleted_at"))
        if _soft_deleted(data.get("deleted_at")) else None)
    data["version"] = max(_safe_version(data.get("version")), 0)
    for key in ("created_at", "updated_at"):
        if key in data:
            # Giờ biến thể dd-mm-yyyy/toàn giác nguyên văn qua API làm
            # hồ sơ/danh sách lệch chuẩn UTC như tài khoản vòng 117.
            data[key] = _canonical_utc_text(data.get(key)) or None
    # Chỉ trả trường hội viên đã biết: cột thừa đời cũ trong members
    # không lọt nguyên văn qua danh sách/hồ sơ/API (vòng 177; users
    # vòng 132, subscriptions/checkins/expenses vòng 150 đã làm trước).
    return {key: data.get(key) for key in (
        "id", "code", "full_name", "phone", "email", "gender",
        "birth_date", "address", "avatar_path", "note", "is_locked",
        "trial_until", "member_kind", "lead_status", "converted_at",
        "created_at", "updated_at", "deleted_at",
        "version") if key in data}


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
    # Công nợ hồ sơ/chuông không tính hóa đơn vé ngày: vé chưa trả QR
    # là khoản chờ thu tại quầy vé, không phải công nợ gói tập.
    data["debt_vnd"] = sum(
        invoice_debt(item)
        for item in (
            _normalize_invoice_data(dict(row), ledger)
            for row in conn.execute("SELECT * FROM invoices").fetchall())
        if item.get("member_id") == int(member["id"])
        and item.get("invoice_kind") != "day_ticket")
    data["has_day_ticket_today"] = _valid_day_ticket(
        conn, int(member["id"]), today()) is not None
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
        f"SELECT member_id, start_date FROM subscriptions"
        f" WHERE member_id IN ({placeholders})",
        tuple(member_ids),
    ).fetchall():
        mid = int(r["member_id"] or 0)
        if mid not in member_id_set:
            continue
        previous_ids.add(mid)
        start_day = _member_date_value(r["start_date"])
        if start_day is not None and start_day.isoformat() <= day_text:
            started_ids.add(mid)
    # Nhật ký chuyển nhượng đọc cùng một parser với hồ sơ
    # (_transferred_away_map): CAST/substr SQL nguyên văn trượt
    # action/dấu cách/chữ số toàn giác đời cũ nên danh sách báo
    # trial trong khi hồ sơ báo expired (hoặc ngược lại).
    transferred_map = _transferred_away_map(conn)
    transferred_ids = [
        sub_id for mid in member_ids
        for sub_id in transferred_map.get(mid, [])]
    transferred_starts: dict[int, object] = {}
    if transferred_ids:
        marks = ",".join("?" for _ in transferred_ids)
        transferred_starts = {
            int(r["id"]): r["start_date"]
            for r in conn.execute(
                f"SELECT id, start_date FROM subscriptions"
                f" WHERE id IN ({marks})", tuple(transferred_ids)).fetchall()
        }
    for mid in member_ids:
        sub_ids = transferred_map.get(mid, [])
        if not sub_ids:
            continue
        previous_ids.add(mid)
        for sub_id in sub_ids:
            if sub_id not in transferred_starts:
                started_ids.add(mid)
                continue
            start_day = _member_date_value(transferred_starts[sub_id])
            if start_day is not None and start_day.isoformat() <= day_text:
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
    ticket_today_ids: set[int] = set()
    ledger = _invoice_ledger(conn)
    try:
        # Vé ngày hôm nay đọc cùng query hóa đơn (LEFT JOIN): quét
        # riêng bảng vé là chuông thông báo vượt trần query vòng 29.
        # invoice_id/valid_date vé biến thể (toàn giác/dd-mm-yyyy)
        # không JOIN/so nguyên văn được: vé biến thể nối mọi hóa đơn
        # rồi xét mã/ngày thật ở Python, vẫn một query cho chuông.
        invoice_rows = conn.execute(
            "SELECT i.*, t.member_id AS _ticket_member_id,"
            " t.invoice_id AS _ticket_invoice_id,"
            " t.valid_date AS _ticket_valid_date,"
            " t.status AS _ticket_status,"
            " t.deleted_at AS _ticket_deleted_at"
            " FROM invoices i LEFT JOIN day_tickets t"
            " ON t.invoice_id = i.id"
            " OR typeof(t.invoice_id) <> 'integer'").fetchall()
    except sqlite3.Error:
        invoice_rows = conn.execute("SELECT * FROM invoices").fetchall()
    seen_invoice_ids: set[int] = set()
    for r in invoice_rows:
        raw = dict(r)
        item = _normalize_invoice_data(dict(r), ledger)
        if item.get("invoice_kind") == "day_ticket":
            ticket_member = _safe_id_or_none(raw.get("_ticket_member_id"))
            ticket_day = _member_date_value(raw.get("_ticket_valid_date"))
            if (ticket_member in member_id_set
                    and _safe_id_or_none(raw.get("_ticket_invoice_id"))
                    == item.get("id")
                    and ticket_day is not None
                    and ticket_day.isoformat() == day_text
                    and not _day_ticket_cancelled(
                        raw.get("_ticket_status"))
                    and not _soft_deleted(raw.get("_ticket_deleted_at"))
                    and not _invoice_cancelled(item.get("status"))
                    and invoice_debt(item) <= 0):
                ticket_today_ids.add(ticket_member)
            continue
        if item.get("id") in seen_invoice_ids:
            continue
        seen_invoice_ids.add(item.get("id"))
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
        elif active is not None:
            # Gói phụ bảo lưu không che gói đang tập được (vòng 210).
            status = "active"
        elif mid in frozen_ids:
            status = "frozen"
        elif (_member_date_value(member["trial_until"]) if "trial_until" in member.keys() else None) is not None and day_text <= _member_date_value(member["trial_until"]).isoformat() <= (today() + timedelta(days=30)).isoformat() and mid not in started_ids:
            status = "trial"
        elif mid in upcoming_ids:
            status = "pending"
        elif "member_kind" in member.keys() and _is_lead_values(
                member["member_kind"],
                member["converted_at"]
                if "converted_at" in member.keys() else None):
            status = "lead"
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
        data["has_day_ticket_today"] = mid in ticket_today_ids
        result.append(data)
    return result


@_read_snapshot
def list_members(conn: sqlite3.Connection, query: str = "") -> list[dict]:
    query = (query or "").strip()
    # Danh sách hội viên không gồm khách vé ngày chưa đăng ký gói
    # (hồ sơ tiềm năng ở trang Vé ngày): lẫn vào là tổng hội viên,
    # nhắc hết hạn và chuông công nợ đều sai.
    all_rows = [
        row for row in conn.execute(
            "SELECT * FROM members ORDER BY full_name COLLATE NOCASE"
        ).fetchall()
        if not _soft_deleted(row["deleted_at"])]
    lead_ids = {
        int(row["id"]) for row in all_rows
        if "member_kind" in row.keys() and _is_lead_values(
            row["member_kind"],
            row["converted_at"] if "converted_at" in row.keys()
            else None)}
    if lead_ids:
        # Khách vé ngày đời cũ đã có gói còn hiệu lực/sắp bắt đầu là
        # hội viên thật: loại theo member_kind trần thì biến mất khỏi
        # danh sách hội viên mà chăm sóc vé ngày cũng không còn (230).
        official_ids = {
            item["member_id"]
            for item in _subscription_rows(conn, lead_ids)
            if item["status"] == "active"
            and (_safe_parse_date(item.get("end_date")) or date.min)
            >= today()}
        lead_ids -= official_ids
    rows = [row for row in all_rows if int(row["id"]) not in lead_ids]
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
    # Tên chỉ ký hiệu (⭐) là tên nhìn thấy thật như tên gói vòng 216/
    # giới tính vòng 215; placeholder dấu câu (---) vẫn bị chặn.
    if full_name and not any(
            ch.isalnum()
            or unicodedata.category(ch).startswith("S")
            for ch in full_name):
        raise GymError("Họ tên không hợp lệ")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS
           or unicodedata.category(ch) == "Cs" for ch in note):
        raise GymError("Ghi chú không hợp lệ")
    # Ghi chú chỉ filler vô hình là ghi chú trống (vòng 230), không
    # phải lỗi: lưu về rỗng như dữ liệu đời cũ đọc lên.
    if ("".join(ch for ch in note if ch not in _FILLER_MARKS).strip()
            and not _visible_note_text(note)):
        raise GymError("Ghi chú không hợp lệ")
    # Độ dài đo sau chuẩn hóa như khi đọc hồ sơ: ligature 'ﬁ' nở thành
    # 'fi' qua NFKC nên 60 ký tự lưu thành tên 120 ký tự rồi form sửa
    # gửi lại bị chặn; khoảng trắng thừa gộp lại thì tên nhìn thấy
    # ngắn không bị chặn oan.
    if len(_clean_member_label(full_name)) > 100:
        raise GymError("Họ tên quá dài (tối đa 100 ký tự)")
    if len(unicodedata.normalize("NFKC", email).strip()) > 100:
        raise GymError("Email quá dài (tối đa 100 ký tự)")
    if len(_clean_visible_text(address)) > 200:
        raise GymError("Địa chỉ quá dài (tối đa 200 ký tự)")
    if len(unicodedata.normalize("NFKC", note).strip()) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")


def validate_member_contact(phone: str, email: str) -> None:
    email = _clean_email_value(email)
    # normalize_phone bỏ hết chữ cái nên "abc0901234567xyz" từng lưu thành
    # SĐT hợp lệ: chỉ nhận số và dấu phân cách quen thuộc, + ở đầu.
    raw = unicodedata.normalize("NFKC", str(phone or "")).strip()
    # Chữ số thập phân Unicode (Ả Rập/Devanagari) và dấu ngăn gạch
    # chéo/gạch dưới là cùng số với dạng thường như tìm kiếm vòng
    # 136: normalize_phone đọc được nhưng kiểm tra nhập lại từ chối.
    raw = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in raw)
    # Dấu ngăn dán từ Word/web (gạch dài en/em, chấm giữa, tab) là
    # cùng một số như gạch thường normalize_phone đã đọc: từ chối thì
    # lễ tân dán SĐT từ tin nhắn/Word không thêm được hội viên.
    raw = re.sub(r"[\u2010-\u2015\u2212\u00b7\u2022\u30fb\t]", "-", raw)
    # Dấu ngăn dán từ danh bạ/tin nhắn (: ; | [ ] ~ * # = \\) là cùng
    # một số như dấu ngăn tìm kiếm vòng 226: normalize_phone đọc đúng
    # mà kiểm tra nhập từ chối thì không thêm được hội viên (230).
    if re.search(r"[^0-9+ .()\-/_:;|\[\]{}~*#=\\\\]", raw) or raw.count("+") > 1 or ("+" in raw and not raw.startswith("+")):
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
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    born = _member_date_value(value)
    if born is None:
        raise GymError("Ngày tháng không hợp lệ")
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
    # Mã placeholder (UNKNOWN/0/null/none) lượt quét bỏ qua như
    # không có mã: tạo được là quét mã hội viên không bao giờ nhận.
    if _is_placeholder_code(code):
        raise GymError("Mã hội viên không hợp lệ")


def _identity_key(value: object) -> str:
    """Khóa so mã nhận diện: NFKC + bỏ khoảng trắng/vô hình + thường.
    Mã đời cũ toàn giác/thừa khoảng trắng (' ＨＶ9001 ') là cùng mã với
    HV9001 ở lượt quét, so chính xác thì tạo trùng mã/mã mặt được."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = _strip_invisible_mn(
        unicodedata.normalize("NFKC", str(value or "")))
    # Chữ số thập phân Unicode khác (Ả Rập FACE١٢٣) và dấu tổ hợp
    # (COMB\u0301INE) là cùng mã nhận diện với dạng ASCII/thường như
    # tìm kiếm/SĐT đã đọc: giữ nguyên thì quét FACE123/COMBINE không
    # khớp mã đã đăng ký, hồ sơ chờ quét mặt vĩnh viễn.
    text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in unicodedata.normalize("NFD", text))
    text = "".join(
        ch for ch in text
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in ("Cf", "Cc", "Mn", "Me"))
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
            "SELECT id, code, phone, deleted_at FROM members WHERE id <> ?",
            (member_id,)):
        if _soft_deleted(row["deleted_at"]):
            continue
        if code_phone and normalize_phone(row["phone"]) == code_phone:
            return True
        if _identity_key(
                _member_display_code(row["id"], row["code"])) in variant_keys:
            return True
    return False


def _face_external_in_use(conn: sqlite3.Connection, external: str, member_id: int) -> bool:
    key = _identity_key(external)
    if not key:
        return False
    # Mã mặt đã gắn cho hội viên khác (đang hoạt động) thì không dùng
    # lại được, kể cả mã đời cũ toàn giác/thừa khoảng trắng.
    # Chỉ mã enrolled mới nhất của mỗi người là mã đang sống: mã cũ
    # đã đổi không chặn người khác lấy nữa như hồ sơ/quét đã bỏ qua.
    canonical = _canonical_enrolled_face_codes(conn)
    owners = _member_lookup_for_ids(conn, set(canonical))
    if any(
            owner_id != member_id
            and owner_id in owners
            and not _soft_deleted(owners[owner_id].get("deleted_at"))
            and _identity_key(external_code) == key
            for owner_id, external_code in canonical.items()):
        return True
    # Mã hội viên cũng là mã nhận diện mặc định (resolve_face_member đối
    # chiếu mã hội viên TRƯỚC mã mặt): không ai được lấy mã hội viên của
    # người khác làm mã mặt — kể cả khi chủ mã đã đổi mã mặt khác hoặc đã bị
    # xóa (mã hội viên không bao giờ dùng lại, khôi phục vẫn nhận về chủ mã).
    return any(
        _identity_key(_member_display_code(row["id"], row["code"])) == key
        for row in conn.execute(
            "SELECT id, code FROM members WHERE id <> ?", (member_id,)))


def _usable_avatar_or_empty(conn: sqlite3.Connection, avatar: str) -> str:
    """Avatar /faces/ đúng dạng nhưng file không tồn tại thì hồ sơ vỡ ảnh
    vĩnh viễn và chặn ảnh quét mới thay vào: coi như chưa có ảnh."""
    return avatar if _avatar_usable(conn, avatar) else ""


@_serialized
def create_member(conn: sqlite3.Connection, payload: dict, created_by: int | None = None) -> dict:
    # Khóa payload biến thể (fullName/phoneNumber/trialDays...) gửi
    # thẳng API từng bị bỏ qua lặng lẽ, báo thiếu họ tên/SĐT dù đã
    # gửi đủ — cùng lớp lỗi khóa payload vòng 141–147 ở gói/khuyến
    # mại/tiền/POS/tài khoản/cài đặt.
    payload = _canonical_payload(payload, (
        "full_name", "phone", "email", "address", "note", "gender",
        "birth_date", "trial_days", "is_locked", "code",
        "face_external_id", "avatar_path",
    ), aliases={
        "emailAddress": "email",
        "faceCode": "face_external_id",
        "phoneNumber": "phone",
    })
    full_name = _text_value(payload.get("full_name", ""), "Họ tên")
    raw_phone = _text_value(payload.get("phone", ""), "Số điện thoại")
    phone = normalize_phone(raw_phone)
    if not full_name or not phone:
        raise GymError("Hội viên cần họ tên và số điện thoại")
    email = _clean_email_value(
        _text_value(payload.get("email", ""), "Email"))
    validate_member_contact(raw_phone, email)
    address = _text_value(payload.get("address", ""), "Địa chỉ")
    note = _text_value(payload.get("note", ""), "Ghi chú")
    gender = _text_value(payload.get("gender", ""), "Giới tính")
    validate_member_text(full_name, email, address, note, gender)
    # Lưu dạng đã chuẩn hóa như khi đọc hồ sơ, không lưu ligature/
    # khoảng trắng thừa để lần mở form sau hiện một dạng khác.
    full_name = _clean_member_label(full_name)
    address = _clean_member_label(address)
    gender = _clean_member_label(gender)
    note = _visible_note_text(note)
    if len(gender) > 30:
        raise GymError("Giới tính quá dài")
    validate_birth_date(payload.get("birth_date"))
    birth_date = validate_birth_date(payload.get("birth_date"))
    trial_days = _parse_int(payload.get("trial_days") or 0, "Số ngày tập thử không hợp lệ")
    if trial_days < 0 or trial_days > 30:
        raise GymError("Số ngày tập thử phải từ 1 đến 30")
    is_locked = _locked_bool_value(payload.get("is_locked", 0))
    if trial_days > 0 and is_locked:
        raise GymError("Hội viên đang bị tạm khóa, không cho tập thử được")
    code = unicodedata.normalize(
        "NFKC", _text_value(payload.get("code", ""), "Mã hội viên")
    )
    # Mã HV chữ số Ả Rập (HV١٢٣) là cùng mã HV123 như toàn giác đã
    # chuẩn hóa: giữ nguyên thì _validate_member_code từ chối oan.
    code = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in code) or next_member_code(conn)
    if len(code) > 32:
        raise GymError("Mã hội viên quá dài (tối đa 32 ký tự)")
    _validate_member_code(code)
    if _member_code_phone_collision(conn, code, phone):
        raise GymError("Mã hội viên hoặc số điện thoại trùng mã nhận diện của hội viên khác")
    if _phone_in_use(conn, phone):
        # SĐT đã có hồ sơ khách vé ngày: tạo hồ sơ mới là trùng người
        # và mất lịch sử vé; chỉ lễ tân sang trang Vé ngày đăng ký gói
        # ngay trên hồ sơ cũ.
        lead = next((
            row for row in conn.execute("SELECT * FROM members")
            if not _soft_deleted(row["deleted_at"])
            and normalize_phone(row["phone"]) == phone
            and _is_lead_values(
                dict(row).get("member_kind"),
                dict(row).get("converted_at"))), None)
        if lead is not None:
            raise GymError(
                "Số điện thoại đã có hồ sơ khách vé ngày, hãy mở trang "
                "Vé ngày để đăng ký gói trên hồ sơ cũ, không tạo hồ sơ trùng")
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
                gender,
                birth_date,
                address,
                _usable_avatar_or_empty(conn, persist_face_image(_text_value(payload.get("avatar_path", ""), "Ảnh đại diện"), db_dir_for_conn(conn))),
                note,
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


def _transferred_away_map(
        conn: sqlite3.Connection) -> dict[int, list[int]]:
    """Gói từng chuyển nhượng đi theo người bán, đọc nhật ký biến thể.

    Action thừa khoảng trắng/toàn giác, detail thừa dấu cách/dấu
    chấm cuối/không dấu/chữ số toàn giác đời cũ vẫn là cùng một
    lượt chuyển nhượng: so nguyên văn thì người bán thành người
    mới lại (tập thử/khuyến mại lần hai) và danh sách lệch hồ sơ."""
    if not conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name = 'audit_logs'"
    ).fetchone():
        return {}
    result: dict[int, list[int]] = {}
    pattern = re.compile(
        r"^goi #(\d+) chuyen tu hoi vien (\d+) sang (\d+)\.?$")
    for row in conn.execute(
            "SELECT action, detail FROM audit_logs").fetchall():
        if _variant_key(row["action"]) != "transfer_subscription":
            continue
        text = " ".join(_strip_diacritics(row["detail"]).split())
        match = pattern.match(text)
        if not match:
            continue
        sub_id, seller_id = int(match.group(1)), int(match.group(2))
        ids = result.setdefault(seller_id, [])
        if sub_id not in ids:
            ids.append(sub_id)
    return result


def _transferred_away_ids(
        conn: sqlite3.Connection, member_id: int) -> list[int]:
    """Gói hội viên từng giữ rồi chuyển nhượng đi: dòng subscriptions
    đã sang tên người nhận nên đếm theo member_id hiện tại thì người
    bán thành "người mới" lại (tập thử/khuyến mại người mới lần hai).
    Nhật ký chuyển nhượng là dấu vết còn lại của lịch sử đó."""
    return _transferred_away_map(conn).get(int(member_id), [])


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
    existing_trial = _member_date_value(member.get("trial_until"))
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
    # Khóa payload biến thể phải chuẩn hóa TRƯỚC khi kiểm tra version:
    # expectedVersion 999999 từng không bị chặn mà version vẫn tăng,
    # khóa lạc quan bị lách, sửa hồ sơ báo thành công mà không đổi gì.
    payload = _canonical_payload(payload, (
        "full_name", "phone", "email", "address", "note", "gender",
        "birth_date", "is_locked", "code", "face_external_id",
        "avatar_path", "expected_version",
    ), aliases={
        "emailAddress": "email",
        "faceCode": "face_external_id",
        "phoneNumber": "phone",
    })
    current = get_member(conn, member_id)
    _check_version(current, payload, "Hội viên")
    # Mã hội viên không đổi được: gửi mã khác từng bị bỏ qua lặng lẽ, lễ
    # tân tưởng đã đổi mã trong khi máy quét vẫn đối chiếu mã cũ.
    # null là không gửi (giữ nguyên), chuỗi rỗng mới là xóa/reset tường
    # minh: API sửa từng phần gửi null từng xóa mất avatar, reset mã
    # mặt về mã hội viên hoặc báo lỗi tên/SĐT/khóa.
    sent = {key for key, value in payload.items() if value is not None}
    if current.get("member_kind") == "lead" and "face_external_id" in sent:
        raise GymError(
            "Khách vé ngày chưa quét mặt; đăng ký gói thành hội viên "
            "rồi mới gắn mã mặt")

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
    email = _clean_email_value(field("email", "Email"))
    address = field("address", "Địa chỉ")
    note = field("note", "Ghi chú")
    gender = field("gender", "Giới tính")
    # Form sửa gửi lại nguyên văn SĐT/email đời cũ không hợp lệ thì
    # giữ nguyên như ngày sinh/vượt trần đã làm: kiểm tra chặt cả hai
    # thì không sửa được tên/địa chỉ. Chỉ trường thật sự đổi mới xét.
    phone_changed = "phone" in sent and (
        phone != normalize_phone(str(current["phone"] or ""))
        or bool(re.search(r"[A-Za-z]", raw_phone))
        or (raw_phone.strip() != str(current["phone"] or "").strip()
            and not (9 <= len(phone) <= 11)))
    email_changed = (
        "email" in sent
        and email != _clean_email_value(current["email"]))
    if phone_changed or email_changed:
        validate_member_contact(
            raw_phone if phone_changed else "0900000000",
            email if email_changed else "")
    # Giá trị đời cũ đã vượt trần (ligature nở qua NFKC) mà form gửi
    # lại nguyên văn thì giữ được như sản phẩm vòng 129; đặt giá trị
    # mới vượt trần vẫn chặn ở validate_member_text.
    normalized = {
        "full_name": _clean_member_label(full_name),
        "email": email,
        "address": _clean_member_label(address),
        "note": _visible_note_text(note),
        "gender": _clean_member_label(gender),
    }
    caps = {"full_name": 100, "email": 100, "address": 200,
            "note": 1000, "gender": 30}

    def validation_value(key: str, raw: str) -> str:
        if key not in sent:
            return "x" if key == "full_name" else ""
        if (normalized[key] == str(current[key] or "")
                and len(normalized[key]) > caps[key]):
            return "x" if key == "full_name" else ""
        return raw

    validate_member_text(
        validation_value("full_name", full_name),
        validation_value("email", email) if not email_changed else email,
        validation_value("address", address),
        validation_value("note", note),
        validation_value("gender", gender),
    )
    full_name = normalized["full_name"]
    email = normalized["email"]
    address = normalized["address"]
    note = normalized["note"]
    gender = normalized["gender"]
    if ("gender" in sent and len(gender) > 30
            and gender != str(current["gender"] or "")):
        raise GymError("Giới tính quá dài")
    if "birth_date" in sent:
        # Ngày sinh đời cũ ở tương lai (dữ liệu lỗi từ trước) mà form
        # gửi lại nguyên văn thì giữ, không chặn sửa hồ sơ: chỉ ngày
        # sinh mới khác ngày đã lưu mới kiểm tra lại như nhập mới.
        submitted_day = _member_date_value(payload.get("birth_date"))
        stored_day = _member_date_value(current["birth_date"])
        if (submitted_day is not None and stored_day is not None
                and submitted_day == stored_day):
            birth_date = current["birth_date"]
        else:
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
                _locked_bool_value(payload["is_locked"]) if "is_locked" in sent
                else _member_locked_value(current["is_locked"]),
                _member_next_version(conn, member_id),
                member_id,
            ),
        )
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        raise GymError("Số điện thoại đã tồn tại") from exc
    # Khóa/mở khóa hội viên và đổi mã mặt qua form sửa hồ sơ là thao
    # tác nhạy cảm: chi tiết giống hệt lần sửa tên/SĐT thì admin không
    # biết ai khóa người hay gắn mã mặt mới (vòng 222).
    member_flags = []
    old_locked = _member_locked_value(current["is_locked"])
    new_locked = (
        _locked_bool_value(payload["is_locked"]) if "is_locked" in sent
        else old_locked)
    if new_locked != old_locked:
        member_flags.append("khóa hội viên" if new_locked else "mở khóa hội viên")
    if "face_external_id" in sent and face_external and _identity_key(
            face_external) != _identity_key(
                current.get("face_code") or current.get("code")):
        member_flags.append(f"đổi mã mặt {face_external}")
    audit(
        conn, user_id, "update_member",
        f"Hội viên #{member_id} sửa thông tin: {full_name}, {phone}"
        + (f" ({'; '.join(member_flags)})" if member_flags else ""))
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
    if member.get("member_kind") == "lead":
        raise GymError(
            "Khách vé ngày chưa quét mặt; đăng ký gói thành hội viên "
            "rồi mới gắn mã mặt")
    # Khóa biến thể externalMemberId/faceCode bị bỏ qua báo thiếu mã
    # như khóa payload vòng 141–144 (vòng 145).
    payload = _canonical_payload(
        payload, ("external_member_id", "face_external_id"),
        aliases={"face_code": "external_member_id",
                 "external_id": "external_member_id",
                 "face_id": "external_member_id"})
    raw_external = payload.get("external_member_id")
    if raw_external is None or (
            isinstance(raw_external, str) and not raw_external.strip()):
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
        "day_tickets": _day_tickets_for_member(conn, member_id),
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
    # Vé ngày hôm nay/tương lai còn hiệu lực hoặc vé chưa trả tiền
    # bất kể ngày: xóa hồ sơ là khách mất vé đã mua và khoản chờ thu
    # biến mất khỏi quầy vé/chuông nợ (vé ngày không vào công nợ gói).
    for ticket in _day_tickets_for_member(conn, member_id):
        if ticket["status"] != "valid":
            continue
        if int(ticket.get("debt_vnd") or 0) > 0:
            raise GymError(
                "Khách còn vé ngày chưa thanh toán, thu đủ hoặc hủy vé"
                " trước khi xóa hồ sơ")
        if ticket["valid_date"] >= today().isoformat():
            raise GymError(
                "Khách còn vé ngày hôm nay, hết ngày mới xóa hồ sơ được")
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
    display_code = _member_display_code(row["id"], row["code"])
    if _phone_in_use(conn, str(row["phone"] or ""), member_id):
        raise GymError("Số điện thoại của hội viên đã xóa đang được hội viên khác sử dụng, không khôi phục được")
    if _face_external_in_use(conn, display_code, member_id):
        raise GymError("Mã hội viên của hội viên đã xóa trùng mã nhận diện của hội viên khác, không khôi phục được")
    if _member_code_phone_collision(conn, display_code, str(row["phone"] or ""), member_id):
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
    if enrolled is not None and _identity_key(
            enrolled["external_member_id"]) != _identity_key(display_code):
        if _face_external_in_use(conn, enrolled["external_member_id"], member_id):
            # Mã hiển thị placeholder đời cũ không đăng ký lại được
            # (quét bỏ qua): tắt mã mặt thay vì chặn khôi phục.
            reset_code = (
                display_code
                if not _is_placeholder_code(display_code) else "")
            upsert_face_enrollment(conn, member_id, reset_code, commit=False)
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

def _validate_plan_values(name: str, price: int, months: int, sessions: int | None, description: str, *, keep_name: bool = False, keep_description: bool = False) -> str:
    if price <= 0 or months <= 0:
        raise GymError("Gói tập cần giá hợp lệ và thời hạn lớn hơn 0")
    if price > 10**12 or months > 600:
        raise GymError("Giá hoặc thời hạn gói tập quá lớn")
    if sessions is not None and (sessions <= 0 or sessions > 100000):
        raise GymError("Số buổi phải lớn hơn 0 hoặc để trống")
    # Tên/mô tả cũ ligature nở qua trần khi đọc ra: form gửi lại
    # nguyên văn đã đọc phải giữ được như hồ sơ hội viên vòng 140,
    # đặt giá trị mới vượt trần vẫn chặn.
    if len(name) > 100 and not keep_name:
        raise GymError("Tên gói tập quá dài (tối đa 100 ký tự)")
    if len(description) > 1000 and not keep_description:
        raise GymError("Mô tả gói tập quá dài")
    # Tên gói vào nhật ký/hồ sơ/CSV một dòng; ký tự điều khiển (xuống
    # dòng, NUL) lưu nguyên làm vỡ dòng nhật ký và hiển thị như tên
    # hội viên vòng 65. Mô tả vẫn xuống dòng được, chỉ chặn NUL/điều
    # khiển khác.
    if name:
        _validate_visible_label(name, "Tên gói tập")
        # Tên chỉ ký hiệu/emoji (⭐) là tên nhìn thấy thật như JS giữ
        # nguyên; chỉ dấu câu/dấu tổ hợp mới không hợp lệ (vòng 216).
        if not any(ch.isalnum()
                   or unicodedata.category(ch).startswith("S")
                   for ch in name):
            raise GymError("Tên gói tập không hợp lệ")
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS
           or _is_invisible_mark(ch) for ch in description):
        raise GymError("Mô tả gói tập không hợp lệ")
    return name or f"{months} tháng"


@_serialized
def create_plan(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    # Khóa tiếng Việt/đồng nghĩa (ten_goi/gia/so_thang/so_buoi/
    # mo_ta/dang_ban, plan_name/price/months/sessions/desc/active)
    # là cùng trường chuẩn: bỏ qua lặng lẽ thì tạo gói báo thiếu
    # giá/thời hạn dù đã gửi đủ (vòng 231).
    payload = _canonical_payload(payload, (
        "name", "price_vnd", "duration_months", "session_limit",
        "description", "is_active"), aliases={
            "ten_goi": "name", "ten": "name", "plan_name": "name",
            "gia": "price_vnd", "gia_goi": "price_vnd",
            "gia_tien": "price_vnd", "price": "price_vnd",
            "so_thang": "duration_months",
            "thoi_han": "duration_months",
            "thoi_han_thang": "duration_months",
            "months": "duration_months",
            "duration": "duration_months",
            "so_buoi": "session_limit", "buoi": "session_limit",
            "sessions": "session_limit", "session": "session_limit",
            "mo_ta": "description", "desc": "description",
            "dang_ban": "is_active", "active": "is_active"})
    raw_name = _text_value(payload.get("name", ""), "Tên gói tập")
    if raw_name:
        _validate_visible_label(raw_name, "Tên gói tập")
    # Filler vô hình trong tên gói là khoảng trắng như đọc legacy:
    # giữ nguyên thì nhật ký/snapshot dính chữ (vòng 231).
    name = " ".join(_strip_invisible_mn(
        unicodedata.normalize("NFKC", "".join(
            ch if ch not in _FILLER_MARKS else " "
            for ch in raw_name))).split())
    price = _unit_int(payload.get("price_vnd", 0), _PRICE_UNITS,
                      "Giá gói tập không hợp lệ")
    months = _unit_int(payload.get("duration_months", 0), _MONTH_UNITS,
                       "Thời hạn gói tập không hợp lệ")
    sessions = _optional_sessions(payload.get("session_limit"))
    description = _strip_invisible_mn(unicodedata.normalize(
        "NFKC", _text_value(payload.get("description", ""), "Mô tả gói tập"))).strip()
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
    payload = _canonical_payload(payload, (
        "name", "price_vnd", "duration_months", "session_limit",
        "description", "is_active", "expected_version"), aliases={
            "ten_goi": "name", "ten": "name", "plan_name": "name",
            "gia": "price_vnd", "gia_goi": "price_vnd",
            "gia_tien": "price_vnd", "price": "price_vnd",
            "so_thang": "duration_months",
            "thoi_han": "duration_months",
            "thoi_han_thang": "duration_months",
            "months": "duration_months",
            "duration": "duration_months",
            "so_buoi": "session_limit", "buoi": "session_limit",
            "sessions": "session_limit", "session": "session_limit",
            "mo_ta": "description", "desc": "description",
            "dang_ban": "is_active", "active": "is_active",
            # phien_ban/version cũ phải chặn ghi đè như
            # expected_version, không bỏ qua lặng lẽ (vòng 231).
            "phien_ban": "expected_version",
            "version": "expected_version"})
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
        name = " ".join(_strip_invisible_mn(
            unicodedata.normalize("NFKC", "".join(
                ch if ch not in _FILLER_MARKS else " "
                for ch in raw_name))).split())
    elif _clean_member_label(raw_current["name"]) and len(
            current["name"]) <= 100:
        name = current["name"]
    else:
        name = raw_current["name"]
    if "price_vnd" in payload:
        price = _unit_int(payload.get("price_vnd"), _PRICE_UNITS,
                          "Giá gói tập không hợp lệ")
    elif 0 < _legacy_stored_int(raw_current["price_vnd"]) <= 10**12:
        price = current["price_vnd"]
    else:
        price = raw_current["price_vnd"]
    if "duration_months" in payload:
        months = _unit_int(payload.get("duration_months"), _MONTH_UNITS,
                           "Thời hạn gói tập không hợp lệ")
    elif 0 < _legacy_stored_int(raw_current["duration_months"]) <= 600:
        months = current["duration_months"]
    else:
        months = raw_current["duration_months"]
    if "session_limit" in payload:
        sessions = _optional_sessions(payload.get("session_limit"))
    elif raw_current["session_limit"] in (None, ""):
        sessions = None
    elif 0 < _legacy_stored_int(raw_current["session_limit"]) <= 100000:
        sessions = current["session_limit"]
    else:
        sessions = raw_current["session_limit"]
    if "description" in payload:
        description = _strip_invisible_mn(unicodedata.normalize(
            "NFKC", _text_value(payload.get("description"), "Mô tả gói tập"))).strip()
    elif isinstance(raw_current["description"], (str, bytes, bytearray)) and len(
            current["description"]) <= 1000:
        description = current["description"]
    else:
        description = raw_current["description"]
    keep_name = isinstance(name, str) and name == current["name"]
    keep_description = (
        isinstance(description, str)
        and description == current["description"])
    if isinstance(price, int) and isinstance(months, int) and (
            sessions is None or isinstance(sessions, int)) and isinstance(name, str) and isinstance(description, str):
        name = _validate_plan_values(
            name, price, months, sessions, description,
            keep_name=keep_name, keep_description=keep_description)
    else:
        if "name" in payload and name:
            _validate_visible_label(name, "Tên gói tập")
            if not any(ch.isalnum()
                       or unicodedata.category(ch).startswith("S")
                       for ch in name) or (
                    len(name) > 100 and not keep_name):
                raise GymError("Tên gói tập không hợp lệ")
        if "price_vnd" in payload and not (0 < price <= 10**12):
            raise GymError("Giá gói tập không hợp lệ")
        if "duration_months" in payload and not (1 <= months <= 600):
            raise GymError("Thời hạn gói tập không hợp lệ")
        if "session_limit" in payload and sessions is not None and not (1 <= sessions <= 100000):
            raise GymError("Số buổi gói tập không hợp lệ")
        if "description" in payload and (
                (len(description) > 1000 and not keep_description)
                or any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
                       or ch in _INVISIBLE_SCAN_CHARS
                       or _is_invisible_mark(ch) for ch in description)):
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
         _next_version(conn, "plans", int(current["id"])), current["id"]),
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
        # Ngày rác không chặn xóa (vòng 81 CJ5): chỉ gói có ngày thật
        # còn hiệu lực mới chặn, không thì gói bị kẹt vĩnh viễn vì
        # dòng đăng ký ngày rác không bao giờ hết hạn được.
        and (_safe_parse_date(item.get("end_date")) or date.min) >= today()
        for item in _subscription_rows(conn))
    if in_use:
        raise GymError("Gói đang có hội viên tập, không xóa được")
    conn.execute(
        "UPDATE plans SET deleted_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP, "
        "version = ? WHERE id = ?",
        (_next_version(conn, "plans", int(current["id"])), current["id"]),
    )
    audit(conn, user_id, "delete_plan", f"Gói {current['name']}")
    conn.commit()
    return {"ok": True}


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    return _parse_int(value)


def _promotion_enum_key(value: object) -> str:
    """Khóa enum khuyến mại biến thể dấu phân cách/camelCase
    (discount-fixed, bonusDays, new member) là cùng giá trị với
    dạng snake_case chuẩn như khóa payload vòng 141. Dấu tổ hợp
    chèn (discount_perce\u0301nt) và nhãn tiếng Việt của giao diện
    ('giảm phần trăm') cũng vậy: bỏ dấu thanh trước khi so, không
    thì chương trình đang chạy thành inactive (vòng 217)."""
    text = _variant_text(value)
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = _strip_diacritics(text)
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_").casefold()


def _promotion_benefit_type(value: object) -> str:
    """Loại ưu đãi biến thể hoa/toàn giác/vô hình/dấu phân cách chèn
    lúc app đang chạy vẫn là loại thật; lạ giữ dạng sạch để form
    báo không hợp lệ."""
    benefit = _promotion_enum_key(value)
    benefit = {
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
        # Nhãn mới vòng 232: giảm giá phần trăm/giảm trực tiếp/
        # cộng thêm ngày/thêm ngày tập.
        "giam_gia_phan_tram": "discount_percent",
        "phan_tram_giam": "discount_percent",
        "giam_truc_tiep": "discount_fixed",
        "giam_tien_truc_tiep": "discount_fixed",
        "so_tien_giam": "discount_fixed",
        "cong_them_ngay": "bonus_days",
        "them_ngay_tap": "bonus_days",
    }.get(benefit, benefit)
    return benefit if benefit in {
        "discount_percent", "discount_fixed", "bonus_days"
    } else _variant_text(value)


def _promotion_applies_to(value: object) -> str:
    applies = _promotion_enum_key(value)
    applies = {
        "tat_ca": "all", "moi_dang_ky": "all",
        "tat_ca_dang_ky": "all", "moi_thanh_vien": "all",
        "tat_ca_thanh_vien": "all",
        "hoi_vien_moi": "new_member", "thanh_vien_moi": "new_member",
        "nguoi_moi": "new_member", "khach_moi": "new_member",
        "chi_thanh_vien_moi": "new_member",
        "thanh_vien_moi_dang_ky_lan_dau": "new_member",
        "chi_thanh_vien_moi_dang_ky_lan_dau": "new_member",
        "dang_ky_lan_dau": "new_member",
        "gia_han": "renewal", "chi_gia_han": "renewal",
        "thanh_vien_gia_han": "renewal",
        "chi_thanh_vien_gia_han": "renewal",
        "hoi_vien_gia_han": "renewal", "dang_ky_gia_han": "renewal",
        # Nhãn mới vòng 232: khách hàng mới/hội viên cũ/gia hạn
        # gói/mọi người.
        "khach_hang_moi": "new_member",
        "chi_khach_moi": "new_member",
        "khach_dang_ky_moi": "new_member",
        "hoi_vien_cu": "renewal", "thanh_vien_cu": "renewal",
        "khach_cu": "renewal", "gia_han_goi": "renewal",
        "chi_gia_han_goi": "renewal",
        "moi_nguoi": "all", "tat_ca_khach_hang": "all",
        "tat_ca_khach": "all",
    }.get(applies, applies)
    return applies if applies in {
        "all", "new_member", "renewal"} else _variant_text(value)


def _stored_int_or_none(value: object) -> int | None:
    """Số nguyên đã lưu dạng BLOB/toàn giác/nhóm nghìn -> int có dấu;
    rác thật trả None để phân biệt với 0/âm/vượt trần. Dạng bảng tính
    còn cứu được như _legacy_stored_int (nhóm nghìn kèm thập phân
    toàn 0 '100.000,00', thập phân toàn 0 '100,0', nhóm số bằng
    khoảng trắng '100 000', chữ số thập phân Unicode '١٠٠٠٠٠') cũng
    là cùng một số nguyên, không phải rác: chỉ xét giá trị thật thì
    chương trình hiện đúng số nhưng bị coi inactive (vòng 157). Số
    lẻ thật ('100.5') vẫn trả None."""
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
        text = "".join(
            str(unicodedata.digit(ch))
            if unicodedata.category(ch) == "Nd" else ch
            for ch in unicodedata.normalize("NFKC", value)
            if unicodedata.category(ch)
            not in {"Cf", "Zl", "Zp", "Mn", "Me"}
            and not ch.isspace())
        if re.fullmatch(r"[+-]?[0-9]+", text):
            number = int(text)
        elif re.fullmatch(r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+", text):
            number = int(re.sub(r"[.,]", "", text))
        elif re.fullmatch(
                r"[+-]?[0-9]{1,3}(?:[.,][0-9]{3})+[.,]0+", text):
            head = re.split(r"[.,]0+$", text)[0]
            number = int(re.sub(r"[.,]", "", head))
        elif re.fullmatch(r"[+-]?[0-9]+[.,]0+", text):
            number = int(re.split(r"[.,]", text, maxsplit=1)[0])
        else:
            return None
    return number if abs(number) <= 10**15 else None


_PERCENT_UNITS = {"%": 1, "phan tram": 1, "percent": 1}
_USAGE_UNITS = {"suat": 1, "luot": 1}
_UNLIMITED_TEXT = {"khong gioi han", "khong han che", "vo han",
                   "unlimited", "∞"}


def _promotion_number(value: object, units: dict[str, int]) -> int | None:
    """Số khuyến mại kèm đơn vị đúng trường (giảm 100k/10%/10 phần
    trăm, tặng 7 ngày/1 tuần, 50 suất) là cùng số với dạng trần như
    giá/thời hạn gói vòng 231: từ chối thì chương trình nhập tay/
    dán bảng tính báo lỗi oan, số đời cũ lưu kèm đơn vị thành
    inactive. Đơn vị sai trường (giảm cố định 7 ngày, giảm % 10k)
    vẫn trả None để báo lỗi."""
    stored = _stored_int_or_none(value)
    if stored is not None:
        return stored
    try:
        return _unit_int(value, units, "Số nhập không hợp lệ")
    except GymError:
        return None


def _usage_unlimited(value: object) -> bool:
    return isinstance(value, (str, bytes, bytearray)) and \
        _fold_unit_text(value) in _UNLIMITED_TEXT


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
        # plan_id = 0 đời cũ là "mọi gói" như payload vòng 172
        # (Q3): chỉ rác thật (không parse được) và âm mới là
        # không hợp lệ, 0 vẫn là chương trình chạy được.
        if parsed_plan is None or parsed_plan < 0:
            return False
    usage = promotion.get("usage_limit")
    if usage not in (None, "") and not _usage_unlimited(usage):
        parsed_usage = _promotion_number(usage, _USAGE_UNITS)
        # 0 đời cũ nghĩa không giới hạn như best/list vẫn hiểu.
        if parsed_usage is None or not (0 <= parsed_usage <= 1000000):
            return False
    if benefit == "discount_percent" and "discount_value" in promotion:
        value = _promotion_number(
            promotion.get("discount_value"), _PERCENT_UNITS)
        return value is not None and 1 <= value <= 100
    if benefit == "discount_fixed" and "discount_value" in promotion:
        value = _promotion_number(
            promotion.get("discount_value"), _PRICE_UNITS)
        return value is not None and 1 <= value <= 10**12
    if benefit == "bonus_days" and "bonus_days" in promotion:
        value = _promotion_number(promotion.get("bonus_days"), _DAY_UNITS)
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
    # Ngày chạy dạng tên tháng/kèm giờ thật đời cũ là cùng ngày với
    # ISO như ngày bắt đầu gói vòng 141; đuôi giờ rác vẫn inactive.
    start = _member_date_value(promotion.get("start_date"))
    end = _member_date_value(promotion.get("end_date"))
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
    # plan_id = 0 đời cũ là "mọi gói" như payload vòng 172 (Q3),
    # không phải gói không hợp lệ: chỉ rác thật và âm mới hiện
    # "(gói không hợp lệ)".
    plan_id_valid = raw_plan_id in (None, "") or (
        parsed_plan_id is not None and parsed_plan_id >= 0)
    promotion["id"] = _safe_id_or_none(promotion.get("id")) or 0
    promotion["name"] = _visible_label_or(
        promotion.get("name"), "Khuyến mại không tên")
    for key in ("start_date", "end_date"):
        if key in promotion:
            parsed_day = _member_date_value(promotion.get(key))
            promotion[key] = (
                parsed_day.isoformat() if parsed_day is not None
                else _stored_date_text(promotion.get(key)))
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
    # Giảm cố định vượt trần đời cũ hiện nguyên số khổng lồ qua API
    # trong khi giảm %/tặng ngày đã kẹp: kẹp hiển thị ở trần nhập.
    promotion["discount_value"] = min(_legacy_stored_int(
        promotion.get("discount_value")), 10**12)
    if promotion["benefit_type"] == "discount_percent":
        promotion["discount_value"] = min(promotion["discount_value"], 100)
    promotion["bonus_days"] = min(
        _legacy_stored_int(promotion.get("bonus_days")), 3650)
    # Suất đời cũ lưu kèm đơn vị (50suat) hiện đúng số như
    # values_valid, không thành không giới hạn (vòng 232).
    limit = (None if _usage_unlimited(promotion.get("usage_limit"))
             else _promotion_number(
                 promotion.get("usage_limit"), _USAGE_UNITS))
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
        # Gói áp dụng tên chỉ ký hiệu (⭐, vòng 216) là gói thật:
        # _clean_visible_text về rỗng làm chương trình hiện
        # "(gói đã xóa)" + plan_usable False oan (vòng 217).
        plan_name = _clean_member_label(promotion.get("plan_name"))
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
    # Chỉ trả trường khuyến mại đã biết + trường dẫn xuất: cột thừa
    # đời cũ trong promotions không lọt qua API (vòng 177; đường
    # list dùng SELECT liệt kê cột nên đã sạch, đường get SELECT *
    # thì lọt — nay cả hai đều whitelist).
    return {key: promotion.get(key) for key in (
        "id", "name", "start_date", "end_date", "plan_id",
        "benefit_type", "discount_value", "bonus_days", "applies_to",
        "usage_limit", "is_active", "values_valid", "status",
        "deleted_at", "version", "created_at", "updated_at",
        "plan_name", "plan_usable", "used_count", "usage_exhausted")
        if key in promotion}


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
                # Ngày đăng ký chèn lúc app đang chạy dạng tên tháng/
                # kèm giờ thật là cùng ngày với ISO như _subscription_rows
                # đã chuẩn hóa: _safe_parse_date chỉ đọc ISO nên suất
                # bị đếm thiếu, bảng hiện còn suất trong khi
                # _promotion_used_count/get_promotion đã tính hết suất.
                and _member_date_value(item.get("start_date")) is not None
                and (_member_date_value(item.get("end_date")) or date.min) >= day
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


_PROMOTION_ALIASES = {
    "ten_khuyen_mai": "name", "ten_chuong_trinh": "name",
    "ten": "name", "promotion_name": "name",
    "ngay_bat_dau": "start_date", "tu_ngay": "start_date",
    "start": "start_date", "ngay_ket_thuc": "end_date",
    "den_ngay": "end_date", "end": "end_date",
    "ma_goi": "plan_id", "goi_id": "plan_id", "plan": "plan_id",
    "loai_uu_dai": "benefit_type", "loai_khuyen_mai": "benefit_type",
    "loai": "benefit_type", "benefit": "benefit_type",
    "gia_tri_giam": "discount_value",
    "so_tien_giam": "discount_value",
    "phan_tram_giam": "discount_value", "muc_giam": "discount_value",
    "discount": "discount_value",
    "so_ngay_tang": "bonus_days", "ngay_tang": "bonus_days",
    "doi_tuong": "applies_to", "ap_dung_cho": "applies_to",
    "doi_tuong_ap_dung": "applies_to",
    "gioi_han_suat": "usage_limit", "so_suat": "usage_limit",
    "gioi_han_so_luong": "usage_limit",
    "dang_chay": "is_active", "dang_ban": "is_active",
    "active": "is_active"}


def validate_promotion_payload(conn: sqlite3.Connection, payload: dict, current: dict | None = None) -> dict:
    # Khóa tiếng Việt/đồng nghĩa (ten_khuyen_mai/ngay_bat_dau/
    # loai_uu_dai/so_ngay_tang/doi_tuong/gioi_han_suat/dang_chay)
    # là cùng trường chuẩn như gói vòng 231 (vòng 232).
    payload = _canonical_payload(payload, (
        "name", "start_date", "end_date", "plan_id", "benefit_type",
        "discount_value", "bonus_days", "applies_to", "is_active",
        "usage_limit"), aliases=_PROMOTION_ALIASES)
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
        # Tên vào nhật ký/hồ sơ/CSV một dòng như tên gói/hội viên: ký tự
        # điều khiển chèn được dòng audit giả, tên vô hình/bidi/chỉ dấu
        # tổ hợp hiện thành dòng trống không phân biệt được chương trình.
        _validate_visible_label(name, "Tên khuyến mại")
        # Độ dài đo sau NFKC/gộp khoảng trắng như hồ sơ/gói vòng
        # 140/141: đo trước thì khoảng trắng thừa bị chặn oan, tên cũ
        # ligature nở qua trần gửi lại nguyên văn đã đọc cũng bị chặn.
        name = " ".join(unicodedata.normalize("NFKC", name).split())
        keep_name = bool(current) and name == _clean_member_label(
            current.get("name"))
        # Tên chỉ ký hiệu/emoji (⭐) là nhãn nhìn thấy thật như tên
        # gói vòng 216; placeholder ---/chỉ dấu tổ hợp vẫn bị chặn.
        if not any(ch.isalnum()
                   or unicodedata.category(ch).startswith("S")
                   for ch in name):
            raise GymError("Tên khuyến mại không hợp lệ")
        if len(name) > 100 and not keep_name:
            raise GymError("Tên khuyến mại quá dài (tối đa 100 ký tự)")
    else:
        name = _visible_label_or(
            current.get("name"), "Khuyến mại không tên")
    # Thiếu ngày chạy không tự thành hôm nay (parse_date mặc định hôm nay
    # cho đăng ký gói/chi phí): tạo khuyến mại quên ngày sẽ thành chương
    # trình 1 ngày hôm nay, sửa từng phần gửi null sẽ ghi đè ngày cũ.
    raw_start = payload.get("start_date") or current.get("start_date")
    raw_end = payload.get("end_date") or current.get("end_date")
    if not raw_start or not raw_end:
        raise GymError("Khuyến mại cần ngày bắt đầu và ngày kết thúc")
    def parse_sent_date(raw: object) -> date:
        # Ngày gửi dạng legacy/toàn giác/tên tháng/kèm giờ thật vẫn
        # là ngày thật như ngày bắt đầu gói vòng 141; đuôi giờ rác
        # và ngày không tồn tại vẫn bị từ chối.
        parsed = _member_date_value(raw)
        if parsed is None:
            raise GymError("Ngày tháng không hợp lệ")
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
    start = parse_sent_date(raw_start) if start_sent else _member_date_value(raw_start)
    end = parse_sent_date(raw_end) if end_sent else _member_date_value(raw_end)
    if (start_sent or end_sent) and start is not None \
            and end is not None and end < start:
        raise GymError("Ngày kết thúc khuyến mại phải sau ngày bắt đầu")
    start_text = (
        start.isoformat() if start is not None
        else _stored_date_text(raw_start) or raw_start)
    end_text = (
        end.isoformat() if end is not None
        else _stored_date_text(raw_end) or raw_end)
    if "plan_id" in payload or creating:
        raw_plan_id = payload.get("plan_id")
        if raw_plan_id in (None, "") or not _variant_text(raw_plan_id):
            plan_id = None
        else:
            plan_id = _safe_id_or_none(raw_plan_id)
            if plan_id is None:
                raise GymError("Số nhập không hợp lệ")
            if plan_id == 0:
                # plan_id = "0"/"0.0"/toàn giác là cùng "không có gói"
                # như số 0 đã về None ở trên: không báo "không tìm
                # thấy gói" như mã gói thật gõ sai.
                plan_id = None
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
            bonus_days = _promotion_number(
                payload.get("bonus_days", current.get("bonus_days", 0)) or 0,
                _DAY_UNITS)
            if bonus_days is None:
                raise GymError("Số ngày tặng thêm không hợp lệ")
            if bonus_days <= 0 or bonus_days > 3650:
                raise GymError("Số ngày tặng thêm phải từ 1 đến 3650")
        else:
            bonus_days = _promotion_number(
                current.get("bonus_days"), _DAY_UNITS)
            if bonus_days is None:
                bonus_days = current.get("bonus_days", 0)
        discount_value = (
            0 if benefit_sent or "discount_value" in payload
            else current.get("discount_value", 0))
    elif benefit_type in {"discount_percent", "discount_fixed"}:
        if "discount_value" in payload or benefit_sent:
            discount_value = _promotion_number(
                payload.get("discount_value",
                            current.get("discount_value", 0)) or 0,
                _PERCENT_UNITS if benefit_type == "discount_percent"
                else _PRICE_UNITS)
            if discount_value is None:
                raise GymError("Giá trị giảm không hợp lệ")
            if benefit_type == "discount_percent":
                if discount_value < 1 or discount_value > 100:
                    raise GymError("Giảm theo phần trăm phải từ 1 đến 100")
            elif discount_value <= 0 or discount_value > 10**12:
                raise GymError("Số tiền giảm phải lớn hơn 0")
        else:
            discount_value = _promotion_number(
                current.get("discount_value"),
                _PERCENT_UNITS if benefit_type == "discount_percent"
                else _PRICE_UNITS)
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
            discount_value = _promotion_number(
                payload.get("discount_value") or 0,
                {**_PRICE_UNITS, **_PERCENT_UNITS})
            if discount_value is None:
                raise GymError("Giá trị giảm không hợp lệ")
        else:
            discount_value = _promotion_number(
                current.get("discount_value"),
                {**_PRICE_UNITS, **_PERCENT_UNITS})
            if discount_value is None:
                discount_value = current.get("discount_value", 0)
        if "bonus_days" in payload:
            bonus_days = _promotion_number(
                payload.get("bonus_days") or 0, _DAY_UNITS)
            if bonus_days is None:
                raise GymError("Số ngày tặng thêm không hợp lệ")
        else:
            bonus_days = _promotion_number(
                current.get("bonus_days"), _DAY_UNITS)
            if bonus_days is None:
                bonus_days = current.get("bonus_days", 0)
    if "usage_limit" in payload or creating:
        raw_usage = payload.get("usage_limit")
        if raw_usage in (None, "") or not _variant_text(raw_usage) \
                or _usage_unlimited(raw_usage):
            # 'không giới hạn' suất là để trống như số buổi gói.
            usage_limit = None
        else:
            usage_limit = _promotion_number(raw_usage, _USAGE_UNITS)
            if usage_limit is None:
                raise GymError("Số nhập không hợp lệ")
            if usage_limit == 0:
                # usage_limit = 0 là "không giới hạn" như dữ liệu đời
                # cũ (vòng 82) và như số 0 đã về None ở trên: chuỗi
                # "0"/"0.0"/toàn giác gửi lên cũng là không giới hạn,
                # không báo lỗi chỉ vì khác kiểu JSON.
                usage_limit = None
        if usage_limit is not None and (
                usage_limit <= 0 or usage_limit > 1000000):
            raise GymError("Giới hạn sử dụng khuyến mại phải lớn hơn 0")
    else:
        usage_limit = (
            None if _usage_unlimited(current.get("usage_limit"))
            else _promotion_number(
                current.get("usage_limit"), _USAGE_UNITS))
        if usage_limit is None and not _usage_unlimited(
                current.get("usage_limit")):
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


def _promotion_benefit_text(data: dict) -> str:
    benefit = _variant_key(data.get("benefit_type"))
    if benefit == "discount_percent":
        return f"giảm {_legacy_stored_int(data.get('discount_value'))}%"
    if benefit == "discount_fixed":
        amount = _legacy_stored_int(data.get("discount_value"))
        return f"giảm {amount:,}đ".replace(",", ".")
    if benefit == "bonus_days":
        return f"tặng {_legacy_stored_int(data.get('bonus_days'))} ngày"
    return _variant_text(data.get("benefit_type")) or "ưu đãi lạ"


def _promotion_audit_detail(data: dict, current: dict | None = None) -> str:
    # Nhật ký khuyến mại chỉ ghi tên thì nhân viên đổi giảm 10% thành
    # 90%/đổi hạn/suất/gói/bật-tắt mà admin không thấy gì khác lần lưu
    # trước (vòng 222): ghi lợi ích + phạm vi, không ghi dữ liệu thừa.
    benefit = _promotion_benefit_text(data)
    if current is not None:
        old_benefit = _promotion_benefit_text(current)
        if old_benefit != benefit:
            benefit = f"{old_benefit} -> {benefit}"
    plan_id = _safe_int_or_none(data.get("plan_id"))
    usage = _safe_int_or_none(data.get("usage_limit"))
    return (
        f"Khuyến mại {data['name']}: {benefit}, "
        f"{data.get('start_date')}–{data.get('end_date')}, "
        f"{'gói #' + str(plan_id) if plan_id else 'mọi gói'}, "
        f"{_variant_text(data.get('applies_to'))}, "
        f"{str(usage) + ' suất' if usage else 'không giới hạn suất'}, "
        f"{'bật' if _legacy_active_value(data.get('is_active')) else 'tắt'}")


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
    audit(conn, user_id, "create_promotion", _promotion_audit_detail(data))
    result = get_promotion(conn, int(cur.lastrowid))
    conn.commit()
    return result


@_serialized
def update_promotion(conn: sqlite3.Connection, promotion_id: int, payload: dict, user_id: int | None = None) -> dict:
    payload = _canonical_payload(payload, (
        "name", "start_date", "end_date", "plan_id", "benefit_type",
        "discount_value", "bonus_days", "applies_to", "is_active",
        "usage_limit", "expected_version"),
        aliases={**_PROMOTION_ALIASES,
                 # phien_ban/version cũ phải chặn ghi đè như
                 # expected_version (vòng 232, như gói vòng 231).
                 "phien_ban": "expected_version",
                 "version": "expected_version"})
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
    if data["plan_id"] is not None:
        parsed_update_plan = _safe_int_or_none(data["plan_id"])
        if parsed_update_plan is None or parsed_update_plan < 0:
            # plan_id rác đời cũ ghi lại nguyên văn vỡ FOREIGN KEY: hạ
            # về NULL kèm tắt chương trình, quản trị viên chọn lại gói
            # + bật lại trong form sửa thay vì chương trình lặng lẽ
            # thành mọi gói.
            data["plan_id"] = None
            data["is_active"] = 0
        elif parsed_update_plan == 0:
            # plan_id = 0 đời cũ là "mọi gói" như payload vòng 172
            # (Q3): chỉ hạ về NULL, không tắt chương trình oan khi
            # sửa từng phần (vd chỉ sửa tên).
            data["plan_id"] = None
        elif not conn.execute(
                "SELECT 1 FROM plans WHERE id = ?",
                (parsed_update_plan,)).fetchone():
            # Gói áp dụng đã bị xóa cứng (dòng plans không còn):
            # ghi lại plan_id cũ vỡ FOREIGN KEY thành IntegrityError
            # thô, chặn cả sửa tên. Hạ về NULL kèm tắt như plan_id
            # rác để quản trị viên chọn lại gói + bật lại; gói xóa
            # mềm còn dòng thì giữ nguyên như cũ. Đổi sang gói không
            # tồn tại khác đã bị validate báo lỗi trước đó.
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
            (data["name"], data["start_date"], data["end_date"], data["plan_id"], data["benefit_type"], data["discount_value"], data["bonus_days"], data["applies_to"], data["is_active"], data.get("usage_limit"), _next_version(conn, "promotions", int(current["id"])), int(current["id"])),
        )
    finally:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
    audit(conn, user_id, "update_promotion",
          _promotion_audit_detail(data, current))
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
            (_next_version(conn, "promotions", int(current["id"])), int(current["id"])),
        )
    finally:
        if keep_garbage:
            conn.execute("PRAGMA ignore_check_constraints = OFF")
    audit(conn, user_id, "delete_promotion",
          _promotion_audit_detail(current))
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
    if promotion_id is False:
        # promotion_id = 0/"0"/khoảng trắng/false là cùng "không có mã"
        # như legacyId phía giao diện trả 0 khi chưa chọn: coi như
        # không áp dụng, không báo "không tìm thấy" như mã thật gõ sai.
        return None
    if isinstance(promotion_id, str) and not _variant_text(promotion_id):
        return None
    if _safe_id_or_none(promotion_id) == 0:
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


def _promotions_including_deleted(conn: sqlite3.Connection) -> list[dict]:
    """Mọi khuyến mại kể cả đã xóa mềm, thứ tự như list_promotions.

    Chỉ cho dòng bỏ lỡ tính động của đăng ký cũ chưa có snapshot:
    chương trình bị xóa sau lúc đăng ký vẫn là chương trình hội viên
    đã bỏ lỡ (luật snapshot: sửa/xóa sau đó không viết lại dòng bỏ
    lỡ), list_promotions loại chương trình đã xóa nên dòng bỏ lỡ
    biến mất khỏi hồ sơ. Đường tự áp dụng/chọn tay vẫn dùng
    list_promotions/get_promotion nên chương trình đã xóa không áp
    dụng lại được."""
    data = [
        enrich_promotion(dict(row))
        for row in conn.execute("SELECT * FROM promotions").fetchall()
    ]
    data.sort(key=lambda item: (
        _safe_parse_date(item.get("start_date")) or date.min,
        item["id"]), reverse=True)
    return data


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
                    label = _clean_member_label(name)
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
        for promo in _promotions_including_deleted(conn):
            # Chương trình xóa sau lúc đăng ký vẫn là bỏ lỡ như
            # snapshot đường mới; xóa trước lúc đăng ký thì lúc ấy
            # chương trình không còn chạy, không phải bỏ lỡ. Xét
            # trạng thái như chưa xóa (values_valid rác vẫn inactive
            # qua cờ enrich giữ nguyên).
            deleted_moment = _stored_moment(promo.get("deleted_at"))
            if _soft_deleted(promo.get("deleted_at")):
                created_moment = _stored_moment(created_at)
                if created_moment is not None:
                    if deleted_moment is None \
                            or deleted_moment < created_moment:
                        continue
                else:
                    day_start = datetime(
                        registration_day.year, registration_day.month,
                        registration_day.day).astimezone(timezone.utc)
                    if deleted_moment is None \
                            or deleted_moment < day_start:
                        continue
                status = promotion_status(
                    {**promo, "deleted_at": None}, registration_day)
            else:
                status = promotion_status(promo, registration_day)
            if status != "active":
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
    # Khóa tiếng Việt/đồng nghĩa (ma_hoi_vien/ma_goi/
    # ma_khuyen_mai/ngay_bat_dau/ma_mat, plan/promotion/start) là
    # cùng trường chuẩn (vòng 231).
    payload = _canonical_payload(payload, (
        "member_id", "plan_id", "promotion_id", "start_date",
        "face_external_id", "manual_bonus_days"), aliases={
            "ma_hoi_vien": "member_id", "hoi_vien_id": "member_id",
            "member": "member_id",
            "ma_goi": "plan_id", "goi_id": "plan_id",
            "plan": "plan_id",
            "ma_khuyen_mai": "promotion_id",
            "khuyen_mai_id": "promotion_id",
            "promotion": "promotion_id",
            "ngay_bat_dau": "start_date", "start": "start_date",
            "ma_mat": "face_external_id",
            "tang_them_ngay": "manual_bonus_days",
            "so_ngay_tang": "manual_bonus_days",
            "bonus_days_manual": "manual_bonus_days"})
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
    # Ngày bắt đầu dạng Việt/tên tháng/kèm giờ thật là cùng một ngày
    # với ISO như ngày sinh vòng 140; đuôi giờ rác vẫn bị từ chối.
    # Số nguyên compact chỉ là dữ liệu cũ đã lưu, payload mới gửi số
    # vẫn là sai kiểu như trước.
    raw_start = payload.get("start_date")
    if raw_start and not isinstance(raw_start, (str, bytes, bytearray)):
        raise GymError("Ngày tháng không hợp lệ")
    start = _member_date_value(raw_start) or (
        today() if not raw_start else None)
    if start is None:
        raise GymError("Ngày tháng không hợp lệ")
    if start.year < 2000:
        # Gõ nhầm 0206 thay 2026: gói hết hạn ngay, hóa đơn vẫn ghi nợ
        # thật cho một gói không tập được ngày nào.
        raise GymError("Ngày bắt đầu gói tập không hợp lệ")
    bonus_days = (min(_safe_nonnegative_int(promotion.get("bonus_days")), 3650)
                  if promotion and promotion["benefit_type"] == "bonus_days" else 0)
    # Lễ tân tặng thêm ngày tùy ý: cộng dồn với ngày tặng khuyến
    # mại, lưu riêng manual_bonus_days. Trần 365 ngày chống gõ nhầm.
    # Tặng tay kèm đơn vị ngày/tuần (7 ngày/1 tuần) là cùng số
    # như ngày tặng khuyến mại (vòng 232); đơn vị tiền vẫn chặn.
    manual_bonus_days = _unit_int(
        payload.get("manual_bonus_days", 0) or 0, _DAY_UNITS,
        "Số ngày tặng thêm không hợp lệ")
    if manual_bonus_days < 0:
        raise GymError("Số ngày tặng thêm không được âm")
    if manual_bonus_days > 365:
        raise GymError("Số ngày tặng thêm tối đa 365 ngày")
    end = _subscription_end_or_error(
        start, plan_months, bonus_days + manual_bonus_days)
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
        end = _subscription_end_or_error(
            start, plan_months, bonus_days + manual_bonus_days)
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
    if manual_bonus_days:
        notes.append(f"Tặng thêm {manual_bonus_days} ngày")
    try:
        cur = conn.execute(
            """
            INSERT INTO subscriptions(member_id, plan_id, promotion_id, promotion_name_snapshot, plan_name_snapshot, missed_promotions_snapshot, start_date, end_date, sessions_total, renewed_from_id, bonus_days_applied, manual_bonus_days)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (member_id, plan_id, promotion["id"] if promotion else None, promotion["name"] if promotion else "", plan["name"], missed_snapshot, start.isoformat(), end.isoformat(), plan_sessions, renewed_from_id, bonus_days, manual_bonus_days),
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
        if member.get("member_kind") == "lead":
            # Khách vé ngày đăng ký gói ngay trên hồ sơ cũ: chuyển
            # thành hội viên chính thức, giữ lịch sử vé, lúc này mới
            # gắn mã mặt như luồng thêm hội viên.
            _convert_lead_to_member(
                conn, member_id,
                _text_value(payload.get("face_external_id", ""), "Mã mặt"))
        elif _text_value(payload.get("face_external_id", ""), "Mã mặt"):
            # Mã mặt gửi tường minh khi đăng ký (hồ sơ đã chuyển đổi
            # đời cũ member_kind còn lead) không được bỏ qua lặng lẽ.
            face_external = _text_value(
                payload.get("face_external_id", ""), "Mã mặt")
            _validate_face_code(face_external)
            if len(face_external) > 128:
                raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
            upsert_face_enrollment(
                conn, member_id, face_external, commit=False)
            _attach_unknown_face_events(conn, member_id, face_external)
        if created_by is not None or manual_bonus_days:
            audit(conn, created_by, "create_subscription",
                  f"Đăng ký gói {plan['name']} cho hội viên #{member_id}"
                  + (f", tặng thêm {manual_bonus_days} ngày"
                     if manual_bonus_days else ""))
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
    gia hạn gói gốc thêm một gói nữa chồng chuỗi.

    Đổi gói hiện tại/gói xếp hàng khi chuỗi phía sau đã có gói gia
    hạn/xếp hàng: gói phía sau vẫn renewed_from gói cũ nên chỉ xét
    renewed_from của gói thay thế thì gia hạn gói thay thế tạo thêm
    gói thứ ba chồng chuỗi. Gói active của cùng hội viên bắt đầu sau
    hạn gói thay thế mà renewed_from một gói tiền thân đã đổi cũng
    là gia hạn của chuỗi này; gói xếp hàng tự gia hạn thì gói thay
    thế phía trước bắt đầu trước hạn của nó nên không bị chặn oan."""
    rows = _subscription_rows(conn)
    by_id = {row["id"]: row for row in rows}
    current = by_id.get(subscription_id) or {}
    current_end = _safe_parse_date(current.get("end_date"))
    # (mã gói cha, có phải chuỗi gia hạn trực tiếp của gói đang xét)
    stack: list[tuple[int, bool]] = [(subscription_id, True)]
    cursor = current
    seen_ancestors: set[int] = set()
    while cursor.get("renewed_from_id"):
        predecessor = by_id.get(cursor["renewed_from_id"])
        if (
            predecessor is None
            or predecessor["status"] != "changed"
            or predecessor["id"] in seen_ancestors
        ):
            break
        seen_ancestors.add(predecessor["id"])
        stack.append((predecessor["id"], False))
        cursor = predecessor
    visited: set[tuple[int, bool]] = set()
    while stack:
        current_id, direct = stack.pop()
        if (current_id, direct) in visited:
            continue
        visited.add((current_id, direct))
        for row in rows:
            if row["renewed_from_id"] != current_id:
                continue
            if row["member_id"] != member_id:
                continue
            if row["id"] == subscription_id:
                continue
            if row["status"] == "active":
                if direct:
                    return True
                row_start = _safe_parse_date(row.get("start_date"))
                if (
                    row_start is not None and current_end is not None
                    and row_start > current_end
                ):
                    return True
            if row["status"] == "changed":
                stack.append((row["id"], direct))
    return False


@_serialized
def renew_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    # ma_goi_moi/new_plan_id bị bỏ qua là gia hạn lặng lẽ dùng gói
    # cũ, hóa đơn sai gói (vòng 231).
    payload = _canonical_payload(
        payload, ("plan_id", "promotion_id", "manual_bonus_days"),
        aliases={"ma_goi_moi": "plan_id", "goi_moi_id": "plan_id",
                 "new_plan_id": "plan_id", "new_plan": "plan_id",
                 "ma_goi": "plan_id", "plan": "plan_id",
                 "ma_khuyen_mai": "promotion_id",
                 "khuyen_mai_id": "promotion_id",
                 "promotion": "promotion_id",
                 "tang_them_ngay": "manual_bonus_days",
                 "so_ngay_tang": "manual_bonus_days",
                 "bonus_days_manual": "manual_bonus_days",
                 "ngay_tang_them": "manual_bonus_days"})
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
    renew_payload = {"member_id": old["member_id"], "plan_id": renew_plan_id, "start_date": start.isoformat(),
                     "manual_bonus_days": payload.get("manual_bonus_days", 0)}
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
    payload = _canonical_payload(
        payload, ("plan_id", "promotion_id", "manual_bonus_days"),
        aliases={"ma_goi_moi": "plan_id", "goi_moi_id": "plan_id",
                 "new_plan_id": "plan_id", "new_plan": "plan_id",
                 "ma_goi": "plan_id", "plan": "plan_id",
                 "ma_khuyen_mai": "promotion_id",
                 "khuyen_mai_id": "promotion_id",
                 "promotion": "promotion_id",
                 "tang_them_ngay": "manual_bonus_days",
                 "so_ngay_tang": "manual_bonus_days",
                 "bonus_days_manual": "manual_bonus_days",
                 "ngay_tang_them": "manual_bonus_days"})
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
    # Đổi gói chấm dứt bảo lưu của gói cũ như hủy gói: cửa sổ bảo lưu
    # còn phủ hôm nay phải đóng ở hôm qua, không thì hội viên vừa đổi
    # gói vừa được tính nghỉ có phép trong streak/at-risk dù gói mới
    # đã chạy từ hôm nay. Tính credit trước khi đóng cửa sổ để ngày
    # bảo lưu vẫn được trừ khỏi ngày đã dùng như lúc hủy.
    currently_frozen = _current_freeze_until(old, conn) is not None
    new_frozen_until = (
        yesterday.isoformat() if currently_frozen else old.get("frozen_until")
    )
    # Gói xếp hàng chưa bắt đầu giữ nguyên khoảng ngày gốc; gói bắt đầu
    # hôm nay kết thúc hôm nay. Không ghi end_date trước start_date.
    changed_end = old_end if old_start > yesterday else max(old_start, min(old_end, yesterday))
    conn.execute(
        "UPDATE subscriptions SET status = 'changed', end_date = ?, frozen_until = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
        (changed_end.isoformat(), new_frozen_until, subscription_id),
    )
    if currently_frozen:
        _close_freeze_window(conn, subscription_id, yesterday.isoformat())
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
            "manual_bonus_days": payload.get("manual_bonus_days", 0),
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


@_read_snapshot
def get_invoice(conn: sqlite3.Connection, invoice_id: int) -> dict:
    # bool True == id 1 trong SQLite, số khổng lồ vỡ OverflowError thô.
    invoice_id = _parse_int(invoice_id, "Không tìm thấy hóa đơn")
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy hóa đơn")
    # last_paid_at lưu UTC như mọi mốc *_at; list_invoices/hồ sơ đã
    # đổi về giờ địa phương nên lấy một hóa đơn mà trả UTC thì cùng
    # một khoản thu cho hai ngày khác nhau (17:30 UTC 10/12 thành
    # 00:30 11/12 giờ VN) — biên nhận cắt ngày thanh toán sẽ lệch ngày.
    return _localize_times(
        _normalize_invoice_data(dict(row), _invoice_ledger(conn)),
        ("last_paid_at",))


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
        item["plan_name"] = (
            "Vé ngày" if item.get("invoice_kind") == "day_ticket"
            else _visible_label_or(
                subscription.get("plan_name_snapshot"),
                _clean_member_label(plan.get("name"))))
        item["promotion_name"] = _visible_label_or(
            item.get("promotion_name_snapshot"),
            _clean_member_label(promotion.get("name"))) or None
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
    # Khóa biến thể invoiceId/amountVnd/paymentMethod bị bỏ qua lặng
    # lẽ thì thu tiền báo lỗi oan hoặc ghi tiền mặt thay chuyển
    # khoản như sửa gói/gia hạn vòng 141.
    # Khóa tiếng Việt/đồng nghĩa (ma_hoa_don/so_tien/phuong_thuc/
    # ghi_chu, amount/paid_amount) là cùng trường chuẩn; số tiền
    # kèm đơn vị đúng trường (100k/100.000đ/0,1tr) như giá gói
    # vòng 231, đơn vị sai trường (7 ngày/10%) vẫn chặn (233).
    payload = _canonical_payload(
        payload, ("invoice_id", "amount_vnd", "method", "note"),
        {"payment_method": "method",
         "ma_hoa_don": "invoice_id", "hoa_don_id": "invoice_id",
         "invoice": "invoice_id",
         "so_tien": "amount_vnd", "so_tien_thanh_toan": "amount_vnd",
         "amount": "amount_vnd", "paid_amount": "amount_vnd",
         "payment_amount": "amount_vnd",
         "phuong_thuc": "method",
         "phuong_thuc_thanh_toan": "method",
         "ghi_chu": "note"})
    invoice_id = _parse_int(payload.get("invoice_id", 0), "Hóa đơn không hợp lệ")
    amount = _money_input_int(payload.get("amount_vnd", 0),
                              "Số tiền thanh toán không hợp lệ")
    method = _canonical_method(_text_value(
        payload.get("method", "cash"), "Phương thức thanh toán"))
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán chỉ gồm tiền mặt hoặc chuyển khoản")
    # Đo độ dài sau NFKC/gộp khoảng trắng như tên hội viên/gói/
    # khuyến mại: khoảng trắng thừa bị chặn oan, ligature nở qua
    # trần vẫn lưu rồi hiện dài hơn trần khi đọc ra.
    note = " ".join(unicodedata.normalize(
        "NFKC", _text_value(payload.get("note", ""), "Ghi chú")).split())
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



# --- Vé ngày -------------------------------------------------------------
# Khách vé ngày là hồ sơ tiềm năng nhẹ ngay trong bảng members
# (member_kind='lead'): chỉ tên + SĐT, không quét mặt, vé gắn vào hồ
# sơ đó và giữ lịch sử; đăng ký gói thì chuyển chính hồ sơ cũ thành
# hội viên. Vé hiệu lực đúng ngày bán (giờ địa phương), ra vào nhiều
# lần, không trừ buổi, không đốt tập thử, không áp khuyến mại gói.
# Tiền vé đi qua hóa đơn HD thường (invoice_kind='day_ticket') nên
# tiền mặt/VietQR/SePay dùng chung; doanh thu tách mục vé ngày.

DAY_TICKET_PRICE_KEY = "day_ticket_price_vnd"


def _day_tickets_table_exists(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND lower(name) = 'day_tickets'").fetchone())


def _day_ticket_items(conn: sqlite3.Connection) -> list[dict]:
    """Mọi vé ngày đã chuẩn hóa kèm trạng thái thanh toán hóa đơn.

    Chỉ trả trường vé đã biết (whitelist): cột thừa đời cũ trong
    day_tickets không lọt qua API."""
    if not _day_tickets_table_exists(conn):
        return []
    ledger = _invoice_ledger(conn)
    invoices = {}
    for row in conn.execute("SELECT * FROM invoices").fetchall():
        item = _normalize_invoice_data(dict(row), ledger)
        if item["id"]:
            invoices[item["id"]] = item
    members = {}
    for row in conn.execute("SELECT * FROM members").fetchall():
        raw = dict(row)
        member_id = _safe_id_or_none(raw.get("id"))
        if member_id:
            members[member_id] = raw
    items = []
    for row in conn.execute("SELECT * FROM day_tickets").fetchall():
        raw = dict(row)
        ticket_id = _safe_id_or_none(raw.get("id")) or 0
        member_id = _safe_id_or_none(raw.get("member_id")) or 0
        invoice_id = _safe_id_or_none(raw.get("invoice_id")) or None
        invoice = invoices.get(invoice_id or 0) or {}
        member = members.get(member_id) or {}
        status = (
            "cancelled" if _day_ticket_cancelled(raw.get("status"))
            else "valid")
        deleted = _soft_deleted(raw.get("deleted_at"))
        debt = invoice_debt(invoice) if invoice else 0
        is_paid = bool(
            invoice and not _invoice_cancelled(invoice.get("status"))
            and debt <= 0)
        items.append({
            "id": ticket_id,
            "member_id": member_id,
            "invoice_id": invoice_id,
            # Ngày hiệu lực rác giữ nguyên văn làm sort khách tiềm
            # năng vỡ int() và đếm vé báo cáo lệch: chỉ ngày parse
            # được mới là ngày hiệu lực thật (vòng 225).
            "valid_date": (
                parsed_day.isoformat()
                if (parsed_day := _member_date_value(
                    raw.get("valid_date"))) is not None else ""),
            "price_vnd": _legacy_stored_int(raw.get("price_vnd")),
            "status": status,
            "deleted": deleted,
            "member_name": (
                _clean_member_label(raw.get("member_name_snapshot"))
                or _clean_member_label(member.get("full_name"))
                or "Khách vé ngày"),
            "member_phone": (
                normalize_phone(raw.get("member_phone_snapshot") or "")
                or normalize_phone(member.get("phone") or "")),
            "member_code": _member_display_code(
                member_id, member.get("code")),
            "member_kind": (
                "lead" if _is_lead_values(
                    member.get("member_kind"),
                    member.get("converted_at")) else "member"),
            "member_deleted": _soft_deleted(member.get("deleted_at")),
            "member_locked": _member_locked_value(member.get("is_locked")),
            "member_version": max(
                _safe_version(member.get("version")), 0),
            "lead_status": _lead_status(member.get("lead_status")),
            "invoice_code": invoice.get("code") or "",
            "invoice_status": invoice.get("status") or "",
            "paid_vnd": _legacy_stored_int(invoice.get("paid_vnd")),
            "debt_vnd": debt,
            "is_paid": is_paid,
            "created_at": _canonical_utc_text(raw.get("created_at")),
        })
    items.sort(key=lambda item: (item["valid_date"], item["id"]),
               reverse=True)
    return items


def _ticket_usable(item: dict, day: date) -> bool:
    return (
        item["status"] == "valid" and not item["deleted"]
        and item["valid_date"] == day.isoformat() and item["is_paid"])


def _valid_day_ticket(
        conn: sqlite3.Connection, member_id: int,
        day: date) -> dict | None:
    """Vé ngày đã trả tiền còn hiệu lực đúng ngày `day` (giờ địa
    phương): hết ngày là hết vé, vé chưa trả QR chưa vào được."""
    for item in _day_ticket_items(conn):
        if item["member_id"] == member_id and _ticket_usable(item, day):
            return item
    return None


def _day_ticket_today_any(
        conn: sqlite3.Connection, member_id: int) -> dict | None:
    """Vé hôm nay bất kể đã trả hay chưa (chặn bán trùng/xóa hồ sơ)."""
    day_text = today().isoformat()
    for item in _day_ticket_items(conn):
        if (item["member_id"] == member_id and item["status"] == "valid"
                and not item["deleted"]
                and item["valid_date"] == day_text):
            return item
    return None


def _day_ticket_member_ids_on(
        conn: sqlite3.Connection, day: date) -> set[int]:
    return {
        item["member_id"] for item in _day_ticket_items(conn)
        if _ticket_usable(item, day)}


def _day_ticket_block_reason(
        conn: sqlite3.Connection, member_id: int,
        event_day: date | None = None) -> str:
    day = event_day or today()
    items = [
        item for item in _day_ticket_items(conn)
        if item["member_id"] == member_id and item["status"] == "valid"
        and not item["deleted"]]
    for item in items:
        if item["valid_date"] == day.isoformat() and not item["is_paid"]:
            return ("Vé ngày chưa thanh toán, thu tiền/QR xong mới "
                    "check-in được")
    past = [item["valid_date"] for item in items
            if item["valid_date"] and item["valid_date"] < day.isoformat()]
    if past:
        return (f"Vé ngày đã hết hạn ngày {max(past)}, "
                "mua vé ngày mới để vào tập")
    return ""


def _day_tickets_for_member(
        conn: sqlite3.Connection, member_id: int) -> list[dict]:
    return [
        item for item in _day_ticket_items(conn)
        if item["member_id"] == member_id and not item["deleted"]]


def get_day_ticket_price(conn: sqlite3.Connection) -> int:
    """Giá vé ngày hiện tại (0 = chưa thiết lập). Sửa giá chỉ áp cho
    vé bán sau; vé đã bán giữ giá snapshot lúc bán."""
    price = _legacy_stored_int(get_setting(conn, DAY_TICKET_PRICE_KEY))
    return price if 0 < price <= 10 ** 12 else 0


@_serialized
def update_day_ticket_price(
        conn: sqlite3.Connection, payload: dict,
        user_id: int | None = None) -> dict:
    payload = _canonical_payload(
        _unwrap_settings_payload(payload),
        ("price_vnd", "expected_version"),
        aliases={"price": "price_vnd", "amount": "price_vnd",
                 "gia_ve": "price_vnd", "ticket_price": "price_vnd",
                 # Gia/gia_ve_ngay/so_tien là cùng giá vé; giá kèm
                 # đơn vị (50k/60.000đ) như giá gói (vòng 233).
                 "gia": "price_vnd", "gia_ve_ngay": "price_vnd",
                 "so_tien": "price_vnd", "gia_ban": "price_vnd",
                 "version": "expected_version",
                 "settings_version": "expected_version"})
    price = _money_input_int(payload.get("price_vnd", 0),
                             "Giá vé ngày không hợp lệ")
    if not 0 < price <= 10 ** 12:
        raise GymError("Giá vé ngày phải lớn hơn 0")
    # Khóa lạc quan như cài đặt VietQR/DAHAHI: hai quầy cùng sửa giá,
    # lượt sau theo bản cũ không ghi đè lặng lẽ (vòng 228).
    current_version = _settings_version(
        conn, "day_ticket_price_version")
    _check_version(
        {"version": current_version}, payload, "Giá vé ngày")
    set_setting(conn, DAY_TICKET_PRICE_KEY, price)
    new_version = _next_settings_version(
        conn, "day_ticket_price_version", current_version)
    set_setting(conn, "day_ticket_price_version", str(new_version))
    audit(conn, user_id, "update_day_ticket_price",
          f"Giá vé ngày {price:,}đ".replace(",", "."))
    conn.commit()
    return {"price_vnd": price, "version": new_version}


@_read_snapshot
def list_day_tickets(
        conn: sqlite3.Connection, query: str = "") -> dict:
    """Trang Vé ngày: giá hiện tại, vé hôm nay và danh sách khách vé
    ngày chưa đăng ký gói để lễ tân gọi chăm sóc."""
    items = [
        item for item in _day_ticket_items(conn)
        if not item["deleted"] and item["status"] == "valid"]
    day_text = today().isoformat()
    today_tickets = [
        item for item in items if item["valid_date"] == day_text]
    # Đang trong phòng: lượt mở của khách vé hôm nay.
    inside_ids = {
        _safe_id_or_none(item.get("member_id"))
        for item in _open_checkin_rows(conn)}
    for item in today_tickets:
        item["inside"] = item["member_id"] in inside_ids
    # Khách chưa đăng ký gói: có lịch sử vé, chưa có gói còn hiệu lực
    # (kể cả hội viên cũ hết hạn mua vé ngày), chưa bị khóa/xóa.
    by_member: dict[int, list[dict]] = {}
    for item in items:
        if item["member_deleted"] or item["member_locked"]:
            continue
        by_member.setdefault(item["member_id"], []).append(item)
    leads = []
    for member_id, tickets in by_member.items():
        if active_subscription(conn, member_id) is not None:
            continue
        upcoming = any(
            sub["status"] == "active"
            and (_safe_parse_date(sub.get("start_date")) or date.min)
            > today()
            and (_safe_parse_date(sub.get("end_date")) or date.min)
            >= today()
            for sub in _subscription_rows(conn, {member_id}))
        if upcoming:
            continue
        latest = tickets[0]
        leads.append({
            "member_id": member_id,
            "full_name": latest["member_name"],
            "phone": latest["member_phone"],
            "code": latest["member_code"],
            "member_kind": latest["member_kind"],
            "version": latest["member_version"],
            "lead_status": latest["lead_status"],
            "ticket_count": len(tickets),
            "last_ticket_date": latest["valid_date"],
            "last_price_vnd": latest["price_vnd"],
            "total_spent_vnd": sum(
                ticket["paid_vnd"] for ticket in tickets),
            "has_ticket_today": any(
                ticket["valid_date"] == day_text for ticket in tickets),
        })
    leads.sort(key=lambda lead: (
        lead["lead_status"] == "not_interested",
        lead["lead_status"] == "contacted",
        # Vé gần nhất lên trước trong cùng nhóm chăm sóc.
        tuple(-int(part) for part in lead["last_ticket_date"].split("-"))
        if lead["last_ticket_date"] else (0, 0, 0),
        lead["full_name"].casefold()))
    query = (query or "").strip()
    if query:
        haystacks = _member_search_haystacks(conn)
        # Tên/SĐT hiện trên bảng vé là snapshot lúc bán: hồ sơ đổi
        # tên/SĐT sau đó thì tìm theo chữ đang hiện phải vẫn ra
        # người (vòng 226), như tìm theo tên hiện tại.
        for item in items:
            snapshot = " ".join(
                _strip_diacritics(part) for part in (
                    item.get("member_name") or "",
                    item.get("member_phone") or "",
                    normalize_phone(item.get("member_phone") or "")))
            member_id = item["member_id"]
            haystacks[member_id] = (
                haystacks.get(member_id, "") + " " + snapshot)
        today_tickets = [
            item for item in today_tickets
            if _matches_search(query, haystacks.get(item["member_id"], ""))]
        leads = [
            lead for lead in leads
            if _matches_search(query, haystacks.get(lead["member_id"], ""))]
    return {
        "price_vnd": get_day_ticket_price(conn),
        "version": _settings_version(conn, "day_ticket_price_version"),
        "valid_date": day_text,
        "today_tickets": today_tickets,
        "leads": leads,
    }


@_serialized
def sell_day_ticket(
        conn: sqlite3.Connection, payload: dict,
        user_id: int | None = None) -> dict:
    """Bán vé ngày: chỉ xin tên + SĐT, không quét mặt.

    Trùng SĐT gắn vé vào hồ sơ cũ (khách tiềm năng hoặc hội viên cũ
    hết hạn), tuyệt đối không tạo hồ sơ trùng. Thu tiền mặt ghi thu
    ngay; QR/chuyển khoản chưa thu thì hóa đơn chờ thanh toán như hóa
    đơn thường, vé chỉ check-in được khi đã trả đủ."""
    payload = _canonical_payload(payload, (
        "full_name", "phone", "member_id", "method", "paid",
        "expected_price_vnd"),
        aliases={"phoneNumber": "phone", "payment_method": "method",
                 "expected_price": "expected_price_vnd",
                 # Khóa tiếng Việt/đồng nghĩa bán vé (vòng 233).
                 "ho_ten": "full_name", "ten_khach": "full_name",
                 "so_dien_thoai": "phone", "sdt": "phone",
                 "ma_hoi_vien": "member_id", "hoi_vien_id": "member_id",
                 "phuong_thuc": "method",
                 "da_thu": "paid", "da_thanh_toan": "paid",
                 "trang_thai_thu": "paid",
                 "gia_ky_vong": "expected_price_vnd",
                 "gia_du_kien": "expected_price_vnd"})
    price = get_day_ticket_price(conn)
    if price <= 0:
        raise GymError(
            "Chưa thiết lập giá vé ngày, đặt giá vé trước khi bán")
    # Form bán vé hiện giá lúc mở: quầy kia đổi giá trong lúc đó thì
    # không thu khách giá khác giá đã báo, chặn trước mọi ghi.
    if payload.get("expected_price_vnd") not in (None, ""):
        expected_price = _money_input_int(
            payload.get("expected_price_vnd"), "Giá vé ngày không hợp lệ")
        if expected_price != price:
            raise GymError(
                "Giá vé ngày đã thay đổi, tải lại trang rồi bán lại "
                "theo giá mới")
    method = _canonical_method(_text_value(
        payload.get("method", "cash"), "Phương thức thanh toán"))
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán chỉ gồm tiền mặt hoặc chuyển khoản")
    if "paid" in payload and payload.get("paid") is not None:
        # Nhãn đã thu/chưa thu/ghi nợ là cùng trạng thái thu tiền
        # như bool giao diện gửi (vòng 233).
        paid_label = _enum_label_key(payload.get("paid"))
        if paid_label in {"da thu", "da thanh toan", "thu roi",
                          "paid", "thanh toan luon"}:
            paid = True
        elif paid_label in {"chua thu", "chua thanh toan", "ghi no",
                            "debt", "unpaid"}:
            paid = False
        else:
            paid = bool(_bool_value(
                payload.get("paid"), "Trạng thái thu tiền không hợp lệ"))
    else:
        paid = method == "cash"
    raw_member_id = payload.get("member_id")
    member = None
    existing_member = False
    if raw_member_id not in (None, ""):
        member = get_member(
            conn, _parse_int(raw_member_id, "Hội viên không hợp lệ"))
        existing_member = True
        phone = normalize_phone(
            _text_value(payload.get("phone", ""), "Số điện thoại"))
        if phone and phone != member["phone"]:
            raise GymError(
                "Số điện thoại không khớp hồ sơ đã chọn, kiểm tra lại "
                "tránh gắn vé nhầm người")
    else:
        full_name = _text_value(payload.get("full_name", ""), "Họ tên")
        raw_phone = _text_value(payload.get("phone", ""), "Số điện thoại")
        phone = normalize_phone(raw_phone)
        if not full_name or not phone:
            raise GymError("Bán vé ngày cần họ tên và số điện thoại")
        validate_member_contact(raw_phone, "")
        validate_member_text(full_name, "", "", "")
        full_name = _clean_member_label(full_name)
        for row in conn.execute("SELECT * FROM members").fetchall():
            raw = dict(row)
            if _soft_deleted(raw.get("deleted_at")):
                continue
            if normalize_phone(raw.get("phone") or "") == phone:
                member = get_member(conn, int(raw["id"]))
                existing_member = True
                break
        if member is None:
            code = next_member_code(conn)
            if _member_code_phone_collision(conn, code, phone):
                raise GymError(
                    "Mã hồ sơ hoặc số điện thoại trùng mã nhận diện "
                    "của hội viên khác")
            try:
                cur = conn.execute(
                    """
                    INSERT INTO members(code, full_name, phone, member_kind)
                    VALUES (?, ?, ?, 'lead')
                    """,
                    (code, full_name, phone),
                )
            except sqlite3.IntegrityError as exc:
                raise GymError(
                    "Số điện thoại đã có hồ sơ, tìm theo SĐT để gắn "
                    "vé vào hồ sơ cũ") from exc
            member = get_member(conn, int(cur.lastrowid))
    if member["is_locked"]:
        raise GymError("Hồ sơ đang bị tạm khóa, không bán vé ngày được")
    member_id = int(member["id"])
    if _day_ticket_today_any(conn, member_id) is not None:
        raise GymError(
            "Khách đã có vé ngày hôm nay, vé ra vào nhiều lần trong "
            "ngày nên không cần mua thêm")
    day_text = today().isoformat()
    try:
        inv_cur = conn.execute(
            """
            INSERT INTO invoices(member_id, subscription_id, promotion_id,
                promotion_name_snapshot, total_vnd, discount_vnd,
                credit_vnd, paid_vnd, status, invoice_kind, note, due_date)
            VALUES (?, NULL, NULL, '', ?, 0, 0, ?, ?, 'day_ticket', ?, ?)
            """,
            (member_id, price, price if paid else 0,
             "paid" if paid else "unpaid",
             f"Vé ngày {day_text}", day_text),
        )
        invoice_id = int(inv_cur.lastrowid)
        conn.execute(
            "UPDATE invoices SET code = ? WHERE id = ?",
            (f"HD{invoice_id:06d}", invoice_id))
        cur = conn.execute(
            """
            INSERT INTO day_tickets(member_id, invoice_id, valid_date,
                price_vnd, member_name_snapshot, member_phone_snapshot,
                status, sold_by)
            VALUES (?, ?, ?, ?, ?, ?, 'valid', ?)
            """,
            (member_id, invoice_id, day_text, price,
             member["full_name"], member["phone"], user_id),
        )
        ticket_id = int(cur.lastrowid)
        if paid:
            conn.execute(
                "INSERT INTO payments(invoice_id, amount_vnd, method,"
                " received_by, note) VALUES (?, ?, ?, ?, ?)",
                (invoice_id, price, method, user_id, "Vé ngày"))
        audit(conn, user_id, "sell_day_ticket",
              f"Bán vé ngày {price:,}đ cho {member['full_name']} "
              f"({member['phone']})".replace(",", "."))
        result = next(
            item for item in _day_ticket_items(conn)
            if item["id"] == ticket_id)
        result["existing_member"] = existing_member
        result["member"] = get_member(conn, member_id)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return result



@_serialized
def cancel_day_ticket(
        conn: sqlite3.Connection, ticket_id: int,
        user_id: int | None = None) -> dict:
    """Hủy vé ngày chưa thanh toán (khách bỏ QR/đổi ý): vé và hóa đơn
    cùng hủy để không treo công nợ; vé đã thu tiền thì hoàn/xóa phiếu
    thu trước như hóa đơn thường."""
    ticket_id = _parse_int(ticket_id, "Không tìm thấy vé ngày")
    item = next((
        ticket for ticket in _day_ticket_items(conn)
        if ticket["id"] == ticket_id and not ticket["deleted"]), None)
    if item is None or item["status"] == "cancelled":
        raise GymError("Không tìm thấy vé ngày")
    if item["paid_vnd"] > 0:
        raise GymError(
            "Vé đã thu tiền, hoàn tiền/xóa phiếu thu trước khi hủy vé")
    conn.execute(
        "UPDATE day_tickets SET status = 'cancelled',"
        " updated_at = CURRENT_TIMESTAMP WHERE id = ?", (ticket_id,))
    if item["invoice_id"]:
        conn.execute(
            "UPDATE invoices SET status = 'cancelled' WHERE id = ?",
            (item["invoice_id"],))
    audit(conn, user_id, "cancel_day_ticket",
          f"Hủy vé ngày #{ticket_id} của {item['member_name']}")
    conn.commit()
    return {"ok": True, "id": ticket_id}

@_serialized
def update_lead_status(
        conn: sqlite3.Connection, member_id: int, payload: dict,
        user_id: int | None = None) -> dict:
    """Đánh dấu chăm sóc khách vé ngày: đã liên hệ / không quan tâm /
    chưa liên hệ (rỗng)."""
    payload = _canonical_payload(
        payload, ("lead_status", "status", "expected_version"),
        aliases={"version": "expected_version",
                 "settings_version": "expected_version"})
    raw = payload.get("lead_status", payload.get("status", ""))
    text = _text_value(raw, "Trạng thái liên hệ")
    status = _lead_status_value(text)
    if status is None:
        raise GymError(
            "Trạng thái liên hệ chỉ gồm đã liên hệ hoặc không quan tâm")
    member = get_member(conn, _parse_int(member_id, "Không tìm thấy hồ sơ"))
    # Hai quầy cùng chăm sóc một khách: lượt theo danh sách cũ không
    # ghi đè lựa chọn mới của quầy kia (vòng 228).
    _check_version(member, payload, "Trạng thái chăm sóc khách vé ngày")
    if member.get("member_kind") != "lead" and not _day_tickets_for_member(
            conn, int(member["id"])):
        raise GymError("Hồ sơ này không phải khách vé ngày")
    conn.execute(
        "UPDATE members SET lead_status = ?,"
        " updated_at = CURRENT_TIMESTAMP, version = ? WHERE id = ?",
        (status, _member_next_version(conn, int(member["id"])),
         int(member["id"])))
    audit(conn, user_id, "lead_status",
          f"Khách vé ngày #{member['id']} trạng thái liên hệ: "
          f"{status or 'chưa liên hệ'}")
    result = get_member(conn, int(member["id"]))
    conn.commit()
    return result


def _convert_lead_to_member(
        conn: sqlite3.Connection, member_id: int,
        face_external: str) -> None:
    """Chuyển hồ sơ khách vé ngày thành hội viên chính thức trên cùng
    hồ sơ (giữ lịch sử vé), gắn mã mặt như luồng thêm hội viên.
    Không tự commit: nằm trong giao dịch đăng ký gói/chuyển nhượng."""
    member = get_member(conn, member_id)
    external = _text_value(face_external, "Mã mặt") or (
        get_face_external_id(conn, member_id) or member["code"])
    _validate_face_code(external)
    if len(external) > 128:
        raise GymError("Mã mặt quá dài (tối đa 128 ký tự)")
    if _face_external_in_use(conn, external, member_id):
        raise GymError("Mã trên máy quét mặt đã gắn với hội viên khác")
    conn.execute(
        "UPDATE members SET member_kind = 'member', lead_status = '',"
        " converted_at = CURRENT_TIMESTAMP,"
        " updated_at = CURRENT_TIMESTAMP, version = ? WHERE id = ?",
        (_member_next_version(conn, member_id), member_id))
    upsert_face_enrollment(conn, member_id, external, commit=False)
    _attach_unknown_face_events(conn, member_id, external)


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
        ).total_seconds() <= 1800:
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
def check_in(conn: sqlite3.Connection, payload: dict, user_id: int | None = None, *, commit: bool = True, for_role: str = "") -> dict:
    # Khóa biến thể memberId/occurredAt bị bỏ qua lặng lẽ thì báo
    # không tìm thấy hội viên hoặc ghi giờ hiện tại thay giờ đã gửi
    # như gói/thu tiền vòng 141/143 (vòng 145).
    payload = _canonical_payload(payload, (
        "member_id", "source", "occurred_at", "checkin_at", "note",
        "device_id", "match_score"))
    member_id = _parse_int(payload.get("member_id", 0), "Hội viên không hợp lệ")
    # Source biến thể hoa thường/toàn giác/thừa khoảng trắng/dấu phân
    # cách là cùng nguồn như dữ liệu lưu đời cũ đã chuẩn hóa khi mở
    # DB; rỗng là như không gửi (thủ công).
    raw_source = payload.get("source", "manual")
    if raw_source is None or (
            isinstance(raw_source, str) and not raw_source.strip()):
        raw_source = "manual"
    source = _checkin_source_value(raw_source)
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
    note_text = _text_value(payload.get("note", ""), "Ghi chú điểm danh")
    _validate_money_text(note_text, "Ghi chú điểm danh", allow_newline=True)
    # Ghi chú cắt ở 1000 ký tự như thiết kế vòng 40, nhưng cắt SAU
    # chuẩn hóa/gộp khoảng trắng: khoảng trắng thừa từng ăn hết trần
    # làm mất chữ thật phía sau (vòng 145).
    note_text = "\n".join(
        " ".join(line.split())
        for line in unicodedata.normalize("NFKC", note_text).splitlines()
    ).strip()[:1000]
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
                and in_moment <= event_instant < out_moment
                for item in member_rows):
            raise GymError("Hội viên đã có lượt điểm danh vào lúc này")
    if source == "face" and member.get("member_kind") == "lead":
        # Khách vé ngày không quét mặt: vào bằng check-in tay tại quầy
        # (tìm tên/SĐT hoặc danh sách vé hôm nay), đăng ký gói rồi mới
        # gắn mã mặt.
        raise GymError(
            "Khách vé ngày check-in thủ công tại quầy, không quét mặt")
    subscription = active_subscription(conn, member_id, event_day)
    trial_active = _trial_active(
        conn, member_id, member.get("trial_until"), (event_day or today()).isoformat()
    )
    # Vé ngày đã trả tiền còn hiệu lực đúng ngày vào: ra vào nhiều
    # lần, không trừ buổi gói (kể cả khi đang có gói buổi) và không
    # đốt lượt tập thử.
    day_ticket = _valid_day_ticket(
        conn, member_id, event_day or today())
    if day_ticket is not None:
        subscription = None
        trial_active = False
    if subscription is None and not trial_active and day_ticket is None:
        raise GymError(_day_ticket_block_reason(
            conn, member_id, event_day)
            or subscription_block_reason(conn, member_id, event_day))
    if occurred_at:
        cur = conn.execute(
            """
            INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note, checkin_at)
            VALUES (?, ?, ?, ?, ?, 'accepted', ?, ?)
            """,
            (member_id, subscription["id"] if subscription else None, source, device_id, match_score, note_text or ("Vé ngày" if day_ticket is not None else "Tập thử" if subscription is None else ""), occurred_utc),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO checkins(member_id, subscription_id, source, device_id, match_score, result, note)
            VALUES (?, ?, ?, ?, ?, 'accepted', ?)
            """,
            (member_id, subscription["id"] if subscription else None, source, device_id, match_score, note_text or ("Vé ngày" if day_ticket is not None else "Tập thử" if subscription is None else "")),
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
    # Cảnh báo công nợ chỉ cho vai trò được xem tài chính: PT bị chặn
    # mọi đường tài chính (debt_vnd về 0 ở danh sách/hồ sơ/tổng quan,
    # chuông PT không có mục công nợ) nhưng điểm danh tay là đường ghi
    # duy nhất PT được dùng — trả warning nguyên văn là lộ đúng số nợ.
    # Máy quét cũng chỉ được nhận id/mã/tên/ảnh/trạng thái (vòng 162).
    if debt > 0 and not _role_restricted(for_role) \
            and _canonical_word(for_role) != "device":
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
            # Gio ra truoc gio vao la nhap sai, ke ca lech vai phut:
            # kep lang ve dung gio vao tung tao luot 0 phut (vong 190).
            raise GymError("Giờ check-out không được trước giờ check-in")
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
    # Gio dong cua ghi bu phai la gio that: rac tung ghi nguyen van
    # vao checkout_at (luot thanh khong doc duoc gio ra), an han
    # 30 phut phai tinh theo gio dong cua chu khong theo bay gio
    # (dong bu 00:10 cho luot vao 23:58 hom truoc bi dong 23:59:59).
    if checkout_at:
        closing_moment = _parse_event_datetime(checkout_at)
        if closing_moment is None:
            raise GymError("Thời gian đóng cửa không hợp lệ")
    else:
        closing_moment = _now_local()
    now = _utc_text_of_local(closing_moment)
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
            close_stale_open_checkin(
                conn, member_id, closing_moment.date(),
                event_moment=closing_moment)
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
    if "source" in item:
        item["source"] = _checkin_source_value(item["source"])
    if "result" in item:
        item["result"] = _variant_key(item["result"])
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
    # Chỉ trả trường điểm danh đã biết + trường dẫn xuất/nội bộ: cột
    # thừa đời cũ trong checkins không lọt qua dashboard/API.
    known = (
        "id", "member_id", "subscription_id", "checkin_at",
        "checkout_at", "source", "device_id", "match_score", "result",
        "note", "created_at", "updated_at", "member_name",
        "member_code", "member_avatar", "plan_name", "_in_moment",
        "_out_moment", "_member_exists", "_member_deleted",
        "_checkout_future")
    for key in list(item):
        if key not in known:
            del item[key]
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
        # lặng trả rỗng như hôm đó không có lượt ra vào nào. Ngày dạng
        # Việt/tên tháng/kèm giờ thật là cùng ngày với ISO như lọc
        # chi phí vòng 144 (vòng 145).
        parsed_day = _member_date_value(day)
        if parsed_day is None:
            raise GymError("Ngày tháng không hợp lệ")
        day = parsed_day.isoformat()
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
    # NFD trước: NFKC gộp dấu tổ hợp vào chữ đứng trước (e + U+0301
    # thành é) nên bỏ Mn/Me sau NFKC không còn gì để bỏ.
    text = unicodedata.normalize("NFD", str(key))
    text = "".join(
        ch for ch in text
        if ch not in _FILLER_MARKS
        and unicodedata.category(ch) not in ("Cf", "Cc", "Mn", "Me"))
    text = unicodedata.normalize("NFKC", text)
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
                    # Container bản ghi máy khác hay bọc (vòng 206):
                    # detail/info/scan/punch/checkin/access/face/
                    # verification/body/response/content/entry chứa
                    # mã/giờ/direction mà không đi xuống thì lượt mất
                    # hẳn hoặc toggle oan.
                    "detail", "details", "info", "scan", "punch",
                    "checkin", "access", "face", "verification",
                    "recognition", "body", "response", "content",
                    "entry", "transaction", "attendancerecord",
                    "scanrecord", "punchrecord",
                    # Container người/thiết bị máy khác hay bọc
                    # (vòng 221): visitor/identity/card/terminal/
                    # device_info chứa mã/giờ/direction mà không đi
                    # xuống thì lượt mất hẳn hoặc toggle oan.
                    "visitor", "customer", "client", "subject",
                    "identity", "profile", "account", "holder",
                    "card", "credential", "biometric", "capture",
                    "snapshot", "gate", "door", "terminal",
                    "deviceinfo", "scanner", "machine", "reader",
                    "unit", "equipment",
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
    # Mọi Cf (soft hyphen, Arabic letter mark, function application...)
    # và dấu Mn vô hình (variation selector, grapheme joiner) cũng là
    # mã bẩn như zero-width: để lọt thì mã placeholder biến thể thành
    # mã sự kiện dùng chung nuốt lượt thật, mã người biến thể thành
    # mặt lạ không gắn được (vòng 205).
    if any(ord(ch) < 32 or ord(ch) == 127
           or unicodedata.category(ch) == "Cf"
           or ch in _FILLER_MARKS
           or _is_invisible_mark(ch) for ch in text):
        return ""
    return text


def _is_placeholder_code(text: str) -> bool:
    """Mã placeholder dùng chung mọi lượt (0/unknown/N/A/null): nhận làm
    mã người/thiết bị thì che mất mã hợp lệ ở khóa sau và mọi lượt lạ
    gộp thành một người/một máy."""
    cleaned = _strip_invisible_marks(
        unicodedata.normalize("NFKC", text)).strip().lower()
    return cleaned in {
        "0", "-1", "null", "none", "nil", "unknown", "n/a", "na", "-",
    } or _is_placeholder_code_squashed(text)


def _is_placeholder_code_squashed(text: str) -> bool:
    """Biến thể dấu phân cách của mã placeholder: "N.A."/"N-A" là "na",
    "---"/"..." chỉ toàn dấu gạch/chấm, "0-0"/"00.00" là toàn số 0 —
    máy khác gửi kèm dấu mà bỏ qua thì lượt thật bị nuốt/che mất mã
    hợp lệ ở khóa sau (vòng 190). Mã thật có chữ/số khác ("A-B" ->
    "ab", "EVT-1") không rơi vào tập này."""
    cleaned = _strip_invisible_marks(
        unicodedata.normalize("NFKC", text)).strip().lower()
    squashed = re.sub(r"[\s._\-/]+", "", cleaned)
    if not squashed:
        return bool(cleaned)
    if squashed in {"na", "null", "none", "nil", "unknown"}:
        return True
    if all(ch == "0" for ch in squashed):
        return True
    # Mã placeholder lặp qua dấu phân cách ("N/A/N/A" -> "nana",
    # "unknown-unknown"): dồn dấu rồi xét nguyên văn thì lọt, lượt
    # thật sau bị nuốt thành duplicate (vòng 191). Chỉ xét khi có
    # dấu phân cách để mã thật "nana" không bị hiểu nhầm.
    if re.search(r"[\s._\-/]", cleaned):
        for base in ("na", "null", "none", "nil", "unknown"):
            if (len(squashed) % len(base) == 0
                    and squashed == base * (len(squashed) // len(base))):
                return True
    return False


def _is_placeholder_event_id(text: str) -> bool:
    """Mã sự kiện placeholder dùng chung mọi lượt: chỉ 0/-1/GUID toàn 0
    từng bị bỏ qua nên máy gửi event_id=N/A/unknown/na/-/0000 cho mọi
    lượt thì lượt quét thật thứ hai bị nuốt thành duplicate, không
    check-out được — cùng tập placeholder với mã người/thiết bị, thêm
    chuỗi toàn số 0 và GUID toàn 0."""
    cleaned = text.strip().lower()
    if _is_placeholder_code(cleaned):
        return True
    if cleaned and all(ch == "0" for ch in cleaned):
        return True
    return cleaned in {
        "00000000-0000-0000-0000-000000000000",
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
        # Khóa DAHAHI vòng 146 (employee_no/member_number/...) cũng là
        # khóa máy quét trực tiếp có thể gửi: thiếu thì quét trực tiếp
        # rejected "Thiếu mã nhận diện" dù đồng bộ DAHAHI nhận đúng
        # người (vòng 160).
        "employee_no",
        "member_number",
        "person_number",
        "staff_number",
        "card_code",
        "badge_code",
        "external_code",
        "enroll_id",
        "pin_code",
        # Cùng khóa DAHAHI vòng 206 như _dahahi_identifier: thiếu thì
        # quét trực tiếp rejected dù đồng bộ nhận đúng người.
        "personnel_code",
        "personnel_id",
        "personnel_no",
        "badge_no",
        "badge_number",
        "customer_code",
        "customer_id",
        "worker_code",
        "worker_id",
        "identity_code",
        "enroll_number",
        "face_no",
        # Cùng khóa DAHAHI vòng 221 như _dahahi_identifier.
        "client_code", "client_id", "customer_no", "trainee_code",
        "subject_id", "subject_code", "enrol_id", "enrollment_id",
        "registration_id", "card_uid", "rfid_code", "nfc_id",
        "member_uuid", "person_uuid", "employee_card", "staff_card",
        "identity_id", "identity_no", "face_token", "candidate_id",
        "code",
        "pin",
        "uid",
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
    # 1) Mã hội viên (kể cả mã HV hiển thị khi mã đời cũ rỗng).
    key = _identity_key(identifier)
    for row in members:
        if key and _identity_key(
                _member_display_code(row["id"], row["code"])) == key:
            return get_member(conn, int(row["id"]))
    # 2) Mã mặt đã đăng ký — TRƯỚC SĐT: mã mặt toàn số (vd "0900001303")
    # mà đối chiếu SĐT trước sẽ nhận nhầm sang chủ số đó. Chỉ mã
    # enrolled mới nhất của mỗi người là mã đang sống.
    active_ids = {int(row["id"]) for row in members}
    for member_id, external_code in _canonical_enrolled_face_codes(
            conn).items():
        if (member_id in active_ids and key
                and _identity_key(external_code) == key):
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
            if isinstance(raw_member_id, str):
                cleaned = _clean_scan_code(raw_member_id[:1024])
                if cleaned and not _is_placeholder_code(cleaned):
                    by_str = _member_by_identifier(conn, cleaned)
                    if by_str is not None:
                        if identifier:
                            # member_id là mã của người này, mã nhận diện
                            # là mã của người khác: cùng mâu thuẫn như
                            # member_id số (vòng 145) — không lặng lẽ
                            # điểm danh cho người theo mã nhận diện.
                            by_code = _member_by_identifier(
                                conn, identifier)
                            if (by_code is not None
                                    and int(by_code["id"])
                                    != int(by_str["id"])):
                                raise GymError(
                                    "Mã nhận diện không khớp hội viên")
                        else:
                            identifier = cleaned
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
            "checkin_type",
            "punch_type",
            "access_type",
            # Khóa hướng tường minh của máy khác (vòng 175): type/action/
            # mode/state mang "in"/"out" mà bỏ qua thì lượt RA tường minh
            # thành check-in oan (chưa vào phòng mà quét ra lại được vào).
            "type",
            "action",
            "mode",
            "state",
            # Khóa hướng máy khác hay gửi (vòng 206).
            "entry_type",
            "pass_type",
            "io_type",
            "direction_code",
            # Khóa hướng máy khác hay gửi (vòng 220).
            "io",
            "entry_exit",
            "passage_type",
            "gate_direction",
            "atten_direction",
            # Khóa hướng máy khác hay gửi (vòng 221).
            "scan_type", "record_type", "movement_type", "door_type",
            "check_direction",
            "punch_direction",
            "door_direction",
        ),
    ):
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            # Mã số kiểu máy chấm công (ZKTeco/Dahua: 0 = vào, 1 = ra):
            # bỏ qua thì lượt RA tường minh thành check-in oan như khóa
            # chữ. Số khác (2/3 nghỉ giữa giờ...) không phải vào/ra.
            if isinstance(value, float) and not value.is_integer():
                continue
            if int(value) == 0:
                return "in"
            if int(value) == 1:
                return "out"
            continue
        if not isinstance(value, str):
            continue
        # Dấu ngăn check.out/check/out/check:out/check–out (en dash,
        # non-breaking hyphen) là cùng direction như check-out: chỉ
        # bỏ -/_/khoảng trắng thì lượt RA tường minh thành check-in
        # oan (vòng 205).
        raw_text = _strip_diacritics(value.strip())
        # "0"/"1" dạng chuỗi (kể cả toàn giác đã về ASCII, "1.0"/"0.0"
        # dạng thập phân máy gửi) cùng quy ước mã số trên; xét trước
        # khi bỏ dấu ngăn kẻo "1.0" thành "10". Số khác không phải
        # vào/ra thì xét ứng viên sau.
        if re.fullmatch(r"[+-]?[0-9]+(?:[.,]0+)?", raw_text):
            number = int(re.split(r"[.,]", raw_text, maxsplit=1)[0])
            if number == 0:
                return "in"
            if number == 1:
                return "out"
            continue
        text = re.sub(r"[\s\-_./:\u2010-\u2015]+", "", raw_text)
        if text in {
            "in", "checkin", "enter", "entry", "entrance", "inbound",
            "arrival", "clockin", "signin",
            "vao", "divao", "vaophong",
            # Động từ dạng -ing/nguyên thể/quá khứ máy khác hay gửi.
            "arrive", "entering", "arrived", "entered",
            "punchin", "swipein", "login", "ingress",
            "den", "diden",
            # Dạng máy khác hay gửi (vòng 206).
            "comein", "inside", "checkedin",
            # Cụm tiếng Việt/tiếng Anh máy nội địa hay gửi (vòng 220):
            # bỏ qua thì lượt VÀO/RA tường minh thành toggle oan.
            "denphong", "toiphong", "vaophongtap", "vaotap",
            "entergym",
            # Cụm vào ca/đến nơi máy nội địa hay gửi (vòng 221).
            "vaoca", "dennoi",
            "checkinsuccessful", "checkinsuccess",
        }:
            return "in"
        if text in {
            "out", "checkout", "exit", "leave", "outbound",
            "departure", "clockout", "signout",
            "ra", "dira", "rave",
            "depart", "leaving", "exiting", "departed", "exited",
            "punchout", "swipeout", "logout", "egress",
            "ve", "roi", "roiphong",
            "goout", "outside", "checkedout",
            "raphong", "rakhoiphong", "dive", "vephong", "exitgym",
            "raca", "roidi",
            "checkoutsuccessful", "checkoutsuccess",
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
        and not text.lower().startswith(
            ("http://", "https://", "data:", "/faces/"))
        and all(char.isalnum() or char in "+/=" for char in text[:200])
    ):
        return f"data:image/jpeg;base64,{text}"
    # Base64 urlsafe (-/_ thay +//, vòng 206): persist_face_image chỉ
    # nhận bảng chữ thường nên ảnh máy gửi dạng urlsafe bị bỏ mất
    # avatar; đổi về bảng thường trước khi xét magic bytes.
    compact = "".join(text.split())
    if (
        len(compact) > 100
        and ("-" in compact or "_" in compact)
        and all(char.isalnum() or char in "+/=-_" for char in compact)
    ):
        return "data:image/jpeg;base64," + compact.translate(
            str.maketrans("-_", "+/"))
    return text


def _scan_image_value(payload: dict) -> str:
    keys = ("attenImage", "image", "image_url", "imageUrl", "photo", "photo_url", "photoUrl", "picture", "snapshot", "capture", "avatar", "avatar_path", "face_image", "faceimage", "faceImage",
            # Khóa ảnh máy khác hay gửi (vòng 221): face_photo/
            # image_data/snapshot_url không xét thì mất avatar.
            "face_photo", "facePhoto", "photo_data", "image_data",
            "capture_image", "snapshot_url", "pic", "pic_url",
            "thumb", "thumbnail", "portrait")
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


def _accepted_face_event_at(
        conn: sqlite3.Connection, member_id: int,
        moment: datetime) -> dict | None:
    """Lượt quét đã accepted (vào/ra) của hội viên tại đúng instant.

    Cùng một lượt quét có thể đến bằng hai đường: webhook trực tiếp
    ghi mã sự kiện nguyên dạng của máy, đồng bộ DAHAHI ghi mã tổng
    hợp dahahi:<device>:<mã> — chống trùng theo mã không nhận ra
    nhau nên lượt RA đường thứ hai bị toggle thành check-in mới
    (vòng 228). Lượt rejected không tính: lượt RA đến sớm bị rejected
    rồi lô nhập có cả VÀO/RA sau đó vẫn phải đóng được lượt.
    """
    instant = _moment_instant(moment)
    rows = [
        item for item in rows_to_dicts(conn.execute(
            "SELECT * FROM face_events WHERE member_id = ?"
            " OR typeof(member_id) = 'blob'"
            " OR CAST(member_id AS TEXT) GLOB '*[^ -~]*'",
            (member_id,)).fetchall())
        if _safe_id_or_none(item.get("member_id")) == member_id
        and _variant_key(item.get("result")) in ("checkin", "checkout")
        and _stored_moment(item.get("occurred_at")) == instant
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
        if abs(delta) <= 30:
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


def _record_duplicate_event(
    conn: sqlite3.Connection,
    payload: dict,
    member_id: int,
    occurred_moment: datetime,
) -> None:
    """Ghi lượt duplicate, chống trùng 30 giây như rejected: hội viên
    đứng trước máy quét liên tục từng sinh hàng loạt dòng duplicate +
    toast trùng mỗi 2,5 giây poll (vòng 220). Lượt duplicate cách
    lượt trước hơn 30 giây vẫn ghi như cũ."""
    moment_instant = _moment_instant(occurred_moment)
    for row in conn.execute(
            "SELECT member_id, result, occurred_at FROM face_events"
            " WHERE lower(trim(CAST(result AS TEXT))) = 'duplicate'"
            " OR typeof(result) = 'blob'"
            " OR result GLOB '*[^ -~]*'").fetchall():
        if _variant_key(row["result"]) != "duplicate":
            continue
        if _safe_id_or_none(row["member_id"]) != member_id:
            continue
        occurred = _stored_moment(row["occurred_at"])
        if occurred is not None and abs(
                (moment_instant - occurred).total_seconds()) <= 30:
            return
    record_face_event(conn, payload, member_id, "duplicate", commit=False)


def _face_external_event_id(payload: dict) -> str:
    """Mã lượt quét máy gửi kèm (nếu có) — dùng để chống xử lý trùng một lượt quét."""
    for key in (
        "external_event_id", "externalEventId", "event_id", "eventId",
        "attenId", "atten_id", "attendance_id", "checkin_id",
        "check_in_id", "transaction_id", "transactionId", "uuid",
        "guid", "log_id", "logId", "record_id", "recordId",
        # Khóa mã sự kiện DAHAHI vòng 131/146: thiếu thì máy gửi lại
        # cùng lượt (giờ xảy ra mới) sau 30 giây toggle thành
        # check-out oan thay vì duplicate (vòng 160).
        "punch_id", "scan_id", "access_id", "face_event_id",
        "attendance_record_id",
        "log_no", "record_no", "scan_no", "event_no",
        "attendance_no", "sequence_no",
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
                # Placeholder dùng chung mọi lượt (event_id=0/N/A/
                # unknown, GUID toàn 0) như đường DAHAHI vòng 101/146:
                # dùng làm mã chống trùng thì lượt thật sau bị nuốt
                # thành duplicate (vòng 175).
                if _is_placeholder_event_id(cleaned):
                    continue
                if cleaned:
                    return _cap_dahahi_event_id(cleaned)
    return ""


@_serialized
def face_scan(conn: sqlite3.Connection, payload: dict, *, for_role: str = "") -> dict:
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
    # quét thật nên vẫn xử lý như lượt mới. Có mã sự kiện vẫn xét giờ:
    # cùng lượt đã vào bằng đồng bộ DAHAHI mang mã tổng hợp khác dạng
    # mã webhook nên chống trùng theo mã ở trên không nhận ra (vòng 228).
    occurred_moment = _event_moment_from(payload)
    if occurred_moment is not None:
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
            _record_duplicate_event(conn, payload, member_id, event_moment)
            return {
                "accepted": True,
                "action": "duplicate",
                "message": "Hội viên đang trong phòng",
                "member": get_member(conn, member_id),
                "checkin": get_checkin(conn, _safe_id_or_none(open_row["id"])),
            }
        if open_row is not None and not force_checkout and float(open_row["seconds_ago"] or 0) < 30:
            _record_duplicate_event(conn, payload, member_id, event_moment)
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
            # Cảnh báo nợ trong message chỉ cho vai trò được xem tài
            # chính: máy quét chỉ nhận id/mã/tên/ảnh/trạng thái, server
            # đã lược member nhưng message vẫn mang số nợ (vòng 162).
            for_role=for_role,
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
    # Chỉ trả trường lượt quét đã biết: cột thừa đời cũ trong
    # face_events không lọt qua poll cho mọi vai trò vì SELECT *.
    out = {
        key: event[key]
        for key in (
            "id", "device_id", "member_id", "external_member_id",
            "external_event_id", "match_score", "result", "reason",
            "occurred_at", "member_name", "member_code",
            "member_avatar", "member_exists", "raw_payload")
        if key in event
    }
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
        # since_id thập phân/toàn giác ("1.0"/"１"/"1,0") là cùng mốc
        # với số nguyên: rơi về 0 thì poll trả trang đầu, JS nhảy mốc
        # tới id lớn nhất và mất đoạn giữa (vòng 220).
        text = unicodedata.normalize(
            "NFKC", str(since_id)).strip()
        match = re.fullmatch(r"\+?([0-9]+)(?:[.,]0+)?", text)
        if match:
            since_id = min(int(match.group(1)), 10**15)
        else:
            # since_id khổng lồ là "đã thấy hết", không quay về 0
            # hiện lại cũ.
            since_id = 10**15 if text.isdigit() else 0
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
                " SELECT 'enrollment', id, NULL, NULL, NULL,"
                " external_member_id, status, member_id"
                " FROM member_face_enrollments").fetchall():
            if row["kind"] == "enrollment":
                enrollment_rows.append(row)
                continue
            if _soft_deleted(row["deleted_at"]):
                continue
            active_member_ids.add(int(row["id"]))
            known_identifiers.update(_face_seen_identifiers(
                _member_display_code(row["id"], row["code"]),
                _clean_visible_text(row["phone"]), ""))
        # Chỉ mã enrolled mới nhất của mỗi người là mã đã thuộc hội
        # viên: mã cũ đã đổi là mặt lạ chờ gắn như quét đã bỏ qua.
        canonical_seen: set[int] = set()
        for row in sorted(
                enrollment_rows,
                key=lambda item: _safe_id_or_none(item["id"]) or 0,
                reverse=True):
            owner_id = _safe_id_or_none(row["member_id"])
            if (owner_id not in active_member_ids
                    or owner_id in canonical_seen
                    or _variant_key(row["status"]) != "enrolled"):
                continue
            canonical_seen.add(owner_id)
            key = _identity_key(row["external_member_id"])
            if key:
                known_identifiers.add(key)
        # Không cắt 500 lượt đầu: 510 lượt cùng một mã lạ (hoặc mã đã
        # thuộc hội viên) mới nhất từng che mặt lạ cũ khác mã phía sau,
        # chuông báo mà danh sách chờ gắn không bao giờ có dòng đó
        # (vòng 205). Trần dừng vẫn là 50 dòng extra thực gắn.
        for event in unknown:
            code = _identity_key(event.get("external_member_id"))
            if (not code or code in seen_codes
                    or _is_placeholder_code(
                        _variant_text(event.get("external_member_id")))
                    or code in known_identifiers
                    or normalize_phone(code) in known_identifiers):
                continue
            seen_codes.add(code)
            if event["_safe_id"] in seen_ids:
                continue
            extra_rows.append(event)
            if len(extra_rows) >= 50:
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
                and (not _clean_visible_text(
                    event.get("external_member_id"))
                    or _is_placeholder_code(_variant_text(
                        event.get("external_member_id"))))):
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
        # Dấu tổ hợp (Mn/Me) chèn giữa key đời cũ (vietqr_ba\u0301nk)
        # là cùng cài đặt với key chuẩn như ký tự vô hình: NFD tách
        # dấu trước khi bỏ, vì NFKC gộp dấu vào chữ đứng trước làm
        # không còn gì để bỏ.
        text = "".join(
            ch for ch in unicodedata.normalize(
                "NFD", str(raw or ""))
            if unicodedata.category(ch) not in ("Cf", "Cc", "Mn", "Me")
        )
        text = unicodedata.normalize("NFKC", text).strip()
        # Key đời cũ dấu chấm/gạch/khoảng trắng/gạch dưới đôi/gạch
        # chéo/hai chấm/camelCase (vietqr.bank, dahahi-poll-minutes,
        # vietqrBank, vietqr__bank, vietqr/account, DAHahiDomain) là
        # cùng cài đặt với key gạch dưới chuẩn: so theo dãy chữ/số
        # thuần, dấu ngăn và cách viết hoa không còn ý nghĩa. Key
        # chuẩn vẫn được ưu tiên đọc trước ở trên.
        return re.sub(r"[^a-z0-9]", "", text.lower())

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


def _vietqr_account_text(text: str) -> str:
    """Số tài khoản lưu cũ chữ số thập phân Unicode (Ả Rập...) và
    nhóm số bằng khoảng trắng/chấm/gạch/gạch dưới/gạch chéo là cùng
    tài khoản với dạng số liền khi đọc, không để badge/QR lệch nhau."""
    digit_text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in text).strip()
    # Dấu ngăn nghìn/thập phân Ả Rập (٬/٫) đi cùng chữ số Ả Rập:
    # ٬ là dấu nhóm như dấu phẩy, ٫ là dấu thập phân như dấu chấm
    # (thập phân lẻ vẫn giữ nguyên để từ chối ở dưới).
    digit_text = digit_text.replace("٬", ",").replace("٫", ".")
    # Dấu ngăn không mơ hồ (khoảng trắng/gạch ngang/gạch dưới/gạch
    # chéo) bỏ trước; dấu chấm/phẩy vừa là dấu nhóm nghìn vừa là dấu
    # thập phân nên chỉ bỏ khi khớp mẫu nhóm nghìn hoặc thập phân toàn
    # 0. Tài khoản lưu dạng số thực "123456.00"/"123456,00" (bảng tính
    # Việt dùng dấu phẩy thập phân) về 123456; nhóm nghìn "123,456"
    # cũng về 123456 như nhóm bằng dấu chấm/khoảng trắng. Thập phân lẻ
    # thật ("123456.50") hay nhóm sai ("123.45") không được đoán thành
    # một tài khoản khác ("12345650"/"12345") rồi sinh QR sai tài
    # khoản: giữ nguyên để kiểm tra hợp lệ từ chối, không sinh QR.
    grouped = re.sub(r"[\s\-_/]+", "", digit_text)
    if "." not in grouped and "," not in grouped:
        return grouped
    # Dấu chấm/phẩy cuối quyết định: phần sau dấu cuối có 1-2 chữ số
    # là thập phân ("123456.50", "123.45") — không đoán thành một tài
    # khoản khác; toàn 0 ("123456.00") hay rỗng thì bỏ dấu thập phân;
    # còn lại (3+ chữ số) là nhóm nghìn ("1234.5678" đã khóa vòng 92,
    # "123.456") nên bỏ mọi dấu chấm/phẩy.
    sep_at = max(grouped.rfind("."), grouped.rfind(","))
    head, tail = grouped[:sep_at], grouped[sep_at + 1:]
    # Nhóm nghìn đuôi 000 ("123.456.000") là một nhóm nữa, không phải
    # thập phân: cắt đuôi là sinh QR sai tài khoản 123456. Chỉ khi đầu
    # đã là nhóm nghìn cùng dấu ngăn và đuôi đúng 3 số 0 mới giữ đủ;
    # "123456.000" (đầu không nhóm) vẫn là thập phân toàn 0.
    if tail == "000" and re.fullmatch(
            r"[0-9]{1,3}(?:" + re.escape(grouped[sep_at])
            + r"[0-9]{3})+", head):
        return re.sub(r"[.,]", "", grouped)
    if tail == "" or set(tail) == {"0"}:
        return re.sub(r"[.,]", "", head)
    if len(tail) <= 2:
        return grouped
    return re.sub(r"[.,]", "", grouped)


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
    settings["account"] = _vietqr_account_text(account_text)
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
    if _role_restricted(for_role):
        # PT không xem tài chính: số tài khoản nhận tiền không cần cho PT
        # (nhân viên vẫn xem được để đối chiếu, chỉ admin sửa).
        settings["account"] = ""
        settings["account_name"] = ""
    return settings


@_serialized
def update_vietqr_settings(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    if not isinstance(payload, dict):
        raise GymError("Cài đặt VietQR không hợp lệ")
    # Khóa payload biến thể (bank-code/account-number/account-name/
    # sepay-token/expectedVersion, toàn giác/dấu phân cách) gửi thẳng
    # API từng bị bỏ qua lặng lẽ: báo đã lưu mà ngân hàng/tài khoản/mã
    # SePay vẫn là bản cũ, form cũ lọt khóa lạc quan.
    payload = _canonical_payload(
        _unwrap_settings_payload(payload),
        ("bank", "account", "account_name", "sepay_token",
         "expected_version"),
        {"bank_code": "bank", "account_number": "account",
         "account_no": "account", "sepay_api_key": "sepay_token",
         # Đồng nghĩa còn lại (vòng 226): bank_id/bin/stk/
         # chu_tai_khoan từng bị bỏ qua lặng lẽ nên lưu một phần
         # (tài khoản mới, ngân hàng cũ) mà báo thành công;
         # settings_version là tên khóa version nội bộ, bỏ qua thì
         # form cũ lọt khóa lạc quan như "version" vòng 211.
         "bank_id": "bank", "bank_bin": "bank", "bin": "bank",
         "stk": "account", "so_tai_khoan": "account",
         "acct_number": "account", "acct_no": "account",
         "chu_tai_khoan": "account_name",
         "ten_tai_khoan": "account_name",
         "beneficiary_name": "account_name",
         "sepay_api_token": "sepay_token",
         "webhook_key": "sepay_token",
         "settings_version": "expected_version",
         # Đồng nghĩa gửi thẳng API (vòng 211): account_holder/
         # holder_name/owner_name/sepay_key/api_key từng bị bỏ qua
         # lặng lẽ; "version" là trường GET trả về, gửi lại nguyên
         # object mà bỏ qua thì lọt khóa lạc quan.
         "account_holder": "account_name",
         "holder_name": "account_name",
         "owner_name": "account_name",
         "sepay_key": "sepay_token", "sepay_secret": "sepay_token",
         "api_key": "sepay_token",
         # Alias tiếng Việt còn lại (vòng 233): ma_ngan_hang/so_tk/
         # ten_chu_tai_khoan/ma_sepay từng bị bỏ qua lặng lẽ.
         "ma_ngan_hang": "bank", "ngan_hang": "bank",
         "so_tk": "account", "tai_khoan": "account",
         "ten_chu_tai_khoan": "account_name",
         "chu_tk": "account_name",
         "ma_sepay": "sepay_token",
         "version": "expected_version"})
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
        # chối tên chèn zero-width/bidi/DEL như vòng 62/76.
        text = unicodedata.normalize("NFKC", str(value))
        if clean_invisible:
            text = "".join(
                ch for ch in text
                if unicodedata.category(ch) not in ("Cf", "Cc"))
        return text.strip()

    bank = _text_field("bank", clean_invisible=True).upper()
    # Nhập mới vẫn chặt như thiết kế cũ (khoảng trắng/chữ số không
    # ASCII bị từ chối, form giao diện tự canonical trước khi gửi);
    # chỉ tài khoản lưu cũ dạng biến thể mới chuẩn hóa khi đọc.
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
        # Mã dán toàn giác/chèn ký tự vô hình là cùng mã ASCII như
        # đường đọc mã lưu cũ đã chuẩn hóa: canonical trước khi kiểm
        # tra, không từ chối oan rồi lễ tân tưởng mã sai.
        sepay_token = _normalize_sepay_token(sepay_token)
        # Mã đi vào header Authorization khi hỏi SePay và header webhook
        # khi SePay gọi về: chỉ ASCII in được không khoảng trắng, ký tự
        # có dấu lưu vào là không bao giờ khớp header được nữa.
        if not sepay_token or len(sepay_token) > 512 or any(
            not 33 <= ord(ch) <= 126 for ch in sepay_token
        ):
            raise GymError("Mã SePay không hợp lệ")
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
    # Chỉ đổi tên chủ tài khoản thì dòng nhật ký giống hệt lần lưu
    # trước: ghi cờ đổi tên (không ghi tên) để admin biết có đổi
    # thông tin nhận tiền (vòng 207).
    if account_name != current["account_name"]:
        detail += " (đổi tên tài khoản)"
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


def vietqr_url(conn: sqlite3.Connection, invoice: dict, amount: object) -> str | None:
    settings = get_vietqr_settings(conn)
    # Số tiền QR kèm đơn vị đúng trường (100k) từ query/API là cùng
    # số tiền như thu tiền vòng 233; đơn vị sai trường không sinh QR.
    if isinstance(amount, (str, bytes, bytearray)):
        try:
            amount = _money_input_int(amount, "Số tiền không hợp lệ")
        except GymError:
            return None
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


_SEPAY_ZONE_OFFSETS = {
    # Múi giờ tên theo RFC 2822 (dạng đã lỗi thời nhưng ngân hàng vẫn
    # gửi): UT/GMT là UTC, còn lại là múi Mỹ cố định theo tên (EST là
    # giờ chuẩn, EDT là giờ tiết kiệm ánh sáng, không tự đổi DST).
    "UT": "+00:00", "GMT": "+00:00",
    "EST": "-05:00", "EDT": "-04:00", "CST": "-06:00", "CDT": "-05:00",
    "MST": "-07:00", "MDT": "-06:00", "PST": "-08:00", "PDT": "-07:00",
    # Múi tên châu Á/châu Âu không mơ hồ (WIB = giờ VN, SGT/HKT +08,
    # JST/KST +09, CET/CEST, EET/EEST): trả rỗng là mất khóa chống
    # trùng như múi Mỹ vòng 182. BST/IST mơ hồ nhiều nước nên không đoán.
    "WIB": "+07:00", "WITA": "+08:00", "WIT": "+09:00",
    "SGT": "+08:00", "HKT": "+08:00", "JST": "+09:00", "KST": "+09:00",
    "CET": "+01:00", "CEST": "+02:00", "EET": "+02:00", "EEST": "+03:00",
    # Múi tên không mơ hồ còn lại (MSK/TRT/EAT +03, SAST +02, WET/WEST,
    # PKT +05, NPT +05:45, AWST/ACST/AEST/AEDT, NZST/NZDT, AKST/AKDT,
    # HST) và UTC trần: trả rỗng là mất khóa chống trùng như trên.
    # BST/IST/GST/AST mơ hồ nhiều nước nên không đoán.
    "UTC": "+00:00", "WET": "+00:00", "WEST": "+01:00",
    "SAST": "+02:00", "MSK": "+03:00", "TRT": "+03:00",
    "EAT": "+03:00", "PKT": "+05:00", "NPT": "+05:45",
    "AWST": "+08:00", "ACST": "+09:30", "AEST": "+10:00",
    "AEDT": "+11:00", "NZST": "+12:00", "NZDT": "+13:00",
    "AKST": "-09:00", "AKDT": "-08:00", "HST": "-10:00",
}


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
    # Chu thich IANA (Asia/Bangkok) mang mui that nhu runtime:
    # doi thanh hau to truoc khi bo chu thich khong so (vong 229).
    raw = re.sub(
        r"\s*\((" + _IANA_ZONE_PATTERN + r")\)\s*$", r" \1", raw)
    # Chú thích cuối RFC 2822 ("+0000 (UTC)", "(UTC)") không mang giờ:
    # bỏ để offset/ngày trước nó đọc được như _parse_event_datetime
    # vòng 169; chú thích mang số ("(GMT+7)") giữ nguyên để không cắt
    # thành giờ thật. Không bỏ thì cùng giao dịch qua poll (có chú
    # thích) và webhook (không chú thích) thành hai ghi chú khác nhau.
    comment = re.search(r"\s*\(([^()]*)\)\s*$", raw)
    if comment and not re.search(r"\d", comment.group(1)):
        raw = raw[:comment.start()].strip()
    # Chú thích offset trong ngoặc ("(GMT+07:00)", "(+07:00)") mang giờ
    # thật: đổi thành hậu tố offset thay vì trả rỗng mất khóa chống trùng.
    paren_offset = re.search(
        r"\s*\((?:GMT|UTC)?([+-]\d{1,2}(?::?\d{2})?)\)\s*$",
        raw, flags=re.IGNORECASE)
    if paren_offset:
        raw = raw[:paren_offset.start()].strip() + " GMT" + paren_offset.group(1)
    # Giờ kiểu Việt '21h00'/'9:00 p.m.' là cùng thời điểm chuyển.
    raw = _strip_weekday_prefix(_normalize_time_notation(raw))
    iana = _extract_iana_zone(raw)
    if iana is False:
        return ""
    if iana:
        wall_text, zone, offset = iana
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return ""
        instant = _iana_instant(wall, zone, offset)
        if instant is None:
            return ""
        moment = instant.astimezone(
            timezone(timedelta(hours=7))).replace(tzinfo=None)
        if not (2000 <= moment.year <= 2100):
            return ""
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    raw, ordinal_invalid = _ordinal_prefix_iso(raw)
    if ordinal_invalid:
        return ""
    week_prefix = re.match(r"^(\d{4}-?[Ww]\d{2}(?:-?\d)?)(?=[ T])", raw)
    if week_prefix:
        week_day = _iso_week_date(week_prefix.group(1))
        if week_day is not None:
            raw = week_day.isoformat() + raw[week_prefix.end():]
    # Epoch dạng chuỗi số (giây/mili-giây) một số nguồn gửi thay số;
    # đuôi thập phân lẻ giây (1700000000.5) cũng là cùng thời điểm.
    if re.fullmatch(r"[0-9]{10}(?:[0-9]{3}(?:[0-9]{3})?)?(?:\.[0-9]+)?", raw):
        return _sepay_tx_date(float(raw))
    # Epoch khoa hoc (1.7653284e9) nhu event/migration da nhan.
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[eE][+-]?[0-9]+", raw):
        return _sepay_tx_date(float(raw))
    # Tên tháng/RFC 2822/hậu tố ICT (09 Dec 2026 21:00:00,
    # Wed, 09 Dec 2026 21:00:00 +0700, 2026-12-09 21:00:00 ICT) cũng
    # là cùng thời điểm chuyển: không parse được là mất khóa chống trùng.
    # Tháng viết tắt kèm dấu chấm (Sept.) và offset GMT/UTC kèm phút
    # (GMT+7:30, UTC+07:30) cũng là cùng thời điểm, không phải rác.
    months = {name: i + 1 for i, name in enumerate((
        "jan", "feb", "mar", "apr", "may", "jun",
        "jul", "aug", "sep", "oct", "nov", "dec"))}
    month_name = re.fullmatch(
        r"(?:[A-Za-z]{3,9},\s*)?(\d{1,2})(?i:st|nd|rd|th)?[ -]([A-Za-z]{3,9})\.?[ -](\d{4}) "
        r"(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?(?:\s*([AaPp][Mm]))?"
        r"(?:\s*([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|ICT|"
        r"GMT[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|"
        r"UTC[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|UTC|UT|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT|WIB|WITA|WIT|SGT|HKT|JST|KST|CEST|CET|EEST|EET|WET|WEST|SAST|MSK|TRT|EAT|PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST|Z))?",
        raw) or re.fullmatch(
        r"([A-Za-z]{3,9})\.?[ -](\d{1,2})(?i:st|nd|rd|th)?,?[ -](\d{4}) "
        r"(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?(?:\s*([AaPp][Mm]))?"
        r"(?:\s*([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|ICT|"
        r"GMT[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|"
        r"UTC[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?|UTC|UT|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT|WIB|WITA|WIT|SGT|HKT|JST|KST|CEST|CET|EEST|EET|WET|WEST|SAST|MSK|TRT|EAT|PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST|Z))?",
        raw)
    if month_name:
        groups = month_name.groups()
        if groups[0].isdigit():
            day, month_text, year = groups[0], groups[1], groups[2]
        else:
            month_text, day, year = groups[0], groups[1], groups[2]
        month = months.get(month_text[:3].lower())
        if not month:
            return ""
        hour = int(groups[3])
        minute = int(groups[4])
        second = int(groups[5] or 0)
        if groups[6]:
            if not 1 <= hour <= 12:
                return ""
            if groups[6].upper() == "PM" and hour < 12:
                hour += 12
            elif groups[6].upper() == "AM" and hour == 12:
                hour = 0
        try:
            if hour == 24 and minute == 0 and second == 0:
                # 24:00 ten thang la nua dem hom sau nhu runtime.
                moment = datetime(
                    int(year), month, int(day)) + timedelta(days=1)
            elif hour > 23 or minute > 59 or second > 59:
                return ""
            else:
                moment = datetime(int(year), month, int(day), hour,
                                  minute, second)
        except (ValueError, OverflowError):
            return ""
        offset = groups[7]
        if offset:
            # Múi giờ tên theo RFC 2822 (UT/GMT = UTC, EST/PST... là
            # múi Mỹ cố định) và offset 2 chữ số (+07 = giờ VN) cũng
            # là cùng thời điểm chuyển: không parse được là mất khóa
            # chống trùng, cùng giao dịch qua poll và webhook thành hai
            # ghi chú khác nhau.
            upper = offset.upper()
            if upper in _SEPAY_ZONE_OFFSETS:
                offset = _SEPAY_ZONE_OFFSETS[upper]
            elif re.fullmatch(r"[+-]\d{1,2}", offset):
                offset = f"{offset[0]}{int(offset[1:]):02d}:00"
        if offset and offset.upper() not in ("ICT", "GMT+7", "UTC+7", "+0700", "+07:00", "+07"):
            if offset.upper() == "Z":
                offset = "+00:00"
            elif offset.upper().startswith(("GMT", "UTC")):
                # GMT+7 / UTC+07:30 / GMT-5:45 / GMT+0730: giờ:phút sau
                # tiền tố, có hoặc không có dấu hai chấm, giây bỏ qua.
                try:
                    rest = offset[3:]
                    sign = rest[0]
                    body = rest[1:]
                    if ":" in body:
                        chunks = body.split(":")
                        hours = int(chunks[0])
                        minutes = int(chunks[1]) if len(chunks) > 1 and chunks[1] else 0
                    elif len(body) > 2:
                        hours, minutes = int(body[:2]), int(body[2:4])
                    else:
                        hours, minutes = int(body or 0), 0
                    if hours > 23 or minutes > 59:
                        return ""
                    offset = f"{sign}{hours:02d}:{minutes:02d}"
                except ValueError:
                    return ""
            elif re.fullmatch(
                    r"[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?", offset):
                parts = _split_offset_body(offset[1:])
                if parts is None:
                    return ""
                offset = (
                    f"{offset[0]}{parts[0]:02d}:{parts[1]:02d}")
            try:
                tz = timezone(timedelta(
                    hours=int(offset[1:3]), minutes=int(offset[4:6])))
                if offset[0] == "-":
                    tz = timezone(-timedelta(
                        hours=int(offset[1:3]), minutes=int(offset[4:6])))
                moment = moment.replace(tzinfo=tz).astimezone(
                    timezone(timedelta(hours=7))).replace(tzinfo=None)
            except (ValueError, OverflowError):
                return ""
        if not (2000 <= moment.year <= 2100):
            return ""
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    raw = re.sub(r"\s+(?:ICT|GMT\+7|UTC\+7)$", "", raw, flags=re.IGNORECASE)
    # Hậu tố múi giờ tên (UT/GMT/EST...) ở cuối định dạng ISO cũng là
    # cùng thời điểm: đổi về offset số để fromisoformat đọc được, thay
    # vì trả rỗng rồi mất khóa chống trùng.
    zone = re.search(r"\s+(UTC|UT|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT|WIB|WITA|WIT|SGT|HKT|JST|KST|CEST|CET|EEST|EET|WET|WEST|SAST|MSK|TRT|EAT|PKT|NPT|AWST|ACST|AEST|AEDT|NZST|NZDT|AKST|AKDT|HST)$", raw, flags=re.IGNORECASE)
    if zone:
        raw = raw[:zone.start()] + " " + _SEPAY_ZONE_OFFSETS[zone.group(1).upper()]
    # GMT/UTC kèm offset số (GMT+7:30, UTC+0730, GMT+7:30:15) ở cuối
    # định dạng ISO cũng là cùng thời điểm: nhánh tên tháng đã nhận,
    # nhánh ISO trả rỗng nên cùng giao dịch qua poll (tên tháng) và
    # webhook (ISO) thành hai ghi chú khác nhau, ghi tiền hai lần.
    named_offset = re.search(
        r"\s+(GMT|UTC)([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$",
        raw, flags=re.IGNORECASE)
    if named_offset:
        try:
            sign = named_offset.group(2)[0]
            body = named_offset.group(2)[1:]
            if ":" in body:
                chunks = body.split(":")
                hours, minutes = int(chunks[0]), int(chunks[1])
            elif len(body) > 2:
                hours, minutes = int(body[:2]), int(body[2:4])
            else:
                hours, minutes = int(body or 0), 0
            if hours > 23 or minutes > 59:
                return ""
            raw = (raw[:named_offset.start()]
                   + f" {sign}{hours:02d}:{minutes:02d}")
        except ValueError:
            return ""
    def _hour12(hour: str, ampm: str | None) -> str:
        value = int(hour)
        if ampm:
            if ampm.upper() == "PM" and value < 12:
                value += 12
            elif ampm.upper() == "AM" and value == 12:
                value = 0
        return f"{value:02d}"

    # Offset hau to slash/compact/ISO 1 chu so (+7, +7:30) va 24:00
    # la cung thoi diem nhu runtime: tra rong la mat khoa chong trung.
    def _suffix_text(suffix: str | None) -> str | None:
        if not suffix or not suffix.strip():
            return ""
        suffix = suffix.strip()
        if suffix in ("Z", "z"):
            return "+00:00"
        parts = _split_offset_body(suffix[1:])
        if parts is None:
            return None
        return f"{suffix[0]}{parts[0]:02d}:{parts[1]:02d}"

    def _rolled(year, month, day, hour, minute, second, ampm):
        """(ngay, gio) sau khi xu ly AM/PM va 24:00; rac tra None."""
        if ampm:
            if not 1 <= hour <= 12:
                return None
            if ampm.upper() == "PM" and hour < 12:
                hour += 12
            elif ampm.upper() == "AM" and hour == 12:
                hour = 0
        if minute > 59 or second > 59:
            return None
        try:
            base = date(int(year), int(month), int(day))
        except ValueError:
            return None
        if hour == 24 and minute == 0 and second == 0:
            try:
                return base + timedelta(days=1), 0
            except OverflowError:
                return None
        if hour > 23:
            return None
        return base, hour

    suffix_pat = r"(?:\s*([Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?))?"
    # Compact dính liền/có khoảng trắng (20261209210000,
    # 20261209 21:00:00) cũng là cùng thời điểm chuyển.
    compact = re.fullmatch(
        r"(\d{4})(\d{2})(\d{2})(?:[Tt ](\d{1,2}):(\d{1,2})"
        r"(?::(\d{1,2}))?|[Tt]?(\d{2})(\d{2})(\d{2}))" + suffix_pat,
        raw)
    if compact:
        rolled = _rolled(
            compact.group(1), compact.group(2), compact.group(3),
            int(compact.group(4) or compact.group(7)),
            int(compact.group(5) or compact.group(8)),
            int(compact.group(6) or compact.group(9) or 0), None)
        suffix = _suffix_text(compact.group(10))
        if rolled is None or suffix is None:
            return ""
        raw = (f"{rolled[0].isoformat()} {rolled[1]:02d}:"
               f"{int(compact.group(5) or compact.group(8)):02d}:"
               f"{int(compact.group(6) or compact.group(9) or 0):02d}"
               f"{suffix}")
    # Năm/tháng/ngày gạch chéo/chấm/một chữ số (2026/12/9 21:00:00)
    # một số nguồn gửi, giờ 12h kèm AM/PM cũng là cùng thời điểm.
    ymd = re.fullmatch(
        r"(\d{4})[/.\-](\d{1,2})[/.\-](\d{1,2})[Tt ](\d{1,2})"
        r"(?::(\d{1,2})(?::(\d{1,2}))?)?(?:\s*([AaPp][Mm]))?"
        + suffix_pat,
        raw)
    if ymd:
        rolled = _rolled(
            ymd.group(1), ymd.group(2), ymd.group(3), int(ymd.group(4)),
            int(ymd.group(5) or 0), int(ymd.group(6) or 0),
            ymd.group(7))
        suffix = _suffix_text(ymd.group(8))
        if rolled is None or suffix is None:
            return ""
        raw = (f"{rolled[0].isoformat()} {rolled[1]:02d}:"
               f"{int(ymd.group(5) or 0):02d}:"
               f"{int(ymd.group(6) or 0):02d}{suffix}")
    # Định dạng VN ngày/tháng/năm kèm giờ (chỉ ngày không giờ vẫn bỏ
    # như dưới: không biết giờ chuyển thật thì mất khóa chống trùng).
    vn = re.fullmatch(
        r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})[Tt ](\d{1,2})"
        r"(?::(\d{1,2})(?::(\d{1,2}))?)?(?:\s*([AaPp][Mm]))?"
        + suffix_pat,
        raw)
    if vn:
        rolled = _rolled(
            vn.group(3), vn.group(2), vn.group(1), int(vn.group(4)),
            int(vn.group(5) or 0), int(vn.group(6) or 0), vn.group(7))
        suffix = _suffix_text(vn.group(8))
        if rolled is None or suffix is None:
            return ""
        raw = (f"{rolled[0].isoformat()} {rolled[1]:02d}:"
               f"{int(vn.group(5) or 0):02d}:"
               f"{int(vn.group(6) or 0):02d}{suffix}")
    # Chỉ ngày không giờ thì không biết giờ chuyển thật: ghi thành nửa đêm
    # làm 2 lần chuyển cùng ngày cùng số tiền trùng ghi chú, lần hai mất.
    # Thà coi như không có giờ để đường đếm số lần xuất hiện xử lý.
    # ISO giờ/phút/giây một chữ số, chỉ-giờ rút gọn và t/z thường
    # ('2026-12-09 21:0:0', '2026-12-09 21', '...t21:00:00z') là
    # cùng thời điểm: cổng regex hai chữ số từng trả rỗng mất khóa
    # chống trùng. Pad về canonical, giữ offset phía sau.
    iso_pad = re.fullmatch(
        r"(\d{4})-(\d{1,2})-(\d{1,2})[Tt ](\d{1,2})"
        r"(?::(\d{1,2})(?::(\d{1,2})(?:[.,]\d+)?)?)?"
        r"(\s*(?:[Zz]|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?))?",
        raw)
    if iso_pad:
        rolled = _rolled(
            iso_pad.group(1), iso_pad.group(2), iso_pad.group(3),
            int(iso_pad.group(4)), int(iso_pad.group(5) or 0),
            int(iso_pad.group(6) or 0), None)
        suffix = _suffix_text(iso_pad.group(7))
        if rolled is None or suffix is None:
            return ""
        raw = (f"{rolled[0].isoformat()} {rolled[1]:02d}:"
               f"{int(iso_pad.group(5) or 0):02d}:"
               f"{int(iso_pad.group(6) or 0):02d}{suffix}")
    if not re.match(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}", raw):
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
                "transaction_datetime", "transactionDatetime",
                "transfer_datetime", "transferDatetime",
                "payment_datetime", "paymentDatetime",
                "tx_date", "trans_date", "created_date", "date_created",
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
    Mã HD1000000 trở lên (7+ số, đầu khác 0) là mã thật của hóa đơn
    id lớn: không trích được thì tiền chuyển đúng nội dung QR vẫn
    không ghi vào hóa đơn nào.
    """
    if isinstance(content, bool) or not isinstance(content, (str, int)):
        return []
    # Nội dung toàn giác (ＨＤ０００００１) hoặc chèn ký tự vô hình giữa
    # HD và số vẫn là cùng mã hóa đơn: chuẩn hóa NFKC + bỏ ký tự định
    # dạng vô hình trước khi khớp.
    text = unicodedata.normalize("NFKC", str(content))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    # Dấu tổ hợp chèn vào mã (H\u0301D000001) và viết HĐ bằng bàn phím
    # Việt là cùng mã HD như mã lưu vòng 218: bỏ Mn/Me, đ/Đ về D.
    text = "".join(
        ch for ch in unicodedata.normalize("NFD", text)
        if unicodedata.category(ch) not in ("Mn", "Me"))
    text = text.replace("đ", "D").replace("Đ", "D")
    # Số cũng có thể bị ngân hàng nhóm lại (HD-000-001): nhận 6 chữ số
    # cách nhau bởi dấu phân cách, vẫn chặn mã 7 số 0 dẫn đầu dính
    # liền; mã 7+ số đầu khác 0 (HD1000000) nhận đủ. Dấu ngăn còn lại
    # dán từ Word/web (^/`/$/?/!/•/gạch Unicode) cũng là dấu ngăn.
    sep = r"[\s\-._/:+#=|()–—;,\[\]{}~*&%@\\'\"<>«»·^`$?!•−‐‑‒―°]"
    return [
        "HD" + re.sub(r"[^0-9]", "", digits)
        for digits in re.findall(
            rf"H{sep}*D{sep}*"
            rf"((?:[0-9]{sep}*){{5}}[0-9]"
            rf"|[1-9](?:{sep}*[0-9]){{6,}})(?![0-9])",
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
                "transfer_description", "transferDescription",
                "payment_description", "paymentDescription",
                "transaction_description", "transactionDescription",
                "bank_description", "bankDescription",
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
                "ft_code", "bank_ref", "bankRef", "unique_id", "uniqueId",
                "bank_transaction_id", "bankTransactionId", "sepay_id",
                "sepayId", "reference_no", "referenceNo", "ref_no",
                "txn_ref", "txnRef", "trans_id", "ft_number",
                "gateway_transaction_id"):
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


def _sepay_word_variants(norm: str) -> set[str]:
    """Biến thể bỏ tiền tố/hậu tố ghép (payment_failed -> failed,
    thanh toán thất bại -> thatbai, outgoing_transfer -> outgoing):
    chỉ so nguyên dạng ghép đã liệt kê thì trạng thái/hướng ghép
    tiền tố còn lại vẫn ghi thu khoản chưa về/tiền ra."""
    prefixes = ("payment", "transaction", "transfer", "order",
                "invoice", "thanhtoan", "giaodich", "chuyenkhoan",
                "chuyentien", "money", "tien", "dang")
    suffixes = ("payment", "transaction", "transfer", "thanhtoan",
                "giaodich", "tien")
    variants = {norm}
    frontier = [norm]
    for _ in range(3):
        nxt = []
        for word in frontier:
            for prefix in prefixes:
                if word.startswith(prefix) and len(word) > len(prefix):
                    nxt.append(word[len(prefix):])
            for suffix in suffixes:
                if word.endswith(suffix) and len(word) > len(suffix):
                    nxt.append(word[:-len(suffix)])
        nxt = [word for word in nxt if word not in variants]
        if not nxt:
            break
        variants.update(nxt)
        frontier = nxt
    return variants


def _sepay_canonical_key(key: object) -> str:
    text = unicodedata.normalize("NFKC", str(key or ""))
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc")).strip()
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z][a-z])", "_", text)
    text = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", "_", text)
    return re.sub(r"[\s.\-/:]+", "_", text).strip("_").lower()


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
    "bank_transaction_id", "bankTransactionId", "sepay_id", "sepayId",
    "reference_no", "referenceNo", "ref_no", "txn_ref", "txnRef",
    "trans_id", "ft_number", "gateway_transaction_id",
    "transfer_description", "transferDescription", "payment_description",
    "paymentDescription", "transaction_description",
    "transactionDescription", "bank_description", "bankDescription",
    "transaction_datetime", "transactionDatetime", "transfer_datetime",
    "transferDatetime", "payment_datetime", "paymentDatetime",
    "tx_date", "trans_date", "created_date", "date_created",
    "credit_amount", "creditAmount", "paid_amount", "paidAmount",
    "payment_amount", "paymentAmount", "received_amount",
    "receivedAmount", "money_in", "moneyIn", "debit_amount",
    "debitAmount", "out_amount", "outAmount", "withdraw_amount",
    "withdrawAmount", "withdrawal_amount", "payout_amount",
    "error_code", "errorCode", "status_code", "statusCode",
    "http_status", "httpStatus", "response_code", "is_error",
    "has_error", "entries", "history", "bank_transactions",
    "transfers", "page_count", "total_page", "pages",
    "next_page_url", "next_url",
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
    # Trường lỗi kèm giao dịch (error_message=Invalid token) hoặc mã
    # lỗi HTTP ở status/error_code cũng là giao dịch chưa thành công.
    for key in ("error", "error_message", "errorMessage"):
        error = item.get(key)
        if isinstance(error, str) and error.strip() and _sepay_norm_word(error) not in {
                "0", "false", "none", "null", "ok", "success"}:
            return True
        if isinstance(error, (dict, list)) and error:
            return True
    for key in ("error_code", "errorCode", "status_code", "statusCode"):
        value = item.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and (value >= 400 or value < 0):
            return True
        if isinstance(value, str) and re.search(r"(?<![0-9])[4-9][0-9]{2}(?![0-9])", unicodedata.normalize("NFKC", value)):
            return True
    for key in ("status", "transaction_status", "transactionStatus",
                "state", "verify_result", "verifyResult",
                "success", "is_success", "isSuccess", "result"):
        value = item.get(key)
        # Trạng thái dạng bool/số 0 (status=false, success=0) cũng là
        # giao dịch chưa thành công, không chỉ dạng chữ.
        if value is False or (
                isinstance(value, (int, float))
                and not isinstance(value, bool)
                and (value == 0 or value >= 400 or value < 0)):
            return True
        if _sepay_word_variants(_sepay_norm_word(value)) & {
            "failed", "fail", "error", "cancelled", "canceled", "pending",
            "processing", "reversed", "refunded", "denied", "rejected",
            "void", "voided", "expired", "thatbai", "dangxuly", "dahuy",
            "huy", "hoantien", "choduyet", "chuathanhcong",
            "khongthanhcong", "unsuccessful", "declined",
            "dahoantien", "dahoan", "dangcho", "choxuly", "dangchoduyet",
            "bituchoi", "inprogress", "chargeback", "awaiting",
            "awaitingconfirmation", "onhold", "dispute", "disputed",
            "false", "off", "no", "timeout", "timedout", "unpaid",
            "notpaid", "waiting", "queued", "held", "suspended",
            "blocked", "invalid", "unmatched", "mismatch", "notfound",
            "cancel", "returned", "bounced", "incomplete", "failure",
            "errored", "settlementfailed", "hoantra", "chuahoanthanh",
            # Dạng ghép chưa có trong từ vựng: tiền chưa về/đã hoàn mà
            # ghi thu là ghi oan như các trạng thái trên.
            "reversal", "voidedpayment", "cancelledbybank",
            "canceledbybank", "expiredpayment", "declinedbyissuer",
            "insufficientfunds", "insufficientbalance",
            "returnedtosender", "refundpending", "partiallyrefunded",
            "disputedcharge", "unconfirmed", "notconfirmed",
            "verificationfailed", "otpfailed", "bihuy", "dabihuy",
            "dangchoxuly", "choxacnhan", "chuaxacnhan", "huybo",
            "hoanlai", "tralai", "pendingconfirmation",
            "awaitingpayment", "inreview", "reviewing", "manualreview",
            "riskreview", "frozen", "locked", "restricted",
            "abandoned", "fraud", "refund",
        }:
            return True
    return False


def _sepay_is_outgoing(item: dict) -> bool:
    """Giao dịch tiền ra không bao giờ được ghi thu cho hóa đơn, kể cả khi
    nội dung chứa mã HD (chủ phòng chuyển tiền đi ghi nội dung đó)."""
    item = _sepay_canonical_dict(item)
    for key in ("transferType", "transfer_type", "direction", "type"):
        if _sepay_word_variants(_sepay_norm_word(item.get(key))) & {
            "out", "outgoing", "outbound", "debit", "dr", "db", "chi",
            "chira", "withdrawal", "moneyout", "tienra", "ruttien",
            "chuyenra", "tiendi", "chuyendi", "ghino", "outward",
            "paymentout", "outgoingpayment", "sentout", "payout",
            "cashout", "transferout", "paymentsent", "sent",
            "withdraw", "chitien", "dbit", "debittransfer", "rut", "d",
            "withdrawalrequest", "cashwithdrawal", "atmwithdrawal",
            "chuyenkhoandi", "chitieu", "thanhtoandi", "outtransfer",
            "chuyentienra", "tienchuyenra", "chuyentiendi",
        }:
            return True
    # Chỉ có amount_out (không có tiền vào) là giao dịch ra kể cả khi
    # transferAmount vẫn mang số tiền: lấy transferAmount ghi thu là
    # ghi oan khoản chủ phòng đã chi đi.
    amount_out = max(
        _sepay_amount_value(item.get(key)) for key in (
            "amount_out", "amountOut", "debit_amount", "debitAmount",
            "out_amount", "outAmount", "withdraw_amount",
            "withdrawAmount", "withdrawal_amount", "payout_amount"))
    amount_in = max(
        _sepay_amount_value(item.get(key)) for key in (
            "amount_in", "amountIn", "credit_amount", "creditAmount",
            "paid_amount", "paidAmount", "payment_amount",
            "paymentAmount", "received_amount", "receivedAmount",
            "money_in", "moneyIn"))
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
    # Hoa thường/dấu ngăn nhóm số xét ở _canonical_sepay_note khi so
    # chống trùng, ghi chú vẫn giữ mã nguyên dạng ngân hàng gửi.
    ref = "".join(
        ch for ch in unicodedata.normalize(
            "NFD", unicodedata.normalize("NFKC", str(value)))
        if ord(ch) >= 32 and ord(ch) != 127
        and unicodedata.category(ch) not in ("Cf", "Mn", "Me")).strip()
    # Cùng mã giao dịch số, poll gửi "00123" còn webhook gửi 123 là một:
    # giữ nguyên dạng chữ thì chống trùng không nhận ra, ghi tiền 2 lần.
    # Dạng số thực chuỗi "123.0"/"+123"/toàn giác cũng là cùng mã.
    numeric_ref = re.fullmatch(r"\+?([0-9]+)(?:\.0+)?", ref)
    if numeric_ref:
        ref = numeric_ref.group(1).lstrip("0") or "0"
    # Mã placeholder dùng chung mọi giao dịch (0, GUID toàn 0, null...)
    # không phải mã định danh: giữ lại thì khoản thật thứ hai bị chống
    # trùng nuốt mất.
    if ref.lower() in {"0", "null", "none", "-", "n/a", "na",
                       "unknown", "undefined", "empty"} or \
            re.fullmatch(r"x{3,}", ref, flags=re.IGNORECASE) or \
            re.fullmatch(r"0+(?:-0+)+", ref):
        return ""
    if len(ref) > 128:
        # Cắt cụt 128 ký tự làm hai mã dài khác nhau ở đuôi thành một,
        # khoản thật thứ hai bị coi trùng: giữ tiền tố + băm toàn mã.
        # Băm dạng canonical hoa thường/dấu ngăn để biến thể cùng mã
        # dài vẫn nhận ra trùng ở _canonical_sepay_note.
        canonical = re.sub(r"[\s\-./]+", "", ref).upper()
        digest = hashlib.sha256(
            canonical.encode("utf-8")).hexdigest()[:27]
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
        text = "".join(
            ch for ch in unicodedata.normalize("NFKC", raw)
            if unicodedata.category(ch) not in ("Cf", "Cc"))
        text = re.sub(r"\s+", "", text.strip()).replace("\u2212", "-")
        text = re.sub(r"(?i)^(?:vnđ|vnd|đồng|dong|₫|đ)", "", text)
        text = re.sub(r"(?i)(?:vnđ|vnd|đồng|dong|₫|đ)\.?$", "", text)
        # Chỉ chữ số ASCII: float() nhận cả "1e6"/"300_000"/chữ số Ả Rập,
        # những dạng đó không phải số tiền ngân hàng gửi.
        # Nhóm nghìn cùng một dấu ngăn ("1.000.000") phải xét trước
        # đuôi thập phân toàn 0: cắt nhóm 000 cuối là ghi 1.000đ cho
        # khoản 1.000.000đ. Dấu ngăn lẫn ("1.000,000") vẫn là thập
        # phân như cũ.
        if re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{3})+", text) or \
                re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
            return value if abs(value) <= 10**12 else 0
        grouped = re.fullmatch(r"([+-]?[0-9]{1,3}(?:[.,][0-9]{3})+)[.,]0+", text)
        if grouped:
            text = grouped.group(1)
        if re.fullmatch(r"[+-]?[0-9]{1,3}([.,][0-9]{3})+", text):
            value = int(re.sub(r"[.,]", "", text))
            return value if abs(value) <= 10**12 else 0
        plain = re.fullmatch(r"([+-]?[0-9]+)(?:[.,]0+)?", text)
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
        # Poll gửi FT-123 còn webhook gửi ft123 là một giao dịch:
        # khóa chống trùng bỏ hoa thường/dấu ngăn nhóm số (giữ gạch
        # dưới, ký tự định danh thật), ghi chú lưu vẫn nguyên dạng.
        ref = re.sub(r"[\s\-./]+", "", ref).upper()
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
        text = " ".join(text.split())
        # Mã giao dịch trong ngoặc biến thể hoa thường/dấu ngăn là
        # cùng dấu vết như khóa chống trùng ghi chú.
        return re.sub(
            r"\(SePay #([^)]+)\)",
            lambda m: "(" + _canonical_sepay_note(
                f"SePay #{m.group(1)}") + ")",
            text, flags=re.IGNORECASE)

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


@_serialized
def _audit_sepay_ambiguous_duplicate(conn: sqlite3.Connection, code: str, amount: int, note: str) -> None:
    """Webhook đơn không mã/không giờ trùng khoản đã ghi: không phân biệt
    được SePay gửi lại hay khách chuyển thật lần hai (đường poll đếm được
    nhờ danh sách trả về, webhook đơn thì không có danh sách để đếm).
    Không được im lặng: lần hai có thể là tiền thật cần đối chiếu/hoàn,
    nên để lại nhật ký cho lễ tân đối chiếu sao kê. Chống spam như
    _audit_sepay_unmatched: gửi lại cùng khoản không thêm dòng mới.
    Đây là xử lý an toàn của giới hạn vòng 152 để lại, không phải tính
    năng mới: tiền không tự ghi thêm, không tự hoàn, chỉ thêm dấu vết."""
    details = [
        _audit_text(
            f"SePay báo nhận thêm {amount:,}đ cho hóa đơn {code} ({note})"
            " nhưng không có mã giao dịch/giờ chuyển nên không phân biệt"
            " được là gửi lại hay chuyển lần hai — đối chiếu sao kê ngân"
            " hàng trước khi thu tay hay hoàn tiền".replace(",", "."))
    ]
    if not _sepay_audit_exists(conn, details):
        audit(conn, None, "sepay_unmatched", details[0])


@_serialized
def _audit_sepay_unmatched_unknown(
        conn: sqlite3.Connection, codes, amount: int, note: str,
        alt_notes: tuple[str, ...] = (), occurrence: int = 1) -> None:
    """Tiền về mà mã HD không tồn tại/không có mã/hai mã: không ghi
    vào hóa đơn nào được nhưng phải để dấu vết đối chiếu sao kê,
    im lặng là tiền khách mất hút như khoản hóa đơn hủy/trả đủ.
    Chống spam theo ghi chú giao dịch như _audit_sepay_unmatched."""
    suffix = f" (khoản {occurrence})" if occurrence > 1 else ""
    code_text = ", ".join(sorted(codes)) or "không có mã HD"
    amount_text = f"{amount:,}".replace(",", ".")
    details = [
        _audit_text(
            f"SePay nhận {amount_text}đ không khớp mã hóa đơn "
            f"({code_text}) ({n}){suffix}, cần đối chiếu sao kê "
            "ngân hàng")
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
    for key in ("is_error", "has_error"):
        value = data.get(key)
        if value is True or (
                isinstance(value, (int, float))
                and not isinstance(value, bool) and value >= 1) or \
                _sepay_norm_word(value) in {"true", "yes", "on", "1"}:
            return True
    for key in ("success", "ok", "isSuccess", "is_success"):
        value = data.get(key)
        if value is False or value == 0 and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if _sepay_norm_word(value) in {
                "false", "0", "error", "failed", "fail", "off", "no"}:
            return True
    for key in ("error", "error_message", "errorMessage"):
        error = data.get(key)
        # error="null"/"false"/"0" là không lỗi như đường xét giao dịch:
        # chặn oan là khoản thật về mà lễ tân chờ mãi.
        if isinstance(error, str) and error.strip() and \
                _sepay_norm_word(error) not in {
                    "0", "false", "none", "null", "ok", "success",
                    "no", "off"}:
            return True
        if isinstance(error, (dict, list)) and error:
            return True
        if isinstance(error, (int, float)) and not isinstance(error, bool) and error:
            return True
    for key in ("result", "state"):
        if _sepay_norm_word(data.get(key)) in {
                "error", "failed", "fail", "off", "no", "false",
                "failure", "errored", "cancel", "cancelled"}:
            return True
    # Envelope chỉ mang message lỗi (Invalid token...) kèm data cũ vẫn
    # ghi tiền theo phản hồi đã báo lỗi; message thành công/nội dung
    # chuyển khoản mã HD không chứa các cụm này.
    for key in ("message", "detail", "msg"):
        text = _sepay_norm_word(data.get(key))
        if any(marker in text for marker in (
                "invalidtoken", "invalidkey", "unauthorized",
                "unauthenticated", "accessdenied", "thatbai",
                "khongthanhcong", "tokenexpired", "tokenhethan",
                "tokenkhonghople", "invalidsignature",
                "toomanyrequests", "serviceunavailable",
                "forbidden", "permissiondenied", "ratelimit",
                "servererror", "badrequest", "notfound",
                "loihethong", "khongcoquyen", "dahethan",
                "khonghople")):
            return True
    for key in ("code", "status", "resultCode", "result_code",
                "error_code", "errorCode", "status_code", "statusCode",
                "http_status", "httpStatus", "response_code"):
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and (value >= 400 or value < 0):
            return True
        if isinstance(value, str):
            if re.fullmatch(r"-[0-9]+", value.strip()):
                return True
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
            # AUTH_401 / 401_UNAUTHORIZED cũng là mã lỗi HTTP kèm chữ.
            if re.search(r"(?<![0-9])[4-9][0-9]{2}(?![0-9])", text):
                return True
    return False


def _sepay_envelope_error_any(data: dict) -> bool:
    """Envelope báo lỗi ở tầng ngoài hoặc lồng trong data.data: kèm
    danh sách giao dịch mà vẫn ghi tiền là ghi theo phản hồi đã báo
    lỗi (mã SePay sai...), chỉ xét tầng ngoài thì tiền lỗi vẫn ghi."""
    queue = [data] if isinstance(data, dict) else []
    seen: set = set()
    for _ in range(4):
        nxt: list = []
        for node in queue:
            if id(node) in seen:
                continue
            seen.add(id(node))
            if _sepay_envelope_error(node):
                return True
            for key in ("data", "payload", "response"):
                inner = node.get(key)
                if isinstance(inner, dict):
                    nxt.append(inner)
        if not nxt:
            break
        queue = nxt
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


def _sepay_tx_like_values(mapping: dict) -> list:
    """Các giá trị dict là giao dịch thật (có mã HD hoặc số tiền vào),
    bỏ qua metadata đi kèm (total/pagination/...): dict khóa theo id
    mà một giá trị là metadata thì đường cũ đòi TẤT CẢ giá trị là
    giao dịch nên bỏ cả danh sách, tiền mất im lặng."""
    values = []
    for value in mapping.values():
        if not isinstance(value, dict):
            continue
        if _sepay_item_codes(_sepay_flatten(value)) or _sepay_item_amount(value):
            values.append(value)
    return values


_SEPAY_LIST_KEYS = ("transactions", "transactionList", "transaction_list",
                    "records", "payments", "items", "results", "rows",
                    "list", "content", "entries", "history",
                    "bank_transactions", "transfers")


def _sepay_is_tx_dict(value: object) -> bool:
    """Dict mang trực tiếp mã HD hoặc số tiền vào (không bóc lớp lồng):
    phân biệt giao dịch thật với envelope bọc ngoài nó (envelope bóc
    qua flatten cũng có mã/tiền của giao dịch bên trong)."""
    if not isinstance(value, dict):
        return False
    return bool(_sepay_item_codes(value) or _sepay_item_amount(value))


def _sepay_collect_tx_items(value: object, depth: int = 0) -> list:
    """Thu thập giao dịch từ cấu trúc lồng sâu (tới 3 tầng): danh sách,
    dict khóa theo id, hoặc dict bọc data/transactions hai lớp — đường
    cũ chỉ bóc một lớp nên giao dịch lồng sâu mất hút, tiền về mà
    không ghi. Chỉ đi xuống khóa envelope/danh sách đã biết, không
    quét mọi khóa để ví dụ mẫu trong metadata không bị ghi thành tiền
    thật."""
    if depth > 3 or not isinstance(value, (list, dict)):
        return []
    if isinstance(value, list):
        items: list = []
        for element in value:
            if isinstance(element, dict):
                if _sepay_is_tx_dict(element):
                    items.append(element)
                else:
                    items.extend(_sepay_collect_tx_items(element, depth + 1))
        return items
    if _sepay_is_tx_dict(value):
        return [value]
    envelope_keys = _SEPAY_LIST_KEYS + (
        "data", "transaction", "payload", "response")
    # Giá trị dưới khóa envelope/danh sách được bóc ở nhánh khóa bên
    # dưới; lấy cả ở đây là cùng một giao dịch đếm hai lần (lồng data
    # 3 lớp ghi tiền gấp đôi khoản không mã/không giờ).
    items = [item for key, item in value.items()
             if key not in envelope_keys
             and isinstance(item, dict) and _sepay_is_tx_dict(item)]
    for key in envelope_keys:
        nested = _sepay_parse_json_text(value.get(key))
        if isinstance(nested, (list, dict)):
            branch = _sepay_collect_tx_items(nested, depth + 1)
            # Cùng giao dịch xuất hiện ở hai nhánh envelope (data +
            # transactions) chỉ tính một lần; trùng trong cùng một
            # danh sách vẫn là hai khoản trần thật nên giữ đủ.
            pool = list(items)
            for item in branch:
                match = next(
                    (seen for seen in pool
                     if seen is item or seen == item), None)
                if match is not None:
                    pool.remove(match)
                else:
                    items.append(item)
    seen: set = set()
    result: list = []
    for item in items:
        if id(item) not in seen:
            seen.add(id(item))
            result.append(item)
    return result


def _sepay_overlap_extra(existing: list, extra: list) -> list:
    """Giao dịch lẻ đi kèm danh sách mà đã có trong danh sách (kể cả
    bọc envelope) thì bỏ: so identity không đủ vì canonical/JSON tạo
    bản sao riêng, giữ lại là ghi tiền hai lần khoản trần."""
    pool = list(existing)
    result: list = []
    for item in extra:
        candidates = (
            _sepay_collect_tx_items(item)
            if isinstance(item, dict) and not _sepay_is_tx_dict(item)
            else [item])
        matched = []
        for candidate in candidates:
            match = next(
                (seen for seen in pool
                 if seen is candidate or seen == candidate
                 or (isinstance(seen, dict)
                     and _sepay_flatten(seen) == _sepay_flatten(candidate))),
                None)
            if match is None:
                break
            matched.append(match)
        if candidates and len(matched) == len(candidates):
            for match in matched:
                pool.remove(match)
            continue
        result.append(item)
        pool.extend(candidates)
    return result


def _sepay_poll_items(data: dict) -> list:
    data = _sepay_canonical_dict(data)
    items = _sepay_parse_json_text(data.get("data"))
    if items is not None and not isinstance(items, (list, dict)):
        raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
    if isinstance(items, dict):
        nested_list = None
        for key in ("transactions", "transactionList", "transaction_list",
                    "records", "payments", "data", "items", "results",
                    "rows", "list", "content", "entries", "history",
                    "bank_transactions", "transfers"):
            nested = _sepay_parse_json_text(items.get(key))
            if isinstance(nested, list):
                nested_list = nested
                break
            if isinstance(nested, dict):
                # Giao dịch khóa theo id nằm dưới khóa danh sách
                # ({"transactions": {"1001": {...}}}) cũng là danh
                # sách giao dịch, không phải một giao dịch đơn.
                values = _sepay_tx_like_values(nested)
                if values:
                    nested_list = values
                    break
        if nested_list is not None:
            # Vừa có danh sách giao dịch vừa có giao dịch lẻ khóa theo
            # id/metadata đi kèm: lấy cả hai, trừ phần tử đã có trong
            # danh sách (cùng object mà đếm hai lần thì ghi thừa).
            extra = _sepay_overlap_extra(
                nested_list, _sepay_tx_like_values(items))
            items = list(nested_list) + extra
        elif _sepay_item_codes(_sepay_flatten(items)) or _sepay_item_amount(items):
            # data là một giao dịch đơn lẻ, không phải danh sách.
            items = [items]
        elif items:
            # data là dict khóa theo id giao dịch
            # {"1001": {...}, "1002": {...}}: các giá trị chính là
            # danh sách giao dịch, không phải một giao dịch đơn.
            # Metadata đi kèm (total/pagination, giao dịch lỗi không
            # mã/không tiền) không được làm mất các giao dịch thật.
            items = _sepay_tx_like_values(items)
    if not isinstance(items, list):
        items = None
        for key in ("transactions", "transactionList", "transaction_list",
                    "records", "payments", "results", "items", "rows",
                    "list", "content", "entries", "history",
                    "bank_transactions", "transfers"):
            nested = _sepay_parse_json_text(data.get(key))
            if isinstance(nested, list):
                items = nested
                break
            if isinstance(nested, dict):
                values = _sepay_tx_like_values(nested)
                if values:
                    items = values
                    break
    if items is None:
        # Tầng ngoài chính là một giao dịch đơn lẻ, hoặc dict khóa theo
        # id giao dịch {"1001": {...}, ...} ở tầng ngoài.
        if (_sepay_item_codes(_sepay_flatten(data))
                or _sepay_item_amount(data)):
            items = [data]
        elif data:
            items = _sepay_tx_like_values(data)
        else:
            items = []
    if not items:
        # Lồng sâu hơn một lớp (data.data.transactions, dict khóa theo
        # id dưới transactions): đường trên chỉ bóc một lớp nên trả
        # rỗng, tiền về mà không ghi.
        items = _sepay_collect_tx_items(data)
    if items:
        # Phần tử danh sách có thể là dict khóa theo id hoặc envelope
        # bọc giao dịch ({"1001": {...}}, {"data": {...}}): bóc ra
        # giao dịch thật, không để vòng ghi tiền bỏ qua lặng lẽ.
        expanded: list = []
        for element in items:
            if isinstance(element, dict) and not _sepay_is_tx_dict(element):
                expanded.extend(_sepay_collect_tx_items(element))
            else:
                expanded.append(element)
        items = expanded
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
        # Thập phân toàn 0 đuôi 1-2 chữ số ("3.0"/"20,00") là 3/20,
        # không phải 30/2000; đuôi 3 chữ số là nhóm nghìn ("1.000").
        decimal = re.fullmatch(r"([0-9]+)[.,][0-9]{1,2}", text)
        if decimal:
            return int(decimal.group(1))
        if re.fullmatch(r"[0-9][0-9., ]*", text):
            return int(re.sub(r"[., ]", "", text))
    return 0


def _sepay_meta_dicts(data: dict) -> list:
    """Mọi dict chứa tín hiệu phân trang (total/cursor/links): tầng
    ngoài, data.data và các dict pagination/meta lồng dưới chúng tới
    3 tầng — total/cursor có thể nằm ở data.data.meta.pagination chứ
    không chỉ ngay trong meta, chỉ xét tầng ngoài thì tưởng hết trang
    rồi bỏ tiền ở trang sau."""
    data = _sepay_canonical_dict(data)
    metas: list = []
    seen: set = set()
    queue: list = [data]
    inner = _sepay_parse_json_text(data.get("data"))
    if isinstance(inner, dict):
        queue.append(inner)
    for _ in range(3):
        nxt: list = []
        for meta in queue:
            if id(meta) in seen:
                continue
            seen.add(id(meta))
            metas.append(meta)
            for key in ("pagination", "meta"):
                # meta/pagination bọc JSON trong chuỗi (double-encoded)
                # cũng mang total/cursor như dict thường.
                nested = _sepay_parse_json_text(meta.get(key))
                if isinstance(nested, dict):
                    nxt.append(nested)
        if not nxt:
            break
        queue = nxt
    return metas


def _sepay_next_cursor(data: dict) -> str:
    """Con trỏ trang sau (API phân trang bằng cursor thay vì số trang):
    nằm ở tầng ngoài, data.data hay pagination/meta của chúng (kể cả
    lồng sâu như data.data.meta.pagination). Con trỏ cũng có thể chỉ
    nằm trong liên kết trang sau (links.next?cursor=...). Con trỏ
    rỗng/không phải chuỗi/số thì coi như không có trang sau."""
    for meta in _sepay_meta_dicts(data):
        for key in ("next_cursor", "nextCursor", "cursor"):
            cursor = meta.get(key)
            if isinstance(cursor, (str, int)) and not isinstance(cursor, bool) \
                    and str(cursor).strip():
                return str(cursor).strip()
        # Con trỏ cũng nằm ngay ở next của pagination/meta/tầng ngoài.
        next_value = meta.get("next")
        if isinstance(next_value, dict):
            for key in ("href", "url"):
                if isinstance(next_value.get(key), str) and \
                        "cursor" in next_value[key]:
                    query = urllib.parse.parse_qs(
                        urllib.parse.urlparse(next_value[key]).query)
                    for qkey in ("next_cursor", "nextCursor", "cursor"):
                        values = query.get(qkey) or []
                        if values and str(values[0]).strip():
                            return str(values[0]).strip()
        elif isinstance(next_value, str) and "cursor" in next_value:
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(next_value).query)
            for qkey in ("next_cursor", "nextCursor", "cursor"):
                values = query.get(qkey) or []
                if values and str(values[0]).strip():
                    return str(values[0]).strip()
        links = meta.get("links")
        urls: list = []
        if isinstance(links, dict) and isinstance(links.get("next"), str):
            urls.append(links["next"])
        elif isinstance(links, dict) and isinstance(links.get("next"), dict):
            for key in ("href", "url"):
                if isinstance(links["next"].get(key), str):
                    urls.append(links["next"][key])
        elif isinstance(links, list):
            for link in links:
                if isinstance(link, dict) and _sepay_norm_word(link.get("rel")) == "next":
                    for key in ("href", "url"):
                        if isinstance(link.get(key), str):
                            urls.append(link[key])
        for url in urls:
            query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
            for key in ("next_cursor", "nextCursor", "cursor"):
                values = query.get(key) or []
                if values and str(values[0]).strip():
                    return str(values[0]).strip()
    return ""


def _sepay_has_next_page(data: dict, page: int, collected: int,
                         ignore_cursor: bool = False) -> bool:
    """Còn trang giao dịch nữa không: chỉ lấy trang đầu thì khoản tiền ở
    trang hai (nhiều khoản cùng nội dung) mất hút, lễ tân chờ mãi."""
    data = _sepay_canonical_dict(data)
    for meta in _sepay_meta_dicts(data):
        if not ignore_cursor and _sepay_next_cursor(meta):
            return True
        # Liên kết trang sau cũng có thể nằm trong pagination/meta
        # (không chỉ ở tầng ngoài/data.data như dưới), dạng dict,
        # danh sách rel=next, hoặc chuỗi URL trần.
        links = meta.get("links")
        if isinstance(links, str) and links.strip():
            return True
        if isinstance(links, dict) and links.get("next"):
            return True
        if isinstance(links, list) and any(
                isinstance(link, dict)
                and _sepay_norm_word(link.get("rel")) == "next"
                and (link.get("href") or link.get("url"))
                for link in links):
            return True
        for key in ("total_pages", "totalPages", "last_page", "lastPage",
                    "page_count", "total_page", "pages"):
            if _sepay_meta_int(meta.get(key)) > page:
                return True
        for key in ("has_next", "hasNext", "has_next_page",
                    "hasNextPage", "has_more", "hasMore"):
            value = meta.get(key)
            if value is True or (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool) and value >= 1) or \
                    _sepay_norm_word(value) in {"true", "yes", "on", "1", "y", "t"}:
                return True
        if _sepay_meta_int(meta.get("next_page") or meta.get("nextPage")) > page:
            return True
        if meta.get("next_page_url") or meta.get("next_url"):
            return True
        # next ngay trong pagination/meta/tầng ngoài (chuỗi URL hoặc
        # dict href) cũng là còn trang sau như links.next.
        next_value = meta.get("next")
        if isinstance(next_value, str) and next_value.strip():
            return True
        if isinstance(next_value, dict) and (
                next_value.get("href") or next_value.get("url")):
            return True
        for key in ("total", "total_count", "totalCount", "count",
                    "totalRecords", "total_records", "total_items",
                    "totalItems", "record_count", "records_count",
                    "count_total", "total_record"):
            total = _sepay_meta_int(meta.get(key))
            if total > collected:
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
    cursor = ""
    last_cursor = ""
    previous_page: list | None = None
    for page in range(1, 21):
        url = base_url if page == 1 else f"{base_url}&page={page}"
        if cursor:
            # Máy chủ phân trang bằng cursor thì tham số page bị bỏ
            # qua: không gửi cursor là lặp lại trang 1 mãi.
            url += "&cursor=" + urllib.parse.quote(cursor, safe="")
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
        if isinstance(data, list) and data and all(
                isinstance(item, dict) for item in data):
            # Phản hồi danh sách giao dịch trần cũng là danh sách giao
            # dịch; danh sách rác dạng chuỗi vẫn báo dữ liệu lạ như cũ.
            data = {"data": data}
        if not isinstance(data, dict):
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        if _sepay_envelope_error_any(data):
            raise GymError("SePay trả về dữ liệu lạ, kiểm tra lại mã SePay")
        page_items = _sepay_poll_items(data)
        # Máy chủ bỏ qua &page=2/cursor và trả lại nguyên trang trước:
        # cộng tiếp là khoản trần trong trang đó ghi tiền hai lần
        # (khoản có mã/giờ đã chống trùng, khoản trần đếm theo lần
        # xuất hiện nên không tự nhận ra). Trang sau khác trang
        # trước vẫn lấy đủ như cũ.
        page_fingerprint = [
            _sepay_flatten(item) if isinstance(item, dict) else item
            for item in page_items]
        if page_items and page_fingerprint == previous_page:
            break
        previous_page = page_fingerprint
        items.extend(page_items)
        if not page_items:
            break
        next_cursor = _sepay_next_cursor(data)
        if next_cursor and next_cursor != last_cursor:
            # Còn trang sau theo cursor: đi tiếp bằng con trỏ mới.
            cursor = next_cursor
            last_cursor = next_cursor
            continue
        if next_cursor:
            # Cursor trả lại y hệt (máy chủ không dùng cursor, chỉ
            # echo): đừng gửi lại con trỏ cũ nữa, còn trang sau hay
            # không xét theo tín hiệu số trang/total như trước.
            cursor = ""
        if not _sepay_has_next_page(data, page, len(items),
                                    ignore_cursor=True):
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
        refs = _sepay_item_refs(item)
        ref = refs[0] if refs else ""
        tx_date = _sepay_item_tx_date(item)
        note = _sepay_note(ref, tx_date)
        alt_notes = tuple(_sepay_note(r, tx_date) for r in refs[1:])
        if codes != {invoice["code"]} or amount <= 0:
            if amount > 0 and invoice["code"] in codes:
                # Nội dung mang mã hóa đơn này kèm mã lạ: mơ hồ nên
                # không ghi, nhưng để nhật ký đối chiếu như webhook.
                with _write_txn(conn):
                    if not _sepay_token_current(conn, token):
                        raise GymError(
                            "Mã SePay đã thay đổi, thử lại sau")
                    if still_authorized is not None \
                            and not still_authorized():
                        raise PermissionError("Chưa đăng nhập")
                    occurrence = 1
                    if not ref and not tx_date:
                        seen_unmatched["unknown"] = \
                            seen_unmatched.get("unknown", 0) + 1
                        occurrence = seen_unmatched["unknown"]
                    _audit_sepay_unmatched_unknown(
                        conn, codes, amount, note,
                        alt_notes=alt_notes, occurrence=occurrence)
            continue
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
                # Đã trả đủ: giao dịch có mã/giờ đã ghi rồi thì trùng bình
                # thường, chưa ghi (thu tay trả đủ trước, khách vẫn chuyển
                # QR) thì để nhật ký hoàn tiền. Giao dịch không mã/không
                # giờ thì trùng theo số lần xuất hiện trong danh sách như
                # nhánh còn nợ: danh sách có 2 lần mà mới ghi 1 thì lần 2
                # là tiền thừa cần hoàn, không được coi là "đã ghi" chỉ vì
                # trùng số tiền.
                if not ref and not tx_date:
                    seen_bare_total += amount
                    if seen_bare_total <= _sepay_bare_recorded_total(conn, invoice_id):
                        continue
                    seen_unmatched["paid"] = seen_unmatched.get("paid", 0) + 1
                    _audit_sepay_unmatched(conn, invoice["code"], amount, note, reason="đã thanh toán đủ", alt_notes=alt_notes, occurrence=seen_unmatched["paid"])
                    continue
                already = _sepay_existing_payment(conn, note, invoice_id, amount, ref or tx_date, amount=amount, alt_notes=alt_notes)
                if not already:
                    _audit_sepay_unmatched(conn, invoice["code"], amount, note, reason="đã thanh toán đủ", alt_notes=alt_notes, occurrence=1)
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
    # Trường tiền vào phụ (credit_amount/paid_amount/...) bằng 0 tường
    # minh cũng là không có tiền vào như amount_in=0: lấy transferAmount
    # ghi thu là ghi oan khoản ra. amount_in đứng trước nên thắng khi
    # hai trường mâu thuẫn.
    for key in ("amount_in", "amountIn", "credit_amount", "creditAmount",
                "paid_amount", "paidAmount", "payment_amount",
                "paymentAmount", "received_amount", "receivedAmount",
                "money_in", "moneyIn"):
        raw = item.get(key)
        if raw in (None, ""):
            continue
        value = _sepay_amount_value(raw)
        if value != 0:
            return value
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return value
        if isinstance(raw, str):
            text = "".join(
                ch for ch in unicodedata.normalize("NFKC", raw)
                if unicodedata.category(ch) not in ("Cf", "Cc")).strip()
            if re.fullmatch(
                    r"\(?[+-]?[0-9][0-9., ]*"
                    r"(?:vnđ|vnd|đồng|dong|₫|đ)?\.?\)?$",
                    text, flags=re.IGNORECASE):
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
    for key in ("transferAmount", "transfer_amount", "amount",
                "credit_amount", "creditAmount", "paid_amount",
                "paidAmount", "payment_amount", "paymentAmount",
                "received_amount", "receivedAmount", "money_in",
                "moneyIn"):
        amount = _sepay_amount_value(item.get(key))
        if amount != 0:
            return amount
    return 0


def _webhook_amount(payload: dict) -> int:
    """Số tiền webhook gửi, cùng luật amount_in như đường poll;
    transferAmount = 0 mà amount có tiền thì lấy amount, không để
    trường 0 che mất khoản thật."""
    payload = _sepay_canonical_dict(payload)
    amount_in = _sepay_amount_in(payload)
    if amount_in is not None:
        return amount_in
    for key in ("transferAmount", "transfer_amount", "amount",
                "credit_amount", "creditAmount", "paid_amount",
                "paidAmount", "payment_amount", "paymentAmount",
                "received_amount", "receivedAmount", "money_in",
                "moneyIn"):
        amount = _sepay_amount_value(payload.get(key))
        if amount != 0:
            return amount
    return 0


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


def _sepay_body_token(payload: object) -> str:
    """Mã xác thực webhook nằm trong thân JSON thay vì header (một số
    cấu hình SePay gửi token kèm body): biết mã mới là đã xác thực,
    kênh nào mang mã không làm mã yếu đi."""
    if not isinstance(payload, dict):
        return ""
    data = _sepay_canonical_dict(payload)
    candidates = [data]
    seen: set = {id(data)}
    for _ in range(3):
        nxt: list = []
        for candidate in candidates:
            for key in ("data", "payload", "response"):
                inner = candidate.get(key)
                if isinstance(inner, dict) and id(inner) not in seen:
                    seen.add(id(inner))
                    nxt.append(inner)
        if not nxt:
            break
        candidates.extend(nxt)
    for candidate in candidates:
        for key in ("token", "api_key", "webhook_token", "secret",
                    "auth_token", "authorization"):
            value = candidate.get(key)
            if isinstance(value, str) and value.strip():
                text = value.strip()
                if text.lower().startswith("bearer "):
                    text = text[7:].strip()
                if text:
                    return _normalize_sepay_token(text)
    return ""


def _sepay_webhook_nested(payload: dict):
    """Giá trị giao dịch lồng trong envelope webhook: danh sách hoặc
    giao dịch đơn, kể cả lồng hai lớp {"data": {"transactions": ...}}.

    {"transactions": {...giao dịch...}} không phải list thì vòng cũ
    không bóc (chỉ nhận list), rồi vòng bóc đơn cũng không xét khóa
    "transactions" nên tiền về mà báo không khớp mã hóa đơn.
    Dict khóa theo id {"1001": {...}, "1002": {...}} (kèm metadata
    total/pagination) cũng là danh sách giao dịch như đường poll.
    Dict khóa theo id nằm dưới khóa "transactions" và envelope bọc
    hai lớp {"data": {"data": {"transactions": [...]}}} cũng phải
    bóc ra giao dịch thật, không báo "không khớp mã hóa đơn".
    """
    keys = ("data", "transactions", "transactionList", "transaction_list",
            "records", "payments", "payload", "response", "items",
            "results", "rows", "list", "content", "entries", "history",
            "bank_transactions", "transfers")
    for key in keys:
        nested = _sepay_parse_json_text(payload.get(key))
        if isinstance(nested, list):
            # Vừa có danh sách vừa có giao dịch lẻ khóa theo id đi
            # kèm: lấy cả hai như đường poll, trừ phần tử đã có sẵn.
            extra = _sepay_overlap_extra(
                nested, _sepay_tx_like_values(payload))
            return list(nested) + extra
        if isinstance(nested, dict):
            if _sepay_item_codes(nested) or _webhook_amount(nested):
                return nested
            collected = _sepay_collect_tx_items(nested)
            if collected:
                return collected
    values = _sepay_tx_like_values(payload)
    if values:
        return values
    collected = _sepay_collect_tx_items(payload)
    if collected:
        return collected
    return None


def apply_sepay_webhook(conn: sqlite3.Connection, payload: dict, token: str | None) -> dict:
    stored = _sepay_stored_token(conn)
    if not stored:
        # Chưa cấu hình mã thì webhook mở cho bất kỳ ai gọi được — phải chặn.
        raise GymError("Chưa cấu hình mã xác thực webhook SePay, vào trang Thanh toán để nhập")
    # Payload JSON bọc trong chuỗi (double-encoded) vẫn là cùng giao dịch.
    payload = _sepay_canonical_dict(_sepay_parse_json_text(payload))
    if not _token_equals(_normalize_sepay_token(token), stored):
        # Mã trong thân JSON đã đúng thì các khâu sau (ghi tiền kiểm tra
        # lại mã) cũng phải dùng mã đó, không dùng mã header rỗng/sai.
        body_token = _sepay_body_token(payload)
        if not _token_equals(body_token, stored):
            raise GymError("Webhook không đúng mã xác thực")
        token = body_token
    if isinstance(payload, dict) and _sepay_envelope_error_any(payload):
        # Envelope báo lỗi kèm trường giao dịch vẫn ghi tiền là ghi theo
        # phản hồi đã báo lỗi, như đường poll đã chặn.
        return {"ok": False, "reason": "Dữ liệu webhook báo lỗi"}
    if isinstance(payload, dict) and not (
            _sepay_item_codes(payload) or _webhook_amount(payload)):
        # Envelope {"data": [...]} / {"transactions": [...]}: danh sách
        # giao dịch nằm trong lớp ngoài, xử lý theo lô như list trần.
        # Giao dịch đơn/danh sách lồng hai lớp cũng bóc ở đây để vòng
        # bóc đơn phía dưới không bỏ sót.
        nested = _sepay_webhook_nested(payload)
        if nested is not None:
            payload = nested
    if isinstance(payload, list):
        # SePay gửi lại theo lô: xử lý từng giao dịch, khoản đã ghi thì bỏ
        # qua, khoản mới thì ghi (như đường hỏi SePay ở vòng 12 đã làm).
        # Phần tử lồng envelope/dict khóa theo id được bóc ra rồi xử lý
        # tiếp trong hàng đợi, thay vì báo "không khớp mã hóa đơn".
        seen_amounts: dict[int, int] = {}
        seen_unmatched: dict[tuple[int, str], int] = {}
        recorded = duplicates = failed = 0
        results = []
        queue = list(payload)
        index = 0
        while index < len(queue):
            item = _sepay_parse_json_text(queue[index])
            index += 1
            if not isinstance(item, dict):
                failed += 1
                results.append({"ok": False, "reason": "Dữ liệu giao dịch không hợp lệ"})
                continue
            if not (_sepay_item_codes(item) or _webhook_amount(item)):
                nested = _sepay_webhook_nested(item)
                if isinstance(nested, list):
                    queue[index:index] = nested
                    continue
                if isinstance(nested, dict):
                    item = nested
            res = _apply_sepay_webhook_item(conn, item, seen_amounts, token, seen_unmatched=seen_unmatched)
            results.append(res)
            if res.get("ok") and res.get("duplicate"):
                duplicates += 1
            elif res.get("ok"):
                recorded += 1
            else:
                failed += 1
        return {"ok": True, "processed": len(results), "recorded": recorded,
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
    note = _sepay_note(ref, tx_date)
    alt_notes = tuple(_sepay_note(r, tx_date) for r in refs[1:])

    def _unknown_occurrence() -> int:
        if ref or tx_date or seen_unmatched is None:
            return 1
        key = (tuple(sorted(codes)), "unknown")
        seen_unmatched[key] = seen_unmatched.get(key, 0) + 1
        return seen_unmatched[key]

    if len(codes) != 1 or amount <= 0:
        if amount > 0:
            # Tiền thật về tài khoản mà không mã/hai mã: để nhật ký
            # đối chiếu, không im lặng làm mất dấu vết tiền khách.
            with _write_txn(conn):
                if not _sepay_token_current(conn, token):
                    return {"ok": False,
                            "reason": "Webhook không đúng mã xác thực"}
                _audit_sepay_unmatched_unknown(
                    conn, codes, amount, note, alt_notes=alt_notes,
                    occurrence=_unknown_occurrence())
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
        with _write_txn(conn):
            if not _sepay_token_current(conn, token):
                return {"ok": False,
                        "reason": "Webhook không đúng mã xác thực"}
            _audit_sepay_unmatched_unknown(
                conn, codes, amount, note, alt_notes=alt_notes,
                occurrence=_unknown_occurrence())
        return {"ok": False, "reason": "Không tìm thấy hóa đơn"}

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
            # Trạng thái hủy đọc trước khóa có thể đã cũ: hóa đơn được
            # mở lại (hoàn tiền/xóa phiếu thu chen giữa lúc chờ khóa)
            # thì xét lại tươi trong khóa như nhánh trả đủ vòng 153 —
            # còn nợ thì rơi xuống khối ghi tiền chính, không ghi
            # unmatched "đã hủy" làm mất khoản thu thật.
            fresh = conn.execute(
                "SELECT * FROM invoices WHERE id = ?",
                (invoice["id"],)).fetchone()
            if fresh is None or _invoice_cancelled(fresh["status"]):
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
            # Nợ đọc trước khóa có thể đã cũ: hoàn tiền chen giữa lúc đọc
            # và lúc vào khóa làm nợ dương trở lại — xét lại nợ tươi trong
            # khóa, còn nợ thì rơi xuống khối ghi tiền chính thay vì báo
            # "đã thanh toán đủ" oan; hóa đơn vừa hủy thì ghi unmatched
            # theo lý do hủy chứ không theo lý do trả đủ.
            fresh = conn.execute(
                "SELECT * FROM invoices WHERE id = ?", (invoice["id"],)).fetchone()
            fresh_debt = None
            if fresh is not None and not _invoice_cancelled(fresh["status"]):
                fresh_debt = invoice_debt(
                    _normalize_invoice_data(dict(fresh), _invoice_ledger(conn)))
            if fresh_debt is not None and fresh_debt > 0:
                pay = min(amount, fresh_debt)
            elif fresh is not None and _invoice_cancelled(fresh["status"]):
                _audit_sepay_unmatched(conn, code, amount, note, alt_notes=alt_notes, occurrence=_occurrence("cancelled"))
                return {"ok": False, "reason": "Hóa đơn đã hủy, tiền cần hoàn lại cho khách"}
            else:
                already = (
                    _sepay_existing_payment(conn, note, int(invoice["id"]), amount, ref or tx_date, amount=amount, alt_notes=alt_notes)
                    if (ref or tx_date) else
                    _sepay_existing_payment(conn, note, int(invoice["id"]), amount, "", amount=amount)
                )
                if already:
                    if not (ref or tx_date):
                        _audit_sepay_ambiguous_duplicate(conn, code, amount, note)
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
                if not (ref or tx_date):
                    _audit_sepay_ambiguous_duplicate(conn, code, amount, note)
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
                _audit_sepay_ambiguous_duplicate(conn, code, amount, note)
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
    # Params sau dấu chấm phẩy (host;token=..., /api;jsessionid=...)
    # urlparse giữ trong hostname/path: cắt trước khi rút gọn.
    value = value.split(";")[0]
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
    # Params sau dấu chấm phẩy (host;token=..., /api;jsessionid=...)
    # urlparse giữ trong hostname/path: cắt trước khi rút gọn.
    value = value.split(";")[0]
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
    # Đường dẫn cài đặt cũ có thể chứa token ở một đoạn path
    # (/api/attendance/SECRET): get_settings đã rút gọn còn host cho
    # nhân viên/PT vì "đường dẫn bí mật", kết quả/trạng thái đồng bộ
    # giữ nguyên path là lọt đúng đoạn đó cho nhân viên bấm đồng bộ
    # (vòng 207). Chỉ giữ đoạn endpoint đã biết/số phiên bản.
    known_segments = {
        "api", "attendance", "attendances", "checkin", "checkins",
        "timekeeping", "logs", "log", "dahahi", "face", "faces",
        "events", "event", "sync", "import", "records", "record",
        "transactions", "transaction", "punches", "punch", "scans",
        "scan", "access", "entries", "entry", "data", "list",
    }
    safe_path = ""
    for segment in (parsed.path or "").split("/"):
        if not segment:
            continue
        key = unicodedata.normalize("NFKC", segment).lower()
        if key in known_segments or re.fullmatch(r"v\d+", key):
            safe_path += "/" + segment
        else:
            safe_path += "/•••"
    return (
        f"{scheme}://{display_host}"
        + (f":{port}" if port else "")
        + safe_path)


def _dahahi_public_status(value: str) -> str:
    """Trạng thái đồng bộ cho nhân viên/PT: URL trong thông báo lỗi cũ
    có thể mang credential/query token, rút gọn còn host."""
    # Scheme viết hoa (HTTPS://), scheme-relative (//user:pass@host) và
    # scheme lạ (ftp://) kèm credential cũng phải rút gọn như http
    # thường, không trả nguyên cho nhân viên/PT. Dạng gạch ngược
    # (https:\\user:pass@host\api) trình duyệt hiểu như gạch chéo
    # nên chuẩn hóa trước khi rút gọn (vòng 207).
    value = re.sub(
        r"([a-z][a-z0-9+.-]*):\\+", r"\1://", value or "",
        flags=re.IGNORECASE).replace("\\", "/")
    redacted = re.sub(
        r"(?:[a-z][a-z0-9+.-]*://|//)[^\s'\"]+",
        lambda match: _dahahi_public_url(match.group(0)) or "[địa chỉ máy quét]",
        value or "",
        flags=re.IGNORECASE,
    )
    # Địa chỉ trần không scheme trong thông báo lỗi cũ
    # (user:pass@scanner.local/api?token=..., scanner.local/api?token=...)
    # cũng mang credential/query bí mật: rút gọn còn host như dạng
    # có scheme, không trả nguyên cho nhân viên/PT.
    def _redact_bare_address(match: re.Match) -> str:
        text = match.group(0)
        # Địa chỉ email (duc@gmail.com) không phải địa chỉ máy quét:
        # local@domain không mật khẩu, không cổng, không đường dẫn thì
        # giữ nguyên, không viết lại thành https://gmail.com.
        if "@" in text:
            userinfo, _, rest = text.partition("@")
            if ":" not in userinfo and not re.search(
                    r"(?::\d+|/|[?#;][^\s'\"]*=)", rest):
                return text
        # IPv4 octet > 255 hay "[1234]" không dấu ":" không phải địa
        # chỉ thật (số phiên bản, tham chiếu trong câu): giữ nguyên để
        # khỏi viết lại oan.
        bare = text.split("@")[-1].split("/")[0]
        if bare.startswith("["):
            if ":" not in bare.split("]")[0]:
                return text
        else:
            host = bare.split(":")[0]
            if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host):
                if any(int(octet) > 255 for octet in host.split(".")):
                    return text
        return _dahahi_public_url(text) or "[địa chỉ máy quét]"

    # Host có gạch dưới (scanner_01.local), chấm cuối kèm cổng
    # (scanner.local.:8080) và token ở fragment/semicolon
    # (scanner.local#token=..., scanner.local;token=...) cũng mang
    # bí mật như query: nhãn host nhận gạch dưới, TLD nhận chấm
    # cuối, đuôi địa chỉ nhận cả #/;.
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)?"
        r"(?:[a-z0-9_-]+\.)+[a-z]{2,}\.?(?::\d+)?"
        r"(?:/[^\s'\"]*|\?[^\s'\"]*|#[^\s'\"]+|;[^\s'\"]+)?",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Host không ASCII (máy-chủ.local/api?token=...) kèm cổng/đường
    # dẫn/query cũng mang bí mật: chỉ rút gọn khi có dấu hiệu địa
    # chỉ để chữ tiếng Việt có dấu chấm trong câu không bị viết lại.
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)?"
        r"(?:[^\W_][\w-]*\.)+[^\W\d_]{2,}\.?"
        r"(?:(?::\d+)(?:/[^\s'\"]*|\?[^\s'\"]*|#[^\s'\"]+|;[^\s'\"]+)?"
        r"|/[^\s'\"]*|\?[^\s'\"]+|#[^\s'\"]+|;[^\s'\"]+)",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Địa chỉ IP/IPv6 trần (192.168.1.10:8080/api?token=...,
    # [::1]:8080/api?token=...) mang credential/query như host có dấu
    # chấm vòng 136: rút gọn còn host, không trả nguyên.
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)?"
        r"(?:(?:\d{1,3}\.){3}\d{1,3}"
        r"|\[[0-9a-fA-F:]+(?:%[0-9a-zA-Z]+)?\])"
        r"(?::\d+)?(?:/[^\s'\"]*|\?[^\s'\"]*|#[^\s'\"]+|;[^\s'\"]+)?",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Tên máy một nhãn (localhost, scanner) kèm cổng/userinfo/query
    # cũng mang credential: chỉ rút gọn khi có dấu hiệu địa chỉ
    # (cổng, userinfo hoặc query) để giờ "10:30", ngày "12/2026"
    # hay đường dẫn "v2/transactions" không bị viết lại oan.
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)?"
        r"(?=[a-z0-9_-]*[a-z])[a-z0-9_-]+"
        r"(?:(?::\d+)(?:/[^\s'\"]*|\?[^\s'\"]*|#[^\s'\"]+|;[^\s'\"]+)?"
        r"|/[^\s'\"]*\?[^\s'\"]*|\?[^\s'\"]+|#[^\s'\"]+|;[^\s'\"]+)",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Credential trần trên tên máy một nhãn không cổng/đường dẫn
    # (user:pass@scanner) và IPv6 trần không ngoặc (::1:8080/...) cũng
    # mang bí mật: chỉ rút gọn khi có userinfo kèm mật khẩu hoặc "::"
    # để giờ "10:30", ngày "12/2026", số phiên bản "1.2.3" và email
    # "duc@gmail.com" (không mật khẩu, không cổng/đường dẫn) giữ nguyên
    # nhờ bộ lọc email trong _redact_bare_address.
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)"
        r"(?=[a-z0-9_-]*[a-z])[a-z0-9_-]+",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    redacted = re.sub(
        r"(?<![\w/@:.\-\[])(?:[^\s'\"/@:]+(?::[^\s'\"/@]*)?@)?"
        r"(?=[0-9a-fA-F:]*::)(?:[0-9a-fA-F]{0,4}:){2,}[0-9a-fA-F:]*"
        r"(?::\d+)?(?:/[^\s'\"]*|\?[^\s'\"]*|#[^\s'\"]+|;[^\s'\"]+)?",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Tên máy quét một nhãn kèm đường dẫn chứa secret
    # (scanner/api/SECRET, localhost/api/SECRET) không có query/cổng
    # nên lượt tên máy một nhãn ở trên bỏ qua: rút gọn còn host như
    # host có dấu chấm; đường dẫn tương đối thường (v2/transactions)
    # không phải tên máy quét nên giữ nguyên (vòng 211).
    redacted = re.sub(
        r"(?<![\w/@:.\-])(?:localhost|scanner[a-z0-9_-]*)"
        r"(?::\d+)?/[^\s'\"]+",
        _redact_bare_address,
        redacted,
        flags=re.IGNORECASE,
    )
    # Credential trần không kèm địa chỉ (token=..., api_key: ...,
    # Authorization: Bearer ...) trong thông báo lỗi cũ cũng là bí
    # mật như query token: che giá trị, giữ nhãn để biết lỗi gì
    # (vòng 207). Dạng JSON/có dấu nháy ({"token": "SECRET"},
    # token="SECRET"), nhãn ghép camelCase (authToken, clientSecret,
    # privateKey), Authorization trần không scheme, Bearer có dấu
    # nháy và dấu bằng mã hóa phần trăm (token%3DSECRET) cũng là
    # credential như vậy (vòng 211).
    redacted = re.sub(
        r"\b(authorization\s*:\s*(?:bearer|basic|token|apikey)\s+)"
        r"['\"]?[^\s'\"]+",
        r"\1•••", redacted, flags=re.IGNORECASE)
    redacted = re.sub(
        r"\b(authorization\s*:\s*)[A-Za-z0-9._~+/=-]{8,}",
        r"\1•••", redacted, flags=re.IGNORECASE)
    redacted = re.sub(
        r"\b(bearer|basic)\s+['\"]?[A-Za-z0-9._~+/=-]{8,}",
        r"\1 •••", redacted, flags=re.IGNORECASE)
    # Nhãn credential còn lại (webhook_secret, signing_key, session,
    # cookie, credential, jwt, signature, auth, key, sid), hậu tố
    # _value/_id/_code (token_value, access_key_id), dấu ngăn ->/|
    # và giá trị có dấu nháy chứa khoảng trắng (token="my secret")
    # cũng là bí mật như vậy (vòng 226).
    redacted = re.sub(
        r"(?<![A-Za-z0-9_])(['\"]?)"
        r"(token|access[_-]?token|auth[_-]?token|refresh[_-]?token|"
        r"id[_-]?token|session[_-]?token|bearer[_-]?token|"
        r"api[_-]?key|app[_-]?key|access[_-]?key|auth[_-]?key|"
        r"private[_-]?key|signing[_-]?(?:key|secret)|master[_-]?key|"
        r"encryption[_-]?key|api[_-]?secret|app[_-]?secret|"
        r"client[_-]?secret|device[_-]?secret|webhook[_-]?secret|"
        r"shared[_-]?secret|secret(?:[_-]?key)?|password|passwd|pwd|"
        r"session(?:[_-]?id)?|sid|cookie|credentials?|jwt|signature|"
        r"auth|key)"
        r"(?:[_-]?(?:value|id|code))?"
        r"(['\"]?\s*(?:[:=]|%3[da]|->|\|)\s*)"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s'\",;]+)",
        r"\1\2\3•••", redacted, flags=re.IGNORECASE)
    # Authorization: Digest ... response="hash" không có scheme
    # bearer/basic nên hai lượt trên bỏ qua (vòng 226).
    redacted = re.sub(
        r"\b(authorization\s*:\s*digest\s+)[^\n]+",
        r"\1•••", redacted, flags=re.IGNORECASE)
    # IP dạng số nguyên (2130706433:8080/api/SECRET) không có chữ
    # cái nên lượt tên máy một nhãn bỏ qua (vòng 226).
    redacted = re.sub(
        r"(?<![\w/@:.\-])\d{7,}(?::\d+)?/[^\s'\"]+",
        _redact_bare_address, redacted, flags=re.IGNORECASE)
    return redacted


def _clean_dahahi_setting_text(value: object) -> str:
    """Cài đặt lưu cũ/nhập mới toàn giác hoặc chèn ký tự vô hình về
    dạng canonical: domain/key/device nguyên văn biến thể làm đồng bộ
    gọi sai địa chỉ/header hoặc vỡ header HTTP."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    # Chữ số thập phân Unicode khác (IP/key/mã thiết bị dạng Ả Rập)
    # là cùng giá trị ASCII như toàn giác đã canonical ở trên.
    text = "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in text)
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
        "1", "true", "yes", "on", "enabled", "active",
        # Lưu cũ/sửa tay tiếng Việt (vòng 206): "bật" từng thành tắt
        # lặng lẽ, poll không chạy dù đã cấu hình. Không dấu/đồng
        # nghĩa (bat/mở/mo/đang bật) cũng là bật như vậy (vòng 211).
        "bật", "bat", "mở", "mo", "đang bật", "dang bat",
    } or _legacy_stored_int(enabled_text) >= 1
    # Poll nhóm nghìn "1.000"/toàn giác là 1000 phút: float() đọc
    # thành 1.0 nên máy quét bị hỏi mỗi phút thay vì theo chu kỳ.
    # Poll lưu cũ kèm đơn vị ("15 phút", "15min", "15 phút/lần") là
    # chu kỳ 15: đọc nguyên văn thành mặc định 10 sai chu kỳ đã cấu
    # hình (vòng 211).
    poll_text = re.sub(
        r"\s*(?:phút|phut|mins?|minutes?|m)(?:\s*/\s*(?:lần|lan))?\s*$",
        "", unicodedata.normalize(
            "NFKC", str(settings["poll_minutes"] or "")).strip(),
        flags=re.IGNORECASE)
    poll_value = _legacy_stored_int(poll_text)
    if not poll_value:
        try:
            poll_value = int(float(poll_text or 10))
        except (TypeError, ValueError, OverflowError):
            poll_value = 10
    settings["poll_minutes"] = min(max(poll_value, 1), 1440)
    settings["secret_set"] = bool(settings["secret_key"])
    settings["version"] = _settings_version(conn, "dahahi_version")
    if _role_restricted(for_role):
        # PT không xem thông tin thiết bị: mã thiết bị cũng trống như
        # app key (form DAHAHI trên trang Điểm danh PT mở được điền
        # luôn mã này; /api/device-info đã chặn PT từ trước).
        settings["device_code"] = ""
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
    # IP/cổng chữ số Ả Rập là cùng địa chỉ ASCII như toàn giác.
    text = "".join(
        str(unicodedata.digit(char))
        if unicodedata.category(char) == "Nd" else char
        for char in text)
    if len(text) > 500 or any(
        ord(char) <= 32 or ord(char) == 127 or char in _INVISIBLE_SCAN_CHARS
        for char in text
    ):
        raise GymError(f"{label} không hợp lệ")
    if text.startswith("//"):
        # Scheme-relative (//scanner.local:8080) là cùng địa chỉ
        # https như đường đọc trạng thái đã rút gọn: canonical ngay
        # khi lưu, không để đồng bộ prepend thành https:////...
        text = f"https:{text}"
    if text:
        # URL chứa user:password/query token là credential nằm trong cài
        # đặt thường: domain được trả cho nhân viên/PT và ghi nhật ký nên
        # không nhận credential trong URL, khóa bí mật có ô riêng.
        if "?" in text or "#" in text or "\\" in text or ";" in text:
            # Dấu gạch ngược trình duyệt hiểu như gạch chéo nên
            # địa chỉ lưu một đằng, nơi gọi một nẻo.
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
        if not hostname or username or password or "@" in parsed.netloc:
            # Userinfo rỗng (https://@scanner.local) cũng là
            # credential dạng lạ trong cài đặt thường.
            raise GymError(f"{label} không hợp lệ")
        if "%" in hostname and ":" not in hostname:
            # Host mã hóa phần trăm (%73canner.local) không phân
            # giải được như host thường; % chỉ hợp lệ ở zone IPv6.
            raise GymError(f"{label} không hợp lệ")
        # Host không ASCII ("máy-chủ.local", vòng 176): key/mã thiết bị
        # đã chặn không ASCII từ trước, domain để lọt thì đồng bộ gọi
        # sai địa chỉ đã lưu. Host IDNA không được nhận ở đây; đường
        # dẫn có dấu vẫn được vì _fetch_dahahi_json mã hóa phần trăm.
        if any(ord(char) > 127 for char in hostname):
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
    # Khóa payload biến thể (apiUrl/secretKey/deviceCode/pollMinutes/
    # expectedVersion, toàn giác/dấu phân cách) gửi thẳng API từng bị
    # bỏ qua lặng lẽ: báo đã lưu mà kết nối máy quét vẫn là bản cũ,
    # form cũ lọt khóa lạc quan.
    payload = _canonical_payload(_unwrap_settings_payload(payload), (
        "enabled", "domain", "api_url", "app_key", "secret_key",
        "device_code", "poll_minutes", "expected_version"), aliases={
        # url/website + settings_version (vòng 226) như VietQR.
        "url": "domain", "website": "domain",
        "settings_version": "expected_version",
        # Tên đồng nghĩa gửi thẳng API (vòng 206): is_enabled/
        # server_url/api_key/api_secret/device_id/sync_interval từng
        # bị bỏ qua lặng lẽ, báo đã lưu mà kết nối vẫn là bản cũ.
        # Khóa chuẩn tường minh vẫn thắng đồng nghĩa.
        "is_enabled": "enabled", "enable": "enabled",
        "active": "enabled",
        "server_url": "domain", "base_url": "domain",
        "domain_url": "domain", "host": "domain",
        "endpoint": "api_url", "api_endpoint": "api_url",
        "api_key": "app_key",
        "api_secret": "secret_key", "secret": "secret_key",
        "device_id": "device_code", "device_sn": "device_code",
        "serial_number": "device_code",
        "sync_interval": "poll_minutes",
        "poll_interval": "poll_minutes",
        "polling_interval": "poll_minutes",
        "polling_minutes": "poll_minutes",
        "interval_minutes": "poll_minutes",
        # Đồng nghĩa ngắn + version từ GET (vòng 211): server/device/
        # poll/interval/app_secret từng bị bỏ qua lặng lẽ, version
        # gửi lại nguyên object lọt khóa lạc quan như VietQR.
        "server": "domain", "device": "device_code",
        "poll": "poll_minutes", "interval": "poll_minutes",
        "app_secret": "secret_key",
        "version": "expected_version",
        # Đồng nghĩa máy khác hay gửi (vòng 221): is_active/
        # host_url/endpoint_url/access_key/api_token/terminal_code/
        # sync_minutes từng bị bỏ qua lặng lẽ, báo đã lưu mà kết nối
        # vẫn là bản cũ. Khóa chuẩn tường minh vẫn thắng đồng nghĩa.
        "is_active": "enabled", "active_flag": "enabled",
        "enabled_flag": "enabled",
        "server_host": "domain", "host_url": "domain",
        "base_uri": "domain",
        "api_host": "api_url", "endpoint_url": "api_url",
        "access_key": "app_key", "auth_key": "app_key",
        "api_token": "secret_key", "access_token": "secret_key",
        "auth_secret": "secret_key", "private_key": "secret_key",
        "terminal_code": "device_code", "machine_code": "device_code",
        "scanner_code": "device_code", "device_serial": "device_code",
        "terminal_id": "device_code",
        "sync_minutes": "poll_minutes",
        "refresh_minutes": "poll_minutes",
        "check_interval": "poll_minutes",
    })
    current = get_dahahi_settings(conn, include_secret=True)
    _check_version(current, payload, "Cài đặt DAHAHI")
    # Kiểm tra mọi trường TRƯỚC khi ghi: enabled "false" vẫn bật, list/dict
    # thành chuỗi "['x']", poll_minutes khổng lồ/lẻ, secret có khoảng
    # trắng/xuống dòng (vỡ header), domain javascript: trước đây lưu nguyên.
    raw_enabled = payload.get("enabled")
    if isinstance(raw_enabled, str) and unicodedata.normalize(
            "NFKC", raw_enabled).strip().lower() in (
                "bật", "bat", "mở", "mo", "đang bật", "dang bat",
                "tắt", "tat", "đóng", "dong"):
        # Nhập mới tiếng Việt như lưu cũ (vòng 206, mở rộng vòng 211).
        raw_enabled = unicodedata.normalize(
            "NFKC", raw_enabled).strip().lower() in (
                "bật", "bat", "mở", "mo", "đang bật", "dang bat")
    enabled = (
        _bool_value(raw_enabled, "Trạng thái DAHAHI không hợp lệ")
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
        # Chu kỳ chữ số Ả Rập là cùng số ASCII như key/device (vòng 206).
        raw_poll = "".join(
            str(unicodedata.digit(char))
            if unicodedata.category(char) == "Nd" else char
            for char in raw_poll)
        # Chu kỳ kèm đơn vị ("15 phút") như lưu cũ (vòng 211).
        raw_poll = re.sub(
            r"\s*(?:phút|phut|mins?|minutes?|m)"
            r"(?:\s*/\s*(?:lần|lan))?\s*$",
            "", raw_poll.strip(), flags=re.IGNORECASE)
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
    # Đổi App key/API URL/bật-tắt/chu kỳ là đổi kết nối máy quét:
    # nhật ký chỉ ghi domain/thiết bị thì admin khác không biết
    # key/địa chỉ đồng bộ đã bị đổi (vòng 207). Không ghi giá trị key.
    if api_url != current["api_url"]:
        detail += f", API {_dahahi_domain_for_audit(api_url)}"
    if bool(enabled) != bool(current["enabled"]):
        detail += ", bật đồng bộ" if enabled else ", tắt đồng bộ"
    if poll_minutes != current["poll_minutes"]:
        detail += f", chu kỳ {poll_minutes} phút"
    if app_key != current["app_key"]:
        detail += " (đổi App key)" if app_key else " (xóa App key)"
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
            if moment is None and digits[8:10] == "24" and set(
                    digits[10:]) <= {"0"}:
                # Compact 24:00 ("20261209240000"/"202612092400") cũng
                # là nửa đêm hôm sau như dạng có dấu hai chấm (vòng 191).
                try:
                    moment = datetime(
                        int(digits[0:4]), int(digits[4:6]),
                        int(digits[6:8])) + timedelta(days=1)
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
    # Giờ kiểu Việt '10h30'/'a.m.'/'p.m.' cũng là giờ thật.
    text = _strip_weekday_prefix(
        _normalize_time_notation(_clean_dahahi_setting_text(value)))
    iana = _extract_iana_zone(text)
    if iana is False:
        return None
    if iana:
        wall_text, zone, offset = iana
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        instant = _iana_instant(wall, zone, offset)
        if instant is None:
            return None
        moment = _local_naive_from_aware(instant)
        return moment if 2000 <= moment.year <= 2100 else None
    text, ordinal_invalid = _ordinal_prefix_iso(text)
    if ordinal_invalid:
        return None
    if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", text):
        # Epoch máy gửi dạng chuỗi thập phân/khoa học ("1762063800.0",
        # "1.7620638e9") cũng là giờ thật như epoch số; trước đây không
        # có dấu hai chấm nên bị bỏ.
        return _parse_event_datetime(float(text))
    # Chú thích cuối RFC 2822 ("+0000 (UTC)") không mang giờ: bỏ
    # để offset trước nó đọc được; chú thích mang số ("(GMT+7)")
    # giữ nguyên để không cắt thành giờ thật.
    comment = re.search(r"\s*\(([^()]*)\)\s*$", text)
    if comment and not re.search(r"\d", comment.group(1)):
        text = text[:comment.start()].strip()
    # Bảng tính xuất "2026-12-09, 10:00:00": dấu phẩy ngăn ngày/giờ
    # không làm lượt quét bù mất giờ thật.
    text = re.sub(r",\s+(?=\d{1,2}:)", " ", text)
    # Lẻ giây dài hơn micro giây hoặc dấu phẩy thập phân kiểu bảng
    # tính (10:00:00,1234567): strptime %f chỉ nhận tối đa 6 số nên
    # cắt về micro giây như fromisoformat, không mất giờ thật.
    text = re.sub(
        r"(:\d{2})[.,](\d+)",
        lambda m: f"{m.group(1)}.{m.group(2)[:6]}", text)
    # Hậu tố múi giờ viết tắt (ICT/GMT/UTC+7) và RFC 2822
    # (Wed, 09 Dec 2026 03:00:00 GMT): cắt offset rồi coi giờ tường
    # là giờ địa phương thì lệch instant, bỏ qua thì mất giờ thật.
    # "UT" là vùng RFC 2822 cũ, cùng nghĩa UTC. Offset kèm giây
    # (GMT+7:30:15) và khoảng trắng giữa tên múi với offset
    # (GMT +7) cũng là cùng mốc: không nhận ở đây thì rơi xuống nhánh
    # offset số cuối chuỗi, phần tên múi còn lại bị đệ quy đổi UTC về
    # giờ địa phương rồi mới áp offset nên instant lệch cả múi.
    tz_match = re.fullmatch(
        r"(.+?)\s+(ICT|GMT|UTC|UT|" + _ZONE_NAME_PATTERN[3:-1] + r")"
        r"\s*([+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)?",
        text, re.IGNORECASE)
    if tz_match:
        wall_text = re.sub(
            r"^[A-Za-z]{3,9},\s+", "", tz_match.group(1).strip())
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        suffix = tz_match.group(3)
        zone_name = tz_match.group(2).upper()
        if suffix and zone_name not in ("ICT", "GMT", "UTC", "UT"):
            # Tên múi cố định kèm offset số là dạng rác/mơ hồ.
            return None
        if suffix:
            sign = 1 if suffix[0] == "+" else -1
            parts = _split_offset_body(suffix[1:])
            if parts is None:
                return None
            hours, minutes, seconds = parts
            delta = sign * timedelta(
                hours=hours, minutes=minutes, seconds=seconds)
        else:
            delta = timedelta(minutes=(
                420 if zone_name == "ICT"
                else _ZONE_NAME_OFFSETS.get(zone_name, 0)))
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
            # Compact dính 24:00:00 cũng là nửa đêm hôm sau như dạng
            # hai chấm; datetime(..., 24, ...) ném ValueError.
            if (int(compact.group(4)) == 24
                    and int(compact.group(5)) == 0
                    and int(compact.group(6) or 0) == 0):
                moment = datetime(
                    int(compact.group(1)), int(compact.group(2)),
                    int(compact.group(3))) + timedelta(days=1)
            else:
                moment = datetime(
                    int(compact.group(1)), int(compact.group(2)),
                    int(compact.group(3)), int(compact.group(4)),
                    int(compact.group(5)), int(compact.group(6) or 0))
        except ValueError:
            return None
        return moment if 2000 <= moment.year <= 2100 else None
    # Ngày + giờ compact (2026-12-09 100000/1000) là giờ tường địa
    # phương; giờ compact rác (999999) không thành nửa đêm.
    # Giờ compact kèm AM/PM ('100000 PM') cũng là giờ thật.
    date_compact = re.fullmatch(
        r"(.+?)(?:[ T]|,\s*)(\d{2})(\d{2})(\d{2})?(?:\.\d+)?"
        r"\s*([AaPp][Mm])?", text)
    if date_compact:
        # Ngày tên tháng + giờ compact ('09 Dec 2026 100000'):
        # _safe_parse_date không đọc tên tháng nên mất giờ thật,
        # trong khi migration đổi tên tháng về ISO trước nên đọc
        # được — restart app giờ lượt vào mới hiện lại.
        day = _member_date_value(date_compact.group(1))
        if day is not None:
            hour = int(date_compact.group(2))
            minute = int(date_compact.group(3))
            second = int(date_compact.group(4) or 0)
            ampm = date_compact.group(5)
            if ampm:
                if not 1 <= hour <= 12:
                    return None
                if ampm.lower() == "pm" and hour < 12:
                    hour += 12
                elif ampm.lower() == "am" and hour == 12:
                    hour = 0
            try:
                if hour == 24 and minute == 0 and second == 0:
                    moment = datetime(
                        day.year, day.month, day.day) + timedelta(days=1)
                else:
                    moment = datetime(
                        day.year, day.month, day.day, hour, minute,
                        second)
            except (ValueError, OverflowError):
                return None
            return moment if 2000 <= moment.year <= 2100 else None
    # Máy ghi nửa đêm cuối ngày là 24:00:00 của ngày hôm trước;
    # 24:00:00.500 cũng là nửa đêm hôm sau (lẻ giây bỏ theo chuẩn
    # giây của migration), không phải giờ rác.
    midnight = re.fullmatch(
        r"(.+?)[ T]24:00(?::00(?:[.,]\d+)?)?", text)
    if midnight:
        day = _member_date_value(midnight.group(1))
        if day is None:
            return None
        try:
            moment = datetime(day.year, day.month, day.day) + timedelta(
                days=1)
        except (ValueError, OverflowError):
            return None
        return moment if 2000 <= moment.year <= 2100 else None
    # Có offset múi giờ (Z, +00:00, +0000...): đổi về giờ địa phương thật,
    # không cắt offset rồi coi giờ tường là giờ địa phương (lệch 7h với Z).
    # Xét trước nhánh không hai chấm: compact/chỉ-giờ kèm offset ngắn
    # ('20261209T100000+07', '2026-12-09 10Z') không có hai chấm nên
    # từng bị trả None dù migration đọc được.
    offset_match = re.search(
        r"(Z|[+-]\d{1,2}(?::?\d{2})?(?::\d{2})?)$", text, re.IGNORECASE)
    if offset_match:
        delta = _offset_delta(text)
        wall_text = text[:offset_match.start()].strip()
        if delta is None or not wall_text or re.fullmatch(
                r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", wall_text):
            return None
        # Dạng slash/dd-mm-yyyy kèm offset có giây fromisoformat
        # không đọc: parse giờ tường bằng chính các định dạng máy
        # quét rồi gắn offset thật, không cắt offset.
        if re.search(r"\s\d{1,2}-\d{1,2}$", wall_text):
            # Giờ gạch nối rác ('09-12-2026 10-00-00'): đuôi -00 bị
            # ăn thành offset hai lần làm giờ nhảy ngày.
            return None
        wall = _parse_event_datetime(wall_text)
        if wall is None:
            return None
        aware = wall.replace(tzinfo=timezone(delta))
        moment = _local_naive_from_aware(aware)
        return moment if 2000 <= moment.year <= 2100 else None
    if ":" not in text:
        # Ngày + giờ chỉ-giờ rút gọn ("2026-12-09 22", "09 Dec 2026
        # 10 PM", "20261209T10"): migration đọc được qua fromisoformat
        # còn lượt quét mất giờ thật. 24 là nửa đêm hôm sau như 24:00.
        hour_only = re.fullmatch(
            r"(.+?)[\sT](\d{1,2})\s*([AaPp][Mm])?", text)
        if hour_only:
            day = _member_date_value(hour_only.group(1))
            if day is not None:
                hour = int(hour_only.group(2))
                ampm = hour_only.group(3)
                if ampm:
                    if not 1 <= hour <= 12:
                        return None
                    if ampm.lower() == "pm" and hour < 12:
                        hour += 12
                    elif ampm.lower() == "am" and hour == 12:
                        hour = 0
                elif hour > 24:
                    return None
                try:
                    moment = datetime(
                        day.year, day.month, day.day) + timedelta(
                            hours=hour)
                except (ValueError, OverflowError):
                    return None
                return moment if 2000 <= moment.year <= 2100 else None
        # Chỉ có ngày (2026-12-09) thì không biết giờ quét, không tự
        # biến thành nửa đêm check-in.
        return None
    normalized = re.sub(
        r"^[A-Za-z]{3,9},\s+", "", text.replace("T", " ").strip())
    # Ngày dạng Việt/tên tháng ('09 tháng 12 năm 2026 10:00:00',
    # '09 Sept. 2026 10:00:00'): strptime %b không đọc 'Sept.' và
    # không biết 'tháng', đổi về ISO trước rồi mới thử định dạng.
    normalized = _month_name_to_iso(_vietnamese_date_iso(normalized))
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
        "%Y-%m-%d %I:%M:%S.%f %p", "%d/%m/%Y %I:%M:%S.%f %p",
        "%d-%m-%Y %I:%M:%S.%f %p", "%Y/%m/%d %I:%M:%S.%f %p",
        "%d.%m.%Y %I:%M:%S.%f %p", "%Y.%m.%d %I:%M:%S.%f %p",
        # Ngày dạng chấm dd.mm.yyyy/yyyy.mm.dd của máy đặt locale khác.
        "%d.%m.%Y %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M",
        "%Y.%m.%d %H:%M:%S.%f", "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M",
        "%d.%m.%Y %I:%M:%S %p", "%d.%m.%Y %I:%M %p",
        # Tên tháng tiếng Anh (09 Dec 2026 / Dec 09, 2026).
        "%d %b %Y %H:%M:%S", "%d %b %Y %H:%M",
        "%d %B %Y %H:%M:%S", "%d %B %Y %H:%M",
        "%b %d, %Y %H:%M:%S", "%b %d, %Y %H:%M",
        "%B %d, %Y %H:%M:%S", "%B %d, %Y %H:%M",
        "%d %b %Y %H:%M:%S.%f", "%d %B %Y %H:%M:%S.%f",
        "%b %d, %Y %H:%M:%S.%f", "%B %d, %Y %H:%M:%S.%f",
        "%d %b %Y %I:%M:%S %p", "%d %b %Y %I:%M %p",
        "%d %B %Y %I:%M:%S %p", "%d %B %Y %I:%M %p",
        "%b %d, %Y %I:%M:%S %p", "%b %d, %Y %I:%M %p",
        "%B %d, %Y %I:%M:%S %p", "%B %d, %Y %I:%M %p",
        "%d %b %Y %I:%M:%S.%f %p", "%b %d, %Y %I:%M:%S.%f %p",
        # Tên tháng đầy đủ + lẻ giây + AM/PM: chỉ thiếu hai định
        # dạng này so với tên viết tắt nên lượt quét mất giờ thật.
        "%d %B %Y %I:%M:%S.%f %p", "%B %d, %Y %I:%M:%S.%f %p",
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
            "employee_no",
            "member_number",
            "person_number",
            "staff_number",
            "card_code",
            "badge_code",
            "external_code",
            "enroll_id",
            "pin_code",
            # Khóa mã người máy khác hay gửi (vòng 206): personnel_*/
            # badge_no/customer_*/worker_* không nhận diện thì lượt
            # thật bị đếm lỗi thiếu mã.
            "personnel_code",
            "personnel_id",
            "personnel_no",
            "badge_no",
            "badge_number",
            "customer_code",
            "customer_id",
            "worker_code",
            "worker_id",
            "identity_code",
            "enroll_number",
            "face_no",
            # Khóa mã người máy khác hay gửi (vòng 221):
            # client_*/subject_*/enrollment_id/card_uid/member_uuid
            # không nhận diện thì lượt thật bị đếm lỗi thiếu mã.
            "client_code", "client_id", "customer_no", "trainee_code",
            "subject_id", "subject_code", "enrol_id", "enrollment_id",
            "registration_id", "card_uid", "rfid_code", "nfc_id",
            "member_uuid", "person_uuid", "employee_card", "staff_card",
            "identity_id", "identity_no", "face_token", "candidate_id",
            "code",
            # pin/uid mơ hồ hơn (có thể là mã khác) nên xét sau code.
            "pin",
            "uid",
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
                "datetime", "dateTime", "occurred_at",
                "punch_at", "scan_at", "checkin_at", "attendance_at",
                "record_time", "log_time", "access_time",
                # Khóa giờ máy khác hay gửi (vòng 206): *_datetime/
                # captured_at/detected_at không nhận diện thì lượt
                # thật bị đếm lỗi thiếu giờ.
                "atten_datetime", "check_datetime", "scan_datetime",
                "punch_datetime", "access_datetime", "event_date_time",
                "checkin_datetime", "attendance_datetime",
                "occurred_time", "captured_at", "detected_at",
                "recognition_time",
                # Khóa giờ máy khác hay gửi (vòng 221):
                # recognition_datetime/checked_at/entry_time/
                # event_timestamp không nhận diện thì lượt thật bị
                # đếm lỗi thiếu giờ.
                "recognition_datetime", "verify_datetime",
                "auth_datetime", "checked_at", "entry_time",
                "exit_time", "clock_in_time", "present_at",
                "occurred_datetime", "event_timestamp",
                "scan_timestamp", "atten_timestamp", "timestamp_ms",
                "unix_time"):
        for value in _record_lookup_all(record, (key,)):
            moment = _parse_event_datetime(value)
            if moment is not None:
                return moment
    # Ngày và giờ tách riêng (date=2026-12-09, time=10:00:00): giờ
    # riêng lẻ không parse được thành mốc, ghép lại mới là giờ quét.
    for date_value in _record_lookup_all(
            record, ("date", "attenDate", "check_date", "attendance_date",
                     "checkin_date", "event_date", "scan_date",
                     "punch_date", "record_date", "log_date",
                     "access_date", "verify_date", "auth_date")):
        if isinstance(date_value, float) and date_value.is_integer():
            date_value = int(date_value)
        if not isinstance(date_value, (str, int)) or isinstance(
                date_value, bool):
            continue
        # Ngày tách riêng đọc như ngày hồ sơ (ISO/compact/slash/tên
        # tháng/kèm giờ) thay vì chỉ vài định dạng strptime: ngày tên
        # tháng đã đọc được ở dạng đầy đủ từ vòng 139 nhưng ở đây vẫn
        # rớt vì danh sách định dạng thiếu.
        day = _member_date_value(date_value)
        if day is None:
            continue
        # Giờ tách riêng dùng cùng bộ khóa giờ như dạng đầy đủ
        # (vòng 146 thêm punch_at/scan_at/record_time/...): trước đây
        # nhánh này chỉ xét 7 khóa nên date + punch_time/record_time/
        # log_time/access_time/checkin_at mất giờ thật, lượt quét bị
        # đếm lỗi thay vì nhập.
        for time_value in _record_lookup_all(
                record, ("time", "atten_time", "attenTime", "check_time",
                         "checkTime", "event_time", "eventTime",
                         "checkin_time", "check_in_time", "scan_time",
                         "auth_time", "verify_time", "punch_time",
                         "punch_at", "scan_at", "checkin_at",
                         "attendance_at", "record_time", "log_time",
                         "access_time", "created_at", "occurred_at",
                         "atten_datetime", "check_datetime",
                         "scan_datetime", "punch_datetime",
                         "access_datetime", "event_date_time",
                         "checkin_datetime", "attendance_datetime",
                         "occurred_time", "captured_at", "detected_at",
                         "recognition_time",
                         "recognition_datetime", "verify_datetime",
                         "auth_datetime", "checked_at", "entry_time",
                         "exit_time", "clock_in_time", "present_at",
                         "occurred_datetime", "event_timestamp",
                         "scan_timestamp", "atten_timestamp",
                         "timestamp_ms", "unix_time")):
            if isinstance(time_value, float) and time_value.is_integer():
                time_value = int(time_value)
            if not isinstance(time_value, (str, int)) or isinstance(
                    time_value, bool):
                continue
            time_text = _clean_dahahi_setting_text(time_value)
            # Lẻ giây dài hơn micro giây/dấu phẩy thập phân như dạng
            # đầy đủ: cắt về micro giây, không mất giờ quét thật.
            time_text = re.sub(
                r"(:\d{2})[.,](\d+)",
                lambda m: f"{m.group(1)}.{m.group(2)[:6]}", time_text)
            # Giờ tách riêng kèm múi giờ ("10:00:00 GMT+7", "10 PM"
            # không phút): định dạng đồng hồ thuần không đọc được nên
            # lượt quét mất hẳn — ghép với ngày rồi đọc bằng bộ đọc
            # đầy đủ trước khi thử định dạng thuần (vòng 191).
            combined = _parse_event_datetime(
                f"{day.isoformat()} {time_text}")
            if combined is not None:
                return combined
            if re.fullmatch(r"24:00(?::00(?:[.,]\d+)?)?", time_text):
                # Nửa đêm cuối ngày tách riêng như dạng đầy đủ.
                try:
                    moment = datetime(
                        day.year, day.month, day.day) + timedelta(days=1)
                except (ValueError, OverflowError):
                    continue
                if 2000 <= moment.year <= 2100:
                    return moment
                continue
            if re.fullmatch(r"24:?00(?::?00(?:[.,]\d+)?)?", time_text):
                # Giờ compact 24:00 tách riêng ('240000'/'2400')
                # cũng là nửa đêm hôm sau: strptime %H%M%S ăn
                # '2400' thành 02:40 (giờ 2 phút 40) thay vì từ
                # chối, còn '240000' thì mất lượt vì thừa số 0.
                try:
                    moment = datetime(
                        day.year, day.month, day.day) + timedelta(days=1)
                except (ValueError, OverflowError):
                    continue
                if 2000 <= moment.year <= 2100:
                    return moment
                continue
            if re.fullmatch(r"\d+", time_text) and len(time_text) not in (4, 6):
                # Compact không đúng 4/6 chữ số mơ hồ/rác: strptime
                # %H%M ăn '930' thành 09:03, '25' thành 02:05 (giờ
                # tách riêng '10' từng thành 01:00 cùng cách).
                # Chỉ-giờ 1-2 chữ số hợp lệ đã qua nhánh ghép ngày.
                continue
            compact_ampm = re.fullmatch(
                r"(\d+)\s*[AaPp][Mm]", time_text)
            if compact_ampm and len(compact_ampm.group(1)) not in (4, 6):
                continue
            for fmt in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M",
                        "%I:%M:%S.%f %p", "%I:%M:%S %p", "%I:%M %p",
                        "%I %p",
                        "%H%M%S", "%H%M", "%I%M%S %p", "%I%M %p"):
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
                "terminal_code", "machine_code",
                "device_no", "terminal_no", "scanner_id",
                "scanner_code", "reader_id",
                # Khóa thiết bị máy khác hay gửi (vòng 206):
                # terminal_sn/device_serial_number/reader_code không
                # xét thì hai máy trùng attenId nuốt lượt nhau.
                "terminal_sn", "machine_sn", "scanner_sn",
                "device_serial_number", "reader_code", "serial_no",
                "device_uuid", "terminal_uuid",
                # Khóa thiết bị máy khác hay gửi (vòng 221):
                # terminal_serial/gate_id/door_code/equipment_id/
                # mac_address không xét thì hai máy trùng attenId
                # nuốt lượt nhau.
                "terminal_serial", "machine_serial", "scanner_serial",
                "reader_serial", "gate_id", "gate_code", "door_id",
                "door_code", "unit_id", "equipment_id",
                "equipment_code", "mac_address", "device_name",
                "terminal_name",
                # Khóa thuần "device" (vòng 176): hai máy gửi cùng
                # attenId mà bản ghi chỉ ghi device thì mã sự kiện
                # không xét máy, lượt máy sau bị chống trùng nuốt mất.
                # Đặt cuối để khóa chuyên biệt (device_code/sn/...)
                # thắng khi cả hai cùng có mặt.
                "device"):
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
        "unverified", "notverified", "facemismatch",
        "blurry", "masked",
        # Dạng thất bại máy khác hay gửi (vòng 175): "failure" không
        # có trong tập cũ nên quét thất bại vẫn điểm danh vào oan.
        "failure", "unsuccessful", "notsuccess", "notsuccessful",
        # Dạng thất bại máy khác hay gửi (vòng 206).
        "accessdenied", "verifyfailed", "facenotrecognized",
        "unknownperson", "unregistered", "notenrolled", "blocked",
        "refused", "reject", "identificationfailed", "authfailure",
        "matchfailure", "nopermission", "permissiondenied",
        # Dạng thất bại máy khác hay gửi (vòng 221).
        "stranger", "maskdetected", "multiplefaces",
        "facetoosmall", "toodark", "blurred",
    }
    # _record_lookup_all lọc bỏ bool nên status/verify_result=false
    # không tới được vòng xét chuỗi bên dưới: xét trực tiếp ở đây.
    failed_keys = {
        "success", "status", "result", "verifyresult", "authresult",
        "recognitionresult", "verifystatus", "matchstatus",
        "recognitionstatus", "authstatus", "facestatus",
        "livenessresult", "verifyresultcode", "matchresult",
        "recognitionresultcode",
        # Cờ xác thực dạng bool (vòng 175): verified/matched=false mà
        # không xét thì máy báo không khớp mặt vẫn điểm danh vào oan.
        # _record_lookup_all lọc bỏ bool nên chỉ vòng walk trực tiếp
        # này mới thấy được giá trị False.
        "verified", "isverified", "matched", "ismatched", "ismatch",
        "match", "authenticated", "liveness", "facematch",
        "isfacematch", "verify", "auth",
        # Cờ xác thực dạng bool máy khác hay gửi (vòng 206):
        # recognized/access_granted/authorized/valid=false mà không
        # xét thì máy báo từ chối vẫn điểm danh vào oan.
        "recognized", "isrecognized", "identified", "isidentified",
        "facedetected", "passed", "ispassed", "accessgranted",
        "granted", "allowed", "isallowed", "authorized",
        "isauthorized", "valid", "isvalid",
        # Cờ xác thực dạng bool máy khác hay gửi (vòng 221):
        # recognition_success/access_allowed/approved/detected/
        # found/registered/known=false mà không xét thì máy báo từ
        # chối vẫn điểm danh vào oan.
        "recognitionsuccess", "verifysuccess", "matchsuccess",
        "authsuccess", "accessallowed", "entryallowed", "permitted",
        "approved", "isapproved", "accepted", "isaccepted",
        "confirmed", "isconfirmed", "detected", "isdetected",
        "found", "isfound", "enrolled", "registered", "known",
        "isknown", "permission",
    }

    def _failed_text(text: str) -> bool:
        # Cụm thất bại nằm trong giá trị dài hơn (access_denied,
        # face_not_recognized) cũng là máy từ chối (vòng 206).
        return text in failed_values or any(
            marker in text for marker in (
                "denied", "failed", "failure", "notrecognized",
                "unrecognized", "mismatch",
                # Cụm thất bại trong giá trị dài (vòng 221):
                # unknown_user/face_unknown/access_blocked/
                # verify_timeout/not_registered/low_quality_face.
                "unknown", "blocked", "timeout", "notregistered",
                "notfound", "lowquality", "nopermission"))

    def walk(node: object, depth: int) -> bool:
        if not isinstance(node, dict) or depth > 6:
            return False
        for key, value in node.items():
            norm_key = _norm_record_key(key)
            if norm_key in failed_keys and (
                value is False
                or (isinstance(value, (int, float))
                    and not isinstance(value, bool) and value == 0)
                or (isinstance(value, str)
                    and _failed_text(
                        _strip_diacritics(value.strip())
                        .replace("-", "").replace("_", "")
                        .replace(" ", "")))
            ):
                return True
        return any(
            walk(value, depth + 1)
            for key, value in node.items()
            if _norm_record_key(key) in {
                "data", "event", "record", "attendance", "result",
                "payload", "item", "log", "body", "response",
                # Cờ bool false lồng dưới person/user/employee/member
                # (vòng 176): _record_lookup_all có đi xuống đây nhưng
                # lọc bỏ bool, còn walk cũ không đi xuống nên máy báo
                # không khớp mặt vẫn điểm danh vào oan.
                "person", "user", "employee", "member",
                # Container cờ thất bại máy khác hay bọc (vòng 206,
                # cùng tập container với _record_lookup_all).
                "detail", "details", "info", "scan", "punch",
                "checkin", "access", "face", "verification",
                "recognition", "content", "entry", "transaction",
                # Container cờ thất bại máy khác hay bọc (vòng 221,
                # cùng tập container với _record_lookup_all).
                "visitor", "customer", "client", "subject",
                "identity", "profile", "account", "holder", "card",
                "credential", "biometric", "capture", "snapshot",
                "gate", "door", "terminal", "deviceinfo", "scanner",
                "machine", "reader", "unit", "equipment"}
        )

    if walk(record, 0):
        return True
    for key in ("status", "result", "verify_result", "verifyResult",
                "auth_result", "authResult", "recognition_result",
                "verify_status", "match_status", "recognition_status",
                "auth_status", "face_status", "liveness_result",
                "verify_result_code", "match_result",
                "recognition_result_code",
                "verified", "is_verified", "matched", "is_matched",
                "is_match", "match", "authenticated", "liveness",
                "face_match", "is_face_match", "verify", "auth",
                "recognized", "is_recognized", "identified",
                "is_identified", "face_detected", "passed",
                "is_passed", "access_granted", "granted", "allowed",
                "is_allowed", "authorized", "is_authorized", "valid",
                "is_valid",
                "recognition_success", "verify_success",
                "match_success", "auth_success", "access_allowed",
                "entry_allowed", "permitted", "approved",
                "is_approved", "accepted", "is_accepted", "confirmed",
                "is_confirmed", "detected", "is_detected", "found",
                "is_found", "enrolled", "registered", "known",
                "is_known", "permission"):
        for value in _record_lookup_all(record, (key,)):
            if isinstance(value, str):
                text = (
                    _strip_diacritics(value.strip())
                    .replace("-", "").replace("_", "").replace(" ", ""))
                if _failed_text(text):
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
                "log_no", "record_no", "scan_no", "event_no",
                "attendance_no", "sequence_no",
                # Khóa mã sự kiện máy khác hay gửi (vòng 206).
                "atten_no", "checkin_no", "punch_no", "transaction_no",
                "seq_no", "unique_id", "event_uuid", "txn_id", "row_id",
                # Khóa mã sự kiện máy khác hay gửi (vòng 221):
                # event_code/scan_code/entry_id/recognition_id không
                # xét thì gửi lại cùng lượt bị xử lý thành lượt mới.
                "event_code", "log_code", "record_code", "scan_code",
                "punch_code", "access_code", "transaction_code",
                "attendance_code", "checkin_code", "entry_id",
                "visit_id", "movement_id", "recognition_id",
                "verify_id", "external_id", "reference_id",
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
            if _is_placeholder_event_id(cleaned):
                # Placeholder dùng chung mọi lượt (attenId=0/N/A/
                # unknown, GUID toàn 0): dùng làm mã chống trùng thì
                # lượt thật sau bị nuốt (vòng 175, cùng tập với đường
                # quét trực tiếp).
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
    if value.lower().startswith(("http://", "https://", "data:image/")):
        # Scheme viết hoa (HTTP://, vòng 206) là cùng URL như thường:
        # _scan_image_value/persist đã nhận mà ở đây bỏ thì mất avatar.
        return value
    if len(value) > 100 and all(char.isalnum() or char in "+/=" for char in value[:200]):
        return f"data:image/jpeg;base64,{value}"
    return ""


def import_dahahi_records(
    conn: sqlite3.Connection, records: list[dict], device_code: str = "",
    user_id: int | None = None, *, settings_snapshot=None,
    still_authorized=None,
) -> dict:
    # Nhập tay cũng là một lượt đồng bộ: đang có lượt đồng bộ tự động
    # chạy mà nhập tay chen vào thì hai lô xen kẽ từng lượt — lượt ra của
    # lô này có thể xét trước khi lượt vào của lô kia được nhập nên bị
    # rejected oan, hội viên kẹt trạng thái đang trong phòng. Xếp hàng chờ
    # lượt kia xong rồi nhập tiếp theo đúng thứ tự (không từ chối ngay để
    # giữ ngữ nghĩa vòng 32: nhiều lượt nhập cùng một bản ghi đều trả về
    # ok, lượt sau chống trùng bỏ qua). Chờ tối đa 60 giây rồi mới báo
    # thử lại sau. Khóa là RLock nên lượt đồng bộ đang giữ khóa gọi nhập
    # tiếp (cùng luồng) vẫn được. Khóa file giữ thêm phía hai tiến
    # trình: RLock chỉ có tác dụng trong một bản app (vòng 168).
    import time as _time

    deadline = _time.monotonic() + 60
    if not _DAHAHI_SYNC_LOCK.acquire(blocking=True, timeout=60):
        raise GymError("Đang đồng bộ DAHAHI, thử lại sau")
    try:
        remaining = deadline - _time.monotonic()
        with _dahahi_sync_file_lock(conn, timeout=max(remaining, 0)) as acquired:
            if not acquired:
                raise GymError("Đang đồng bộ DAHAHI, thử lại sau")
            return _import_dahahi_records(
                conn, records, device_code, user_id,
                settings_snapshot=settings_snapshot,
                still_authorized=still_authorized)
    finally:
        _DAHAHI_SYNC_LOCK.release()


def _import_dahahi_records(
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
                    # Mã cũ chỉ mang device cài đặt nên hai máy trùng
                    # attenId va nhau: lượt máy D1 đã nhập theo mã cũ,
                    # lượt máy D2 gửi lại cũng trùng mã cũ mà bị bỏ
                    # qua thì mất lượt máy D2 (vòng 176). So device
                    # trong bản ghi gốc của lượt đã nhập: khác máy
                    # thì xử lý tiếp dưới mã mới có device của bản
                    # ghi; không rõ máy (bản ghi gốc không có device)
                    # thì giữ hành vi cũ là bỏ qua để lượt nhập trước
                    # khi xét device không bị xử lý lại toggle oan.
                    legacy_device = ""
                    legacy_raw = legacy.get("raw_payload") or ""
                    if isinstance(legacy_raw, (bytes, bytearray)):
                        legacy_raw = bytes(legacy_raw).decode(
                            "utf-8", errors="ignore")
                    try:
                        legacy_payload = json.loads(legacy_raw or "{}")
                    except (TypeError, ValueError):
                        legacy_payload = None
                    if isinstance(legacy_payload, dict):
                        legacy_device = _dahahi_record_device(
                            legacy_payload)
                    new_device = _dahahi_record_device(record)
                    if (legacy_device and new_device
                            and legacy_device != new_device):
                        pass
                    elif _future_rejected(legacy):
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
            # Cùng lượt quét đã accepted bằng webhook trực tiếp (mã sự
            # kiện khác dạng nên chống trùng theo mã không thấy): bỏ
            # qua, không toggle thành lượt mới. Direction ngược tường
            # minh cùng một giây là lượt thật thứ hai, vẫn xử lý.
            accepted = _accepted_face_event_at(conn, member_id, event_time)
            if accepted is not None:
                direction = _direction_kind(record)
                accepted_result = _variant_key(accepted.get("result"))
                if not ((direction == "out"
                         and accepted_result == "checkin")
                        or (direction == "in"
                            and accepted_result == "checkout")):
                    summary["skipped"] += 1
                    continue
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
        # Đóng cửa chen sau lượt nhập cuối: trả kết quả nhập, không ghi
        # audit sau sao lưu đóng cửa như đồng bộ DAHAHI vòng 198
        # (allow_closing từng ghi audit sau đóng cửa ở đường nhập tay).
        try:
            with _write_txn(conn):
                if still_authorized is not None and not still_authorized():
                    raise PermissionError("Chưa đăng nhập")
                audit(conn, user_id, "import_dahahi",
                      f"Nhập dữ liệu DAHAHI thủ công: {summary['total']} lượt, "
                      f"{summary['rejected']} lỗi")
        except GymError:
            pass
    return summary


_DAHAHI_LIST_KEYS = (
    "data", "items", "records", "list", "rows", "events", "content",
    "attenlist", "attendance", "attendances", "attendance_list",
    "attendance_logs", "attendance_records", "checkins", "checkin_list",
    "checkin_logs", "logs", "punch_logs", "scan_logs", "face_logs",
    "access_logs", "entries", "history",
    "result", "results", "payload", "response", "body",
    "response_data", "result_data", "data_list", "record_list",
    "scan_records", "punch_records", "checkin_records",
    "attendance_data", "timekeeping",
    "face_records", "access_records",
    # Khóa danh sách dạng *Data/*Events máy khác hay gửi (vòng 206):
    # scanData/punchData/faceEvents không nhận diện thì đồng bộ báo
    # sai dạng, không nhập lượt nào.
    "scan_data", "punch_data", "checkin_data", "face_data",
    "access_data", "timekeeping_data", "logs_data",
    "face_events", "attendance_events", "punch_events",
    "scan_events", "access_events",
    "timekeeping_records", "timekeeping_logs",
    # Khóa danh sách máy khác hay gửi (vòng 221): punch_list/
    # scan_list/punches/scans/transactions/visits không nhận diện
    # thì đồng bộ báo sai dạng, không nhập lượt nào.
    "punch_list", "scan_list", "face_list", "access_list",
    "timekeeping_list", "event_list", "record_data", "log_data",
    "event_data", "result_list", "item_list", "punches", "scans",
    "face_scans", "recognitions", "transactions", "visits",
    "movements", "passages",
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
        # Mã dạng chữ ghép (AUTH_FAILED/TOKEN_EXPIRED/INVALID_TOKEN/
        # ACCESS_DENIED, vòng 206): xét từng token, phủ định
        # (NO_ERROR) không phải lỗi.
        tokens = re.split(r"[^a-z0-9]+", _strip_diacritics(lowered))
        if any(
            token in {"failed", "failure", "expired", "invalid",
                      "unauthorized", "unauthorised", "forbidden",
                      "denied", "error", "err",
                      # Mã chữ ghép máy khác hay gửi (vòng 221):
                      # SESSION_TIMEOUT/RATE_LIMITED/ACCOUNT_LOCKED/
                      # IP_BLOCKED/SIGNATURE_MISMATCH.
                      "timeout", "limited", "locked", "blocked",
                      "mismatch"}
            and (index == 0 or tokens[index - 1] not in {
                "no", "not", "without", "non"})
            for index, token in enumerate(tokens)
        ):
            return True
        # Trạng thái/code dạng chữ không kèm mã ("Bad Request",
        # "Service Unavailable", "Not Authorized"): tập từ của khóa
        # message đã có các cụm này nhưng khóa status/code thì chưa,
        # envelope lỗi từng được nhập như thành công (vòng 191).
        # Dấu ngăn trong mã chữ ghép (BAD_REQUEST/NOT_FOUND/
        # SERVICE_UNAVAILABLE, vòng 221) là cùng cụm như khoảng
        # trắng: chuẩn hóa trước khi xét cụm.
        spaced = re.sub(r"[^a-z0-9]+", " ", _strip_diacritics(lowered))
        if any(phrase in spaced for phrase in (
                "bad request", "not found", "service unavailable",
                "internal server error", "bad gateway",
                "gateway timeout", "request timeout", "not authorized",
                "unauthorized", "forbidden", "too many requests")):
            return True
        # Mã kèm chữ ("HTTP 404", "404 Not Found", "Error 500"):
        # regex cũ đòi dấu -/_ sát số nên "404 Not Found" lọt thành
        # envelope thành công, nhập lượt của phản hồi lỗi rồi đẩy mốc
        # (vòng 176).
        match = re.match(
            r"(?:(?:e|err|error|auth|http|status|code)[-\s_.]?)?"
            r"(\d{3})\b", lowered)
        if match:
            code = int(match.group(1))
            return code != 0 and not 200 <= code <= 299
        # Mã nằm giữa câu ("Not Found (404)", "Error: 404",
        # "HTTP/1.1 404 Not Found"): regex neo đầu chuỗi không thấy
        # mã nên envelope lỗi từng được nhập như thành công (vòng 191).
        # Chỉ nhận số 3 chữ số đứng riêng (không dính số/thập phân
        # khác) để "v1.2.3"/"2026-12-09" không thành mã lỗi.
        match = re.search(r"(?<![\d.])(\d{3})(?![\d.])", lowered)
        if match:
            code = int(match.group(1))
            return code != 0 and not 200 <= code <= 299
        match = re.fullmatch(
            r"(?:e|err|auth|error|http)[-_]?(\d{3})|(\d{3})[-_].*", lowered)
        if match:
            return int(match.group(1) or match.group(2)) >= 400
        return bool(re.fullmatch(r"err[-_]?\d+", lowered))
    return False


def _dahahi_flag_true(value: object) -> bool:
    if value is True:
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value != 0
    return isinstance(value, str) and _dahahi_norm_value(value) in {
        "true", "1", "yes", "on", "error", "failed",
        # has_error="y"/"t" như cờ has_next (vòng 221).
        "y", "t",
    }


def _dahahi_envelope_error_fields(lowered: dict) -> bool:
    """Phần envelope không mơ hồ khi không có khóa danh sách (vòng 206):
    error*/cờ lỗi/message nói rõ lỗi. Tách riêng để nhánh có danh sách
    dùng chung logic error/message bên dưới qua _dahahi_envelope_error
    đầy đủ; ở đây chỉ xét các khóa này."""
    if any(
        _dahahi_flag_true(lowered.get(key))
        for key in ("haserror", "iserror", "errorflag", "failed",
                    "isfailed")
    ):
        return True
    # Cờ thành công tắt không kèm khóa danh sách (is_ok=false kèm
    # trường bản ghi, vòng 221) cũng là envelope lỗi.
    if any(
        _dahahi_flag_false(lowered.get(key))
        for key in ("isok", "issucceeded", "hassucceeded",
                    "authenticated")
    ):
        return True
    for error_key in ("error", "errors", "errormessage", "errormsg",
                      "errmsg",
                      # Trường lỗi máy khác hay gửi (vòng 221).
                      "fault", "exception", "errordetail", "errorinfo",
                      "errortext", "errorreason", "failurereason"):
        error = lowered.get(error_key)
        if isinstance(error, (list, tuple, set, dict)):
            if any(item not in (None, "", 0, False)
                   for item in (error.values()
                                if isinstance(error, dict) else error)):
                return True
        elif error not in (None, "", 0, False):
            return True
    for message_key in ("message", "msg", "detail"):
        message = lowered.get(message_key)
        if isinstance(message, str):
            text = _strip_diacritics(
                _clean_dahahi_setting_text(message)).lower()
            if any(phrase in text for phrase in (
                    "invalid", "unauthorized", "unauthorised",
                    "forbidden", "denied", "error", "failed",
                    "failure", "not found", "khong hop le",
                    "khong co quyen", "loi xac thuc", "expired",
                    "too many requests", "service unavailable",
                    "bad gateway", "gateway timeout",
                    "request timeout", "rate limit", "bad request",
                    "not authorized", "unauthenticated",
                    "authentication required", "bad credentials",
                    "login again", "please login",
                    # Cụm lỗi máy khác hay gửi (vòng 221).
                    "login required", "not logged in",
                    "sign in required", "wrong password",
                    "incorrect password", "quota exceeded",
                    "limit exceeded", "server busy", "try again later",
                    "temporarily unavailable", "timed out",
                    "maintenance")):
                return True
    return False


def _dahahi_envelope_error(data: dict) -> bool:
    """Envelope báo lỗi kèm danh sách: nhập dữ liệu của envelope lỗi là
    ghi lượt quét từ phản hồi đã bị máy chủ từ chối. Chỉ xét khi có khóa
    chứa danh sách để bản ghi đơn lẻ có trường code=mã hội viên không bị
    hiểu nhầm. Biến thể success=0/"0", ok=false, error="...", status=401,
    code="ERR", resultCode khác 0/200 cũng là envelope lỗi."""
    lowered = {_dahahi_norm_key(key): value for key, value in data.items()}
    has_list_key = any(
        _dahahi_norm_key(key) in lowered for key in _DAHAHI_LIST_KEYS
    )
    if not has_list_key:
        # Envelope lỗi không kèm khóa danh sách nhưng kèm trường bản
        # ghi (error="unauthorized" + employee_code/attenTime, vòng
        # 206): chỉ xét khóa envelope không mơ hồ (error*/cờ lỗi/
        # message nói rõ lỗi) để bản ghi đơn lẻ có code=mã hội viên
        # hay status của chính lượt quét không bị hiểu nhầm.
        return _dahahi_envelope_error_fields(lowered)
    if any(
        _dahahi_flag_false(lowered.get(key))
        for key in ("success", "ok", "issuccess", "successful",
                    "succeeded", "issuccessful",
                    # Cờ thành công máy khác hay gửi (vòng 221).
                    "isok", "issucceeded", "hassucceeded",
                    "authenticated")
    ):
        return True
    # Cờ lỗi dạng đúng (has_error/is_error/failed=true, vòng 206).
    if any(
        _dahahi_flag_true(lowered.get(key))
        for key in ("haserror", "iserror", "errorflag", "failed",
                    "isfailed")
    ):
        return True
    # error_message/errorMessage có nội dung cũng là envelope lỗi như
    # error; error=[]/{} là danh sách lỗi rỗng, không chặn đồng bộ.
    for error_key in ("error", "errors", "errormessage", "errormsg",
                      "errmsg",
                      # Trường lỗi máy khác hay gửi (vòng 221).
                      "fault", "exception", "errordetail", "errorinfo",
                      "errortext", "errorreason", "failurereason"):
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
                    "khong co quyen", "loi xac thuc", "expired",
                    "too many requests", "service unavailable",
                    "bad gateway", "gateway timeout",
                    "request timeout", "rate limit",
                    # "Bad Request"/"Not authorized" không chứa các cụm
                    # trên nguyên văn ("not authorized" khác
                    # "unauthorized") nên envelope lỗi kèm danh sách
                    # từng được nhập như thành công (vòng 176).
                    "bad request", "not authorized",
                    "unauthenticated",
                    # Cụm xác thực máy khác hay gửi (vòng 206).
                    "authentication required", "bad credentials",
                    "login again", "please login",
                    # Cụm lỗi máy khác hay gửi (vòng 221).
                    "login required", "not logged in",
                    "sign in required", "wrong password",
                    "incorrect password", "quota exceeded",
                    "limit exceeded", "server busy", "try again later",
                    "temporarily unavailable", "timed out",
                    "maintenance")):
                return True
    # result/state/outcome="failed"/"error" kèm data vẫn là phản hồi
    # bị máy chủ từ chối, không nhập lượt quét trong đó.
    # pending/processing/partial là phản hồi chưa hoàn tất: nhập phần
    # đã có rồi đẩy mốc là mất phần còn lại.
    pending_values = {
        "pending", "processing", "queued", "inprogress", "in_progress",
        "partial", "partialsuccess", "partial_success",
        "partially_completed", "partiallycompleted",
    }
    for state_key in ("result", "state", "outcome", "success", "ok",
                      "resultstatus", "apistatus"):
        state = lowered.get(state_key)
        if isinstance(state, str) and _dahahi_norm_value(state) in (
                pending_values):
            return True
    for state_key in ("result", "state", "outcome",
                      # Khóa trạng thái máy khác hay gửi (vòng 221).
                      "resultstatus", "apistatus"):
        state = lowered.get(state_key)
        if _dahahi_flag_false(state):
            return True
        if isinstance(state, str) and _dahahi_norm_value(state) in {
            "error", "fail", "failed", "failure",
            "unauthorized", "forbidden", "denied",
            "timeout", "timed_out", "cancelled", "canceled",
        }:
            return True
    # status_text/response_status như status (vòng 221).
    for status_key in ("status", "statustext", "responsestatus"):
        status = lowered.get(status_key)
        if _dahahi_flag_false(status):
            return True
        if isinstance(status, str) and _dahahi_norm_value(status) in {
            "error", "fail", "failed", "failure",
            "unauthorized", "forbidden", "denied", "not_found",
            "not found", "notfound", "timeout", "timed_out",
            "cancelled", "canceled",
        } | pending_values:
            return True
        if isinstance(status, (int, float)) and not isinstance(status, bool) and status >= 400:
            return True
        if isinstance(status, str) and _clean_dahahi_setting_text(status).isdigit() and int(_clean_dahahi_setting_text(status)) >= 400:
            return True
        if isinstance(status, str) and _dahahi_code_error(status):
            return True
    status = lowered.get("status")
    # status dạng chữ kèm mã ("404 Not Found", "500 Internal Server
    # Error", "HTTP 404"): chỉ xét tập từ thì lọt, nhập lượt của
    # phản hồi lỗi rồi đẩy mốc (vòng 176). Mã 2xx ("200 OK") vẫn là
    # thành công qua _dahahi_code_error.
    if isinstance(status, str) and _dahahi_code_error(status):
        return True
    for status_key in ("statuscode", "httpstatus", "responsecode",
                       # Khóa mã HTTP máy khác hay gửi (vòng 221).
                       "httpcode"):
        status_code = lowered.get(status_key)
        if isinstance(status_code, (int, float)) and not isinstance(
                status_code, bool) and status_code >= 400:
            return True
        if isinstance(status_code, str):
            code_text = _clean_dahahi_setting_text(status_code)
            if code_text.isdigit() and int(code_text) >= 400:
                return True
            # Dạng chữ kèm mã như khóa status ("404 Not Found" ở
            # status_code/http_status/response_code, vòng 206).
            if _dahahi_code_error(status_code):
                return True
    return any(
        _dahahi_code_error(lowered.get(key))
        for key in ("code", "resultcode", "result_code", "errorcode",
                    "error_code",
                    # Khóa mã kết quả máy khác hay gửi (vòng 221):
                    # return_code/ret_code/err_code/errno khác 0/2xx
                    # là envelope lỗi như code.
                    "returncode", "retcode", "errcode", "errno")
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
            if isinstance(value, str):
                # Danh sách dạng chuỗi JSON ("[{...}]") một số API cũ
                # trả về (vòng 176): bóc thay vì báo sai dạng rồi bỏ
                # cả lô; chuỗi không phải JSON vẫn là scalar hỏng.
                text = value.strip()
                if text[:1] in ("[", "{"):
                    try:
                        parsed = json.loads(text)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, (list, dict)):
                        value = parsed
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
        # Danh sách dạng dict khóa theo id ({"1001": {...}, "1002":
        # {...}}): một số API trả lượt quét như object khóa theo mã bản
        # ghi thay vì mảng (SePay đã nhận dạng này ở vòng 152 FB3,
        # DAHAHI thì chưa nên đồng bộ báo sai dạng, không nhập lượt
        # nào). Chỉ nhận khi có ít nhất một giá trị dict là bản ghi
        # thật (có mã người + giờ quét); giá trị dict không phải bản
        # ghi đếm vào rác như phần tử lạ trong danh sách; giá trị
        # scalar là metadata (total/...) thì bỏ qua.
        if not saw_list_key:
            dict_values = [
                value for value in data.values()
                if isinstance(value, dict)]
            if dict_values:
                good = [
                    value for value in dict_values
                    if _dahahi_identifier(value)
                    and _dahahi_event_time(value) is not None]
                if good:
                    return good, len(dict_values) - len(good)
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
        # Total kèm đơn vị ("1000 records", vòng 221) là cùng số
        # như total thuần: float() vỡ thành total 0, tưởng đã lấy
        # hết, đẩy mốc mất các trang sau.
        text = re.sub(
            r"\s*(?:records?|items?|entries|rows?|logs?|events?)\s*$",
            "", text, flags=re.IGNORECASE)
        # Total nhóm nghìn kèm thập phân ("1,000.00"/"1.000,50"): chỉ
        # nhóm nghìn thì regex cũ đọc được, kèm đuôi thập phân thì
        # float("1,000.00") vỡ -> total 0, tưởng đã lấy hết, đẩy mốc
        # mất các trang sau. Tách phần nguyên nhóm nghìn với đuôi thập
        # phân rồi mới đổi số (đuôi lẻ thật thì cắt về nguyên như "3.0").
        match = re.fullmatch(
            r"(\d{1,3}(?:[., ']\d{3})+)([.,](\d+))?", text)
        if match:
            # Nhóm nghìn dấu nháy ("1'000", vòng 206) như dấu chấm/phẩy.
            integer = re.sub(r"[., ']", "", match.group(1))
            frac = match.group(3) or ""
            try:
                return max(int(float(
                    integer + ("." + frac if frac else ""))), 0)
            except ValueError:
                return 0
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
    if not isinstance(data, dict) or depth > 10:
        # Sâu hơn 6 tầng (vòng 176) rồi 10 tầng (vòng 191): envelope
        # response/body/result/meta/total 4 tầng từng bị coi là hết
        # trang rồi đẩy mốc qua mất các trang sau; chỉ xét dict dưới
        # khóa envelope nên không chạm vào bản ghi trong danh sách.
        return info
    lowered = {_dahahi_norm_key(key): value for key, value in data.items()}
    for key in ("total", "totalcount", "totalrecords", "totalitems",
                "recordcount", "count", "totalelements", "recordtotal",
                "grandtotal", "totalrows", "rowcount",
                # Tổng số bản ghi máy khác hay gửi (vòng 206).
                "totalrecord", "numrecords", "totalnum",
                "totalrecordcount",
                # Tổng số bản ghi máy khác hay gửi (vòng 221).
                "recordstotal", "itemstotal", "totalentries",
                "entrycount", "totalfound", "totalhits",
                "totalsize"):
        if key in lowered:
            info["total"] = _dahahi_number(lowered[key])
            break
    for key in ("totalpages", "totalpage", "pagecount", "pages",
                "lastpage",
                # Tổng số trang máy khác hay gửi (vòng 206).
                "pagetotal", "numpages", "totalpagecount",
                # Tổng số trang máy khác hay gửi (vòng 221).
                "numberofpages", "pagestotal", "maxpage"):
        if key in lowered:
            info["total_pages"] = _dahahi_number(lowered[key])
            break
    for key in ("hasnext", "hasmore", "hasnextpage", "hasmorepage",
                "more",
                # Cờ còn trang máy khác hay gửi (vòng 206).
                "hasmoredata", "morepages", "hasnextdata",
                # Cờ còn trang máy khác hay gửi (vòng 221).
                "hasmorerecords", "moredata", "morerecords"):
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
    # Cờ "đã là trang cuối" dạng bool: is_last=false/isLastPage=false
    # là còn trang sau; true là hết. "last_page" dạng số vẫn là tổng
    # số trang (đọc ở vòng total_pages), chỉ bool False mới là cờ.
    for key in ("islast", "islastpage", "last", "lastpage",
                # Cờ trang cuối máy khác hay gửi (vòng 221).
                "isfinal", "finalpage"):
        value = lowered.get(key)
        if value is False or (
            isinstance(value, str)
            and _dahahi_norm_value(value) in {"false", "0", "no", "off"}
        ):
            info["has_next"] = True
    # Phân trang cursor/link: chưa biết tham số cursor của máy chủ nên
    # không tự đi theo URL lạ (mang theo Secret Key), nhưng phải coi là
    # chưa lấy hết để không đẩy last_sync qua phần còn lại. Cursor dạng
    # số và links.next dạng {href: ...} (HAL) cũng là còn trang.
    for key in ("next", "nexturl", "nextcursor", "nextpage",
                "nextpageurl", "nextlink", "nexttoken",
                "continuationtoken", "endcursor", "nextpagetoken",
                # Cursor/offset trang sau máy khác hay gửi
                # (vòng 221).
                "nextoffset", "aftercursor", "continuation"):
        value = lowered.get(key)
        if isinstance(value, dict):
            # "next": {"href": "..."} / {"cursor": "..."} / {"page": 2}:
            # dạng dict mà vòng trước chỉ xét chuỗi/số nên tưởng hết
            # trang, đẩy mốc mất phần còn lại.
            nested = {str(k).lower(): v for k, v in value.items()}
            if any(
                (isinstance(nested.get(sub), str)
                 and nested[sub].strip())
                or (isinstance(nested.get(sub), (int, float))
                    and not isinstance(nested.get(sub), bool)
                    and nested[sub] != 0)
                for sub in ("href", "url", "cursor", "token",
                            "page", "next")
            ):
                info["has_next"] = True
            continue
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
                "pager", "paginationinfo", "body",
                # Container phân trang máy khác hay bọc (vòng 206):
                # meta_data/page_meta/paging_info chứa total mà không
                # đi xuống thì tưởng hết trang, đẩy mốc mất trang sau.
                "metadata", "pagemeta", "paginginfo",
                # Container phân trang máy khác hay bọc (vòng 221).
                "pagedata", "paginationdata", "metainfo",
                "navigation"):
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
_DAHAHI_SYNC_LOCK = threading.RLock()

# Khóa file nào (theo đường dẫn) luồng này đang giữ cho đồng bộ DAHAHI:
# flock trên hai file descriptor khác nhau của cùng một tiến trình vẫn
# chặn nhau nên lượt đồng bộ gọi nhập tiếp (cùng luồng) phải vào lại
# được mà không chờ chính mình.
_DAHAHI_CROSS_LOCK_HELD = threading.local()


@contextlib.contextmanager
def _dahahi_sync_file_lock(conn: sqlite3.Connection, timeout: float):
    """Khóa đồng bộ/nhập DAHAHI xuyên tiến trình (file khóa cạnh DB).

    _DAHAHI_SYNC_LOCK chỉ khóa luồng trong một bản app: mở thêm một
    bản QLGym nữa (cổng khác) cùng DB thì đồng bộ tự động ở bản kia và
    nhập tay ở bản này vẫn xen kẽ từng lượt — lượt ra bị rejected
    trước khi lượt vào được nhập, rồi lần sau bỏ qua vì đã có mã sự
    kiện nên lượt ra mất hẳn (vòng 168). Khóa file giữ suốt cả lần
    tải mạng + nhập như RLock trong tiến trình; DB :memory: (không có
    file) thì chỉ khóa trong tiến trình. Không tạo được file khóa thì
    chạy như cũ, không chặn app.
    """
    from .db import cross_process_lock, db_file_for_conn

    db_file = db_file_for_conn(conn)
    if db_file is None:
        yield True
        return
    lock_path = db_file.with_name(db_file.name + ".dahahi-sync.lock")
    held = getattr(_DAHAHI_CROSS_LOCK_HELD, "paths", None)
    if held is None:
        held = _DAHAHI_CROSS_LOCK_HELD.paths = set()
    key = str(lock_path)
    if key in held:
        yield True
        return
    with cross_process_lock(lock_path, timeout=timeout) as acquired:
        if acquired:
            held.add(key)
            try:
                yield True
            finally:
                held.discard(key)
        else:
            yield False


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
        moment = None
    if moment is not None and moment.tzinfo is not None:
        return moment
    # Moc sua tay dang bien the (AM/PM dinh/gio cham/ordinal/IANA/
    # gio Viet) doc nhu su kien: tra rac thi dong bo lay lai tu hom
    # qua mai, moc khong bao gio tien (vong 229).
    return _parse_event_datetime(text)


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
    if text.startswith("//"):
        # Domain lưu cũ scheme-relative (vòng 196 chỉ canonical khi
        # nhập mới): prepend https:// thành https:////... không gọi
        # được máy quét (vòng 211).
        return f"https:{text}"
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
        # Khóa file giữ thêm phía hai tiến trình như nhập tay: đồng bộ
        # tự động ở bản app kia đang tải mạng mà bản này nhập tay chen
        # vào thì hai lô vẫn xen kẽ từng lượt (vòng 168). Không chờ như
        # nhập tay: vòng poll tự động cứ 30 giây thử lại.
        with _dahahi_sync_file_lock(conn, timeout=0) as acquired:
            if not acquired:
                raise GymError("Đang đồng bộ DAHAHI, thử lại sau")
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
                # Đóng cửa chen vào lúc đang tải mạng: đồng bộ đã xong
                # thì trả kết quả, nhưng không ghi nhật ký sau đóng cửa
                # (allow_closing từng ghi audit sau sao lưu đóng cửa).
                try:
                    with _write_txn(conn):
                        if still_authorized is not None and not still_authorized():
                            raise PermissionError("Chưa đăng nhập")
                        audit(conn, user_id, "sync_dahahi",
                              f"Đồng bộ DAHAHI thủ công: {result.get('total', 0)} lượt, "
                              f"{result.get('rejected', 0)} lỗi")
                except GymError:
                    pass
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
    if not _role_restricted(role):
        return members
    return [_strip_trainer_member(m) for m in members]


def strip_member_detail_financials(detail: dict, role: str) -> dict:
    """PT mở hồ sơ chỉ xem lịch tập, không xem được hóa đơn/thanh toán/bán hàng."""
    if not _role_restricted(role):
        return detail
    out = dict(detail)
    out["invoices"] = []
    out["payments"] = []
    out["sales"] = []
    out["day_tickets"] = []
    out["member"] = _strip_trainer_member(dict(detail.get("member") or {}))
    return out


def strip_dashboard_financials(dashboard_data: dict, role: str) -> dict:
    """PT không xem tài chính: tổng quan trả về doanh thu bằng 0 với vai trò PT."""
    if not _role_restricted(role):
        return dashboard_data
    out = dict(dashboard_data)
    for key in ("revenue_today_vnd", "revenue_month_vnd", "revenue_year_vnd",
                "revenue_day_ticket_today_vnd",
                "revenue_day_ticket_month_vnd",
                "revenue_day_ticket_year_vnd"):
        out[key] = 0
    # Thẻ tồn kho giao diện đã ẩn với PT và chuông PT không có mục tồn
    # kho: API cũng không trả tên/tồn sản phẩm cho PT.
    out["low_stock_products"] = []
    for key in ("expiring_soon", "trials", "birthdays"):
        out[key] = [
            {**item, "phone": ""} for item in dashboard_data.get(key, [])
        ]
    # Ngày sinh nhật trên tổng quan là ngày sinh (tháng/ngày) mà hồ sơ
    # PT đã che birth_date: PT chỉ cần biết còn mấy ngày, không cần
    # ngày sinh của hội viên (vòng 222).
    out["birthdays"] = [
        {**item, "birthday": ""} for item in out.get("birthdays", [])]
    return out


def strip_trainer_financials(trainers: list[dict], role: str) -> list[dict]:
    """PT xem lịch dạy nhưng không xem hoa hồng của mình hay PT khác."""
    if not _role_restricted(role):
        return trainers
    return [{**t, "commission_percent": 0, "commission_total_vnd": 0} for t in trainers]


def strip_pt_session_financials(sessions: list[dict], role: str) -> list[dict]:
    if not _role_restricted(role):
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
    # Chỉ trả trường nhật ký đã biết: cột thừa đời cũ trong
    # audit_logs không lọt nguyên văn qua API vì SELECT a.*.
    rows = [{
        key: row.get(key)
        for key in ("id", "user_id", "action", "detail",
                    "created_at", "username")
    } for row in rows]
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
    start = _member_date_value(subscription.get("frozen_from"))
    end = _member_date_value(subscription.get("frozen_until"))
    if start is None and subscription.get("frozen_from") \
            and end is not None and end >= today():
        # frozen_from rác + frozen_until tương lai là cửa sổ đang
        # chạy như _subscription_frozen_on xét: không nhận thì ngày
        # bảo lưu tính là ngày đã dùng và mở bảo lưu không được.
        start = today()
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
        # Ngày rác đời cũ không chặn hủy/đổi gói như delete_plan vòng 81
        # (CJ5): gói không đọc được hạn thì coi như đã hết hạn — hủy
        # không hoàn tiền, đổi không trừ credit — thay vì báo lỗi chung
        # làm gói kẹt vĩnh viễn (không hủy/đổi/chuyển được).
        return net_price, 0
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


def _shift_queued_freeze_windows(
        conn: sqlite3.Connection, row: dict, old_start: date,
        delta_days: int) -> None:
    """Gói xếp hàng bị dời ngày thì cửa sổ bảo lưu tương lai của chính
    nó dời cùng số ngày: cửa sổ đứng yên là bảo lưu rơi ra trước kỳ
    gói hoặc vào giữa kỳ khác, check-in bị chặn sai ngày. Chỉ dời
    cửa sổ bắt đầu từ ngày bắt đầu cũ của gói (kỳ xếp hàng), cửa sổ
    đã qua là nghỉ có phép thật giữ nguyên."""
    if not delta_days:
        return
    subscription_id = _safe_id_or_none(row.get("id")) or 0
    if not subscription_id:
        return

    def shifted(start: date, end: date) -> tuple[date, date]:
        try:
            return (start + timedelta(days=delta_days),
                    end + timedelta(days=delta_days))
        except OverflowError as exc:
            raise GymError("Thời hạn gói tập không hợp lệ") from exc

    column_from = _member_date_value(row.get("frozen_from"))
    column_until = _member_date_value(row.get("frozen_until"))
    if column_from is not None and column_until is not None \
            and column_from >= old_start:
        new_from, new_until = shifted(column_from, column_until)
        conn.execute(
            "UPDATE subscriptions SET frozen_from = ?, frozen_until = ?"
            " WHERE id = ?",
            (new_from.isoformat(), new_until.isoformat(), subscription_id))
    for freeze_row in conn.execute(
            "SELECT * FROM subscription_freezes").fetchall():
        if _safe_id_or_none(freeze_row["subscription_id"]) != subscription_id:
            continue
        start = _member_date_value(freeze_row["frozen_from"])
        end = _member_date_value(freeze_row["frozen_until"])
        if start is None or end is None or start < old_start:
            continue
        new_from, new_until = shifted(start, end)
        conn.execute(
            "UPDATE subscription_freezes SET frozen_from = ?,"
            " frozen_until = ? WHERE id = ?",
            (new_from.isoformat(), new_until.isoformat(),
             _safe_id_or_none(freeze_row["id"]) or 0))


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
        _shift_queued_freeze_windows(conn, row, start, delta)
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
            _shift_queued_freeze_windows(conn, row, start, -back)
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
        # Kéo về không đẩy ngày bắt đầu xuống quá khứ: gói xếp hàng
        # mua trong lúc bảo lưu dài mà về đúng vị trí gốc (trước hôm
        # nay) thì hết hạn ngay, mất cả gói đã trả tiền. Kẹp ở hôm nay
        # thì gói bắt đầu tập được ngay từ hôm nay, giữ đủ thời lượng.
        # Mở bảo lưu không chạm kẹp này (gói sau luôn bắt đầu sau hôm
        # nay) nên hành vi mở bảo lưu giữ nguyên.
        if back:
            back = min(back, max((start - today()).days, 0))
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
            _shift_queued_freeze_windows(conn, row, start, -back)
            # Hạn thu đã dời theo lúc bảo lưu thì dời ngược cùng số ngày
            # (giữ khoảng ân hạn sau ngày bắt đầu); hóa đơn quá hạn từ
            # trước (due trước ngày bắt đầu cũ) giữ nguyên.
            _shift_invoice_due(conn, row["id"], -back, start)
        prev_end = end
        prev_back = back if chain else 0


def _frozen_chain_pullback_days(
        conn: sqlite3.Connection, subscription: dict, old_end: date) -> int:
    """Số ngày kéo chuỗi xếp hàng về khi hủy/chuyển gói đang bảo lưu.

    Chỉ truyền số ngày còn lại của cửa sổ thì chuỗi chỉ về được bấy
    nhiêu: bảo lưu 14 ngày từ 10 ngày trước, hủy lúc còn 4 ngày thì
    gói xếp hàng vẫn trễ 10 ngày so với vị trí gốc. Ngân sách kéo về
    phải là toàn bộ độ dời chuỗi đã chịu vì gói này: độ dài cửa sổ
    bảo lưu hiện tại, phần hạn kéo dài ròng do bảo lưu (gồm cả các
    đợt bảo lưu–mở sớm trước đó), và độ dời đã ghi của gói xếp hàng
    đầu tiên (gồm cả bảo lưu của gói trước đã đổi sang gói này).
    """
    window = _current_freeze_window(subscription, conn)
    window_days = (
        (window[1] - window[0]).days + 1 if window is not None else 0)
    extension = 0
    try:
        plan = get_plan(conn, int(subscription["plan_id"]))
        months = _parse_int(
            plan.get("duration_months"), "Thời hạn gói tập không hợp lệ")
        bonus = min(
            _safe_nonnegative_int(subscription.get("bonus_days_applied"))
            + _safe_nonnegative_int(
                subscription.get("manual_bonus_days")),
            3650 + 365)
        natural_end = _subscription_end_or_error(
            parse_date(subscription["start_date"]), months, bonus)
        extension = max(
            (parse_date(subscription["end_date"]) - natural_end).days, 0)
    except GymError:
        extension = 0
    first_shift = 0
    expected_start = old_end + timedelta(days=1)
    queued = sorted(
        (item for item in _subscription_rows(
            conn, {int(subscription["member_id"])})
         if item["id"] != int(subscription["id"])
         and item["status"] == "active"
         and (_safe_parse_date(item.get("start_date")) or date.min)
         >= expected_start
         and _safe_parse_date(item.get("end_date")) is not None),
        key=lambda item: (
            _safe_parse_date(item["start_date"]), item["id"]))
    if queued:
        first_shift = _safe_queue_shift(queued[0].get("queue_shift_days"))
    return max(window_days, extension, first_shift)


def _current_freeze_window(
        subscription: dict,
        conn: sqlite3.Connection | None = None) -> tuple[date, date] | None:
    """Cửa sổ bảo lưu thật sự phủ hôm nay, gồm cả cửa sổ chỉ còn nằm
    trong lịch sử subscription_freezes (cột trên gói bị mất/ghi đè):
    trạng thái/check-in đã xét lịch sử nên mở/bảo lưu tiếp/hủy/chuyển
    cũng phải xét cùng một nguồn, không thì bảo lưu cộng hạn hai lần
    hoặc không mở được. Ngày rác/tương lai chưa bắt đầu không tính."""
    candidates: list[tuple[date, date]] = []
    frozen_until = _member_date_value(subscription.get("frozen_until"))
    if frozen_until is not None and frozen_until >= today():
        frozen_from_raw = subscription.get("frozen_from")
        frozen_from = (
            _member_date_value(frozen_from_raw)
            if frozen_from_raw else today())
        if frozen_from is None:
            # frozen_from rác + frozen_until tương lai: check-in đã
            # coi đang bảo lưu (_subscription_frozen_on) nên mở bảo
            # lưu/bảo lưu tiếp/hủy/đổi/chuyển phải nhận cùng cửa sổ,
            # không thì bảo lưu tiếp cộng hạn lần hai. Ngày bắt đầu
            # không đọc được thì tính cửa sổ từ hôm nay.
            frozen_from = today()
        if frozen_from <= today():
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
    start = _member_date_value(frozen_from)
    end = _member_date_value(frozen_until)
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
    sử cũng kết thúc hôm qua như cột frozen_until trên subscriptions.

    Nhiều cửa sổ chồng nhau cùng phủ hôm nay (dữ liệu đời cũ) phải
    đóng tất cả: chỉ đóng một cửa sổ thì gói vẫn đang bảo lưu sau khi
    đã mở/đổi/hủy, mở tiếp trừ hạn lần hai."""
    for row in conn.execute("SELECT * FROM subscription_freezes").fetchall():
        if _safe_id_or_none(row["subscription_id"]) != subscription_id:
            continue
        start = _member_date_value(row["frozen_from"])
        end = _member_date_value(row["frozen_until"])
        if start is not None and end is not None and start <= today() <= end:
            conn.execute(
                "UPDATE subscription_freezes SET frozen_until = ?"
                " WHERE id = ?",
                (new_until, _safe_id_or_none(row["id"]) or 0),
            )

def _excused_freeze_windows(
        subscriptions: list[dict],
        freeze_intervals: list[tuple[int | None, date, date]],
) -> list[tuple[date, date]]:
    """Ngày bảo lưu thật sự là nghỉ có phép của hội viên (vòng 195):
    bảo lưu của một gói phụ/đã hủy trong lúc gói khác vẫn tập được
    không trừ ngày vắng at-risk và không giữ streak — hôm đó hội
    viên vẫn tập được mà không tới. Chỉ ngày không còn gói active
    nào phủ + còn buổi + không bảo lưu mới là nghỉ có phép; bảo lưu
    đời cũ không còn gói phủ nào vẫn tính như trước."""
    intervals = [(sid, start, end) for sid, start, end in freeze_intervals
                 if start is not None and end is not None and end >= start]
    if not intervals:
        return []
    by_subscription: dict[int, list[tuple[date, date]]] = {}
    for sid, start, end in intervals:
        if sid:
            by_subscription.setdefault(sid, []).append((start, end))
    covering = []
    points: set[date] = set()
    for _sid, start, end in intervals:
        points.add(start)
        if end < date.max:
            points.add(end + timedelta(days=1))
    for item in subscriptions:
        start = _member_date_value(item.get("start_date"))
        end = _member_date_value(item.get("end_date"))
        if item.get("status") != "active" or start is None \
                or end is None or end < start:
            continue
        total, used = _safe_sessions(item)
        if total is not None and used >= total:
            continue
        covering.append((item, start, end))
        points.add(start)
        if end < date.max:
            points.add(end + timedelta(days=1))
        for f_start, f_end in by_subscription.get(item.get("id") or 0, []):
            points.add(f_start)
            if f_end < date.max:
                points.add(f_end + timedelta(days=1))
        col_start = _member_date_value(item.get("frozen_from"))
        col_end = _member_date_value(item.get("frozen_until"))
        if col_start is not None and col_end is not None \
                and col_end >= col_start:
            points.add(col_start)
            if col_end < date.max:
                points.add(col_end + timedelta(days=1))

    def _usable_on(day: date) -> bool:
        for item, start, end in covering:
            if not (start <= day <= end):
                continue
            if any(s <= day <= e for s, e in
                   by_subscription.get(item.get("id") or 0, [])):
                continue
            col_start = _member_date_value(item.get("frozen_from"))
            col_end = _member_date_value(item.get("frozen_until"))
            if col_end is not None and col_end >= day and (
                    col_start is None or col_start <= day):
                continue
            return True
        return False

    excused: list[tuple[date, date]] = []
    ordered = sorted(points)
    for index, seg_start in enumerate(ordered):
        seg_end = (ordered[index + 1] - timedelta(days=1)
                   if index + 1 < len(ordered) else seg_start)
        # Đoạn cuối không có điểm đóng: chỉ xét tới hết bảo lưu.
        freeze_ends = [end for _sid, start, end in intervals
                       if start <= seg_start <= end]
        if not freeze_ends:
            continue
        seg_end = min(seg_end, max(freeze_ends))
        if seg_end < seg_start or _usable_on(seg_start):
            continue
        if excused and seg_start <= excused[-1][1] + timedelta(days=1):
            excused[-1] = (excused[-1][0], max(excused[-1][1], seg_end))
        else:
            excused.append((seg_start, seg_end))
    return excused


def _freeze_history_owner(
        row: dict, subscription_owners: dict[int, int]) -> int | None:
    """Chủ cửa sổ lịch sử bảo lưu: member_id hợp lệ giữ nguyên (cửa sổ
    quá khứ của người bán sau chuyển nhượng thuộc người bán), chỉ khi
    member_id rác/0 mới suy từ chủ hiện tại của gói (vòng 210) — bỏ
    qua thì ngày nghỉ có phép mất khỏi streak/at-risk dù gói vẫn bị
    coi đang bảo lưu theo subscription_id."""
    member_id = _safe_id_or_none(row.get("member_id"))
    if member_id:
        return member_id
    subscription_id = _safe_id_or_none(row.get("subscription_id"))
    return subscription_owners.get(subscription_id or 0)


def _subscription_owner_map(conn: sqlite3.Connection) -> dict[int, int]:
    owners: dict[int, int] = {}
    for row in conn.execute(
            "SELECT id, member_id FROM subscriptions").fetchall():
        subscription_id = _safe_id_or_none(row["id"])
        member_id = _safe_id_or_none(row["member_id"])
        if subscription_id and member_id:
            owners[subscription_id] = member_id
    return owners


def _freeze_windows(conn: sqlite3.Connection, member_ids: list[int]) -> dict[int, list[tuple[date, date]]]:
    """Cửa sổ nghỉ có phép của các hội viên: lịch sử + cột cũ trên gói
    (dữ liệu trước vòng 34 chưa kịp backfill), chỉ ngày không còn gói
    nào tập được (vòng 195)."""
    if not member_ids:
        return {}
    wanted = set(member_ids)
    intervals: dict[int, list[tuple[int | None, date, date]]] = {}
    subscription_owners = _subscription_owner_map(conn)
    for row in conn.execute(
            "SELECT subscription_id, member_id, frozen_from, frozen_until"
            " FROM subscription_freezes").fetchall():
        member_id = _freeze_history_owner(
            dict(row), subscription_owners) or 0
        start = _member_date_value(row["frozen_from"])
        end = _member_date_value(row["frozen_until"])
        if member_id in wanted and start and end and end >= start:
            intervals.setdefault(member_id, []).append(
                (_safe_id_or_none(row["subscription_id"]), start, end))
    subscriptions_by_member: dict[int, list[dict]] = {}
    for item in _subscription_rows(conn, wanted):
        subscriptions_by_member.setdefault(item["member_id"], []).append(item)
        start = _member_date_value(item.get("frozen_from"))
        end = _member_date_value(item.get("frozen_until"))
        if start is None and item.get("frozen_from") \
                and end is not None and end >= today():
            # frozen_from rác + frozen_until tương lai là cửa sổ đang
            # chạy như check-in/mở bảo lưu xét (vòng 201).
            start = today()
        if start and end and end >= start:
            intervals.setdefault(item["member_id"], []).append(
                (item.get("id"), start, end))
    result: dict[int, list[tuple[date, date]]] = {}
    for member_id, items in intervals.items():
        windows = _excused_freeze_windows(
            subscriptions_by_member.get(member_id, []), items)
        if windows:
            result[member_id] = windows
    return result

def _reason_text(payload: dict) -> str:
    # Đo độ dài sau NFKC như ghi chú thu tiền: ligature nở qua trần
    # 1000 vẫn lọt nếu đo gốc. Dấu Mn vô hình lược như danh mục chi
    # vòng 204; lý do chỉ dấu tổ hợp là lý do trống giả, chặn như
    # ghi chú hội viên vòng 215 thay vì lưu dòng vô hình vào nhật
    # ký/hoàn tiền (vòng 216).
    # Filler vô hình trong lý do là khoảng trắng, lý do chỉ filler
    # là lý do trống: giữ nguyên thì nhật ký/hoàn tiền hiện dòng
    # trống giả (vòng 231).
    reason = _strip_invisible_mn(unicodedata.normalize(
        "NFKC", "".join(
            ch if ch not in _FILLER_MARKS else " "
            for ch in _text_value(
                payload.get("reason", ""), "Lý do")))).strip()
    # Kiểm ký tự điều khiển trước khi gộp khoảng trắng: xuống dòng
    # trong lý do vẫn chặn như vòng 68, không lặng lẽ thành dấu cách.
    _validate_money_text(reason, "Lý do")
    reason = re.sub(r" +", " ", reason)
    if len(reason) > 1000:
        raise GymError("Lý do không hợp lệ")
    _validate_money_text(reason, "Lý do")
    if reason and not any(
            ch.isalnum() or unicodedata.category(ch).startswith("S")
            for ch in reason):
        raise GymError("Lý do không hợp lệ")
    return reason


@_serialized
def freeze_subscription(conn: sqlite3.Connection, subscription_id: int, payload: dict, user_id: int | None = None) -> dict:
    payload = _canonical_payload(
        payload, ("days", "reason"), {
            "freeze_days": "days", "so_ngay_bao_luu": "days",
            "so_ngay": "days", "ngay_bao_luu": "days",
            "duration_days": "days",
            "ly_do": "reason", "ly_do_bao_luu": "reason"})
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
    days = _unit_int(payload.get("days", 0) or 0, _DAY_UNITS,
                     "Số ngày bảo lưu không hợp lệ")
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
    payload = _canonical_payload(payload, ("reason",), aliases={
        "ly_do": "reason", "ly_do_huy": "reason"})
    reason = _reason_text(payload)
    subscription = get_subscription(conn, subscription_id)
    if subscription["status"] in {"cancelled", "changed"}:
        raise GymError("Gói đã kết thúc")
    # Lượt quên check-out hôm trước đóng cuối ngày hôm qua, không ghi giờ
    # ra là lúc hủy hôm nay; lượt đang trong phòng thật vẫn đóng ngay.
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    # Đóng mọi lượt mở thuộc gói (dữ liệu cũ có thể sót nhiều lượt):
    # chỉ đóng lượt mới nhất thì lượt còn lại giữ người trong phòng
    # và chặn check-in sau dù gói đã hủy. Lượt mở theo chuỗi đổi gói:
    # hội viên check-in dưới gói cũ rồi đổi gói thì lượt vẫn mang mã
    # gói cũ, hủy gói mới mà chỉ đóng lượt mang mã gói mới thì người
    # vẫn kẹt trong phòng.
    chain_ids = _changed_chain_ids(conn, subscription)
    open_rows = [
        row for chain_id in chain_ids
        for row in _due_open_checkins(
            conn, int(subscription["member_id"]), chain_id)]
    for open_row in sorted(
            open_rows,
            key=lambda item: _safe_id_or_none(item.get("id")) or 0):
        check_out(
            conn, int(_safe_id_or_none(open_row.get("id")) or 0),
            commit=False)
    invoices = _invoices_for_subscriptions(conn, [subscription_id])
    invoice = max(invoices, key=lambda item: item["id"], default=None)
    refund_amount = 0
    if invoice is not None:
        # Hóa đơn hiện tại đã hủy (dữ liệu cũ sửa tay, vì trong app chỉ
        # chính cancel_subscription đặt hóa đơn cancelled và cùng lúc
        # đặt gói cancelled) không có nghĩa là cả chuỗi đã quyết toán:
        # vòng lặp dưới đã tự chặn hoàn lần hai trên chính hóa đơn đó
        # (refund_part = 0 khi cancelled, nợ = 0), nên vẫn chạy tiếp
        # để hoàn phần chưa dùng từ các hóa đơn chuỗi còn giữ tiền đã
        # trả; bỏ điều kiện này thì tiền ở hóa đơn cũ không bị kẹt.
        # Chuỗi đổi gói: gói hiện tại + các gói cũ status changed mà nó
        # thay thế. Credit gói cũ nằm trong discount_vnd hóa đơn mới nên
        # hủy gói mới mà chỉ hoàn tiền đã trả trên hóa đơn mới là mất
        # phần credit đã trả ở hóa đơn cũ; ngược lại hoàn cả credit khi
        # hóa đơn cũ chưa trả là chi tiền mặt chưa từng thu.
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
        # độ trễ bảo lưu vĩnh viễn sau khi gói hiện tại đã hủy. Ngân
        # sách kéo về là toàn bộ độ dời chuỗi đã chịu (xem
        # _frozen_chain_pullback_days), không phải chỉ số ngày còn lại
        # của cửa sổ: bảo lưu 14 ngày từ 10 ngày trước, hủy lúc còn 4
        # ngày thì chuỗi phải về đủ 14 ngày, không trễ 10 ngày.
        _shift_contiguous_queued_back(
            conn, int(subscription["member_id"]), int(subscription_id),
            parse_date(subscription["end_date"]),
            _frozen_chain_pullback_days(
                conn, subscription, parse_date(subscription["end_date"])),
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
    payload = _canonical_payload(
        payload, ("to_member_id",),
        {"target_member_id": "to_member_id",
         "receiver_member_id": "to_member_id",
         "hoi_vien_nhan_id": "to_member_id",
         "ma_hoi_vien_nhan": "to_member_id",
         "nguoi_nhan_id": "to_member_id",
         "to_member": "to_member_id"})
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
    # Lượt mở theo chuỗi đổi gói: hội viên check-in dưới gói cũ rồi
    # đổi gói thì lượt vẫn mang mã gói cũ, chỉ xét mã gói chuyển thì
    # chuyển nhượng lọt khi người đang trong phòng.
    close_stale_open_checkin(conn, int(subscription["member_id"]))
    chain_ids = _changed_chain_ids(conn, subscription)
    if any(
            _due_open_checkins(
                conn, int(subscription["member_id"]), chain_id)
            for chain_id in chain_ids):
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
        # Ngân sách kéo về là toàn bộ độ dời chuỗi đã chịu (xem
        # _frozen_chain_pullback_days), không phải chỉ số ngày còn lại
        # của cửa sổ — như hủy gói đang bảo lưu.
        _shift_contiguous_queued_back(
            conn,
            int(subscription["member_id"]),
            int(subscription["id"]),
            parse_date(subscription["end_date"]),
            _frozen_chain_pullback_days(
                conn, subscription, parse_date(subscription["end_date"])),
        )
    if queue_shift:
        # Gói xếp hàng quay về ngày gốc thì cửa sổ bảo lưu tương lai
        # của nó cũng quay về cùng số ngày, không đứng yên ở vị trí
        # đã bị bảo lưu của người bán dời ra.
        _shift_queued_freeze_windows(
            conn, subscription,
            parse_date(subscription["start_date"]), -queue_shift)
        subscription = get_subscription(conn, subscription_id)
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
            # Dòng lịch sử chèn lúc app đang chạy có thể ở dạng tên tháng
            # ("11 Dec 2026"): _safe_parse_date không đọc được nên cửa
            # sổ bị bỏ qua, người bán giữ ngày nghỉ có phép còn người
            # mua mất ngày bảo lưu — đọc bằng _member_date_value như
            # _freeze_windows/_close_freeze_window.
            _member_date_value(row.get("frozen_from")) or date.max,
            _safe_id_or_none(row.get("id")) or 0))
    for row in freeze_rows:
        window_from = _member_date_value(row.get("frozen_from"))
        window_until = _member_date_value(row.get("frozen_until"))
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
    for invoice in _invoices_for_subscriptions(conn, chain_ids):
        conn.execute(
            "UPDATE invoices SET member_id = ? WHERE id = ?",
            (target_id, invoice["id"]),
        )
    if target.get("member_kind") == "lead":
        _convert_lead_to_member(conn, target_id, "")
    audit(conn, user_id, "transfer_subscription", f"Gói #{subscription_id} chuyển từ hội viên {subscription['member_id']} sang {target_id}")
    result = get_subscription(conn, subscription_id)
    conn.commit()
    return result


def _expense_values(payload: dict) -> tuple[str, str, int, str]:
    # Khóa biến thể amountVnd/spentOn bị bỏ qua lặng lẽ thì chi phí
    # báo lỗi oan hoặc ghi ngày hôm nay thay ngày đã gửi (vòng 144).
    payload = _canonical_payload(
        payload, ("category", "note", "amount_vnd", "spent_on"))
    category = _text_value(payload.get("category", ""), "Danh mục chi phí")
    note = _text_value(payload.get("note", ""), "Ghi chú")
    # Danh mục gộp khoảng trắng + chuẩn hóa tương thích như tên sản
    # phẩm: "Điện   nước"/toàn giác và "Điện nước" là một khoản chi,
    # để nguyên thì bảng chi phí hiện hai dòng trông giống hệt nhau.
    # Kiểm tra ký tự điều khiển TRƯỚC khi gộp khoảng trắng, không thì
    # xuống dòng bị gộp thành khoảng trắng và lọt qua kiểm tra.
    _validate_money_text(category, "Danh mục chi phí")
    # Dấu Mn vô hình (variation selector/combining grapheme joiner)
    # không bị _validate_money_text chặn như Cf: lược để danh mục
    # chèn dấu không hiện dòng giống hệt bản thường (vòng 204).
    category = " ".join(_strip_invisible_marks(
        unicodedata.normalize("NFKC", category)).split())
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
    # Ngày chi dạng Việt/tên tháng/kèm giờ thật là cùng ngày với ISO
    # như dữ liệu cũ đã chuẩn hóa: chỉ nhận ISO thì nhập tay
    # 09/12/2026 bị từ chối oan (vòng 144). Thiếu ngày vẫn hôm nay.
    raw_spent_on = payload.get("spent_on")
    if raw_spent_on is None or (
            isinstance(raw_spent_on, str) and not raw_spent_on.strip()):
        spent_on_date = today()
    else:
        spent_on_date = _member_date_value(raw_spent_on)
        if spent_on_date is None:
            raise GymError("Ngày tháng không hợp lệ")
    if spent_on_date < date(2000, 1, 1):
        # Gõ nhầm năm (0206 thay 2026) cũng biến mất khỏi báo cáo kỳ hiện
        # tại như ngày tương lai; chi phí thật của phòng không cũ vậy.
        raise GymError("Ngày chi không hợp lệ")
    if spent_on_date > today():
        # Gõ nhầm năm (2027 thay 2026) thì chi phí biến mất khỏi báo cáo kỳ
        # hiện tại, lợi nhuận hiện thừa mà không ai biết. Chi phí đã chi
        # thật không nằm ở tương lai.
        raise GymError("Ngày chi không được ở tương lai")
    return spent_on_date.isoformat(), category, amount, note


@_serialized
def create_expense(conn: sqlite3.Connection, payload: dict, user_id: int | None = None) -> dict:
    spent_on, category, amount, note = _expense_values(payload)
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


@_serialized
def update_expense(conn: sqlite3.Connection, expense_id: int,
                   payload: dict, user_id: int | None = None) -> dict:
    """Sửa chi phí gõ sai tại chỗ (chỉ admin qua route): cùng kiểm
    tra như tạo mới, nhật ký ghi cả giá trị cũ và mới."""
    expense_id = _parse_int(expense_id, "Không tìm thấy chi phí")
    row = conn.execute("SELECT * FROM expenses WHERE id = ?",
                       (expense_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy chi phí")
    old = _normalize_expense_data(dict(row))
    spent_on, category, amount, note = _expense_values(payload)
    conn.execute(
        "UPDATE expenses SET spent_on = ?, category = ?, "
        "amount_vnd = ?, note = ? WHERE id = ?",
        (spent_on, category, amount, note, expense_id))
    audit(conn, user_id, "update_expense",
          f"Chi phí #{expense_id} {old['category']}: "
          f"{old['amount_vnd']:,}đ ngày {old['spent_on']} -> "
          f"{category}: {amount:,}đ ngày {spent_on}".replace(",", "."))
    result = _normalize_expense_data(dict(conn.execute(
        "SELECT * FROM expenses WHERE id = ?",
        (expense_id,)).fetchone()))
    conn.commit()
    return result


def list_expenses(conn: sqlite3.Connection, date_from: str = "", date_to: str = "") -> list[dict]:
    # Lọc một phía cũng phải có tác dụng: trước đây thiếu một đầu là trả
    # toàn bộ chi phí, bảng chi phí trong báo cáo hiện cả kỳ khác.
    # Lọc kỳ dạng Việt/tên tháng như ngày chi nhập mới (vòng 144):
    # parse_date chỉ ISO thì lọc 01/12/2026 báo lỗi oan.
    start = _member_date_value(date_from) if date_from else None
    end = _member_date_value(date_to) if date_to else None
    if (date_from and start is None) or (date_to and end is None):
        raise GymError("Ngày tháng không hợp lệ")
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
    # Kỳ báo cáo dạng Việt/tên tháng/kèm giờ thật như lọc chi phí/
    # điểm danh: parse_date chỉ ISO thì lọc 01/12/2026 báo lỗi oan.
    start = _member_date_value(date_from) if date_from else today().replace(day=1)
    end = _member_date_value(date_to) if date_to else today()
    if start is None or end is None:
        raise GymError("Ngày tháng không hợp lệ")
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
        _safe_id_or_none(row["id"]): _clean_member_label(row["name"])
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
            "Vé ngày" if invoice.get("invoice_kind") == "day_ticket"
            else _clean_member_label(subscription.get("plan_name_snapshot"))
            or plan_names.get(subscription.get("plan_id") or 0)
            or "Không rõ gói")
        # Cùng tên gói mà chỉ khác hoa/thường (dữ liệu đời cũ) là
        # một dòng doanh thu, không tách hai dòng: doanh thu theo
        # gói gộp theo tên gói (vòng 60: hai gói khác nhau cùng tên
        # snapshot cũng là một dòng), nên khóa gộp là tên đã hạ chữ.
        bucket = by_plan_map.setdefault(plan_name.casefold(), {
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
        if not event["amount_vnd"]:
            # Phiếu thu 0đ/âm đời cũ (số tiền kẹp về 0) không phải một
            # giao dịch theo phương thức (vòng 210).
            continue
        method = _canonical_method(event.get("method"))
        method = _clean_visible_text(method) or "Không rõ"
        # Phương thức rác đời cũ chỉ khác hoa/thường (Momo/MOMO) là
        # một dòng như tên gói vòng 165, nhãn giữ dạng gặp đầu tiên.
        bucket = by_method_map.setdefault(
            method.casefold(),
            {"method": method, "total_count": 0, "total_vnd": 0})
        bucket["total_count"] += 1
        bucket["total_vnd"] += event["amount_vnd"]
    # Doanh thu POS cũng là doanh thu theo phương thức: chỉ đếm tiền
    # thu hội viên thì cộng các dòng by_method không ra tổng doanh
    # thu (trừ hoàn tiền) khi có bán hàng. Xét giống _pos_revenue_vnd
    # (kỳ + cutoff + phương thức/giờ biến thể) để tổng by_method =
    # doanh thu + hoàn tiền; hoàn tiền không có phương thức nên
    # không trừ vào dòng nào (vòng 174).
    for row in conn.execute(
            "SELECT total_vnd, method, created_at FROM sales"):
        moment = _stored_moment_or_date(row["created_at"])
        event = {
            "amount_vnd": _legacy_stored_int(row["total_vnd"]),
            "method": row["method"],
            "moment": moment,
            "local_day": (
                moment.astimezone().date() if moment is not None else None),
        }
        if not _event_in_period(event, start, end, cutoff_moment) \
                or not event["amount_vnd"]:
            continue
        method = _clean_visible_text(
            _canonical_method(event.get("method"))) or "Không rõ"
        # Phương thức rác đời cũ chỉ khác hoa/thường (Momo/MOMO) là
        # một dòng như tên gói vòng 165, nhãn giữ dạng gặp đầu tiên.
        bucket = by_method_map.setdefault(
            method.casefold(),
            {"method": method, "total_count": 0, "total_vnd": 0})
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
        # Khách vé ngày chưa đăng ký gói không là hội viên mới; chuyển
        # thành hội viên thì tính từ ngày chuyển đổi.
        if _is_lead_values(
                item.get("member_kind"), item.get("converted_at")):
            continue
        created_moment = _stored_moment_or_date(
            item.get("converted_at") or item.get("created_at"))
        if not _soft_deleted(item.get("deleted_at")) \
                and created_moment is not None \
                and start <= created_moment.astimezone().date() <= end \
                and (cutoff_moment is None
                     or created_moment <= cutoff_moment):
            new_members += 1
    peak_map: dict[int, int] = {}
    checkin_total = 0
    inside_member_ids: set[int] = set()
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
        member = members_by_id.get(member_id) if member_id else None
        # Lượt của hội viên đã xóa/không tồn tại không vào lượt vào/
        # giờ cao điểm báo cáo, khớp lượt vào hôm nay tổng quan
        # (vòng 90/135); tiền của họ vẫn là doanh thu thật.
        if member is None or _soft_deleted(member.get("deleted_at")):
            continue
        previous = last_checkin_by_member.get(member_id)
        if previous is None or moment > previous:
            last_checkin_by_member[member_id] = moment
        if _is_open_checkout(item.get("checkout_at")):
            # Hai lượt mở đời cũ của cùng một người vẫn là một người
            # trong phòng (vòng 210), khớp tổng quan.
            inside_member_ids.add(member_id)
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
    intervals_by_member: dict[
        int, list[tuple[int | None, date, date]]] = {}
    subscription_owners = {
        item["id"]: item["member_id"] for item in subscriptions
        if item.get("id") and item.get("member_id")}
    for row in freeze_history:
        # Lịch sử bảo lưu tên tháng/kèm giờ thật như cửa sổ trên gói:
        # _safe_parse_date không đọc tên tháng nên người đang bảo lưu
        # vẫn lên at-risk và ngày nghỉ có phép không được trừ.
        frozen_from = _member_date_value(row.get("frozen_from"))
        frozen_until = _member_date_value(row.get("frozen_until"))
        if frozen_from is None or frozen_until is None \
                or frozen_until < frozen_from:
            continue
        subscription_id = _safe_id_or_none(row.get("subscription_id"))
        if subscription_id:
            windows_by_subscription.setdefault(
                subscription_id, []).append((frozen_from, frozen_until))
        member_id = _freeze_history_owner(row, subscription_owners)
        if member_id:
            intervals_by_member.setdefault(member_id, []).append(
                (subscription_id, frozen_from, frozen_until))
    subscriptions_by_member: dict[int, list[dict]] = {}
    for item in subscriptions:
        subscriptions_by_member.setdefault(
            item["member_id"], []).append(item)
        frozen_from = _member_date_value(item.get("frozen_from"))
        frozen_until = _member_date_value(item.get("frozen_until"))
        if frozen_from is not None and frozen_until is not None \
                and frozen_until >= frozen_from:
            intervals_by_member.setdefault(item["member_id"], []).append(
                (item.get("id"), frozen_from, frozen_until))
            windows_by_subscription.setdefault(
                item.get("id") or 0, []).append(
                    (frozen_from, frozen_until))
    at_risk_rows = []
    for member_id, member in members_by_id.items():
        if _soft_deleted(member.get("deleted_at")) \
                or _member_locked_value(member.get("is_locked", 0)) \
                or _is_lead_values(
                    member.get("member_kind"),
                    member.get("converted_at")):
            # Khách vé ngày chưa đăng ký gói không là hội viên vắng
            # tập như danh sách/sắp hết hạn/chuông đã loại lead.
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
        # Bảo lưu gói phụ/đã hủy lúc gói khác vẫn tập được không trừ
        # ngày vắng (vòng 195, cùng luật streak).
        for frozen_from, frozen_until in _excused_freeze_windows(
                member_subscriptions,
                intervals_by_member.get(member_id, [])):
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
        at_risk_rows.append({
            "id": member_id,
            "full_name": _visible_label_or(
                member.get("full_name"), "Hội viên không tên"),
            # Mã trống/SĐT toàn giác/avatar scheme lạ đời cũ hiện
            # như hồ sơ, không hiện dòng trống/số toàn giác/raw URL.
            "code": _member_display_code(member_id, member.get("code")),
            "phone": (normalize_phone(member.get("phone") or "")
                      or _clean_visible_text(member.get("phone"))),
            "avatar_path": _clean_avatar_value(
                member.get("avatar_path")),
            "last_checkin": (
                last_moment.strftime("%Y-%m-%d %H:%M:%S")
                if last_moment is not None else None),
            # Hạn hiện là hạn gói đang tập được, không lấy gói bảo
            # lưu phủ cùng lúc kết thúc muộn hơn (vòng 135).
            "end_date": max(
                _safe_parse_date(item["end_date"])
                for item in usable).isoformat(),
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
    # Doanh thu vé ngày trong kỳ (thu trừ hoàn của hóa đơn vé ngày);
    # doanh thu gói tháng là phần thu hóa đơn còn lại.
    day_ticket_payments = sum(
        event["amount_vnd"] for event in payment_events
        if event.get("invoice_kind") == "day_ticket")
    day_ticket_refunds = sum(
        event["amount_vnd"] for event in refund_events
        if event.get("invoice_kind") == "day_ticket")
    day_ticket_revenue = day_ticket_payments - day_ticket_refunds
    day_ticket_count = sum(
        1 for row in (conn.execute(
            "SELECT valid_date, status, deleted_at FROM day_tickets"
        ).fetchall() if _day_tickets_table_exists(conn) else [])
        if not _day_ticket_cancelled(row["status"])
        and not _soft_deleted(row["deleted_at"])
        and (valid_day := _member_date_value(row["valid_date"]))
        is not None
        and start <= valid_day <= min(end, today()))
    # Tiền mồ côi (hóa đơn đã mất/NULL) vẫn phải vào dòng Không rõ
    # gói để theo gói + bán hàng khớp tổng doanh thu.
    orphan_revenue = (int(revenue) - int(refunds)) - sum(
        row["revenue_vnd"] for row in by_plan_rows)
    if orphan_revenue:
        for row in by_plan_rows:
            if row["plan_name"].casefold() == "Không rõ gói".casefold():
                row["revenue_vnd"] += orphan_revenue
                break
        else:
            by_plan_rows.append({
                "plan_name": "Không rõ gói", "invoices": 0,
                "revenue_vnd": orphan_revenue})
        # Tiền mồ côi cộng sau lần sắp xếp đầu: sắp lại để dòng
        # Không rõ gói không nằm cuối dù doanh thu lớn nhất.
        by_plan_rows.sort(
            key=lambda row: (-row["revenue_vnd"], row["plan_name"]))
    return {
        "from": start.isoformat(),
        "to": end.isoformat(),
        "revenue_vnd": net_revenue,
        "membership_revenue_vnd": int(revenue) - int(day_ticket_payments),
        "day_ticket_revenue_vnd": int(day_ticket_revenue),
        "day_ticket_count": int(day_ticket_count),
        "pos_revenue_vnd": int(pos_revenue),
        "refunds_vnd": int(refunds),
        "expenses_vnd": int(expenses),
        "profit_vnd": net_revenue - int(expenses),
        "new_members": int(new_members),
        "checkins": int(checkin_total),
        "inside_now": len(inside_member_ids),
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
    audit(
        conn, user_id, "create_trainer",
        f"{name}: hoa hồng {commission}%"
        + (f", tài khoản #{trainer_user_id}" if trainer_user_id else ""))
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
    # Chỉ trả trường PT đã biết: cột thừa đời cũ trong trainers không
    # lọt nguyên văn qua API (vòng 177). sessions_total/
    # commission_total_vnd do list_trainers gắn thêm sau.
    return {key: data.get(key) for key in (
        "id", "user_id", "full_name", "phone", "specialty",
        "commission_percent", "is_active", "created_at", "updated_at",
        "deleted_at") if key in data}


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
        "SELECT full_name, commission_percent, deleted_at"
        " FROM trainers WHERE id = ?",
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
    audit(
        conn, user_id, "delete_trainer",
        f"PT #{trainer_id} ({_variant_text(row['full_name'])}, "
        f"hoa hồng {min(max(_legacy_stored_int(row['commission_percent']), 0), 100)}%)")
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
    audit(
        conn, user_id, "create_pt_session",
        f"PT {trainer_id} - hội viên {member_id} lúc {scheduled_at}, "
        f"giá {price:,}đ".replace(",", "."))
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
    # Chỉ trả trường buổi PT đã biết + trường dẫn xuất: cột thừa đời
    # cũ trong pt_sessions không lọt nguyên văn qua API (vòng 177).
    return {key: item.get(key) for key in (
        "id", "trainer_id", "member_id", "scheduled_at", "price_vnd",
        "commission_vnd", "status", "note", "created_at", "updated_at",
        "trainer_name", "member_name", "member_code", "member_avatar")
        if key in item}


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
    audit(
        conn, user_id, "update_pt_session",
        f"Buổi PT #{session_id}: {status}"
        + (f", hoa hồng {commission:,}đ".replace(",", ".")
           if status == "completed" else ""))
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


def _full_name_value(value: object, keep: str = "") -> str:
    # Khoảng trắng thừa gộp lại trước khi đo trần như họ tên hội viên:
    # tên nhìn thấy ngắn không bị chặn oan. Họ tên cũ ligature nở qua
    # trần gửi lại nguyên văn (dạng đã nở) vẫn giữ được để sửa vai
    # trò/trạng thái, tên mới vượt trần vẫn chặn (vòng 147).
    raw_name = unicodedata.normalize(
        "NFKC", _text_value(value, "Họ tên"))
    if raw_name.strip():
        # Kiểm tra ký tự điều khiển/vô hình trên bản gốc trước khi
        # gộp khoảng trắng: gộp trước thì xuống dòng chèn dòng giả
        # thành khoảng trắng thường và lọt kiểm tra.
        _validate_visible_label(raw_name.strip(), "Họ tên")
    full_name = " ".join(raw_name.split())
    if full_name:
        if not any(ch.isalnum() for ch in full_name):
            raise GymError("Họ tên không hợp lệ")
        keep_name = " ".join(
            unicodedata.normalize("NFKC", keep or "").split())
        if len(full_name) > 100 and full_name != keep_name:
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

    payload = _canonical_payload(payload, (
        "username", "password", "full_name", "role", "is_active"))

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

    payload = _canonical_payload(payload, (
        "username", "password", "full_name", "role", "is_active",
        "expected_version"), aliases={"new_password": "password"})

    target_id = _parse_int(target_id, "Không tìm thấy tài khoản")
    row = conn.execute("SELECT * FROM users WHERE id = ?", (target_id,)).fetchone()
    if row is None:
        raise GymError("Không tìm thấy tài khoản")
    _check_version(dict(row), payload, "Tài khoản")
    if "username" in payload:
        # Tên cũ đời trước có khoảng trắng/quá dài gửi lại nguyên văn
        # là không đổi tên: kiểm tra định dạng tạo mới trước thì admin
        # không sửa được họ tên/vai trò của tài khoản đó nữa.
        sent_username = _text_value(payload.get("username"), "Tên đăng nhập")
        if _identity_key(sent_username) != _identity_key(row["username"]):
            _username_value(sent_username)
            raise GymError("Không đổi được tên đăng nhập")
    current_role = _canonical_role(row["role"])
    current_active = 1 if _user_is_active(row["is_active"]) else 0
    role = (
        _canonical_role(_text_value(payload.get("role"), "Vai trò"))
        if "role" in payload else current_role)
    if not role:
        raise GymError("Vai trò không hợp lệ")
    full_name = (
        _full_name_value(
            payload.get("full_name"),
            keep=_variant_text(row["full_name"]))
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
        + (", đổi họ tên" if full_name != _variant_text(
            row["full_name"]) else "")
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
        manual_bonus = _safe_nonnegative_int(
            item.get("manual_bonus_days"))
        if manual_bonus:
            detail += f" · tặng thêm {manual_bonus} ngày"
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
    for member in members if not _role_restricted(role) else []:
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
                     if not _role_restricted(role) else [])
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
            _variant_text(member.get("code")),
            _variant_text(member.get("phone")),
            _variant_text(member.get("face_external_id"))))
    cutoff_moment = _stored_moment(_future_checkin_cutoff_utc())
    unknown_codes = set()
    for row in conn.execute(
            "SELECT member_id, external_member_id, result, occurred_at"
            " FROM face_events").fetchall():
        if _variant_key(row["result"]) != "rejected" \
                or _safe_id_or_none(row["member_id"]) in member_ids:
            continue
        # Mã chèn ký tự vô hình là cùng mã với dạng sạch: clean_visible
        # đổi vô hình thành khoảng trắng nên mã đã gắn vẫn bị đếm mặt
        # lạ và cùng một mặt lạ bị đếm hai lần (vòng 150).
        code = _identity_key(row["external_member_id"])
        if not code or code in known_identifiers \
                or _is_placeholder_code(
                    _variant_text(row["external_member_id"])) \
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
    # Doanh thu vé ngày tách riêng trong tổng: tiền thu/hoàn của hóa
    # đơn vé ngày theo cùng kỳ, để tổng quan thấy rõ mục vé ngày.
    def day_ticket_revenue_between(start_day: date, end_day: date) -> int:
        return (
            sum(event["amount_vnd"] for event in payment_events
                if event.get("invoice_kind") == "day_ticket"
                and _event_in_period(
                    event, start_day, end_day, cutoff_moment))
            - sum(event["amount_vnd"] for event in refund_events
                  if event.get("invoice_kind") == "day_ticket"
                  and _event_in_period(
                      event, start_day, end_day, cutoff_moment)))

    revenue_day_ticket_today = day_ticket_revenue_between(today(), today())
    revenue_day_ticket_month = day_ticket_revenue_between(
        today().replace(day=1), today())
    revenue_day_ticket_year = day_ticket_revenue_between(
        today().replace(month=1, day=1), today())
    # Số vé hôm nay đã trả: hóa đơn vé ngày có thu tiền hôm nay (vé
    # bán và trả trong ngày) và vé còn hiệu lực đúng hôm nay chưa
    # hủy: chỉ đếm phiếu thu thì vé hủy/vé ngày khác trả bù hôm nay
    # vẫn lên số vé cạnh doanh thu vé ngày (vòng 225).
    paid_ticket_invoice_ids = {
        event["invoice_id"] for event in payment_events
        if event.get("invoice_kind") == "day_ticket"
        and event.get("invoice_id")
        and _event_in_period(event, today(), today(), cutoff_moment)}
    day_tickets_today = 0
    if paid_ticket_invoice_ids:
        try:
            ticket_rows = conn.execute(
                "SELECT invoice_id, valid_date, status, deleted_at"
                " FROM day_tickets").fetchall()
        except sqlite3.Error:
            ticket_rows = None
        if ticket_rows is None:
            day_tickets_today = len(paid_ticket_invoice_ids)
        else:
            day_tickets_today = len({
                _safe_id_or_none(row["invoice_id"])
                for row in ticket_rows
                if _safe_id_or_none(row["invoice_id"])
                in paid_ticket_invoice_ids
                and not _day_ticket_cancelled(row["status"])
                and not _soft_deleted(row["deleted_at"])
                and _member_date_value(row["valid_date"]) == today()})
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
            plan_names[plan["id"]] = _clean_member_label(
                raw_plan.get("name"))
    members_by_id = {
        _safe_id_or_none(item.get("id")): item for item in members
        if _safe_id_or_none(item.get("id"))}
    def _sessions_exhausted(item: dict) -> bool:
        return (
            item.get("sessions_total") is not None
            and item.get("sessions_used", 0) >= item["sessions_total"])

    freeze_windows = _freeze_windows_by_subscription(conn)
    expiring_candidates = []
    for item in subscriptions:
        # Gói hết buổi/đang bảo lưu không tập được nữa: nhắc sắp hết
        # hạn là nhắc trùng/sai việc (vòng 195).
        if item["status"] != "active" or _sessions_exhausted(item) \
                or _subscription_frozen_on(item, today(), freeze_windows):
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
        # Đã có gói khác phủ qua ngày hết hạn này (xếp hàng tiếp nối
        # hoặc gói chồng dài hơn) và hôm sau hết hạn vẫn tập được
        # (không hết buổi, không bảo lưu hôm đó) thì không nhắc nữa;
        # gói tiếp nối đang bảo lưu đúng ngày bắt đầu không che nhắc.
        def _covers_after(other: dict) -> bool:
            if other["id"] == item["id"] \
                    or other["member_id"] != item["member_id"] \
                    or other["status"] != "active" \
                    or _sessions_exhausted(other):
                return False
            other_start = _safe_parse_date(other.get("start_date"))
            other_end = _safe_parse_date(other.get("end_date"))
            if other_start is None or other_end is None \
                    or other_start > end_day + timedelta(days=1) \
                    or other_end <= end_day:
                return False
            return not _subscription_frozen_on(
                other, end_day + timedelta(days=1), freeze_windows)
        has_next = any(_covers_after(other) for other in subscriptions)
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
            _clean_member_label(item.get("plan_name_snapshot"))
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
        if item["status"] not in {"active", "expired"}:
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
    # Hai lượt mở đời cũ của cùng một người là một người trong phòng:
    # số đếm và danh sách gộp theo hội viên, giữ lượt vào sớm nhất
    # (vòng 210).
    inside_items.sort(
        key=lambda item: (item["_in_moment"], item.get("id") or 0))
    _inside_seen: set[int] = set()
    _inside_unique = []
    for _item in inside_items:
        _mid = _safe_id_or_none(_item.get("member_id")) or 0
        if _mid and _mid in _inside_seen:
            continue
        if _mid:
            _inside_seen.add(_mid)
        _inside_unique.append(_item)
    inside_items = _inside_unique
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
        if not item.get("birth_date") \
                or item.get("status") == "locked":
            # Hội viên đang khóa không lên nhắc sinh nhật như sắp
            # hết hạn/hết buổi/at-risk đã loại người khóa (vòng 225).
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
            if (joined := item.get("converted_at") or item.get("created_at"))
            and _local_date_of(str(joined))[:7] == month_prefix
            and (
                (_stored_moment(str(joined)) is not None
                 and _stored_moment(str(joined)).strftime("%Y-%m-%d %H:%M:%S") <= cutoff)
                or (_stored_moment(str(joined)) is None
                    and _local_date_of(str(joined)) <= day)
            )
        ),
        "checkins_today": int(checkins_today),
        "revenue_today_vnd": int(revenue_today),
        "revenue_month_vnd": int(revenue_month),
        "revenue_year_vnd": int(revenue_year),
        "revenue_day_ticket_today_vnd": int(revenue_day_ticket_today),
        "revenue_day_ticket_month_vnd": int(revenue_day_ticket_month),
        "revenue_day_ticket_year_vnd": int(revenue_day_ticket_year),
        "day_tickets_today": int(day_tickets_today),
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
    # Chỉ trả trường lớp học đã biết + trường dẫn xuất: cột thừa đời
    # cũ trong class_sessions không lọt nguyên văn qua API (vòng 177).
    # Danh sách bookings do get_class_session gắn thêm sau.
    return {key: data.get(key) for key in (
        "id", "trainer_id", "title", "starts_at", "capacity", "note",
        "created_at", "updated_at", "trainer_name", "booked_count",
        "waitlist_count") if key in data}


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

def _validate_product_name(
        name: object, current_name: str | None = None) -> str:
    # Gộp khoảng trắng thừa + chuẩn hóa tương thích: "Nước  suối",
    # "Nước suối" và dạng toàn giác là một sản phẩm ở dropdown bán
    # hàng, để hai dòng chỉ khác khoảng trắng/hoa thường/dạng chữ thì
    # lễ tân bán nhầm dòng khác giá/tồn.
    raw_name = _text_value(name, "Tên sản phẩm")
    _validate_visible_label(raw_name, "Tên sản phẩm")
    # Cf còn lại (soft hyphen/Arabic letter mark/function
    # application) và Mn vô hình (variation selector/combining
    # grapheme joiner) không nằm trong tập chặn của
    # _validate_visible_label: lược hẳn để tên chèn dấu là cùng một
    # sản phẩm với bản thường, không tạo trùng dòng giống hệt khác
    # giá/tồn (vòng 204).
    clean_name = " ".join(_strip_invisible_marks(
        unicodedata.normalize("NFKC", raw_name)).split())
    if not clean_name:
        raise GymError("Sản phẩm cần tên")
    # Tên cũ chỉ ký hiệu (⭐) gửi lại nguyên văn từ form sửa phải giữ
    # được để sửa tồn/trạng thái như tên vượt trần vòng 144; tạo mới/
    # đổi sang tên chỉ ký hiệu khác vẫn bị chặn (vòng 219).
    if not any(ch.isalnum() for ch in clean_name) \
            and clean_name != current_name:
        raise GymError("Tên sản phẩm không hợp lệ")
    # Tên cũ ligature nở qua trần gửi lại nguyên văn từ form sửa
    # phải giữ được để sửa tồn/trạng thái như tên gói vòng 141;
    # đặt tên mới vượt trần vẫn bị chặn (vòng 144).
    if len(clean_name) > 100 and clean_name != current_name:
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
        existing = _visible_name_key(row["name"])
        if existing and existing == _visible_name_key(name):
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
    # Chỉ trả trường sản phẩm đã biết: cột thừa đời cũ trong products
    # không lọt nguyên văn qua API (vòng 177).
    return {key: item.get(key) for key in (
        "id", "name", "price_vnd", "stock", "is_active", "deleted_at",
        "version", "created_at", "updated_at") if key in item}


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
    # Khóa biến thể priceVnd/isActive bị bỏ qua lặng lẽ thì tạo sản
    # phẩm báo lỗi oan hoặc đang bán thay ngưng bán (vòng 144).
    payload = _canonical_payload(
        payload, ("name", "price_vnd", "stock", "is_active"))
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
    # Khóa biến thể priceVnd/expectedVersion bị bỏ qua lặng lẽ thì
    # sửa giá báo thành công mà không đổi, form cũ lọt khóa lạc
    # quan như sửa gói vòng 141 (vòng 144).
    payload = _canonical_payload(
        payload,
        ("name", "price_vnd", "stock", "is_active", "expected_version"))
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
    # Tên gốc chỉ ký tự vô hình hiện thành nhãn dự phòng "Sản phẩm
    # không tên": form sửa gửi lại đúng nhãn đó (hoặc sửa từng phần
    # không gửi tên) mà ghi nhãn thành tên thật thì bị chặn trùng
    # khi đã có sản phẩm thật mang nhãn, và danh tính dòng đổi lặng
    # lẽ. Giữ nguyên tên gốc vô hình, chỉ đổi khi gửi tên thật khác
    # nhãn dự phòng (vòng 204).
    raw_name_row = conn.execute(
        "SELECT name FROM products WHERE id = ?",
        (current["id"],)).fetchone()
    raw_name = raw_name_row["name"] if raw_name_row is not None else None
    invisible_raw_name = (
        raw_name if isinstance(raw_name, (str, bytes, bytearray))
        and not _clean_visible_text(raw_name) else None)
    if payload.get("name") is not None:
        name = _validate_product_name(
            payload["name"], current_name=current["name"])
        if invisible_raw_name is not None \
                and name == "Sản phẩm không tên":
            name = invisible_raw_name
        else:
            _check_product_name_free(
                conn, name, exclude_id=int(current["id"]))
    else:
        name = (invisible_raw_name if invisible_raw_name is not None
                else current["name"])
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
        f"{current['name']} -> "
        f"{_visible_label_or(name, 'Sản phẩm không tên')}: "
        f"{_safe_nonnegative_int(price):,}đ, "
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
    # Khóa biến thể productId/paymentMethod bị bỏ qua lặng lẽ thì
    # bán báo lỗi oan hoặc ghi tiền mặt thay chuyển khoản như thu
    # tiền vòng 143 (vòng 144).
    payload = _canonical_payload(
        payload,
        ("product_id", "member_id", "quantity", "method",
         "expected_price_vnd"),
        {"payment_method": "method"})
    product = get_product(conn, _parse_int(payload.get("product_id"), "Sản phẩm không hợp lệ"))
    if not product["is_active"]:
        raise GymError("Sản phẩm đang ngừng bán")
    price_vnd = _safe_nonnegative_int(product["price_vnd"])
    stock = _safe_nonnegative_int(product["stock"])
    if price_vnd <= 0:
        # Giá cũ bằng 0/âm lọt qua dữ liệu đời trước: bán là trừ kho
        # miễn phí hoặc vỡ CHECK thành tiền, phải sửa giá trước.
        raise GymError("Giá sản phẩm không hợp lệ, sửa giá trước khi bán")
    # Trường tùy chọn gửi rỗng là như không gửi: expected_price
    # rỗng không kiểm giá, method rỗng là tiền mặt, member_id
    # khoảng trắng là khách lẻ (vòng 144).
    if payload.get("expected_price_vnd") not in (None, "") and not (
            isinstance(payload.get("expected_price_vnd"), str)
            and not payload["expected_price_vnd"].strip()):
        expected_price = _parse_int(
            payload.get("expected_price_vnd"), "Giá sản phẩm không hợp lệ")
        if expected_price != price_vnd:
            raise GymError(
                "Giá sản phẩm vừa thay đổi, bấm Làm mới rồi bán lại")
    quantity = _parse_int(payload.get("quantity", 1), "Số lượng bán không hợp lệ")
    # Phương thức biến thể hoa/toàn giác/zero-width là cùng tiền mặt/
    # chuyển khoản như thu tiền hóa đơn vòng 98, không từ chối oan.
    raw_method = payload.get("method", "cash")
    if raw_method is None or (
            isinstance(raw_method, str) and not raw_method.strip()):
        raw_method = "cash"
    method = _canonical_method(
        _text_value(raw_method, "Phương thức thanh toán"))
    if quantity < 1 or quantity > 10**6:
        raise GymError("Số lượng bán không hợp lệ")
    if method not in {"cash", "transfer"}:
        raise GymError("Phương thức thanh toán không hợp lệ")
    if stock < quantity:
        raise GymError(f"Sản phẩm chỉ còn {stock} trong kho")
    raw_member_id = payload.get("member_id")
    member_id = None
    if raw_member_id not in (None, "") and not (
            isinstance(raw_member_id, str)
            and not raw_member_id.strip()):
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
    # Snapshot là tên thật lúc bán: sản phẩm tên vô hình đời cũ hiện
    # nhãn dự phòng "Sản phẩm không tên", ghi nhãn vào snapshot thì
    # hủy đơn sau khi dòng cũ mất hẳn gộp tồn sang sản phẩm thật
    # mang đúng nhãn đó. Tên vô hình snapshot rỗng, danh sách bán
    # tự hiện nhãn dự phòng/tên hiện tại (vòng 204).
    raw_name_row = conn.execute(
        "SELECT name FROM products WHERE id = ?",
        (product["id"],)).fetchone()
    # Tên chỉ ký hiệu (⭐) là tên thật: _clean_visible_text đòi chữ/số
    # nên snapshot rỗng, danh sách bán hiện "Sản phẩm đã xóa" dù sản
    # phẩm còn đó (vòng 219). Tên vô hình/placeholder vẫn rỗng.
    snapshot = _strip_invisible_marks(_clean_member_label(
        raw_name_row["name"] if raw_name_row is not None else ""))
    try:
        cur = conn.execute(
            "INSERT INTO sales(product_id, member_id, quantity, product_name_snapshot, total_vnd, method, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (product["id"], member_id, quantity, snapshot, total, method, user_id),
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
        # mang đúng tên "Sản phẩm không tên" (vòng 129). Dấu Cf/Mn
        # vô hình chèn trong tên là cùng một sản phẩm (vòng 204).
        return _visible_name_key(value)

    wanted = ""
    if product and product["deleted_at"] is not None:
        # Đã tạo lại sản phẩm cùng tên sau khi xóa dòng cũ: khôi phục
        # dòng cũ là hai sản phẩm trùng tên khác giá/tồn cùng bán.
        # Hoàn kho gộp vào dòng đang dùng, dòng cũ giữ nguyên đã xóa.
        # Tên toàn giác/chứa ký tự vô hình là cùng một sản phẩm; dòng
        # đang bán thật ('yes'/2) thắng dòng ngưng bán đời cũ 'false'
        # (sắp xếp SQL is_active DESC đặt TEXT 'false' lên đầu).
        # Chỉ gộp vào dòng ĐANG BÁN: chỉ còn dòng ngưng bán thì không
        # gộp (vòng 99) mà rơi xuống khôi phục dòng cũ như khi không
        # có ứng viên nào, nếu không tồn hoàn nằm trong sản phẩm
        # không bán được (dropdown chỉ sản phẩm đang bán còn tồn).
        wanted = name_key(product_row["name"])
    elif product is None:
        # Dòng sản phẩm mất hẳn (xóa cứng lúc tắt FK, vòng 189):
        # snapshot giữ tên lúc bán nên vẫn gộp tồn vào dòng cùng tên
        # đang bán được; không có dòng đó thì chỉ xóa đơn như cũ.
        wanted = name_key(row["product_name_snapshot"])
    if wanted:
        candidates = [
            candidate for raw_candidate in conn.execute(
                "SELECT * FROM products").fetchall()
            if wanted
            and name_key(raw_candidate["name"]) == wanted
            for candidate in (_product_dict(raw_candidate),)
            if candidate["deleted_at"] is None
            and candidate["id"] != product_id
            and candidate["is_active"]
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
        _clean_member_label(row["product_name_snapshot"])
        or _clean_member_label(product["name"] if product else "")
        or "Sản phẩm đã xóa"
    )
    # Dòng sản phẩm mất hẳn và không có dòng cùng tên đang bán thì
    # không hoàn kho được: nhật ký ghi "hoàn vào kho" là sai lệch
    # tồn kho khi đối chiếu (vòng 204).
    restore_text = (
        f"hoàn {quantity} vào kho{restored}"
        if merge_target is not None or product is not None
        else "không còn sản phẩm để hoàn kho")
    audit(
        conn, user_id, "cancel_sale",
        f"Hủy bán hàng #{sale_id} {product_name} x{quantity} "
        f"{total_vnd:,}đ, {restore_text}".replace(",", "."),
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
        # Tên hiện tại của sản phẩm là trường API đã khóa (vòng 123):
        # giữ lại sau khi dùng làm dự phòng cho product_name, chỉ
        # làm sạch chứ không bỏ như pop cũ.
        current_name = item.pop("product_current_name", None)
        # Snapshot/tên hiện tại chỉ ký hiệu (⭐) là tên thật như danh
        # sách sản phẩm: làm sạch đòi chữ/số thì đơn bán hiện "Sản
        # phẩm đã xóa" dù sản phẩm còn đó (vòng 219).
        item["product_name"] = (
            _clean_member_label(item.get("product_name_snapshot"))
            or _clean_member_label(current_name)
            or "Sản phẩm đã xóa")
        if current_name is not None:
            item["product_current_name"] = (
                _clean_member_label(current_name) or None)
        item["product_name_snapshot"] = _clean_member_label(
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
    # Chỉ trả trường đơn bán đã biết + trường dẫn xuất: cột thừa đời
    # cũ trong sales không lọt nguyên văn qua API (vòng 177).
    known_sale_keys = (
        "id", "product_id", "member_id", "quantity",
        "product_name_snapshot", "total_vnd", "method", "created_by",
        "created_at", "product_name", "product_current_name",
        "member_name", "member_code",
        "member_avatar", "member_deleted")
    return [{key: item.get(key) for key in known_sale_keys if key in item}
            for item in data]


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
def list_sales(conn: sqlite3.Connection,
               limit: int | None = 100) -> list[dict]:
    # Giao diện chỉ cần 100 đơn gần nhất; xuất CSV đối soát phải đủ
    # lịch sử nên limit=None bỏ trần như xuất ra vào.
    if limit is None:
        rows = conn.execute(
            "SELECT * FROM sales ORDER BY id DESC").fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM sales ORDER BY id DESC LIMIT ?",
            (max(int(limit), 0),)).fetchall()
    return _enrich_sale_rows(conn, rows)


def _measurement_digit_text(value: object) -> str:
    """Chỉ số dạng chữ về chữ số ASCII: NFKC (toàn giác) + chữ số
    thập phân Unicode khác (Ả Rập ٧٠٫٥, Devanagari) như SĐT."""
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = text.replace("\u066b", ".").replace("\u066c", "")
    return "".join(
        str(unicodedata.digit(ch))
        if unicodedata.category(ch) == "Nd" else ch
        for ch in text)


def _measurement_number_value(key: str, value: object) -> float | None:
    """Chỉ số kèm đơn vị đúng trường (70kg/70000g, 170cm/1.65m/1m70,
    15%/15 phần trăm) là cùng số với dạng trần như nhãn giao diện:
    từ chối/hiện trống thì chỉ số đời cũ mất trắng. Đơn vị sai trường
    (cân 70cm) vẫn rác."""
    if isinstance(value, bool) or not isinstance(
            value, (int, float, str, bytes, bytearray)):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", errors="ignore")
    text = _measurement_digit_text(value)
    text = unicodedata.normalize("NFD", text)
    text = "".join(
        ch for ch in text
        if unicodedata.category(ch) not in {"Mn", "Me"})
    text = text.replace("đ", "d").replace("Đ", "D").strip().lower()
    text = re.sub(r"\s+", " ", text)
    if key == "height_cm":
        match = re.fullmatch(
            r"([0-9]+)\s*m\s*([0-9]{1,2})\s*(?:cm)?", text)
        if match:
            whole, part = int(match.group(1)), match.group(2)
            return whole * 100 + int(part) * (10 if len(part) == 1 else 1)
    units = {
        "weight_kg": (("kg", 1.0), ("kgs", 1.0), ("kilogram", 1.0),
                      ("kilograms", 1.0), ("can", 1.0),
                      ("g", 0.001), ("gram", 0.001), ("grams", 0.001)),
        "height_cm": (("cm", 1.0), ("centimeter", 1.0),
                      ("centimeters", 1.0), ("m", 100.0),
                      ("met", 100.0), ("meter", 100.0),
                      ("meters", 100.0)),
        "body_fat_percent": (("%", 1.0), ("percent", 1.0),
                             ("phan tram", 1.0), ("pct", 1.0)),
    }.get(key, ())
    factor = 1.0
    for unit, unit_factor in sorted(
            units, key=lambda item: -len(item[0])):
        if text.endswith(unit):
            factor = unit_factor
            text = text[:-len(unit)].strip()
            break
    else:
        if re.search(r"[a-z%]", text):
            return None
    if not re.fullmatch(r"([0-9]+([.,][0-9]*)?|[.,][0-9]+)", text):
        return None
    return float(text.replace(",", ".")) * factor


@_serialized
def add_measurement(conn: sqlite3.Connection, member_id: int, payload: dict, user_id: int | None = None) -> dict:
    # Khóa payload biến thể (weightKg/heightCm/measuredOn...) gửi thẳng
    # API từng bị bỏ qua lặng lẽ, báo thiếu chỉ số dù đã gửi đủ.
    payload = _canonical_payload(payload, (
        "measured_on", "weight_kg", "height_cm", "body_fat_percent",
        "note"))
    get_member(conn, member_id)
    measured_raw = payload.get("measured_on")
    measured_day = (
        today() if measured_raw is None
        or (isinstance(measured_raw, str) and not measured_raw.strip())
        else _member_date_value(measured_raw))
    if measured_day is None:
        raise GymError("Ngày tháng không hợp lệ")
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
    if any((ord(ch) < 32 and ch not in "\n\t") or ord(ch) == 127
           or ch in _INVISIBLE_SCAN_CHARS for ch in note):
        raise GymError("Ghi chú không hợp lệ")
    if ("".join(ch for ch in note if ch not in _FILLER_MARKS).strip()
            and not _visible_note_text(note)):
        raise GymError("Ghi chú không hợp lệ")
    note = _visible_note_text(note)
    if len(note) > 1000:
        raise GymError("Ghi chú quá dài (tối đa 1000 ký tự)")
    def _measurement_number(label: str, value: object) -> float:
        # float() nhận cả "1_0"/"1e2"/"nan": chỉ thập phân thường,
        # phẩy Việt, chữ số Unicode và đơn vị đúng trường (vòng 230).
        key = {"Cân nặng": "weight_kg", "Chiều cao": "height_cm",
               "Mỡ cơ thể": "body_fat_percent"}[label]
        num = _measurement_number_value(key, value)
        if num is None:
            raise GymError(f"{label} không hợp lệ")
        return num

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
            num = _measurement_number_value(key, item.get(key))
            item[key] = num if num is not None and math.isfinite(num) \
                and floor <= num <= cap and num > 0 else None
        if item.get("weight_kg") and item.get("height_cm"):
            item["bmi"] = round(item["weight_kg"] / ((item["height_cm"] / 100) ** 2), 1)
        else:
            item["bmi"] = None
        item["note"] = _visible_note_text(item.get("note"))
        measured = _member_date_value(item.get("measured_on"))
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
        measured = _member_date_value(item.get("measured_on"))
        valid = measured is not None and measured <= today()
        return (0 if valid else 1,
                -(measured.toordinal() if measured else 0),
                -int(item.get("id") or 0))
    data.sort(key=sort_key)
    # Chỉ trả trường chỉ số đã biết: cột thừa đời cũ trong
    # member_measurements không lọt nguyên văn qua hồ sơ (vòng 177).
    known_measurement_keys = (
        "id", "member_id", "measured_on", "weight_kg", "height_cm",
        "body_fat_percent", "bmi", "note", "created_at")
    return [{key: item.get(key) for key in known_measurement_keys
             if key in item} for item in data[:100]]
