@echo off
chcp 65001 >nul
title Comparativo Fim do Dia — TI Infraestrutura

echo.
echo  ╔══════════════════════════════════════════════╗
echo  ║   COMPARATIVO FIM DO DIA — TI INFRAESTRUTURA ║
echo  ╚══════════════════════════════════════════════╝
echo.

cd /d "%~dp0"
python comparativo_diario.py --turno tarde

echo.
echo  Abrindo relatório no navegador...
for /f %%i in ('python -c "from datetime import date; print(date.today().strftime(\"%%Y-%%m-%%d\"))"') do set HOJE=%%i
start "" "relatorios\comparativo_%HOJE%.html"

echo.
pause
