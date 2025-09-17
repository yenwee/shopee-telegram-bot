@echo off
setlocal EnableExtensions EnableDelayedExpansion

REM Change to script directory
cd /d "%~dp0"

echo 📍 Working directory: %cd%

REM Activate virtual environment if present
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat

set "PIDFILE=bot.pid"

REM Stop existing PID from file if running
if exist "%PIDFILE%" (
  for /f "usebackq delims=" %%P in ("%PIDFILE%") do set "OLDPID=%%P"
  if defined OLDPID (
    echo 🛑 Stopping existing bot PID %OLDPID%
    taskkill /PID %OLDPID% /T /F >nul 2>&1
    timeout /t 2 >nul
  )
)

REM Kill any stray bot.py processes (safety)
echo 🧹 Cleaning stray bot.py processes (if any)...
for /f "skip=1 tokens=1 delims= " %%P in ('wmic process where "CommandLine like '%%bot.py%%'" get ProcessId ^| findstr /r "^[0-9]"') do (
  echo   - Killing PID %%P
  taskkill /PID %%P /T /F >nul 2>&1
)

REM Start single instance and capture PID via PowerShell
echo 🚀 Starting bot...
for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "$p=Start-Process -FilePath 'python' -ArgumentList 'bot.py' -WindowStyle Hidden -PassThru; $p.Id"`) do set "NEWPID=%%I"
echo %NEWPID%>"%PIDFILE%"
echo Started bot PID %NEWPID%

REM Validate exactly one instance
timeout /t 5 >nul
for /f "usebackq delims=" %%C in (`wmic process where "CommandLine like '%%bot.py%%'" get ProcessId ^| findstr /r "^[0-9]" ^| find /c /v ""`) do set COUNT=%%C

echo 🔎 Detected bot.py process count: %COUNT%
if not "%COUNT%"=="1" (
  echo ❌ Validation failed: expected 1 process, found %COUNT%
  exit /b 1
)

echo ✅ Validation passed: exactly one bot process running (PID %NEWPID%)

endlocal 