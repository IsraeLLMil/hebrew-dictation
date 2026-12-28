@echo off
setlocal
cd /d "%~dp0"
set PY=py -3
%PY% -c "import sys" >nul 2>&1 || set PY=python
%PY% -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
  echo Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and run this file again.
  goto fail
)
echo [1/3] Creating a private Python environment...
if not exist venv\Scripts\python.exe %PY% -m venv venv || goto fail
echo [2/3] Installing the libraries...
venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt || goto fail
nvidia-smi >nul 2>&1
if errorlevel 1 (
  echo No NVIDIA card found. The app will use the processor, which is slower.
) else (
  venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements-nvidia.txt || goto fail
)
echo [3/3] Downloading the Hebrew model, about 1.6 GB, only once...
venv\Scripts\python.exe -c "from faster_whisper import download_model; from engine import MODEL; download_model(MODEL)" || goto fail
echo.
echo Done. Double-click start.bat, then hold the RIGHT Ctrl key and speak.
if not "%1"=="/q" pause
exit /b 0
:fail
echo.
echo The installation did not finish. Read the message above.
if not "%1"=="/q" pause
exit /b 1
