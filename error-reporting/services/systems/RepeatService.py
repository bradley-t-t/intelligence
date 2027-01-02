#!/usr/bin/env python3
"""Replies said twice, and turns sent back for nothing. Reads the past week of Claude chats on every computer for
a reply that says again what an earlier message in the same turn said, and keeps one `tooling` ticket for each hook
that caused one, for the Error Monitor to fix that hook.

  RepeatService.py [--dry]   prints "repeats: N" and "wrong rules: N"; exits 1 when a computer that never sleeps
                             or the ticket queue could not be read

It counts what the chats hold, not what the Finish Loop hook says it did, so the hook is never its own judge.
A ticket closes after a week with no repeat, and a repeat from before a ticket closed is not counted again.

It also reads the Finish Loop hook's log on each computer. When most send-backs of one kind led to no work, the rule
behind that kind is wrong, and one ticket for the kind asks for it to be put right. A title may hold several kinds."""
import datetime
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from CorrectionService import MACHINES, REPO  # noqa: E402

DAYS = 7
SHOWN = 10  # repeats one ticket lists
ALWAYS_ON = "Mac mini"
TAG = re.compile(r"\(hook-repeat:([^)]+)\)")
# A kind of send-back is wrong once this many went out in the week and more than half led to no work.
SENT_LEAST = 5
SENT_TAG = re.compile(r"\(send-back:([^)]+)\)")

# Runs on each computer. A reply repeats an earlier one at .2 of its four-word runs or .7 of its words when a Stop hook
# sent the turn back and no work followed, at .6 of its runs when work did follow, and at .8 with no hook.
EXTRACT = r'''
import glob, json, os, re, sys, time
since = time.time() - %d * 86400
floor = time.strftime("%%Y-%%m-%%dT%%H:%%M:%%S", time.gmtime(since))
IDLE = re.compile(r"update_plan|wrap_up|set_session_title|^ToolSearch$|^TodoWrite$|^TaskCreate$|^TaskUpdate$")
def blocks(row):
    content = (row.get("message") or {}).get("content")
    return [{"type": "text", "text": content}] if isinstance(content, str) else [b for b in content or [] if isinstance(b, dict)]
out, seen = [], set()
for path in glob.glob(os.path.join(os.path.expanduser("~"), ".claude", "projects", "*", "*.jsonl")):
    if os.path.getmtime(path) < since:
        continue
    said, hook, worked, title, rows = [], "", False, "", []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            kind = row.get("type")
            if kind in ("ai-title", "custom-title"):
                title = row.get("customTitle") or row.get("aiTitle") or title
            if kind not in ("user", "assistant") or row.get("isSidechain") or str(row.get("entrypoint", "")).startswith("sdk"):
                continue
            text = "\n".join(b.get("text", "") for b in blocks(row) if b.get("type") == "text")
            if kind == "user":
                sent = re.match(r"\s*Stop hook feedback:?\s*(?:([A-Z][\w ]{2,30}):)?", text)
                if sent:
                    hook, worked = sent.group(1) or "Another hook", False
                elif (row.get("origin") or {}).get("kind") == "human":
                    said, hook, worked = [], "", False
                continue
            words = re.findall(r"[a-z0-9']+", text.lower())
            runs = [tuple(words[i:i + 4]) for i in range(len(words) - 3)]
            if len(runs) >= 12:
                alike = max((sum(r in old for r in runs) / len(runs) for old, _ in said), default=0)
                same = max((sum(w in old for w in words) / len(words) for _, old in said), default=0)
                again = alike >= .8 or (hook and (alike >= .6 or (not worked and (alike >= .2 or same >= .7))))
                at = row.get("timestamp", "")
                if again and at >= floor and (at, len(words)) not in seen:
                    seen.add((at, len(words)))
                    rows.append({"at": at, "hook": hook or "No hook", "words": len(words)})
                said.append((set(runs), set(words)))
            worked = worked or any(b.get("type") == "tool_use" and not IDLE.search(str(b.get("name"))) for b in blocks(row))
    for r in rows:
        r.update(session=os.path.basename(path)[:-6], chat=title)
        out.append(r)
sys.stdout.buffer.write(json.dumps(out).encode())
'''

