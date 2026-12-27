@echo off
rem Runs the AI on this PC only: own model folder, local address, cloud features off.
set OLLAMA_MODELS=%~dp0models
set OLLAMA_HOST=127.0.0.1:11434
set OLLAMA_NO_CLOUD=1
"%~dp0ollama\ollama.exe" serve
