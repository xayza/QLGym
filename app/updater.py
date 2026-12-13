"""Kiểm tra/tải bản cập nhật từ GitHub Releases của xayza/QLGym.

Chỉ admin bấm mới chạy (server xét quyền); không tự cập nhật ngầm.
Chưa build thử trên Windows: phần chạy installer chỉ hoạt động trên
Windows với bản đóng gói, máy dev/Linux báo rõ thay vì giả vờ cập nhật.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from .version import APP_VERSION

RELEASES_API = "https://api.github.com/repos/xayza/QLGym/releases/latest"
INSTALLER_NAME = "QLGym-Setup.exe"


def parse_version(value: object) -> tuple[int, ...]:
    parts = re.findall(r"\d+", str(value or ""))
    return tuple(int(part) for part in parts[:4]) or (0,)


def is_newer(latest: object, current: object = APP_VERSION) -> bool:
    return parse_version(latest) > parse_version(current)


def _fetch_json(url: str, timeout: float = 10.0) -> dict:
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json",
                      "User-Agent": f"QLGym/{APP_VERSION}"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read(1024 * 1024).decode("utf-8"))


def check_update(fetch=None) -> dict:
    data = (fetch or _fetch_json)(RELEASES_API)
    tag = str(data.get("tag_name") or data.get("name") or "")
    asset = next(
        (item for item in data.get("assets") or []
         if isinstance(item, dict)
         and str(item.get("name") or "") == INSTALLER_NAME), None)
    return {
        "current_version": APP_VERSION,
        "latest_version": tag.lstrip("vV"),
        "update_available": bool(asset) and is_newer(tag),
        "download_url": str((asset or {}).get("browser_download_url") or ""),
        "size": int((asset or {}).get("size") or 0),
        "digest": str((asset or {}).get("digest") or ""),
        "release_url": str(data.get("html_url") or ""),
    }


def download_installer(info: dict, *, opener=None,
                       dest_dir: str | None = None) -> Path:
    url = str(info.get("download_url") or "")
    if not url.startswith("https://"):
        raise ValueError("Bản phát hành không có file QLGym-Setup.exe")
    dest = Path(dest_dir or tempfile.mkdtemp(prefix="qlgym-update-")) \
        / INSTALLER_NAME
    request = urllib.request.Request(
        url, headers={"User-Agent": f"QLGym/{APP_VERSION}"})
    open_url = opener or urllib.request.urlopen
    digest = hashlib.sha256()
    total = 0
    with open_url(request, timeout=60) as response, \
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
    return dest


def launch_installer(path: Path, *, platform: str | None = None,
                     runner=None) -> None:
    if (platform or sys.platform) != "win32":
        raise ValueError(
            "Cập nhật tự động chỉ chạy trên bản Windows đã đóng gói")
    (runner or subprocess.Popen)([str(path)], close_fds=True)
