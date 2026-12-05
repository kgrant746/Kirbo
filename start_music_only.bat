@echo off
setlocal
set "VOICE_ENABLED=false"
call "%~dp0start_bot.bat"
exit /b %errorlevel%
