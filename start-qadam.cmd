@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "VENV_PY=.venv\Scripts\python.exe"

if not exist "%VENV_PY%" (
    where py >nul 2>nul
    if errorlevel 1 (
        python -m venv .venv
    ) else (
        py -3 -m venv .venv
    )
    if errorlevel 1 goto failed
)

"%VENV_PY%" -c "import fastapi, uvicorn, sqlalchemy, jinja2, jwt, multipart, itsdangerous, passlib, bcrypt, PIL; assert bcrypt.__version__ == '4.0.1'" >nul 2>nul
if errorlevel 1 (
    "%VENV_PY%" -m pip install --disable-pip-version-check -r requirements.txt
    if errorlevel 1 goto failed
)

"%VENV_PY%" start.py %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo QADAM Sport could not start. Check Python 3.10+ and the message above.
pause
exit /b 1
