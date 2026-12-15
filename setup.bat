@echo off
rem One-time setup: a private Python environment in .venv with everything the app needs.
cd /d "%~dp0"
set PY=
for %%V in (3.12 3.13 3.11) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>nul && set PY=py -%%V
  )
)
if not defined PY (
  python -c "import sys; assert (3, 11) <= sys.version_info[:2] <= (3, 13)" >nul 2>nul && set PY=python
)
if not defined PY (
  echo Python 3.11, 3.12 or 3.13 was not found. Install it from https://www.python.org/downloads/
  echo and check "Add python.exe to PATH", then run setup.bat again.
  pause
  exit /b 1
)
echo Using %PY%
%PY% -c "import tkinter" >nul 2>nul || (
  echo This Python has no tkinter. Re-run the Python installer, choose Modify, and check "tcl/tk and IDLE".
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  %PY% -m venv .venv || (echo Could not create .venv & pause & exit /b 1)
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt || (echo Installing failed, see the messages above. & pause & exit /b 1)
echo.
echo Setup done. Start the app with start.bat
echo (right-click, Run as administrator, if the app says the game runs as administrator).
pause
