@echo off
title Buscador de Empleo Automatizado - Geronimo Bussetti
color 0A
cd /d "C:\Users\gerob\Desktop\proyectos_github\buscador_empleo"

echo ============================================================
echo   BUSCADOR DE EMPLEO AUTOMATIZADO (Gmail + Sheets + Gemini)
echo ============================================================
echo.
echo [INFO] Ejecutando analisis en segundo plano... No cierres esta ventana.
echo [INFO] Los detalles tecnicos se guardan en 'ejecucion.log'.
echo.

"C:\Users\gerob\Desktop\proyectos_github\buscador_empleo\venv\Scripts\python.exe" main.py >> ejecucion.log 2>&1

echo [OK] Proceso finalizado. Esta ventana se cerrara en 3 segundos...
timeout /t 3 /nobreak > nul