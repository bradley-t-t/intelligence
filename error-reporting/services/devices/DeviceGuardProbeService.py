"""Runs a device's probe, here or over SSH, and reads what it printed."""

import os
import subprocess

BASE = os.path.dirname(os.path.abspath(__file__))

PROBES = {"mac": "probe_mac.sh", "linux": "probe_linux.sh", "windows": "probe_windows.ps1"}
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15"]
REMOTE_PS1 = "device-guard-probe.ps1"

# Entries Windows writes and removes by itself on every restart.
TRANSIENT_PREFIXES = {"run-keys": ("Application Restart #",)}


def parse(output):
    """The probe's lines as lists, facts, infos and alerts."""
    lists, facts, infos, alerts = {}, {}, {}, []
    for raw in output.splitlines():
        line = raw.rstrip("\r")
        kind, _, rest = line.partition(" ")
        if kind == "@alert" and rest:
            alerts.append(rest)
            continue
        name, _, value = rest.partition(" ")
        if not name:
            continue
        if kind == "@list":
            if any(value.startswith(p) for p in TRANSIENT_PREFIXES.get(name, ())):
                continue
            lists.setdefault(name, set()).add(value)
        elif kind == "@fact":
            facts[name] = value
        elif kind == "@info":
            infos[name] = value
    return lists, facts, infos, alerts


def run_probe(device, patch):
    """Runs one device's probe and returns its output, or raises with the reason."""
    kind = device["kind"]
    script_path = os.path.join(BASE, PROBES[kind])
    timeout = device.get("timeout_seconds", 2400 if patch else 600)
    if kind == "windows":
        copy = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
                               script_path, "%s:%s" % (device["ssh"], REMOTE_PS1)],
                              capture_output=True, text=True, timeout=120)
        if copy.returncode != 0:
            raise RuntimeError((copy.stderr or "scp failed").strip()[-300:])
        command = "powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File %s%s" % (
            REMOTE_PS1, " patch" if patch else "")
        result = subprocess.run(SSH + [device["ssh"], command], capture_output=True, text=True,
                                timeout=timeout)
    else:
        with open(script_path) as handle:
            script = handle.read()
        shell = "bash -s" if kind == "mac" else "sh -s"
        argv = shell.split() if device.get("local") else SSH + [device["ssh"], shell]
        result = subprocess.run(argv, input=script, capture_output=True, text=True, timeout=timeout)
    if "@" not in result.stdout:
        raise RuntimeError((result.stderr or "the probe printed nothing (exit %d)" % result.returncode).strip()[-300:])
    return result.stdout
