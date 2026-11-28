@echo off
echo [TEST] Starting Python...
Z:\data\data\com.termux\files\home\world_player\python\python.exe -c "import sys; print(sys.version)"
echo [TEST] Python exited with code: %ERRORLEVEL%
