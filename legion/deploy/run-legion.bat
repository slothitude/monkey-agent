@echo off
REM ============================================================
REM LEGION Core launcher (Windows)
REM Starts the release binary against the local data dir and the
REM external NATS bus, with the admin token defaulted.
REM Override the token by setting LEGION_TOKEN before running.
REM ============================================================
if "%LEGION_TOKEN%"=="" set "LEGION_TOKEN=monkey-army"

set "EXE=%~dp0..\target\release\legion-core.exe"
set "DATA=%~dp0..\legion-node"

if not exist "%EXE%" (
    echo legion-core.exe not found: %EXE%
    echo build it first:  cargo build --release --offline
    pause
    exit /b 1
)

echo Starting LEGION Core on port 8601 ^(data: %DATA%^)...
echo Admin token: %%LEGION_TOKEN%% is set ^(default monkey-army^)
if "%LEGION_BUS_TOKEN%"=="" (
    echo LEGION_BUS_TOKEN is not set — starting without a bus ^(mailspool-only mode^)
    "%EXE%" --port 8601 --data "%DATA%"
) else (
    "%EXE%" --port 8601 --data "%DATA%" --nats nats://137.23.15.204:8784 --nats-token %LEGION_BUS_TOKEN%
)

echo.
echo legion-core exited.
pause
