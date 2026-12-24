#!/usr/bin/env python3
"""Starts a Claude Code session on the Mac mini about one alert, or one broken routine, on the Systems Index, whichever Mac the
page is open on.

    AlertSessionService.py < JSON     run on the Mac mini: {number or routine, kind, problem, name, text};
                                      prints {url, name}

The session runs in the background with Remote Control on, so it is in the Claude app's Code list on every computer and on
the phone from its first second. The Mac mini's screen stays locked, so nothing here may need a window or a keystroke.
"""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve()
MINI = "trenton-mini"
REPO = Path.home() / "Development/GitHub/AI/intelligence"
SERVICE = "Development/GitHub/AI/intelligence/error-reporting/services/systems/" + HERE.name
# Runs a command in the signed-in session, where the keychain that holds Claude's sign-in can be read.
SIGNED_IN = Path.home() / "Development/GitHub/AI/sunday/clients/ios/scripts/gui-run.sh"
CLAUDE = Path.home() / ".local/bin/claude"
MAX_TEXT = 4000
LINK_TRIES = 40

ASK = """I have a question about alert {number} on the Systems Index, "{problem}".

{text}

Read the ticket first: ssh sunday '~/bin/tickets issue view {number} --comments'. It holds what goes wrong, what the alert \
needs from me and every way that was already tried. Check the live state before you answer. This is a question, so change \
nothing and leave the ticket as it is until I say otherwise in this session."""

FIX = """Fix alert {number} on the Systems Index, "{problem}".

{text}

Read the ticket first: ssh sunday '~/bin/tickets issue view {number} --comments'. It holds what goes wrong, what the alert \
needs from me and every way that was already tried. My words above are my answer to what it needs. If they leave a choice \
open that only I can make, ask me here. Once the fix is proved, comment on the ticket with what was done and how it was \
proved, then close it with ssh sunday '~/bin/tickets issue close {number}', which takes the alert off the page."""


ROUTINE = """The Systems Index lists the routine {routine} as not working: "{problem}".

{text}

Read its latest runs first, in ~/routine-logs/run-ledger.tsv and ~/routine-logs on Sunday (ssh sunday), and any open ticket that \
names it (ssh sunday '~/bin/tickets issue list --state open'). """

ROUTINE_ASK = ROUTINE + """Check the live state before you answer. This is a question, so change nothing until I say otherwise \
in this session."""

ROUTINE_FIX = ROUTINE + """Fix the cause, never the reading, and prove it with a clean run of the routine: the page takes it off \
the list once the run ledger holds one. If the fix leaves a choice open that only I can make, ask me here. Close any ticket the \
fix settles, with what was done and how it was proved."""


def plain(value, most):
    return " ".join(str(value or "").split())[:most]


def checked(given):
    """The request with every field in the shape the prompt needs, or a refusal."""
    number, routine, kind = str(given.get("number") or ""), str(given.get("routine") or ""), given.get("kind")
    text = str(given.get("text") or "").strip()[:MAX_TEXT]
    known = re.fullmatch(r"[a-z0-9][a-z0-9-]{1,59}", routine) if routine else re.fullmatch(r"\d{1,9}", number)
    if not known or kind not in ("ask", "fix") or not text:
        raise ValueError("An alert's number or a routine's id, ask or fix, and some words are needed.")
    return {"number": number, "routine": routine, "kind": kind, "text": text, "problem": plain(given.get("problem"), 90).replace('"', "'"),
            "name": plain(given.get("name"), 40)}


def link(ident):
    """The session's address in the Claude app, which it writes to its transcript once Remote Control connects."""
    for _ in range(LINK_TRIES):
        for path in (Path.home() / ".claude/projects").glob("*/%s-*.jsonl" % ident):
            found = re.search(r'"subtype":"bridge_status".*?"url":"(https://claude\.ai/code/[\w-]+)"', path.read_text(errors="replace"))
            if found:
                return found.group(1)
        time.sleep(0.5)
    return ""


def start(given):
    """Starts the session on this computer, which has to be the Mac mini."""
    given = checked(given)
    routine = " ".join(word.capitalize() for word in given["routine"].split("-"))
    name = "%s / Alert %s" % (given["name"] or routine or "Systems Index", "Fix" if given["kind"] == "fix" else "Question")
    ask, fix = (ROUTINE_ASK, ROUTINE_FIX) if given["routine"] else (ASK, FIX)
    prompt = (fix if given["kind"] == "fix" else ask).format(**given)
    done = subprocess.run([str(SIGNED_IN), str(CLAUDE), "--bg", "--remote-control", name, "--name", name, prompt],
                          cwd=REPO, capture_output=True, text=True, timeout=60)
    ident = re.search(r"backgrounded\W+([0-9a-f]{8})\b", done.stdout)
    if done.returncode or not ident:
        raise RuntimeError("The session did not start: " + ((done.stdout + done.stderr).strip()[-300:] or "no output"))
    return {"url": link(ident.group(1)), "name": name}


def send(given):
    """Asks the Mac mini for the session, from either Mac."""
    given = checked(given)
    if SIGNED_IN.exists() and "mini" in Path.home().name:
        return start(given)
    done = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", MINI, "/usr/bin/python3", SERVICE],
                          input=json.dumps(given), capture_output=True, text=True, timeout=110)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[-300:] or "The Mac mini did not answer.")
    return json.loads(done.stdout.strip().splitlines()[-1])


if __name__ == "__main__":
    try:
        print(json.dumps(start(json.load(sys.stdin))))
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
