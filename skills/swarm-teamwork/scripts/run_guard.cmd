@echo off
setlocal EnableExtensions DisableDelayedExpansion

set "GUARD=%~dp0swarm_guard.py"
set "CFG_DIR="
if defined SWARM_TEAMWORK_GUARDS_PATH call :set_parent_dir "%SWARM_TEAMWORK_GUARDS_PATH%"
if not defined CFG_DIR if defined USERPROFILE set "CFG_DIR=%USERPROFILE%\.gemini\config\swarm-teamwork"
set "CFG_FILE="
if defined CFG_DIR set "CFG_FILE=%CFG_DIR%\python-path.txt"

rem Step A: Explicit SWARM_TEAMWORK_PYTHON override
if defined SWARM_TEAMWORK_PYTHON goto :step_a

rem Step B: Warm fast path via python-path.txt
if defined CFG_FILE if exist "%CFG_FILE%" goto :step_b
goto :step_c

:step_a
set "FOUND_PY="
call :probe_py "%SWARM_TEAMWORK_PYTHON%"
if not defined FOUND_PY goto :deny_bad_override
call "%FOUND_PY%" -B "%GUARD%"
if errorlevel 1 goto :deny_exec_fail
exit /b 0

:step_b
set "CACHED_PY="
for /f "usebackq delims=" %%L in ("%CFG_FILE%") do if not defined CACHED_PY set "CACHED_PY=%%~L"
if not defined CACHED_PY goto :step_b_stale
if not exist "%CACHED_PY%" goto :step_b_stale
if exist "%CACHED_PY%\*" goto :step_b_stale
call "%CACHED_PY%" -B "%GUARD%"
if errorlevel 1 goto :step_b_exec_fail
exit /b 0

:step_b_exec_fail
del /f /q "%CFG_FILE%" >nul 2>nul
goto :deny_cached_fail

:step_b_stale
del /f /q "%CFG_FILE%" >nul 2>nul

:step_c
rem Cold discovery across PATH and fixed-depth standard locations
set "FOUND_PY="
set "WHERE_EXE="
if defined SystemRoot if exist "%SystemRoot%\System32\where.exe" set "WHERE_EXE=%SystemRoot%\System32\where.exe"

if defined WHERE_EXE call :scan_where_python
if not defined FOUND_PY if defined WHERE_EXE call :scan_where_py

if not defined FOUND_PY if defined LOCALAPPDATA call :scan_dir_py "%LOCALAPPDATA%\Programs\Python\Python3*"
if not defined FOUND_PY if defined ProgramFiles call :scan_dir_py "%ProgramFiles%\Python3*"

if not defined FOUND_PY if defined ProgramData call :probe_py "%ProgramData%\miniconda3\python.exe"
if not defined FOUND_PY if defined ProgramData call :scan_dir_py "%ProgramData%\miniconda3\envs\*"

if not defined FOUND_PY if defined USERPROFILE call :probe_py "%USERPROFILE%\miniconda3\python.exe"
if not defined FOUND_PY if defined USERPROFILE call :scan_dir_py "%USERPROFILE%\miniconda3\envs\*"
if not defined FOUND_PY if defined USERPROFILE call :probe_py "%USERPROFILE%\miniforge3\python.exe"
if not defined FOUND_PY if defined USERPROFILE call :scan_dir_py "%USERPROFILE%\miniforge3\envs\*"
if not defined FOUND_PY if defined USERPROFILE call :probe_py "%USERPROFILE%\anaconda3\python.exe"
if not defined FOUND_PY if defined USERPROFILE call :scan_dir_py "%USERPROFILE%\anaconda3\envs\*"

if not defined FOUND_PY if defined LOCALAPPDATA call :scan_dir_py "%LOCALAPPDATA%\uv\python\*"
if not defined FOUND_PY if defined APPDATA call :scan_dir_py "%APPDATA%\uv\python\*"

if defined FOUND_PY goto :run_found

rem Step D: Unconditional fail-closed missing-Python exit
:deny_missing
echo {"decision":"deny","reason":"swarm-teamwork requires Python 3.10+, and no Python 3.10+ interpreter was found on this machine. Install Python 3.10+ in an external terminal, write its executable path to ~/.gemini/config/swarm-teamwork/python-path.txt, or disable the swarm-teamwork plugin before continuing."}
exit /b 0

:deny_bad_override
echo {"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because SWARM_TEAMWORK_PYTHON does not point to a working Python 3.10+ executable. Install Python 3.10+ in an external terminal, fix or unset SWARM_TEAMWORK_PYTHON, or write a valid Python 3.10+ path to ~/.gemini/config/swarm-teamwork/python-path.txt before continuing."}
exit /b 0

:deny_cached_fail
echo {"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because cached Python execution failed (cache cleared). Retry the tool call, or install Python 3.10+ in an external terminal and write its executable path to ~/.gemini/config/swarm-teamwork/python-path.txt."}
exit /b 0

:deny_exec_fail
echo {"decision":"deny","reason":"swarm-teamwork PreToolUse guard failed closed because Python 3.10+ guard execution exited with a non-zero status. Verify or install Python 3.10+ in an external terminal, or write a working Python 3.10+ path to ~/.gemini/config/swarm-teamwork/python-path.txt before retrying."}
exit /b 0

:run_found
if defined CFG_DIR if defined CFG_FILE call :write_cache
call "%FOUND_PY%" -B "%GUARD%"
if errorlevel 1 goto :deny_exec_fail
exit /b 0

:write_cache
if not exist "%CFG_DIR%" mkdir "%CFG_DIR%" >nul 2>nul
> "%CFG_FILE%" 2>nul echo(%FOUND_PY%
exit /b 0

:set_parent_dir
set "CFG_DIR=%~dp1"
if not defined CFG_DIR exit /b 0
if "%CFG_DIR:~-1%"=="\" set "CFG_DIR=%CFG_DIR:~0,-1%"
exit /b 0

:scan_where_python
for /f "usebackq delims=" %%P in (`""%WHERE_EXE%" python python3 <nul 2>nul"`) do if not defined FOUND_PY call :probe_py "%%~P"
exit /b 0

:scan_where_py
for /f "usebackq delims=" %%P in (`""%WHERE_EXE%" py <nul 2>nul"`) do if not defined FOUND_PY call :probe_py_launcher "%%~P"
exit /b 0

:scan_dir_py
for /d %%D in ("%~1") do if not defined FOUND_PY call :probe_py "%%~D\python.exe"
exit /b 0

:probe_py
set "CAND=%~1"
if not defined CAND exit /b 1
if not "%CAND:WindowsApps=%"=="%CAND%" exit /b 1
if not exist "%CAND%" exit /b 1
if exist "%CAND%\*" exit /b 1
call "%CAND%" -B -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" <nul >nul 2>nul
if errorlevel 1 exit /b 1
set "FOUND_PY=%CAND%"
exit /b 0

:probe_py_launcher
set "PY_BIN=%~1"
if not defined PY_BIN exit /b 1
if not exist "%PY_BIN%" exit /b 1
for /f "usebackq delims=" %%E in (`""%PY_BIN%" -3 -B -c "import sys; raise SystemExit(1) if sys.version_info < (3, 10) else print(sys.executable)" <nul 2>nul"`) do if not defined FOUND_PY call :probe_py "%%~E"
exit /b 0
