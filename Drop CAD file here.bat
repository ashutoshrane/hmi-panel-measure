@echo off
rem Drag an .igs file onto this file. It starts the offline AI if needed, looks at the model, then measures it.
if "%~1"=="" (
  echo Drag an .igs file onto this file.
  pause
  exit /b 1
)
curl -s -o nul http://127.0.0.1:11434/api/version || (
  echo Starting the offline AI...
  if exist "%~dp0start_ai.bat" (start "Offline AI" /min cmd /c "%~dp0start_ai.bat") else (start "Offline AI" /min cmd /c "%~dp0..\offline_ai\start_ai.bat")
  curl -s -o nul --retry 30 --retry-delay 1 --retry-connrefused http://127.0.0.1:11434/api/version
)
python -I "%~dp0analyse.py" "%~1" "%~dp0results_%~n1" && start "" "%~dp0results_%~n1\report.html"
pause
