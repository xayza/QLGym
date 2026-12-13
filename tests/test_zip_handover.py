"""Bản ZIP chạy luôn: build-zip.bat + make_zip + updater tải zip.

Sếp chốt 2026-12-13: giao khách QLGym.zip (giải nén, bấm QLGym.exe),
không cài Inno Setup, không mục Control Panel. Dữ liệu tách
%APPDATA%/QLGym nên giải nén đè khi cập nhật/xóa thư mục khi gỡ đều
giữ dữ liệu. Setup/Inno giữ làm tùy chọn phụ.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import ssl
import urllib.error
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import updater  # noqa: E402


def _load_make_zip():
    spec = importlib.util.spec_from_file_location(
        "make_zip", ROOT / "build" / "make_zip.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _zip_bytes(names=("QLGym/QLGym.exe", "QLGym/HƯỚNG DẪN.txt")):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, b"x")
    return buffer.getvalue()


class MakeZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dist = Path(self.tmp.name) / "dist"
        (self.dist / "QLGym" / "_internal").mkdir(parents=True)
        (self.dist / "QLGym" / "QLGym.exe").write_bytes(b"MZ-fake")
        (self.dist / "QLGym" / "_internal" / "lib.dll").write_bytes(b"dll")

    def tearDown(self):
        self.tmp.cleanup()

    def test_zip_contains_exe_guide_and_libs(self):
        make_zip = _load_make_zip()
        result = make_zip.make_zip(self.dist)
        self.assertEqual(result, self.dist / "QLGym.zip")
        with zipfile.ZipFile(result) as archive:
            names = archive.namelist()
            guide = archive.read("QLGym/HƯỚNG DẪN.txt").decode("utf-8-sig")
        self.assertIn("QLGym/QLGym.exe", names)
        self.assertIn("QLGym/_internal/lib.dll", names)
        for phrase in ("Giải nén", "QLGym.exe", "mật khẩu quản trị",
                       "cùng mạng", "xóa thư mục", "%APPDATA%\\QLGym",
                       "ĐÈ LÊN thư mục QLGym cũ"):
            self.assertIn(phrase, guide)

    def test_missing_exe_fails_clearly(self):
        (self.dist / "QLGym" / "QLGym.exe").unlink()
        with self.assertRaises(FileNotFoundError):
            _load_make_zip().make_zip(self.dist)
        self.assertFalse((self.dist / "QLGym.zip").exists())


class BuildZipBatTest(unittest.TestCase):
    def test_bat_needs_only_python_and_builds_zip(self):
        bat = (ROOT / "build" / "build-zip.bat").read_text(
            encoding="utf-8", errors="ignore")
        self.assertIn("3,11", bat)
        self.assertIn("calcsize", bat)  # Python 64-bit
        self.assertIn("pyinstaller", bat.lower())
        self.assertIn("qlgym.spec", bat)
        self.assertIn("make_zip.py", bat)
        self.assertNotIn("ISCC", bat)
        self.assertNotIn("Inno Setup 6\\", bat)


class UpdaterZipTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _info(self, assets):
        return updater.check_update(fetch=lambda url: {
            "tag_name": "v9.9.9", "html_url": "https://example.invalid",
            "assets": assets})

    def test_zip_preferred_over_setup(self):
        payload = _zip_bytes()
        info = self._info([
            {"name": "QLGym-Setup.exe",
             "browser_download_url": "https://example.invalid/setup",
             "size": 3, "digest": ""},
            {"name": "QLGym.zip",
             "browser_download_url": "https://example.invalid/zip",
             "size": len(payload),
             "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}])
        self.assertTrue(info["update_available"])
        self.assertEqual(info["kind"], "zip")
        self.assertEqual(info["asset_name"], "QLGym.zip")
        dest = updater.download_update(
            info, opener=lambda req, timeout: io.BytesIO(payload),
            dest_dir=self.tmp.name)
        self.assertEqual(dest.name, "QLGym.zip")
        self.assertEqual(dest.read_bytes(), payload)
        text = updater.update_instructions(dest)
        self.assertIn("giải nén QLGym.zip đè lên thư mục QLGym cũ", text)
        self.assertIn("%APPDATA%\\QLGym", text)

    def test_setup_fallback_when_no_zip(self):
        info = self._info([{
            "name": "QLGym-Setup.exe",
            "browser_download_url": "https://example.invalid/setup",
            "size": 3, "digest": ""}])
        self.assertEqual(info["kind"], "installer")
        dest = updater.download_update(
            info, opener=lambda req, timeout: io.BytesIO(b"exe"),
            dest_dir=self.tmp.name)
        self.assertEqual(dest.name, "QLGym-Setup.exe")

    def test_broken_zip_rejected_and_removed(self):
        for payload in (b"not-a-zip", _zip_bytes(("QLGym/readme.txt",))):
            info = self._info([{
                "name": "QLGym.zip",
                "browser_download_url": "https://example.invalid/zip",
                "size": len(payload), "digest": ""}])
            with self.assertRaises(ValueError):
                updater.download_update(
                    info, opener=lambda req, timeout, p=payload:
                    io.BytesIO(p), dest_dir=self.tmp.name)
            self.assertFalse((Path(self.tmp.name) / "QLGym.zip").exists())

    def test_open_download_location_windows_only(self):
        calls = []
        updater.open_download_location(
            Path("C:/Users/x/Downloads/QLGym.zip"), platform="win32",
            runner=lambda args, close_fds: calls.append(args))
        self.assertEqual(calls[0][0], "explorer")
        self.assertIn("/select,", calls[0][1])
        with self.assertRaises(ValueError):
            updater.open_download_location(
                Path("QLGym.zip"), platform="linux")

    def test_default_download_dir(self):
        with mock.patch.object(Path, "home",
                               return_value=Path(self.tmp.name)):
            self.assertEqual(updater.default_download_dir(),
                             Path(self.tmp.name))
            (Path(self.tmp.name) / "Downloads").mkdir()
            self.assertEqual(updater.default_download_dir(),
                             Path(self.tmp.name) / "Downloads")


class CertifiUpdaterTest(unittest.TestCase):
    """Máy khách bản zip thiếu chứng chỉ gốc: updater phải dùng
    certifi đóng kèm, lỗi hiện ngắn gọn không lộ mã kỹ thuật."""

    def test_ssl_context_uses_certifi_when_available(self):
        import certifi
        seen = {}
        real_create = ssl.create_default_context

        def fake_create(cafile=None, **kwargs):
            seen["cafile"] = cafile
            return real_create(cafile=cafile, **kwargs)

        with mock.patch.object(ssl, "create_default_context",
                               fake_create):
            context = updater._ssl_context()
        self.assertEqual(seen["cafile"], certifi.where())
        self.assertIsInstance(context, ssl.SSLContext)

    def test_fetch_and_download_pass_ssl_context(self):
        calls = []

        def fake_urlopen(request, timeout=None, context=None):
            calls.append(context)
            return io.BytesIO(b'{"tag_name": "v9.9.9", "assets": []}')

        with mock.patch.object(updater.urllib.request, "urlopen",
                               fake_urlopen):
            updater._fetch_json("https://example.invalid/releases")
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0], ssl.SSLContext)

    def test_friendly_error_hides_technical_detail(self):
        exc = ssl.SSLCertVerificationError(
            "CERTIFICATE_VERIFY_FAILED unable to get local issuer")
        text = updater.friendly_update_error(exc)
        self.assertNotIn("CERTIFICATE_VERIFY_FAILED", text)
        self.assertIn("chứng chỉ", text)
        text = updater.friendly_update_error(
            urllib.error.URLError("getaddrinfo failed"))
        self.assertNotIn("getaddrinfo", text)
        self.assertIn("mạng", text)

    def test_spec_and_bats_bundle_certifi(self):
        spec = (ROOT / "build" / "qlgym.spec").read_text(
            encoding="utf-8")
        self.assertIn("import certifi", spec)
        self.assertIn("certifi.where()", spec)
        self.assertIn('"certifi"', spec)
        for bat_name in ("build-zip.bat", "build.bat"):
            bat = (ROOT / "build" / bat_name).read_text(
                encoding="utf-8", errors="ignore")
            self.assertIn("certifi", bat, bat_name)


if __name__ == "__main__":
    unittest.main()
