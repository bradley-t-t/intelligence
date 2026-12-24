#!/usr/bin/env python3
"""Emails sales@ at most once a day when a client's Stripe billing needs a look.
Stripe is only read, with a read-only key; each problem is emailed at most three times."""
import copy
import json
import os
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from ClientMonitorBillingService import CENTRAL, DASHBOARD, day, flag, read_billing
from ClientMonitorSourceService import USER_AGENT, Unreachable, read_roster

SUPABASE_DASHBOARD = "https://supabase.com/dashboard/project/gujgtjqqurildqurpffh"
RESEND = "https://api.resend.com/emails"
RECIPIENT = "sales@taylorurl.com"
FROM = "TaylorURL Website <website@taylorurl.com>"
STATE = Path(__file__).resolve().parent / "state.json"
EMAILS_PER_FLAG = 3


def look(state, now):
    """Today's flags, whether billing was read, and a line for the log."""
    flags, notes = {}, []
    try:
        roster = read_roster()
        state["roster"] = dict(roster, read_on=now.strftime("%Y-%m-%d"))
    except Unreachable as problem:
        roster = state.get("roster")
        fallback = (" It used the client list it read on %s instead."
                    % day(datetime.strptime(roster["read_on"], "%Y-%m-%d")
                          .replace(hour=12, tzinfo=CENTRAL).timestamp())
                    if roster else " Without a client list, billing wasn't checked.")
        flags["reach:supabase"] = flag(
            "The monitor itself", "it couldn't read the client list from Supabase (%s).%s"
            % (problem, fallback), "none", day(now.timestamp()), SUPABASE_DASHBOARD)
        notes.append("supabase unreachable: %s" % problem)
    if not roster:
        return flags, False, notes
    try:
        billing, count = read_billing(roster, now)
    except Unreachable as problem:
        flags["reach:stripe"] = flag(
            "The monitor itself", "it couldn't reach Stripe (%s), so billing wasn't checked today"
            % problem, "none", day(now.timestamp()), DASHBOARD)
        notes.append("stripe unreachable: %s" % problem)
        return flags, False, notes
    notes.append("%d clients read" % count)
    flags.update(billing)
    return flags, True, notes


def reconcile(state, flags, billing_read, today):
    """Bring state.json up to today and return the flags still owed an email.
    A flag missing today is forgotten, unless Stripe could not be read: then flags stay as they are."""
    known = state.setdefault("flags", {})
    for key in list(known):
        if key not in flags and (billing_read or key.startswith("reach:")):
            del known[key]
    for key in flags:
        known.setdefault(key, {"first_seen": today, "send_count": 0, "last_sent": None})
    return [key for key in flags
            if known[key]["send_count"] < EMAILS_PER_FLAG and known[key]["last_sent"] != today]


def compose(flags, due, known):
    order = sorted(due, key=lambda key: (not key.startswith("reach:"), flags[key]["client"], key))
    count = len(order)
    subject = "Client billing: %d %s" % (count, "thing needs a look" if count == 1
                                         else "things need a look")
    lines = ["%d %s in client billing today." % (count, "thing needs a look" if count == 1
                                                 else "things need a look"), ""]
    for number, key in enumerate(order, 1):
        item, seen = flags[key], known[key]
        first = datetime.strptime(seen["first_seen"], "%Y-%m-%d")
        lines += [
            "%d. %s" % (number, item["client"]),
            "   What's wrong: %s%s" % (item["problem"][0].upper(), item["problem"][1:]),
            "   Amount: %s" % item["amount"],
            "   Date: %s" % item["date"],
            "   %s: %s" % ("Link" if key == "reach:supabase" else "Stripe", item["link"]),
            "   First noticed %s %d. This is email %d of %d about it."
            % (first.strftime("%b"), first.day, seen["send_count"] + 1, EMAILS_PER_FLAG),
            "",
        ]
    lines.append("Each item comes up in at most %d daily emails and then goes quiet. If it "
                 "clears and comes back later, it starts over." % EMAILS_PER_FLAG)
    return subject, "\n".join(lines)


def send(subject, text):
    key = os.environ.get("RESEND_API_KEY")
    if not key:
        raise RuntimeError("RESEND_API_KEY is not set; run under with-credential.py")
    body = json.dumps({"from": FROM, "to": [RECIPIENT], "subject": subject, "text": text}).encode()
    request = urllib.request.Request(RESEND, data=body, method="POST", headers={
        "Authorization": "Bearer %s" % key, "Content-Type": "application/json",
        "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode()).get("id")


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    temporary = STATE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, STATE)


def past_emails(flags, known):
    """Problems still open after their last email, which the email no longer mentions."""
    return ["%s: %s (open since %s)" % (flags[key]["client"], flags[key]["problem"], known[key]["first_seen"])
            for key in sorted(flags) if known[key]["send_count"] >= EMAILS_PER_FLAG]


def said(notes, flags, due, known):
    """Say what the run did, so a ticket filed for an earlier run can close on it. Every clean ending
    prints one of these, or it reads as unreadable output and no clean run can close that ticket."""
    quiet = past_emails(flags, known)
    if quiet:
        # Its emails have run out, so the run stays in attention every morning until the problem clears.
        notes = notes + ["%d still open after %d emails: %s" % (len(quiet), EMAILS_PER_FLAG, "; ".join(quiet))]
    unread = any("unreachable" in note for note in notes)
    if not quiet and not unread:
        print("ROUTINE-STATUS: ok %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    elif not unread:
        # A bill only the owner can chase: a repair turn would have nothing in it to edit.
        print("ROUTINE-STATUS: decision %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    else:
        # An unread Stripe or client list is a day the billing went unchecked: somebody looks at it.
        print("ROUTINE-STATUS: attention %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))


def main():
    dry = "--dry-run" in sys.argv
    now = datetime.now(CENTRAL)
    today = now.strftime("%Y-%m-%d")
    print("%s %s" % (now.strftime("%Y-%m-%d %H:%M %Z"), "dry run" if dry else "run"))

    if "--test" in sys.argv:
        print("sent test", send("Client billing monitor: test",
                                "A test from the client billing monitor on the Pi: delivery works."))
        print("ROUTINE-STATUS: ok sent a delivery test")
        return 0

    stored = load_state()
    state = copy.deepcopy(stored) if dry else stored
    flags, billing_read, notes = look(state, now)
    due = reconcile(state, flags, billing_read, today)
    known = state["flags"]
    print("  %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    for key in sorted(flags):
        seen = known[key]
        print("  %s %s: %s (%d sent, first seen %s)" % (
            "DUE  " if key in due else "quiet", flags[key]["client"], flags[key]["problem"],
            seen["send_count"], seen["first_seen"]))

    if not due:
        print("  nothing to report")
    elif state.get("last_email") == today:
        print("  already emailed today")
        due = []
    else:
        subject, text = compose(flags, due, known)
        if dry:
            print("\n--- would send to %s\nSubject: %s\n\n%s\n---" % (RECIPIENT, subject, text))
            said(notes, flags, due, known)
            return 0
        try:
            print("  sent", send(subject, text))
        except Exception as problem:
            # Nothing is counted as sent, so tomorrow's run tries again.
            print("  email failed: %s" % problem)
            save_state(state)
            return 1
        for key in due:
            known[key]["send_count"] += 1
            known[key]["last_sent"] = today
        state["last_email"] = today
    if not dry:
        save_state(state)
    said(notes, flags, due, known)
    return 0


if __name__ == "__main__":
    sys.exit(main())
