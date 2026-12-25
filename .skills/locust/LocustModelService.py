"""The way to the local model on the PC, and one answer from it."""

import base64
import json
import os
import socket
import subprocess
import threading
import time
import urllib.request

                          # the hook's 450 seconds, and is cut when the hook gives up on it (2026-12-24)
WINDOWS = os.name == "nt"
PC_SSH, MODEL_PORT = "trentons-desktop", 10100
TRY_S, CHECK_S = 900, 300  # the model reads about 60 tokens a second and writes about 5
CONTEXT = 60000


class Model:
    """The way to the model: direct on the PC, an SSH tunnel anywhere else."""

    def __init__(self, stop):
        self.port, self.tunnel, self.id, self.lock, self.stop = MODEL_PORT, None, "", threading.Lock(), stop

    def answers(self):
        try:
            r = urllib.request.Request("http://127.0.0.1:%d/inference/v1/models" % self.port,
                                       headers={"Authorization": "Bearer local"})
            with urllib.request.urlopen(r, timeout=5) as f:
                ids = [m["id"] for m in json.load(f).get("data", [])]
            self.id = ids[0] if ids else ""
            return bool(self.id)
        except (OSError, ValueError):
            return False

    def busy(self):
        """How many conversations the server is working on now; 0 when it will not say."""
        try:
            r = urllib.request.Request("http://127.0.0.1:%d/inference/slots" % self.port,
                                       headers={"Authorization": "Bearer local"})
            with urllib.request.urlopen(r, timeout=5) as f:
                return sum(1 for s in json.load(f) if s.get("is_processing"))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0

    def open(self):
        if WINDOWS or (self.tunnel and self.tunnel.poll() is None):
            return
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.tunnel = subprocess.Popen(
            ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes", "-o", "ConnectTimeout=20",
             "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
             "-L", "127.0.0.1:%d:127.0.0.1:%d" % (self.port, MODEL_PORT), PC_SSH],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def start(self):
        """The model's server on the PC, as a process that outlives the connection that started it."""
        ps = "; ".join([
            '$cmd="cmd.exe /c `"$env:USERPROFILE\\.claude\\skills\\locust\\serve-model.cmd`""',
            "Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
            "-Arguments @{CommandLine=$cmd; CurrentDirectory=$env:USERPROFILE} | Out-Null"])
        cmd = ["powershell", "-NoProfile", "-EncodedCommand", base64.b64encode(ps.encode("utf-16le")).decode()]
        if not WINDOWS:
            cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", PC_SSH, " ".join(cmd)]
        return subprocess.run(cmd, capture_output=True, timeout=90).returncode == 0

    def ready(self):
        """True once the model answers, starting it when it is off."""
        with self.lock:
            for attempt in range(2):
                self.open()
                for _ in range(20 if attempt == 0 else 220):
                    if self.stop.is_set():
                        return False
                    if self.answers():
                        return True
                    if self.tunnel and self.tunnel.poll() is not None:
                        self.open()
                    time.sleep(1)
                if attempt == 0 and not self.start():
                    return False
            return False

    def close(self):
        if self.tunnel:
            self.tunnel.kill()


def ask_model(model, messages):
    """One answer from the model, with no tools: (the words, tokens read, tokens written)."""
    body = {"model": model.id, "max_tokens": 900, "temperature": 0.2, "thinking": {"type": "disabled"}, "messages": messages}
    r = urllib.request.Request("http://127.0.0.1:%d/inference/v1/messages" % model.port, json.dumps(body).encode(),
                               {"Content-Type": "application/json", "Authorization": "Bearer local",
                                "anthropic-version": "2023-06-01"})
    with urllib.request.urlopen(r, timeout=TRY_S) as f:
        said = json.load(f)
    used = said.get("usage") or {}
    return ("".join(b.get("text", "") for b in said.get("content") or []).strip(),
            sum(used.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")),
            used.get("output_tokens") or 0)
