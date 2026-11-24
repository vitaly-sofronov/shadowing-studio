@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Запуск с выводом ошибок. Если окно программы не появилось, скопируйте текст ниже.
echo.
where python >nul 2>&1
if %errorlevel%==0 (
    python shadowing_gui.py
) else (
    py shadowing_gui.py
)
echo.
pause
