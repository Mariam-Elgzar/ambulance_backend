@echo off
echo Starting Frontend...
cd /d %~dp0EgyTraffic-Connected\frontend
python -m http.server 5501 --bind 127.0.0.1