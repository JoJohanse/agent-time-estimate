@echo off
setlocal EnableExtensions EnableDelayedExpansion
rem run.cmd - agent-estimate external launcher, Windows batch (S0 deliverable, PLAN 6.2).
rem Same candidate list and same three assertions as run.sh:
rem   probe (rc / stdout / AE_PROBE_OK / not WindowsApps) then target (rc / stdout / AGENT_ESTIMATE_OK).
rem Exit codes: 0 ok; 2 environment guard failed; target's own 3-8 passed through.
rem Usage:  run.cmd --selftest | run.cmd estimate --plan plan.json | run.cmd params
rem Env:    AGENT_ESTIMATE_PYTHON (preferred candidate), AGENT_ESTIMATE_TARGET (override target),
rem         AGENT_ESTIMATE_TEST_CANDIDATES (S0 test only; semicolon-separated, replaces list)
rem NOTE: all if-blocks are single-line on purpose; cmd.exe mis-parses multi-line
rem       parenthesised blocks inside call :sub routines with delayed expansion.

cd /d "%~dp0." || (echo run.cmd: cannot cd to %~dp0 1>&2 & exit /b 2)

set "MAGIC=AGENT_ESTIMATE_OK"
set "PROBE_PREFIX=AE_PROBE_OK"
set "TARGET=scripts\agent_estimate\__main__.py"
set "IS_SELFTEST=0"
if "%~1"=="--selftest" set "TARGET=scripts\selftest.py" & set "IS_SELFTEST=1" & shift
if "%IS_SELFTEST%"=="0" if not "%AGENT_ESTIMATE_TARGET%"=="" set "TARGET=%AGENT_ESTIMATE_TARGET%"
if "%IS_SELFTEST%"=="0" if not "%AGENT_ESTIMATE_TEST_CANDIDATES%"=="" echo run.cmd: WARNING AGENT_ESTIMATE_TEST_CANDIDATES is set (test hook; unset it in production) 1>&2

if not exist "%TARGET%" echo run.cmd: target script not found: %TARGET% 1>&2 & exit /b 2

set "TMP_OUT=%TEMP%\agent_estimate_%RANDOM%.out"
set "TMPERR=%TEMP%\agent_estimate_%RANDOM%.err"
rem Capture the script's own arguments here: inside "call :sub" the %%* token expands to the
rem SUBROUTINE's arguments (the candidate path first), which would be forwarded to the target as
rem a bogus argv[1]. S0 shipped that bug; the packaged copy forwards the saved value instead.
set "ARGS=%*"
set /a ATTEMPTED=0

if not "%AGENT_ESTIMATE_TEST_CANDIDATES%"=="" goto :override
if not "%AGENT_ESTIMATE_PYTHON%"=="" call :try "%AGENT_ESTIMATE_PYTHON%" & if not !RC!==2 exit /b !RC!
call :try "C:\ProgramData\miniconda3\python.exe" & if not !RC!==2 exit /b !RC!
call :try "C:\Program Files\LibreOfficePortable\program\python.exe" & if not !RC!==2 exit /b !RC!
call :try "%LOCALAPPDATA%\LibreOfficePortable\program\python.exe" & if not !RC!==2 exit /b !RC!
goto :exhausted

:override
for %%c in ("%AGENT_ESTIMATE_TEST_CANDIDATES:;=" "%") do call :try %%~c & if not !RC!==2 exit /b !RC!

:exhausted
echo run.cmd: all !ATTEMPTED! candidate interpreter(s) failed rc/stdout/magic assertions 1>&2
echo run.cmd: set AGENT_ESTIMATE_PYTHON to a working python [3.11+] 1>&2
exit /b 2

rem ------------------------------------------------------------------
rem :try <candidate>  - sets RC=0 ok / 2 failed-continue / 3-8 business passthrough
rem ------------------------------------------------------------------
:try
set "RC=2"
set "CAND=%~1"
if "%CAND%"=="" goto :eof
if not exist "%CAND%" echo run.cmd: skip (not found): %CAND% 1>&2 & goto :eof
set /a ATTEMPTED+=1

set "PROBE_OUT="
for /f "usebackq delims=" %%i in (`"%CAND%" scripts\_probe.py 2^>nul`) do set "PROBE_OUT=%%i"
if not defined PROBE_OUT echo run.cmd: probe failed (empty stdout) for %CAND% 1>&2 & goto :eof
set "PROBE_CHK=!PROBE_OUT:%PROBE_PREFIX%=!"
if "!PROBE_CHK!"=="!PROBE_OUT!" echo run.cmd: probe output mismatch for %CAND%: !PROBE_OUT! 1>&2 & goto :eof
echo !PROBE_OUT! | "%SystemRoot%\System32\find.exe" /i "WindowsApps" >nul
if not errorlevel 1 echo run.cmd: probe resolved to WindowsApps stub: !PROBE_OUT! 1>&2 & goto :eof
echo run.cmd: interpreter OK: !PROBE_OUT! 1>&2

"%CAND%" "%TARGET%" %ARGS% >"%TMP_OUT%" 2>"%TMPERR%"
set "TRC=!errorlevel!"
if not !TRC! equ 0 goto :target_failed
for %%s in ("%TMP_OUT%") do if %%~zs equ 0 goto :target_empty
"%SystemRoot%\System32\findstr.exe" /c:"%MAGIC%" "%TMP_OUT%" >nul
if errorlevel 1 goto :target_nomagic
type "%TMPERR%" 1>&2
type "%TMP_OUT%"
del /q "%TMP_OUT%" "%TMPERR%" >nul 2>&1
set "RC=0"
goto :eof

:target_failed
echo run.cmd: target exited rc=!TRC! for %CAND% 1>&2
type "%TMPERR%" 1>&2
if !TRC! geq 3 if !TRC! leq 8 type "%TMP_OUT%" & set "RC=!TRC!" & del /q "%TMP_OUT%" "%TMPERR%" >nul 2>&1 & goto :eof
del /q "%TMP_OUT%" "%TMPERR%" >nul 2>&1
goto :eof

:target_empty
echo run.cmd: target produced empty stdout for %CAND% 1>&2
type "%TMPERR%" 1>&2
del /q "%TMP_OUT%" "%TMPERR%" >nul 2>&1
goto :eof

:target_nomagic
echo run.cmd: stdout lacks magic token %MAGIC% for %CAND% 1>&2
type "%TMPERR%" 1>&2
del /q "%TMP_OUT%" "%TMPERR%" >nul 2>&1
goto :eof
