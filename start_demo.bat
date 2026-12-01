@echo off
cd /d "%~dp0"
rem Opens the setup window; press "Save & launch demo" there.
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
pythonw setup_gui.py
if errorlevel 1 (
  python start_demo.py
  pause
)
