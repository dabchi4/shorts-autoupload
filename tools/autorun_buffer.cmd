@echo off
rem Автозапуск для Планировщика Windows: докладывает новые ролики в отложку TikTok через Buffer.
rem Аргументы передаются в run.py, например: autorun_buffer.cmd --channel тт-дашка
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0.."
rem вывод — в autorun.log (upload.log пишет сам run.py, двойная запись в один файл на Windows блокируется)
echo. >> autorun.log
echo ===== автозапуск %date% %time% %* >> autorun.log
".venv\Scripts\python.exe" run.py --profile Buffer %* >> autorun.log 2>&1
