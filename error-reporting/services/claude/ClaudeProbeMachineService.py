"""The machine the probe runs on: its home, its Claude app's folder and process, and its JSON files."""

import glob
import json
import os
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
WINDOWS = sys.platform == "win32"


def app_dir():
    """Where the Claude app keeps its config. On Windows, of the Store build's virtualised folder,
    Local\\Claude-Data\\claude_<id> and Roaming\\Claude, the one whose config was written last wins."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA", os.path.join(HOME, "AppData", "Local"))
        roaming = os.path.join(os.environ.get("APPDATA", os.path.join(HOME, "AppData", "Roaming")), "Claude")
        found = glob.glob(os.path.join(local, "Packages", "Claude_*", "LocalCache", "Roaming", "Claude")) + \
            glob.glob(os.path.join(local, "Claude-Data", "claude_*")) + [roaming]
        configs = [d for d in found if os.path.exists(os.path.join(d, "claude_desktop_config.json"))]
        if configs:
            return max(configs, key=lambda d: os.path.getmtime(os.path.join(d, "claude_desktop_config.json")))
        return roaming
    return os.path.join(HOME, "Library", "Application Support", "Claude")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def read_bytes(path):
    """A file's bytes, or b"" when there is no file."""
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return b""


MAC_APP = "/Claude.app/Contents/MacOS/Claude"


def mac_processes():
    """(pid, seconds running, cpu seconds, command) for every process, from ps."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,etime=,time=,comm="], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4:
            try:
                rows.append((int(parts[0]), elapsed_seconds(parts[1]), cpu_seconds(parts[2]), parts[3]))
            except ValueError:
                continue
    return rows


def cpu_seconds(text):
    whole, _, fraction = text.partition(".")
    return elapsed_seconds(whole) + (float("0." + fraction) if fraction else 0.0)


def app_started():
    """When the Claude app's main process started, as epoch seconds, or None if it isn't running."""
    if WINDOWS:
        script = ("$p = Get-Process Claude -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*\\WindowsApps\\Claude_*' -or $_.Path -like '*\\AnthropicClaude\\*' } | "
                  "Sort-Object StartTime | Select-Object -First 1; if ($p) { ([DateTimeOffset]$p.StartTime).ToUnixTimeSeconds() }")
        try:
            return int(powershell(script).strip().splitlines()[-1])
        except (ValueError, IndexError):
            return None
    ages = [age for _, age, _, command in mac_processes() if command.endswith(MAC_APP)]
    return int(time.time() - max(ages)) if ages else None


def elapsed_seconds(text):
    days, _, rest = text.rpartition("-")
    parts = [int(p) for p in rest.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return int(days or 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]


def powershell(script, timeout=120):
    try:
        return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
