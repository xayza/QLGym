"""Đóng gói dist/QLGym thành dist/QLGym.zip (bản chạy luôn, không cài đặt).

Chạy bởi build\\build-zip.bat sau PyInstaller; cũng chạy tay được:
    python build/make_zip.py
Zip chứa thư mục QLGym/ (QLGym.exe + HƯỚNG DẪN.txt + thư viện đi kèm),
giải nén ở đâu cũng chạy, dữ liệu nằm riêng ở %APPDATA%\\QLGym.
"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE_NAME = "HƯỚNG DẪN.txt"
GUIDE_TEXT = """QLGym - HƯỚNG DẪN CHẠY NHANH
============================

1. Giải nén file QLGym.zip ra một thư mục bất kỳ
   (ví dụ Desktop hoặc ổ D). Không chạy trực tiếp trong file zip.
2. Bấm đúp QLGym.exe. App tự mở trình duyệt.
3. Lần đầu mở: tạo mật khẩu quản trị (tên đăng nhập: admin).
   Nhớ mật khẩu này, app không có mật khẩu mặc định.
4. Máy quét mặt: cắm dây LAN cho máy quét cùng mạng với máy tính
   này, app tự tìm máy quét. Khách không cần nhập IP hay mã gì.

CẬP NHẬT BẢN MỚI
- Trong app bấm Kiểm tra cập nhật > Cập nhật để tải QLGym.zip mới
  về thư mục Downloads (hoặc nhận file zip từ kỹ thuật).
- Đóng app hẳn (nút Đóng cửa trong app), rồi giải nén file zip mới
  ĐÈ LÊN thư mục QLGym cũ (chọn ghi đè khi Windows hỏi).
- Mở lại QLGym.exe. Dữ liệu giữ nguyên vì dữ liệu nằm riêng ở
  %APPDATA%\\QLGym, không nằm trong thư mục app.

GỠ BỎ
- Xóa thư mục QLGym đã giải nén là gỡ xong (không có mục trong
  Control Panel vì bản này không cài đặt).
- Muốn xóa sạch cả dữ liệu phòng tập thì xóa thêm thư mục
  %APPDATA%\\QLGym. Không xóa thư mục này thì cài lại vẫn còn
  nguyên hội viên, hóa đơn.
"""


def make_zip(dist_dir: Path | None = None) -> Path:
    dist = Path(dist_dir) if dist_dir else ROOT / "dist"
    app_dir = dist / "QLGym"
    exe = app_dir / "QLGym.exe"
    if not exe.is_file():
        raise FileNotFoundError(
            f"Chưa có {exe} - chạy PyInstaller (build\\build-zip.bat) trước")
    # utf-8-sig: Notepad Windows đọc đúng tiếng Việt.
    (app_dir / GUIDE_NAME).write_text(GUIDE_TEXT, encoding="utf-8-sig")
    zip_path = dist / "QLGym.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app_dir.rglob("*")):
            if path.is_file():
                archive.write(path, Path("QLGym") / path.relative_to(app_dir))
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
    if "QLGym/QLGym.exe" not in names or \
            f"QLGym/{GUIDE_NAME}" not in names:
        zip_path.unlink(missing_ok=True)
        raise RuntimeError("File zip thiếu QLGym.exe hoặc HƯỚNG DẪN.txt")
    return zip_path


if __name__ == "__main__":
    try:
        result = make_zip()
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"Lỗi đóng gói zip: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"Xong: {result} ({result.stat().st_size:,} byte)".replace(",", "."))
