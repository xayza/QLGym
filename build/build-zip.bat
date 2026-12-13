@echo off
setlocal
cd /d %~dp0..
rem Build ban ZIP chay luon (khong can Inno Setup, khong cai dat):
rem can Python 3.11+ 64-bit. Mot lenh: build\build-zip.bat -> dist\QLGym.zip
rem Gui dist\QLGym.zip cho khach: giai nen, bam QLGym.exe la chay.

python -c "import struct,sys; sys.exit(0 if sys.version_info>=(3,11) and struct.calcsize('P')==8 else 1)" || (echo Can Python 3.11+ 64-bit. Tai tai https://www.python.org/downloads/ roi chay lai. & exit /b 1)
for /f "delims=" %%v in ('python -c "from app.version import APP_VERSION; print(APP_VERSION)"') do set APP_VERSION=%%v
echo Building QLGym %APP_VERSION% (ban zip chay luon)

if not exist .venv-build (
  python -m venv .venv-build || exit /b 1
)
call .venv-build\Scripts\activate.bat
python -m pip install --upgrade pip pyinstaller certifi || exit /b 1
pyinstaller --noconfirm --clean build\qlgym.spec || exit /b 1
python build\make_zip.py || exit /b 1
echo Xong: dist\QLGym.zip
echo Gui file dist\QLGym.zip cho khach. Khach giai nen, bam QLGym.exe, tao mat khau lan dau.
endlocal
