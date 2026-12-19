@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYW="
for %%P in (pythonw.exe) do if not defined PYW set "PYW=%%~$PATH:P"
if not defined PYW (
  for /f "usebackq delims=" %%P in (`py -3 -c "import os,sys;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))" 2^>nul`) do (
    if exist "%%P" set "PYW=%%P"
  )
)
if not defined PYW (
  for /f "usebackq delims=" %%P in (`where python.exe 2^>nul`) do (
    if not defined PYW if exist "%%~dpPpythonw.exe" set "PYW=%%~dpPpythonw.exe"
  )
)
if not defined PYW (
  echo Python 3 was not found on this PC.
  echo Install Python 3.10 or newer from https://www.python.org/downloads/ and run this file again.
  pause
  exit /b 1
)

start "" "%PYW%" "%~dp0ValheimBench.pyw"
exit /b 0
