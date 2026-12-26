@echo off
rem Drop an Umweltkalender PDF onto this file to get a CSV for the Home Assistant app.
rem Usage: convert_pdf.bat calendar.pdf [district]
setlocal DisableDelayedExpansion
set PYTHONUTF8=1
chcp 65001 >nul
set "DISTRICT=%~2"
if not defined DISTRICT set "DISTRICT=5"
set "VENV=%~dp0.venv"
set "PY=%~dp0.venv\Scripts\python.exe"
if "%~1"=="" (
  echo Please drag the PDF onto this file.
  goto failed
)
"%PY%" -c "import pymupdf" >nul 2>&1
if errorlevel 1 (
  echo Preparing the converter, only needed once ...
  python -m venv "%VENV%"
  if errorlevel 1 (
    echo Python is missing. Install it from https://www.python.org/downloads/
    goto failed
  )
  "%PY%" -m pip install --quiet --disable-pip-version-check pymupdf
  if errorlevel 1 goto failed
)
"%PY%" "%~dp0extract_halle.py" "%DISTRICT%" "%~f1" > "%~dpn1.csv.tmp"
if errorlevel 1 (
  del "%~dpn1.csv.tmp"
  goto failed
)
move /y "%~dpn1.csv.tmp" "%~dpn1.csv" >nul
if errorlevel 1 goto failed
echo.
echo Done: "%~dpn1.csv"
echo Compare a few dates with the PDF, then upload the file on the page "Muellplan".
pause
exit /b 0

:failed
echo.
echo No CSV was created.
pause
exit /b 1
