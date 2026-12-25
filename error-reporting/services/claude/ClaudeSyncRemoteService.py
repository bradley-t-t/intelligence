"""Runs the probe on one machine over ssh, and sends the PC its test prompt."""

import base64
import json
import os
import re
import subprocess

from ClaudeSyncStateService import BASE

PROBE_PATH = os.path.join(BASE, "probe.py")
# The modules probe.py imports, each after the ones it needs. The other machines hold none of them, so a module
# missing here breaks the probe there.
PROBE_MODULES = ("ClaudeProbeMachineService", "ClaudeProbeConnectorService", "ClaudeProbeHookService",
                 "ClaudeProbeLoginService", "ClaudeProbeApplyService", "ClaudeProbeSetupListService",
                 "ClaudeProbeArchiveService", "ClaudeProbeHookWriteService", "ClaudeProbeSetupWriteService",
                 "ClaudeProbeRestartService", "ClaudeProbeVersionService", "ClaudeProbeFolderService")
# %a keeps the packed source ASCII, so no machine's own encoding can change it.
PROBE_LOADER = """import sys, types
for name, text in %a:
    module = sys.modules[name] = types.ModuleType(name)
    exec(compile(text, name + ".py", "exec"), module.__dict__)
"""
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15"]
TEST_PROMPT = "Reply with just the word ok"


class Offline(Exception):
    pass


def packed_modules():
    """Python that loads PROBE_MODULES from its own text, to go in front of probe.py's source."""
    packed = []
    for name in PROBE_MODULES:
        with open(os.path.join(BASE, name + ".py")) as handle:
            packed.append((name, handle.read()))
    return PROBE_LOADER % (packed,)


def remote(host, *args, timeout=180, payload=None):
    """Runs probe.py on a machine (host None means here, no ssh) and returns its JSON output.
    A payload too big for cmd.exe's 8191-character limit goes into the probe's source instead."""
    with open(PROBE_PATH) as handle:
        source = packed_modules() + handle.read()
    if payload is not None:
        encoded = base64.b64encode(json.dumps(payload).encode()).decode()
        source = "SETUP_PAYLOAD = %r\n" % encoded + source
    command = ["python3", "-"] + list(args) if host is None else SSH + [host, "python3 - " + " ".join(args)]
    try:
        result = subprocess.run(command, input=source, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Offline("no answer in %ds" % timeout)
    if result.returncode == 255:
        raise Offline((result.stderr or "ssh failed").strip().splitlines()[-1][:200])
    for line in result.stdout.splitlines():
        if line.startswith("@claude-sync "):
            return json.loads(line[len("@claude-sync "):])
    raise RuntimeError(("the probe printed nothing (exit %d): %s" % (
        result.returncode, (result.stderr or result.stdout).strip()[-300:])).strip())


def prompt_test(host):
    """Sends the PC a one-word prompt the way the app does; returns (ok, detail). A hook whose
    script is missing blocks it."""
    command = ('cd /d %%USERPROFILE%% && claude -p --no-session-persistence --model haiku "%s"'
               % TEST_PROMPT)
    try:
        result = subprocess.run(SSH + [host, command], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return None, "no answer in 300s"
    text = "\n".join(line for line in (result.stdout + "\n" + result.stderr).splitlines()
                     if line.strip() and "SEP-2352" not in line)
    if re.search(r"blocked by hook", text, re.I):
        reason = [line for line in text.splitlines() if line.strip()][:3]
        return False, " / ".join(reason)[:400]
    if re.search(r"\bok\b", text, re.I) and result.returncode == 0:
        return True, ""
    return None, (text.strip().splitlines() or ["exit %d" % result.returncode])[-1][:300]
