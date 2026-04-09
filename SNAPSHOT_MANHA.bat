@echo off
chcp 65001 >nul
title Snapshot Manhã — TI Infraestrutura

echo.
echo  ╔══════════════════════════════════════════╗
echo  ║   SNAPSHOT MATINAL — TI INFRAESTRUTURA  ║
echo  ╚══════════════════════════════════════════╝
echo.

cd /d "%~dp0"
python comparativo_diario.py --turno manha

echo.
echo  Snapshot salvo. Execute COMPARATIVO_FIM_DIA.bat no fim do expediente.
echo.
pause
