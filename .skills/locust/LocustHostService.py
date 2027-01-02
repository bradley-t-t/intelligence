#!/usr/bin/env python3
"""Runs the local model's server on the PC, and only while the owner is not using the PC.

    LocustHostService.py start    start the server; exits 0 when it is up or loading, 3 when the owner is using the PC
    LocustHostService.py serve    the server itself, ended the moment the owner is back

serve-model.cmd runs `start`. `start` runs `serve` as a scheduled task inside the owner's own sign-in, because Windows
tells no other sign-in, an SSH one included, when the keyboard was last touched. With nobody signed in, `serve` runs
without one and ends at the next sign-in. Standard library only; runs on the PC alone."""
import ctypes
import os
import subprocess
import sys
import time
import winreg
from ctypes import wintypes
from pathlib import Path

ROOT = Path.home() / ".local" / "llama.cpp"
SERVER = "llama-server.exe"
TASK = "Sunday Local Model"
VERDICT = ROOT / "host.txt"        # what the newest `serve` decided: "starting" or "in use"
IN_USE = 3                         # the exit code that says the owner is using the PC
AWAY_S = 900                       # the PC counts as in use until this long after the last key or mouse move
LOOK_S = 2
VERDICT_S = 20
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Six conversations run at once: a chat message takes four, and none of them waits behind a routine or pushes out the
# instructions the last reply already read. Seats nobody is using are cleared into a 1 GB store.
ARGS = ["-m", str(ROOT / "models" / "Muse-Glimmer-1.5-30B-Uncensored-IQ3_S_RCO.gguf"), "-a", "muse-glimmer-1.5-30b-uncensored",
        "--host", "127.0.0.1", "--port", "10100", "--api-prefix", "/inference", "--api-key", "local", "--jinja",
        "--chat-template-file", str(Path(__file__).resolve().with_name("muse-template.jinja")), "-c", "65536", "-np", "6",
        "--kv-unified", "--cache-ram", "1024", "--ctx-checkpoints", "4", "-ctk", "q8_0", "-ctv", "q8_0", "-fa", "on",
        "--fit", "on", "--fit-target", "384"]
REGISTER = """$ErrorActionPreference = 'Stop'
$a = New-ScheduledTaskAction -Execute '%s' -Argument '"%s" serve'
$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName '%s' -Action $a -Principal $p -Settings $s -Force | Out-Null"""


class LastInput(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]


class JobLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION, of which only the flags are set."""
    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
                ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2),
                ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def running(program):
    said = subprocess.run(["tasklist", "/nh", "/fi", "imagename eq " + program], capture_output=True, text=True,
                          errors="replace", creationflags=HIDDEN).stdout
    return program.lower() in said.lower()


def has_desktop():
    """True in the owner's own sign-in, False in a background one, which can see no keyboard and no screen."""
    session = wintypes.DWORD()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
    return session.value != 0


def idle_seconds():
    last = LastInput(ctypes.sizeof(LastInput), 0)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(last)):
        return 0.0
    return ((ctypes.windll.kernel32.GetTickCount() - last.tick) & 0xFFFFFFFF) / 1000


def full_screen():
    """True while a game, a film or a presentation fills the screen, which may go long without a key or the mouse."""
    state = ctypes.c_int()
    return ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (2, 3, 4)


def steam_game():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            return bool(winreg.QueryValueEx(key, "RunningAppID")[0]) and running("steam.exe")
    except OSError:
        return False


def in_use():
    if not has_desktop():
        return running("explorer.exe")
    return idle_seconds() < AWAY_S or full_screen() or steam_game()


def tie(server):
    """Ties the server to this process, so it never goes on with nothing left to stop it."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    job, limits = kernel.CreateJobObjectW(None, None), JobLimits(flags=0x2000)       # ends the server with this process
    if not (job and kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel.AssignProcessToJobObject(job, int(server._handle))):
        server.kill()
        raise ctypes.WinError(ctypes.get_last_error())


def serve():
    if running(SERVER):
        VERDICT.write_text("starting", encoding="utf-8")
        return 0
    if in_use():
        VERDICT.write_text("in use", encoding="utf-8")
        return IN_USE
    with open(ROOT / "serve.log", "wb") as log:
        server = subprocess.Popen([str(ROOT / "bin" / SERVER), *ARGS], stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, creationflags=HIDDEN)
        tie(server)
        VERDICT.write_text("starting", encoding="utf-8")
        while server.poll() is None:
            if in_use():
                server.kill()
                server.wait()
                return IN_USE
            time.sleep(LOOK_S)
    return server.returncode


def powershell(script):
    return subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True,
                          errors="replace", creationflags=HIDDEN)


def run_task():
    return subprocess.run(["schtasks", "/run", "/tn", TASK], capture_output=True, creationflags=HIDDEN).returncode == 0


def start():
    if running(SERVER):
        return 0
    me, python = Path(__file__).resolve(), Path(sys.executable).with_name("pythonw.exe")
    VERDICT.unlink(missing_ok=True)
    if not running("explorer.exe"):
        # A process made through WMI outlives the SSH connection that asked for it.
        return powershell("Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
                          "@{CommandLine='\"%s\" \"%s\" serve'} | Out-Null" % (python, me)).returncode
    if not run_task():
        made = powershell(REGISTER % (python, me, TASK))
        if made.returncode or not run_task():
            print("the task that serves the model could not be made: %s" % made.stderr.strip()[-300:], file=sys.stderr)
            return 1
    until = time.time() + VERDICT_S
    while time.time() < until:
        said = VERDICT.read_text(encoding="utf-8") if VERDICT.exists() else ""
        if said:
            return IN_USE if said == "in use" else 0
        time.sleep(0.2)
    return 1


if __name__ == "__main__":
    if sys.argv[1:] not in (["start"], ["serve"]):
        sys.exit(__doc__)
    sys.exit(start() if sys.argv[1] == "start" else serve())
