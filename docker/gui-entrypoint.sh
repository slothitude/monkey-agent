#!/bin/sh
# Monkey GUI over VNC: virtual display -> tkinter -> x11vnc -> noVNC web page.

Xvfb :99 -screen 0 1280x820x24 -nolisten tcp &
sleep 1
export DISPLAY=:99

x11vnc -display :99 -forever -shared -nopw -listen 0.0.0.0 -rfbport 5901 -quiet &
websockify --web /usr/share/novnc 6080 localhost:5901 &

exec python3 /app/gui/minion_gui.py
