@echo off
rem Double-click to open the OCR test window.
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pcb_serial_ocr gui
if errorlevel 1 pause
