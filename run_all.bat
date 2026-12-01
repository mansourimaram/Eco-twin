@echo off
rem One command: venv -> pinned requirements -> doctor -> tests -> live demo.   run_all.bat [--no-demo]
setlocal
cd /d "%~dp0"
set "PYEXE="
where py >nul 2>nul && (py -3.12 -c "import sys" >nul 2>nul && set "PYEXE=py -3.12")
if not defined PYEXE (where py >nul 2>nul && (py -3.11 -c "import sys" >nul 2>nul && set "PYEXE=py -3.11"))
if not defined PYEXE (where py >nul 2>nul && (py -3.10 -c "import sys" >nul 2>nul && set "PYEXE=py -3.10"))
if not defined PYEXE set "PYEXE=python"
if not exist .venv\Scripts\python.exe (
  echo == creating virtual environment .venv with %PYEXE%
  %PYEXE% -m venv .venv || goto :fail
)
call .venv\Scripts\activate.bat || goto :fail
echo == installing pinned requirements
python -m pip install --upgrade pip >nul
python -m pip install -r requirements-dev.txt || goto :fail
echo == preflight check
python doctor.py || goto :fail
echo == unit tests
python -m pytest -q || goto :fail
if /I "%~1"=="--no-demo" goto :eof
echo == launching the demo (Ctrl+C to stop)
python start_demo.py
goto :eof
:fail
echo.
echo *** run_all stopped: see the message above. Run "python doctor.py" for the exact fix. ***
pause
exit /b 1
