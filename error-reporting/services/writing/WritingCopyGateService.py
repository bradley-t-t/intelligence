"""The writing pass's copywriting gate: hooks that arm it, record what is written, and refuse the
ending while that copy is flagged."""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from WritingScoreService import (STATE_DIR, ScannerUnavailable, _lib, blocking_issues, context,
                                 describe, is_candidate, scan)

read_transcript = getattr(_lib, "read_transcript", None)
final_reply = getattr(_lib, "final_reply", None)


# The copywriting gate: the skill's copy can go out in a reply or into a tree nobody here owns, so
# once armed, every written text file is recorded and scored fresh at the stop.

COPY_SKILL = "copywriting"
COPY_OVERRIDE = "INTELLIGENCE_ALLOW_COPY"
VENDOR_MARKER = getattr(_lib, "VENDOR_MARKER", "VENDOR.txt") if _lib else "VENDOR.txt"


def hook_payload():
    """The hook event on stdin. An unreadable one is an empty one."""
    try:
        return json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        return {}


def hook_session(payload):
    return str(payload.get("session_id")
               or os.environ.get("CLAUDE_CODE_SESSION_ID") or "")


def copy_marker(session):
    """Where an armed gate lives, or None where it cannot have one."""
    if STATE_DIR is None or not session:
        return None
    return STATE_DIR / ("copy-%s.json" % re.sub(r"[^A-Za-z0-9_-]", "", session))


def copy_load(session):
    marker = copy_marker(session)
    if marker is None or not marker.is_file():
        return None
    try:
        return json.loads(marker.read_text())
    except (OSError, ValueError):
        # A marker that cannot be read is a gate that cannot be answered, so it
        # counts as absent rather than as an unanswerable refusal.
        return None


def copy_save(session, record):
    marker = copy_marker(session)
    if marker is None:
        return
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps(record, indent=2, sort_keys=True))


def copy_clear(session):
    marker = copy_marker(session)
    if marker is not None:
        try:
            marker.unlink()
        except OSError:
            pass


def copy_recordable(path):
    """Whether a written path is one the gate scores at the stop."""
    try:
        p = Path(path)
        if not p.is_absolute():
            p = (Path.cwd() / p).resolve()
        if not p.is_file():
            return False
        vendored = {d for d in p.parents if (d / VENDOR_MARKER).is_file()}
        return is_candidate(p, vendored)
    except OSError:
        return False


def cmd_hook_skill():
    """PostToolUse(Skill): arms the gate when the copywriting skill is invoked. It never refuses, and
    a plugin prefix on the skill name arms the same gate."""
    payload = hook_payload()
    skill = str((payload.get("tool_input") or {}).get("skill") or "")
    if not re.fullmatch(r"(?:.*:)?%s" % COPY_SKILL, skill):
        return 0
    session = hook_session(payload)
    record = copy_load(session) or {
        "armed": datetime.now(timezone.utc).isoformat(), "paths": [],
    }
    copy_save(session, record)
    return 0


def cmd_hook_edit():
    """PostToolUse(Write|Edit): records a written path while the gate is armed."""
    payload = hook_payload()
    session = hook_session(payload)
    record = copy_load(session)
    if record is None:
        return 0
    path = str((payload.get("tool_input") or {}).get("file_path") or "")
    if path and copy_recordable(path):
        resolved = str(Path(path).resolve())
        if resolved not in record.get("paths", []):
            record.setdefault("paths", []).append(resolved)
            copy_save(session, record)
    return 0


def copy_reply(payload):
    """The text of the reply the stop is ending, as one scorable body."""
    path = payload.get("transcript_path")
    if not path or not Path(path).exists():
        return ""
    try:
        text, _ = final_reply(read_transcript(path))
        return text or ""
    except Exception:
        return ""


def cmd_guard_stop():
    """Stop: refuses while copy the skill produced still scores blocked. The reply is scored too, since
    copy is often handed back to paste; a reply under the word floor is unscorable and passes."""
    payload = hook_payload()
    session = hook_session(payload)
    record = copy_load(session)
    if record is None:
        return 0
    if os.environ.get(COPY_OVERRIDE) == "1":
        copy_clear(session)
        return 0

    paths = [p for p in record.get("paths", []) if Path(p).is_file()]
    ctx = context()
    root = ctx[0] if ctx else None
    allows = ctx[2].get("allows", {}) if ctx else {}
    every_allow = {key for keys in allows.values() for key in keys}

    flagged = []
    try:
        for result in (scan(paths, root=root) if paths else []):
            if result.get("error"):
                continue
            issues = blocking_issues(result, allows.get(result["label"], {}))
            if issues:
                flagged.append((result["label"], issues))
        reply = copy_reply(payload)
        if reply.strip():
            for result in scan([], root=root, stdin_label="the reply being sent",
                               stdin_text=reply):
                if result.get("error"):
                    continue
                issues = blocking_issues(result, every_allow)
                if issues:
                    flagged.append((result["label"], issues))
    except ScannerUnavailable as err:
        # An unrunnable detector leaves the copy unchecked, so refuse and name the way out.
        print(f"BLOCKED: the copywriting gate could not score the copy it holds.\n\n"
              f"  {err}\n\n"
              f"  {COPY_OVERRIDE}=1 stands the gate down.\n",
              file=sys.stderr)
        return 2

    if not flagged:
        copy_clear(session)
        return 0

    listing = []
    for label, issues in flagged:
        listing.append(f"  {label}")
        listing += [f"    {describe(issue)}" for issue in issues]

    print(
        "BLOCKED: the copy written here still reads as AI writing.\n"
        "\n"
        "The copywriting skill's closing gate is unanswered. Rewrite the phrases\n"
        "below — the avoid-ai-writing standard has the replacements — and the\n"
        "gate opens on the next stop.\n"
        "\n"
        + "\n".join(listing) + "\n"
        "\n"
        "Check your work:\n"
        "\n"
        "  ~/bin/writing-pass.py check <path>\n"
        "\n"
        "A phrase that is right as written is retired once, with the reason:\n"
        "\n"
        "  ~/bin/writing-pass.py allow <path> <type> <phrase> --reason \"...\"\n"
        "\n"
        f"  {COPY_OVERRIDE}=1 stands the gate down.\n",
        file=sys.stderr,
    )
    return 2
