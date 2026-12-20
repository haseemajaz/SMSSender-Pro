@echo off
REM SMSSender Pro launcher (Windows)
REM Requires Python 3.9+ from python.org with "Add Python to PATH".
py smssender-pro.py
if errorlevel 1 (
  echo.
  echo SMSSender Pro did not start. Check that Python 3.9+ is installed
  echo from python.org with "Add Python to PATH" ticked, then try again.
  pause
)
