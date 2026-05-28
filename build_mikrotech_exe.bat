@echo off
setlocal

REM Build production-branded MikroTech.exe at application root using PyInstaller spec.
where pyinstaller >nul 2>&1
if errorlevel 1 (
  echo [ERROR] pyinstaller is not installed in this environment.
  echo Install with: pip install pyinstaller
  exit /b 1
)

if not exist MikroTech.spec (
  echo [ERROR] MikroTech.spec not found at project root.
  exit /b 1
)

if not exist mikrotech_version_info.txt (
  echo [ERROR] mikrotech_version_info.txt not found at project root.
  exit /b 1
)

if not exist MikroTech.ico (
  echo [ERROR] MikroTech.ico not found at project root.
  echo Place your production icon at: MikroTech.ico
  exit /b 1
)

pyinstaller --noconfirm MikroTech.spec
if errorlevel 1 (
  echo [ERROR] build failed.
  exit /b 1
)

if not exist MikroTech mkdir MikroTech
copy /Y dist\MikroTech.exe MikroTech\MikroTech.exe >nul
if errorlevel 1 (
  echo [ERROR] unable to copy dist\MikroTech.exe to MikroTech\MikroTech.exe.
  exit /b 1
)

echo [OK] Built production-branded MikroTech.exe at MikroTech\MikroTech.exe.
exit /b 0
