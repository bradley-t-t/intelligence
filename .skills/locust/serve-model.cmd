@echo off
rem Starts Sunday's local model on the PC, on 127.0.0.1:10100 under /inference. Anything that needs the model runs
rem this when the port is quiet. It ends with 3, and starts nothing, while the owner is using the PC.
python "%~dp0LocustHostService.py" start
