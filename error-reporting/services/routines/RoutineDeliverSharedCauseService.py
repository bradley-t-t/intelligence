"""Folds failures with one cause outside the routines, a usage limit or a Mac that is off, onto one
hold and one ticket."""
import os
import re
import subprocess
import sys


def shared_hold():
    """The shared-hold module, or None where it is not installed yet. Guarded, because a routine
    that cannot read the hold still has to be able to report its own failure."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
        import routine_shared_hold
        return routine_shared_hold
    except Exception:
        return None


# A failure that says the Mac is off, in the wordings the routines use for it ("because the Mac does
# not answer", "trenton-mini is not answering", "trenton-mini has not answered for 30 hours"), and
# the ones with the Mac as the object ("could not be read from the Mac", "could not reach trenton-mini").
MAC_DOWN = re.compile(
    r"\b(?:the mac(?: mini)?|trenton-mini|mac)\b[^.;|]{0,40}?\b(?:does not answer|doesn't answer|did not answer|"
    r"didn't answer|is not answering|isn't answering|not answering|has not answered|hasn't answered|"
    r"is unreachable|unreachable|is off\b|is asleep|cannot be reached|can't be reached|"
    r"could not be reached|not reached)"
    r"|\b(?:could not|couldn't|cannot|can't|unable to|failed to) (?:be read from|be fetched from|"
    r"read from|reach|connect to) (?:the mac(?: mini)?|trenton-mini|mac)\b", re.I)
# The clause offbox-watch writes beside a Mac task it has not heard from.
MAC_AWAKE = re.compile(r"only runs while that computer is awake", re.I)
MAC_PROBE = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "trenton-mini", "true"]


def mac_only(reason):
    """True when every clause of the reason is the Mac not answering. A reason that also names
    something else is not folded, so a real failure beside a closed lid is still heard on its own."""
    clauses = [part.strip() for part in re.split(r"[;|]", str(reason or "")) if part.strip()]
    return bool(clauses) and all(MAC_DOWN.search(part) or MAC_AWAKE.search(part)
                                 for part in clauses)


def mac_answers():
    """Whether the Mac answers ssh from here right now. A probe that cannot run counts as an answer,
    so a broken probe never folds a failure that should be heard."""
    try:
        return subprocess.run(MAC_PROBE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=25).returncode == 0
    except subprocess.TimeoutExpired:
        return False
    except OSError:
        return True


def shared_cause(routine, reason, status, over_limit):
    """(the hold, True when this routine is the first to report the cause), or (None, False) when
    nothing shared is in play.

    A limit is recognised by its wording. Everything else is recognised by its shape: enough
    routines failing close enough together that one thing they share is down. The second needs no
    wording, which is the only way this holds for a cause nobody has met yet."""
    module = shared_hold()
    if module is None:
        return None, False
    try:
        if over_limit:
            first = module.hold("limit", routine, reason)
        elif status != 0 and module.together(routine):
            first = module.hold("together", routine, reason)
        elif mac_only(reason) and (module._read() or {}).get("cause") in (None, "mac"):
            # A Mac that is off fails each routine that needs it hours apart, too far apart for
            # the count above. The wording says it is the Mac and the probe confirms it.
            if mac_answers():
                module.drop("mac")
                return None, False
            first = module.hold("mac", routine, reason)
        else:
            return None, False
        return module.live() or {}, first
    except Exception:
        return None, False


def hold_reason(kept=None):
    """The shared cause in the owner's words, for a ticket, an email or a log line."""
    module = shared_hold()
    try:
        return module.reason(kept) if module else "a cause outside the routine"
    except Exception:
        return "a cause outside the routine"


def hold_ticket(number):
    """Keep the one ticket's number on the hold, so every routine folded onto it afterwards writes
    there instead of filing its own."""
    module = shared_hold()
    if module is None or not number:
        return
    try:
        kept = module.live()
        if kept and not kept.get("ticket"):
            kept["ticket"] = number
            module._write(kept)
    except Exception:
        pass
