@echo off
rem Serves Sunday's local model on the PC, on 127.0.0.1:10100 under /inference. Anything that needs the model
rem runs this when the port is quiet; a second start while one is up or still loading ends here.
rem Six conversations run at once: a chat message takes four, and none of them waits behind a routine or
rem pushes out the instructions the last reply already read. Seats nobody is using are cleared
rem into a 1 GB store, so new conversations always fit.
tasklist /fi "imagename eq llama-server.exe" | find /i "llama-server.exe" >nul && exit /b 0
set "ROOT=%USERPROFILE%\.local\llama.cpp"
"%ROOT%\bin\llama-server.exe" -m "%ROOT%\models\Muse-Glimmer-1.5-30B-Uncensored-IQ3_S_RCO.gguf" -a muse-glimmer-1.5-30b-uncensored --host 127.0.0.1 --port 10100 --api-prefix /inference --api-key local --jinja --chat-template-file "%~dp0muse-template.jinja" -c 65536 -np 6 --kv-unified --cache-ram 1024 --ctx-checkpoints 4 -ctk q8_0 -ctv q8_0 -fa on --fit on --fit-target 384 > "%ROOT%\serve.log" 2>&1
