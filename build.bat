@echo off
rem PinBoard build script (PyInstaller onedir mode). Output: dist\PinBoard\
rem User data next to the exe (pinboard.db, images\) is kept across rebuilds.
cd /d "%~dp0"

set "PYI=pyinstaller"
if exist "..\Scripts\pyinstaller.exe" set "PYI=..\Scripts\pyinstaller.exe"

set "OUT=dist\PinBoard"
set "KEEP=_data_keep"
if exist "%KEEP%" (
  echo Found leftover %KEEP% folder from a previous build. Move its contents back manually first.
  exit /b 1
)
mkdir "%KEEP%"
for %%F in (pinboard.db pinboard.db-journal pinboard.db-wal pinboard.db-shm images data backups) do (
  if exist "%OUT%\%%F" (
    move "%OUT%\%%F" "%KEEP%\%%F" >nul
    if errorlevel 1 (
      echo Cannot move %OUT%\%%F. Close PinBoard and try again.
      goto restore
    )
  )
)

"%PYI%" -D -w --noconfirm --name PinBoard --icon assets\app.ico ^
  --add-data "assets;assets" ^
  main.py
set "RC=%errorlevel%"
goto restore_done_check

:restore
set "RC=1"

:restore_done_check
if not exist "%OUT%" mkdir "%OUT%"
for %%F in (pinboard.db pinboard.db-journal pinboard.db-wal pinboard.db-shm images data backups) do (
  if exist "%KEEP%\%%F" move "%KEEP%\%%F" "%OUT%\%%F" >nul
)
rmdir "%KEEP%" 2>nul

if not "%RC%"=="0" (
  echo.
  echo Build failed.
  exit /b 1
)
echo.
echo Done: dist\PinBoard\PinBoard.exe
