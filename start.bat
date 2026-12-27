@echo off
rem Start OpenFall from this folder. The first start sets everything up, also Python.
setlocal
cd /d "%~dp0"
set "UV=.tools\uv.exe"
if exist "%UV%" goto packages
where uv >nul 2>&1 && set "UV=uv" && goto packages

echo Setting up OpenFall. This happens once and takes a few minutes...
if not exist .tools mkdir .tools
"%SystemRoot%\System32\curl.exe" -fL --retry 3 -o .tools\uv.zip https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip || goto failed
"%SystemRoot%\System32\tar.exe" -xf .tools\uv.zip -C .tools || goto failed
del .tools\uv.zip

:packages
rem A setting of the user's would contradict --managed-python.
set "UV_PYTHON_PREFERENCE="
rem Quick when nothing has changed.
"%UV%" sync --quiet --frozen --no-dev --inexact --managed-python || goto failed
if "%~1"=="" (
    .venv\Scripts\python.exe -m openfall.background
) else (
    .venv\Scripts\python.exe -m openfall %*
)
exit /b

:failed
echo.
echo Setup did not finish. Check the internet connection, then run start.bat again.
pause
exit /b 1
