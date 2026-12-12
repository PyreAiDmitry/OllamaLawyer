@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0\.."

if not exist ".venv\Scripts\python.exe" (
    echo Виртуальное окружение .venv не найдено. Сначала запустите scripts\install.bat
    pause
    exit /b 1
)

set OLLAMA_LAWYER_SUPERVISED=1
set OPENED_BROWSER=0

:run_loop
echo Запуск OllamaLawyer...
if "%OPENED_BROWSER%"=="0" (
    set OPENED_BROWSER=1
    start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"
)

.venv\Scripts\python.exe -m ollama_lawyer.main %*
set EXIT_CODE=%ERRORLEVEL%

if "%EXIT_CODE%"=="42" (
    echo [OllamaLawyer] Переключение сетевого режима LAN/Local — перезапускаю сервер...
    goto run_loop
)

echo Сервер остановлен (код %EXIT_CODE%).
pause
