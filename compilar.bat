@echo off
chcp 65001 >nul
setlocal

:: Ir siempre a la carpeta donde esta guardado este script
cd /d "%~dp0"

echo ========================================================
echo   Compilador - BuscadorEmpleo.exe
echo ========================================================
echo.

:: 1. Verificar que exista el entorno virtual
if not exist "venv\Scripts\activate.bat" (
    echo [ERROR] No se encontro el entorno virtual en:
    echo   "%~dp0venv\Scripts\activate.bat"
    echo.
    echo Crealo primero con: python -m venv venv
    echo.
    pause
    exit /b 1
)

:: 2. Verificar que BuscadorEmpleo.exe no este abierto
tasklist /FI "IMAGENAME eq BuscadorEmpleo.exe" 2>nul | find /I "BuscadorEmpleo.exe" >nul
if not errorlevel 1 (
    echo [ERROR] BuscadorEmpleo.exe esta abierto en este momento.
    echo Cerralo antes de recompilar para poder sobrescribirlo.
    echo.
    pause
    exit /b 1
)

:: 3. Activar entorno virtual
echo [1/3] Activando entorno virtual (venv)...
call "venv\Scripts\activate.bat"

:: 4. Verificar que PyInstaller este instalado dentro del venv
python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo.
    echo [ERROR] PyInstaller no esta instalado dentro de tu venv.
    echo Instalalo con: pip install pyinstaller
    echo.
    pause
    exit /b 1
)

:: 5. Compilar con PyInstaller
echo [2/3] Compilando BuscadorEmpleo.exe...
echo.
python -m PyInstaller --noconfirm --onedir --windowed --name "BuscadorEmpleo" --collect-all customtkinter --collect-data googleapiclient --collect-data certifi app_gui.py

if errorlevel 1 (
    echo.
    echo [ERROR] La compilacion fallo. Revisa el detalle de arriba.
    echo.
    pause
    exit /b 1
)

:: 6. Listo
echo.
echo [3/3] Compilacion finalizada con exito.
echo Ejecutable actualizado en:
echo   "%~dp0dist\BuscadorEmpleo\BuscadorEmpleo.exe"
echo.
pause
endlocal