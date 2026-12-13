@echo off
setlocal
cd /d %~dp0..
rem Build QLGym-Setup.exe tren Windows: can Python 3.11+ va Inno Setup 6.
rem Mot lenh: build\build.bat  ->  dist\QLGym-Setup.exe

for /f "delims=" %%v in ('python -c "from app.version import APP_VERSION; print(APP_VERSION)"') do set APP_VERSION=%%v
python -c "import struct,sys; sys.exit(0 if struct.calcsize('P')==8 else 1)" || (echo Can Python 64-bit de build ban Windows 10 64-bit & exit /b 1)
echo Building QLGym %APP_VERSION%

if not exist .venv-build (
  python -m venv .venv-build || exit /b 1
)
call .venv-build\Scripts\activate.bat
python -m pip install --upgrade pip pyinstaller certifi || exit /b 1
pyinstaller --noconfirm --clean build\qlgym.spec || exit /b 1

set ISCC=
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if "%ISCC%"=="" (
  echo Chua cai Inno Setup 6. Tai tai https://jrsoftware.org/isinfo.php roi chay lai.
  exit /b 1
)
"%ISCC%" /DMyAppVersion=%APP_VERSION% build\qlgym.iss || exit /b 1
echo Xong: dist\QLGym-Setup.exe
echo Kiem tra sau khi cai: Control Panel ^> Programs and Features co muc Club Gym Bac Cuong (QLGym), thu go cai dat (mac dinh giu du lieu).
endlocal
