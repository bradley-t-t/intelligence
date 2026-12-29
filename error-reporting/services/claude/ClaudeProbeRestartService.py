"""Closes and reopens the Claude app, only when nobody would notice."""

import os
import re
import subprocess
import time

from ClaudeProbeApplyService import apply
from ClaudeProbeMachineService import (
    HOME, MAC_APP, WINDOWS, app_started, mac_processes, powershell, read_json)


def idle_minutes():
    """Minutes since anyone touched the console session, from `query user`."""
    try:
        out = subprocess.run(["query", "user"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines()[1:]:
        fields = line.split()
        if "console" not in fields:
            continue
        idle = fields[fields.index("console") + 3] if len(fields) > fields.index("console") + 3 else "none"
        if idle in ("none", "."):
            return 0
        days, _, rest = idle.rpartition("+")
        hours, _, minutes = rest.rpartition(":")
        try:
            return int(days or 0) * 1440 + int(hours or 0) * 60 + int(minutes)
        except ValueError:
            return None
    return 10 ** 6  # nobody signed in at the console


def mac_idle_minutes():
    """Minutes since the Mac's keyboard or mouse was touched, from the HID system."""
    try:
        out = subprocess.run(["ioreg", "-c", "IOHIDSystem"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    found = re.search(r'"HIDIdleTime" = (\d+)', out)
    return int(found.group(1)) // 60_000_000_000 if found else None


def recent_transcript_minutes():
    """Minutes since any Claude Code session here wrote to its transcript. A session driven by phone
    leaves the keyboard idle, so idle time alone would let a restart cut it off."""
    newest = 0.0
    root = os.path.join(HOME, ".claude", "projects")
    try:
        projects = list(os.scandir(root))
    except OSError:
        return None
    for project in projects:
        if not project.is_dir():
            continue
        try:
            for entry in os.scandir(project.path):
                if entry.name.endswith(".jsonl"):
                    newest = max(newest, entry.stat().st_mtime)
        except OSError:
            continue
    return None if not newest else (time.time() - newest) / 60


def busy_sessions():
    """Code sessions that used more than a second of CPU over a twenty-second look."""
    if WINDOWS:
        sample = ("$s = @{}; Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*claude-code*' } | "
                  "ForEach-Object { $s[$_.Id] = $_.CPU }; Start-Sleep 20; $busy = 0; "
                  "Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*claude-code*' } | "
                  "ForEach-Object { if ($s.ContainsKey($_.Id) -and ($_.CPU - $s[$_.Id]) -gt 1) { $busy++ } }; $busy")
        try:
            return int((powershell(sample) or "0").strip().splitlines()[-1])
        except (ValueError, IndexError):
            return 0
    before = {pid: cpu for pid, _, cpu, command in mac_processes() if "/claude-code/" in command}
    time.sleep(20)
    after = {pid: cpu for pid, _, cpu, command in mac_processes() if "/claude-code/" in command}
    return sum(1 for pid, cpu in after.items() if pid in before and cpu - before[pid] > 1)


def working_chats():
    """Chats on this Mac in the middle of something: a turn, a question, or a command left running."""
    working = 0
    root = os.path.join(HOME, ".claude", "sessions")
    try:
        names = [name for name in os.listdir(root) if name.endswith(".json")]
    except OSError:
        names = []
    alive = {pid for pid, _, _, _ in mac_processes()}
    for name in names:
        chat = read_json(os.path.join(root, name), {}) or {}
        if chat.get("pid") in alive and chat.get("status") not in (None, "idle"):
            working += 1
    try:
        commands = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True, errors="replace",
                                  timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        commands = ""
    return working + commands.count("/.claude/shell-snapshots/")


def quiet(min_idle):
    """Why the app can't be restarted right now, or None when nobody would notice."""
    idle = idle_minutes() if WINDOWS else mac_idle_minutes()
    if idle is None or idle < min_idle:
        return "someone is using the machine (idle %s min)" % idle
    written = recent_transcript_minutes()
    if written is not None and written < min_idle / 2:
        return "a Claude session wrote %d min ago" % written
    if not WINDOWS and working_chats():
        return "a chat is working or has a command running"
    if busy_sessions():
        return "a Code session is working"
    return None


def stop_app():
    if WINDOWS:
        powershell("Get-Process Claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*' "
                   "-or $_.Path -like '*claude-code*' } | Stop-Process -Force; Start-Sleep 5")
        return app_started() is None
    pids = [pid for pid, _, _, command in mac_processes() if command.endswith(MAC_APP)]
    for pid in pids:
        try:
            os.kill(pid, 15)  # the app quits cleanly on SIGTERM, as it does from the menu
        except OSError:
            pass
    for _ in range(30):
        if app_started() is None:
            return True
        time.sleep(1)
    for pid in pids:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    time.sleep(2)
    return app_started() is None


def start_app():
    if WINDOWS:
        # A process started over ssh lands in session 0, where nobody can see it, so the
        # launch goes through a one-off scheduled task in the signed-in user's session.
        powershell(
            "$app = (Get-StartApps | Where-Object { $_.Name -eq 'Claude' } | Select-Object -First 1).AppID; "
            "$a = New-ScheduledTaskAction -Execute 'explorer.exe' -Argument ('shell:AppsFolder\\' + $app); "
            "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive; "
            "Register-ScheduledTask -TaskName 'ClaudeSyncRelaunch' -Action $a -Principal $p -Force | Out-Null; "
            "Start-ScheduledTask -TaskName 'ClaudeSyncRelaunch'; Start-Sleep 20; "
            "Unregister-ScheduledTask -TaskName 'ClaudeSyncRelaunch' -Confirm:$false", timeout=180)
    else:
        # The app keeps what it is opened with, and this runs inside a remote login, so only plain values go in.
        plain = {name: os.environ[name] for name in ("HOME", "USER", "LOGNAME", "SHELL") if name in os.environ}
        plain["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
        for turn in range(60):
            if app_started() is not None:
                break
            if turn % 10 == 0:  # an open made while the updater swaps the app in is lost, so it is made again
                subprocess.run(["/usr/bin/open", "-g", "-a", "Claude"], capture_output=True, timeout=60, env=plain)
            time.sleep(1)
    return app_started() is not None


def apply_app(payload, min_idle):
    """Writes the app's own files, which only works while the app is closed (a running app writes
    its copy back within seconds). An open app is restarted only when nobody would notice."""
    if app_started() is None:
        return {"applied": True, "done": apply(payload)}
    why = quiet(min_idle)
    if why:
        return {"applied": False, "why": why}
    if not stop_app():
        return {"applied": False, "why": "the app didn't close"}
    done = apply(payload)
    return {"applied": True, "restarted": start_app(), "done": done}
