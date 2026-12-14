"""Kiểm tra/tải bản cập nhật từ GitHub Releases của xayza/QLGym.

Bản giao khách là ZIP chạy luôn (QLGym.zip): nút Cập nhật tải zip mới
về thư mục Downloads, hướng dẫn đóng app rồi giải nén đè thư mục cũ,
dữ liệu ở %APPDATA%/QLGym giữ nguyên. Bản Setup/Inno
(QLGym-Setup.exe) là tùy chọn phụ: release chỉ có Setup thì vẫn tải
và chạy trình cài như trước.

Chỉ admin bấm mới chạy (server xét quyền); không tự cập nhật ngầm.
Chưa build thử trên Windows: phần mở thư mục/chạy installer chỉ hoạt
động trên Windows với bản đóng gói, máy dev/Linux báo rõ thay vì giả
vờ cập nhật.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from .version import APP_VERSION

RELEASES_API = "https://api.github.com/repos/xayza/QLGym/releases/latest"
ZIP_NAME = "QLGym.zip"
INSTALLER_NAME = "QLGym-Setup.exe"
# Ưu tiên zip chạy luôn; Setup chỉ là đường phụ khi release không có zip.
ASSET_NAMES = (ZIP_NAME, INSTALLER_NAME)


def parse_version(value: object) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts[:4]) or (0,)


def is_newer(latest: object, current: object = APP_VERSION) -> bool:
    return parse_version(latest) > parse_version(current)


def _ssl_context() -> ssl.SSLContext:
    """Bản zip PyInstaller trên máy khách thiếu chứng chỉ gốc hệ
    thống nên kiểm tra cập nhật chết CERTIFICATE_VERIFY_FAILED:
    dùng gói certifi đóng kèm trong spec (cacert.pem), máy dev
    không có certifi thì dùng chứng chỉ mặc định của Python."""
    try:
        import certifi
    except ImportError:
        return ssl.create_default_context()
    return ssl.create_default_context(cafile=certifi.where())


def friendly_update_error(exc: BaseException) -> str:
    """Lỗi cập nhật hiện cho khách ngắn gọn, không lộ traceback/
    mã lỗi kỹ thuật (SSL CERTIFICATE_VERIFY_FAILED...)."""
    # SSLCertVerificationError cũng là ValueError: xét chứng chỉ
    # trước, không thì mã kỹ thuật lọt nguyên văn cho khách.
    if isinstance(exc, (ssl.SSLError, ssl.CertificateError)):
        return ("Không kiểm tra được bản cập nhật do lỗi chứng chỉ "
                "bảo mật. Kiểm tra mạng rồi thử lại.")
    if isinstance(exc, (urllib.error.URLError, TimeoutError,
                        ConnectionError, OSError)):
        return ("Không kiểm tra được bản cập nhật. "
                "Kiểm tra kết nối mạng rồi thử lại.")
    if isinstance(exc, ValueError) and str(exc):
        return str(exc)
    return "Không kiểm tra được bản cập nhật. Thử lại sau."


def _fetch_json(url: str, timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json",
                      "User-Agent": f"QLGym/{APP_VERSION}"})
    with urllib.request.urlopen(
            request, timeout=timeout,
            context=_ssl_context()) as response:
        return json.loads(response.read(1024 * 1024).decode("utf-8"))


def check_update(fetch=None) -> dict:
    data = (fetch or _fetch_json)(RELEASES_API)
    tag = str(data.get("tag_name") or data.get("name") or "")
    assets = [item for item in data.get("assets") or []
              if isinstance(item, dict)]
    asset = next(
        (item for name in ASSET_NAMES for item in assets
         if str(item.get("name") or "") == name), None)
    asset_name = str((asset or {}).get("name") or "")
    return {
        "current_version": APP_VERSION,
        "latest_version": tag.lstrip("vV"),
        "update_available": bool(asset) and is_newer(tag),
        "asset_name": asset_name,
        "kind": "zip" if asset_name == ZIP_NAME else
                "installer" if asset_name == INSTALLER_NAME else "",
        "download_url": str((asset or {}).get("browser_download_url") or ""),
        "size": int((asset or {}).get("size") or 0),
        "digest": str((asset or {}).get("digest") or ""),
        "release_url": str(data.get("html_url") or ""),
    }


def default_download_dir() -> Path:
    """Thư mục Downloads của người dùng (khách dễ tìm file zip);
    không có thì thư mục nhà, không chôn trong thư mục tạm."""
    downloads = Path.home() / "Downloads"
    return downloads if downloads.is_dir() else Path.home()


def download_update(info: dict, *, opener=None,
                    dest_dir: str | None = None) -> Path:
    asset_name = str(info.get("asset_name") or "")
    if asset_name not in ASSET_NAMES:
        asset_name = ZIP_NAME if info.get("kind") == "zip" else INSTALLER_NAME
    url = str(info.get("download_url") or "")
    if not url.startswith("https://"):
        raise ValueError(f"Bản phát hành không có file {asset_name}")
    dest = Path(dest_dir) / asset_name if dest_dir else \
        default_download_dir() / asset_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(
        url, headers={"User-Agent": f"QLGym/{APP_VERSION}"})
    digest = hashlib.sha256()
    total = 0
    # Tải zip cũng qua chứng chỉ certifi như kiểm tra cập nhật;
    # opener giả lập trong test giữ nguyên chữ ký cũ.
    response_ctx = (
        opener(request, timeout=60) if opener is not None
        else urllib.request.urlopen(
            request, timeout=60, context=_ssl_context()))
    with response_ctx as response, \
            open(dest, "wb") as handle:
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                break
            total += len(chunk)
            digest.update(chunk)
            handle.write(chunk)
    expected_size = int(info.get("size") or 0)
    if expected_size and total != expected_size:
        dest.unlink(missing_ok=True)
        raise ValueError("File cập nhật tải về không đủ dung lượng")
    expected_digest = str(info.get("digest") or "")
    if expected_digest.startswith("sha256:") and \
            digest.hexdigest() != expected_digest.split(":", 1)[1].lower():
        dest.unlink(missing_ok=True)
        raise ValueError("File cập nhật không khớp mã kiểm tra SHA-256")
    if asset_name == ZIP_NAME:
        # Zip hỏng/thiếu exe mà báo tải xong thì khách giải nén đè là
        # mất bản đang chạy: kiểm tra ngay lúc tải.
        try:
            with zipfile.ZipFile(dest) as archive:
                names = archive.namelist()
        except zipfile.BadZipFile as exc:
            dest.unlink(missing_ok=True)
            raise ValueError("File QLGym.zip tải về bị hỏng") from exc
        if not any(name.replace("\\", "/").endswith("QLGym.exe")
                   for name in names):
            dest.unlink(missing_ok=True)
            raise ValueError("File QLGym.zip không chứa QLGym.exe")
    return dest


def download_installer(info: dict, *, opener=None,
                       dest_dir: str | None = None) -> Path:
    """Tên cũ giữ cho tương thích; bản mới dùng download_update."""
    return download_update(
        info, opener=opener,
        dest_dir=dest_dir or tempfile.mkdtemp(prefix="qlgym-update-"))


def update_instructions(path: Path) -> str:
    return (
        f"Đã tải bản mới về {path}. Đóng app hẳn (nút Đóng cửa), "
        "giải nén QLGym.zip đè lên thư mục QLGym cũ (chọn ghi đè), "
        "rồi mở lại QLGym.exe. Dữ liệu giữ nguyên ở %APPDATA%\\QLGym.")


def open_download_location(path: Path, *, platform: str | None = None,
                           runner=None) -> None:
    if (platform or sys.platform) != "win32":
        raise ValueError(
            "Cập nhật tự động chỉ chạy trên bản Windows đã đóng gói")
    (runner or subprocess.Popen)(
        ["explorer", f"/select,{path}"], close_fds=True)


def launch_installer(path: Path, *, platform: str | None = None,
                     runner=None) -> None:
    if (platform or sys.platform) != "win32":
        raise ValueError(
            "Cập nhật tự động chỉ chạy trên bản Windows đã đóng gói")
    (runner or subprocess.Popen)([str(path)], close_fds=True)
