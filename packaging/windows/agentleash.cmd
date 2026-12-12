@echo off
rem Run the zipapp beside this file with the py launcher if there is one, else python.
where py >nul 2>nul
if %errorlevel%==0 goto launcher
python "%~dp0agentleash.pyz" %*
exit /b %errorlevel%
:launcher
py -3 "%~dp0agentleash.pyz" %*
exit /b %errorlevel%