# The hook logs each send-back under its kind, and "<kind>_no_work" when the turn then ended with no tool used. Its
# times are the computer's own, so they are made UTC there.
SENT = r'''
import json, os, sys, time
since, out = time.time() - %d * 86400, []
path = os.path.join(os.path.expanduser("~"), ".claude", "state", "finish-loop", "log.jsonl")
if os.path.exists(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
                at = time.mktime(time.strptime(row["ts"], "%%Y-%%m-%%dT%%H:%%M:%%S"))
            except (ValueError, KeyError, TypeError):
                continue
            if at >= since:
                out.append({"at": time.strftime("%%Y-%%m-%%dT%%H:%%M:%%SZ", time.gmtime(at)),
                            "kind": row.get("kind", ""), "session": row.get("session", "")})
sys.stdout.buffer.write(json.dumps(out).encode())
'''


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def asked_of_each(script):
    """(each computer that answered and what the script printed there, the computers that did not answer)."""
    got, away = [], []
    for label, host, python in MACHINES:
        try:
            run = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, python],
                                 input=(script % DAYS).encode(), capture_output=True, timeout=300)
            rows = json.loads(run.stdout.decode("utf-8", "replace")) if run.returncode == 0 else None
        except (subprocess.SubprocessError, OSError, ValueError):
            rows = None
        if rows is None:
            away.append(label)
        else:
            got.append((label, rows))
    return got, away


def gather():
    """(every repeat found, the computers that did not answer)."""
    found = {}
    got, away = asked_of_each(EXTRACT)
    for label, rows in got:
        for row in rows:
            row["machine"] = label
            found.setdefault((row["at"], row["words"]), row)
    return sorted(found.values(), key=lambda r: r["at"]), away


def tickets(*args):
    run = subprocess.run(["tickets", "issue", *args, "-R", REPO], capture_output=True, text=True, timeout=120)
    if run.returncode:
        raise OSError("tickets issue %s: %s" % (args[0], run.stderr.strip()[-200:]))
    return run.stdout


def body_for(hook, rows, last):
    lines = ["- %s, %s, chat \"%s\", session `%s`: a reply of %d words" % (
        r["at"][:16].replace("T", " ") + " UTC", r["machine"], r["chat"], r["session"], r["words"]) for r in rows[-SHOWN:]]
    cause = ("`%s` is how the message that sent the turn back opens; the hook that writes it is in "
             "`~/.claude/hooks/`." % hook) if hook != "No hook" else (
        "No hook sent these turns back, so look at what came between the two copies in the transcript.")
    held = ("\n\nTicket #%d was closed for the same cause and it came back, so that fix did not hold. This one has to be "
            "a stronger kind: take away what asks for the second reply, not reword it." % last) if last else ""
    return ("The owner was given the same reply twice in one turn, %d time(s):\n\n%s\n\n%s%s\n\n"
            "Read each one in `~/.claude/projects/*/<session>.jsonl` on that computer: the first copy, what came "
            "after it, and the second. The rule is that a reply already on screen is never asked for again. A hook "
            "that finds something wrong says it before the reply is written, or asks only for what is new. Keeping a "
            "reply off the screen and asking for another is the same fault, because the chat keeps both. The "
            "Finish Loop's display hook (`display` in `~/.claude/hooks/FinishLoopService.py`) should also have kept the second copy "
            "off the screen; say whether it did, and why not if it did not. Fix the cause through `/systems` "
            "Change on `finish-loop`, with the same hook file on every computer.\n\nThe check runs every evening "
            "(`error-reporting/services/systems/RepeatService.py`). It closes this ticket after a week with no "
            "repeat, and once it is closed counts only repeats from after that.\n" % (len(rows), "\n".join(lines), cause, held))


def send_backs(rows, closed):
    """{kind: (send-backs, the ones that led to no work)}, counted from after the kind's last ticket closed."""
    idle = {}
    for row in rows:
        kind = row["kind"].removesuffix("_no_work")
        if kind != row["kind"] and (kind not in closed or moment(row["at"]) > closed[kind][0]):
            idle.setdefault(kind, []).append(row)
    return {kind: (sum(r["kind"] == kind and (kind not in closed or moment(r["at"]) > closed[kind][0]) for r in rows), held)
            for kind, held in idle.items()}


def wrong_rule_body(kind, sent, idle, last):
    lines = ["- %s, %s, session `%s`" % (r["at"][:16].replace("T", " ") + " UTC", r["machine"], r["session"])
             for r in idle[-SHOWN:]]
    held = ("\n\nTicket #%d was closed for the same rule and it came back, so that fix did not hold. This one has to be "
            "a stronger kind: take the rule out or narrow what it reads, not reword it." % last) if last else ""
    return ("The Finish Loop hook sent %d turn(s) back as `%s` in the last %d days, and %d of them then ended with no "
            "work done. So the rule is probably wrong, and each one cost the owner a round for nothing. The newest:\n\n"
            "%s\n\nRead each one in `~/.claude/projects/*/<session>*.jsonl` on that computer: what the hook said, and "
            "whether anything was really left. Find what the rule misread, in the `~/.claude/hooks/FinishLoop*.py` file "
            "that logs the kind `%s`, and fix it through `/systems` Change on `finish-loop`, with the same hook file on "
            "every computer. Keep the rule catching the turns it was right about, and when it was right about none, "
            "take it out.%s\n\nThe check runs every evening (`error-reporting/services/systems/RepeatService.py`). It "
            "closes this ticket once no more than half the week's send-backs of this kind led to no work, and after "
            "that counts only the ones since.\n" % (sent, kind, DAYS, len(idle), "\n".join(lines), kind, held))


