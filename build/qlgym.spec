# PyInstaller spec: build trên Windows bằng build\build-zip.bat
# (bản zip chạy luôn, chính) hoặc build\build.bat (Setup/Inno, tùy chọn phụ)
# Gom app/static (giao diện + logo) vào exe; dữ liệu người dùng nằm ở
# %APPDATA%/QLGym, không nằm trong thư mục cài.
import os
import sys

sys.path.insert(0, os.path.join(SPECPATH, ".."))
from app.version import APP_VERSION  # noqa: E402,F401  (hằng số phiên bản chung)

block_cipher = None
root = os.path.abspath(os.path.join(SPECPATH, ".."))

# Chứng chỉ gốc certifi đóng kèm: bản zip trên máy khách thiếu
# chứng chỉ hệ thống thì updater chết CERTIFICATE_VERIFY_FAILED.
# Thiếu certifi lúc build phải báo lỗi ngay, không đóng gói thiếu.
import certifi

a = Analysis(
    [os.path.join(root, "run.py")],
    pathex=[root],
    binaries=[],
    datas=[(os.path.join(root, "app", "static"), os.path.join("app", "static")),
           (certifi.where(), "certifi")],
    hiddenimports=["app.lan_device", "app.updater", "app.version", "app.zkteco",
                   "certifi"],
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "test", "unittest", "pydoc"],  # nhẹ cho máy yếu
    cipher=block_cipher,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="QLGym",
    debug=False,
    strip=False,
    upx=False,
    console=True,  # giữ cửa sổ log để hỗ trợ từ xa đọc lỗi
    icon=os.path.join(root, "app", "static", "logo-light.png")
    if os.path.exists(os.path.join(root, "build", "qlgym.ico"))
    else None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="QLGym",
)
