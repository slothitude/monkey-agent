@echo off
rem minion launcher — builds the engine on first run, then opens the GUI
setlocal
cd /d "%~dp0"

if not exist "minion-rs\target\release\minion-rs.exe" (
    echo Building the minion-rs engine ^(first run, ~4 min^)...
    pushd minion-rs
    cargo build --release --offline || cargo build --release
    popd
)

set PYTHONW=C:\Python313\pythonw.exe
if not exist "%PYTHONW%" set PYTHONW=pythonw.exe

start "" "%PYTHONW%" "%~dp0gui\minion_gui.py"
endlocal