def wrong_rules(standing, closed, dry):
    """Keep one ticket for each kind of send-back that mostly leads to no work. Returns the faults met."""
    faults, rows = [], []
    got, away = asked_of_each(SENT)
    for label, found in got:
        rows += [dict(row, machine=label) for row in found]
    if ALWAYS_ON in away:
        faults.append("the %s's log of send-backs could not be read" % ALWAYS_ON)
    counts = send_backs(sorted(rows, key=lambda r: r["at"]), closed)
    # An open ticket holds its kind until the rule is right again, however few were sent since.
    wrong = {kind for kind, (sent, idle) in counts.items()
             if 2 * len(idle) > sent and (sent >= SENT_LEAST or kind in standing)}
    for kind in sorted(wrong):
        sent, idle = counts[kind]
        print("send-back %s: %d of %d led to no work%s" % (
            kind, len(idle), sent, ", ticket #%d is open" % standing[kind] if kind in standing else ""))
        if kind in standing or dry:
            continue
        try:
            print("filed " + tickets("create", "--label", "tooling", "--title",
                                     "A Finish Loop rule sends turns back for nothing (send-back:%s)" % kind, "--body",
                                     wrong_rule_body(kind, sent, idle, closed.get(kind, (0, 0))[1])).strip())
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("no ticket could be opened for the send-back rule %s: %s" % (kind, error))
    for number in sorted(set(standing.values())):
        # A ticket may hold several kinds, and a computer that was not read may hold one.
        if away or dry or any(standing[kind] == number for kind in wrong & set(standing)):
            continue
        try:
            tickets("close", str(number), "--comment",
                    "Most send-backs of this kind no longer end with no work, counted over a week, so this is closed.")
            print("closed #%d" % number)
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("ticket #%d could not be closed: %s" % (number, error))
    print("wrong rules: %d" % len(wrong))
    return faults


def main():
    dry, faults = "--dry" in sys.argv[1:], []
    found, away = gather()
    if away:
        print("chats not read: " + ", ".join(away))
    if ALWAYS_ON in away:
        faults.append("the %s's chats could not be read for repeated replies" % ALWAYS_ON)
    standing, closed, sent_standing, sent_closed = {}, {}, {}, {}
    try:
        for issue in json.loads(tickets("list", "--state", "all", "--label", "tooling", "-L", "1000", "--json",
                                        "number,title,state,closedAt")):
            tag = TAG.search(issue["title"])
            if tag and issue["state"] == "OPEN":
                standing[tag.group(1)] = issue["number"]
            elif tag and issue.get("closedAt"):
                closed[tag.group(1)] = max(closed.get(tag.group(1), (moment(issue["closedAt"]), 0)),
                                           (moment(issue["closedAt"]), issue["number"]))
            for kind in SENT_TAG.findall(issue["title"]):
                if issue["state"] == "OPEN":
                    sent_standing[kind] = issue["number"]
                elif issue.get("closedAt"):
                    sent_closed[kind] = max(sent_closed.get(kind, (moment(issue["closedAt"]), 0)),
                                            (moment(issue["closedAt"]), issue["number"]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print("fault: the ticket queue could not be read for repeated replies: %s" % error)
        return 1
    by_hook = {}
    for row in found:
        if row["hook"] not in closed or moment(row["at"]) > closed[row["hook"]][0]:
            by_hook.setdefault(row["hook"], []).append(row)
    for hook, rows in sorted(by_hook.items()):
        print("%s: %d, newest %s on the %s" % (hook, len(rows), rows[-1]["at"][:16], rows[-1]["machine"]))
        if hook in standing or dry:
            continue
        try:
            print("filed " + tickets("create", "--label", "tooling", "--title",
                                     "The same reply was said twice in one turn (hook-repeat:%s)" % hook, "--body",
                                     body_for(hook, rows, closed.get(hook, (0, 0))[1])).strip())
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("no ticket could be opened for the replies %s repeated: %s" % (hook, error))
    for hook, number in sorted(standing.items()):
        if hook in by_hook or away or dry:  # a computer that was not read may hold one
            continue
        try:
            tickets("close", str(number), "--comment", "No reply has been said twice for a week, so this is closed.")
            print("closed #%d" % number)
        except (OSError, subprocess.SubprocessError) as error:
            faults.append("ticket #%d could not be closed: %s" % (number, error))
    print("repeats: %d" % sum(map(len, by_hook.values())))
    faults += wrong_rules(sent_standing, sent_closed, dry)
    for fault in faults:
        print("fault: " + fault)
    return 1 if faults else 0


if __name__ == "__main__":
    sys.exit(main())
