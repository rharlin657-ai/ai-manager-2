@echo off
cd /d "%~dp0"
echo Checking required packages...
py -c "import pptx, docx, openpyxl" 2>nul
if errorlevel 1 (
    echo Installing python-pptx, python-docx and openpyxl...
    py -m pip install -r requirements.txt
)
echo Starting AI Manager 2...
py server.py
pause
