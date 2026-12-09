@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

cd /d "%~dp0\.."

echo ========================================================
echo   OllamaLawyer — Установка на Windows 11
echo   (Нативная установка без Docker, Node.js и системного ffmpeg)
echo ========================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ОШИБКА] Python 3.11+ не найден в PATH.
    echo Установите Python 3.11 или 3.12 с https://www.python.org/downloads/ (отметьте "Add python.exe to PATH").
    pause
    exit /b 1
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo [ОШИБКА] Требуется Python версии 3.11 или новее.
    python --version
    pause
    exit /b 1
)

where ollama >nul 2>&1
if errorlevel 1 (
    echo [ВНИМАНИЕ] Ollama не найдена в PATH.
    echo Скачайте и установите Ollama для Windows с https://ollama.com/download
    echo.
)

if not exist ".venv" (
    echo [1/3] Создаю виртуальное окружение .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ОШИБКА] Не удалось создать .venv.
        pause
        exit /b 1
    )
)

echo [2/3] Обновляю pip и устанавливаю зависимости OllamaLawyer...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e .
if errorlevel 1 (
    echo [ОШИБКА] Ошибка установки Python-зависимостей.
    pause
    exit /b 1
)

echo.
echo [3/3] Базовые модели Ollama для RTX 2060 Super 8 ГБ + 32 ГБ ОЗУ:
echo   - qwen2.5:7b                         (быстрый анализ на GPU 8 ГБ, рекомендуется для РФ)
echo   - bge-m3                             (эмбеддинги на CPU RAM, не занимают VRAM)
echo   - fableforge-ai/nexus-legal:q4_k_m   (компактная юридическая модель 1.5B)
echo   - hf.co/DICPlay/RusMind-Znanie       (глубокий анализ 26B MoE, GPU+RAM)
echo   - gemma3:4b                          (опционально: визуальный осмотр рекламы)
echo.

where ollama >nul 2>&1
if not errorlevel 1 (
    set /p PULL_DEF="Скачать рекомендуемую пару (qwen2.5:7b и bge-m3) сейчас? [Y/n]: "
    if /I "!PULL_DEF!"=="" set PULL_DEF=Y
    if /I "!PULL_DEF!"=="Y" (
        ollama pull qwen2.5:7b
        ollama pull bge-m3
    )
)

echo.
echo ========================================================
echo   Установка завершена! Запускайте помощника файлом:
echo   scripts\start.bat
echo ========================================================
pause
