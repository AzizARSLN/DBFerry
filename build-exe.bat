@echo off
rem DBFerry.exe dosyasini guncel koddan yeniden derler ve acar.
rem   build-exe.bat            derle ve ac
rem   build-exe.bat /noopen    yalnizca derle
rem   build-exe.bat /password  acilis sifresini yeniden belirle, derle ve ac
setlocal
cd /d "%~dp0"
set "VPY=.venv-exe\Scripts\python.exe"

if exist "%VPY%" goto packages
echo [1/3] Derleme ortami kuruluyor (yalnizca ilk seferde)...
where py >nul 2>nul && (py -3 -m venv .venv-exe) || (python -m venv .venv-exe)
if not exist "%VPY%" (
  echo HATA: Python 3.10 veya ustu bulunamadi.
  goto failed
)

:packages
echo [1/3] Paketler denetleniyor...
"%VPY%" -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller
if errorlevel 1 goto failed

if /i "%~1"=="/password" if exist exe-lock.json del exe-lock.json
if not exist exe-lock.json (
  echo Acilis sifresi: sabit kisim + "+" + gunun tarihi
  "%VPY%" -m dbf_ferry.lock exe-lock.json
)
if not exist exe-lock.json goto failed

if exist dist\DBFerry.exe del dist\DBFerry.exe 2>nul
if exist dist\DBFerry.exe (
  echo HATA: DBFerry.exe su an acik. Penceresini kapatip yeniden deneyin.
  goto failed
)

echo [2/3] DBFerry.exe derleniyor, bir iki dakika surebilir...
"%VPY%" -m PyInstaller --noconfirm --log-level ERROR --onefile --console --name DBFerry ^
  --distpath dist --workpath build --specpath build ^
  --add-data "%CD%\dbf_ferry\web\static;dbf_ferry\web\static" ^
  --add-data "%CD%\exe-lock.json;." ^
  --collect-all psycopg --collect-all psycopg_binary --copy-metadata mcp ^
  dbf.py
if errorlevel 1 goto failed
if not exist dist\DBFerry.exe goto failed

echo [3/3] Hazir: %CD%\dist\DBFerry.exe
if /i not "%~1"=="/noopen" start "DBFerry" "%CD%\dist\DBFerry.exe"
exit /b 0

:failed
echo.
echo Derleme tamamlanamadi.
if /i not "%~1"=="/noopen" pause
exit /b 1
