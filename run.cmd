@echo off
rem run.cmd - repository root entry, delegates to skills/agent-time-estimate/run.cmd.
rem The real environment guard (interpreter candidates + rc/stdout/magic assertions)
rem lives in the skill package copy; this wrapper only forwards and preserves rc.
setlocal
set "HERE=%~dp0"
set "TARGET=%HERE%skills\agent-time-estimate\run.cmd"
if not exist "%TARGET%" (
  echo run.cmd: skill launcher not found: %TARGET% 1>&2
  exit /b 2
)
call "%TARGET%" %*
exit /b %ERRORLEVEL%
