@echo off
cd /d "%~dp0"
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
python start_demo.py %*
if errorlevel 1 echo The demo stopped with an error - read the message above, or run:  python doctor.py
pause
