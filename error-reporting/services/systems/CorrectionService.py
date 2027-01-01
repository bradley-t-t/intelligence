#!/usr/bin/env python3
"""The owner's corrections. Gathers what the owner typed in Claude chats on every computer, so a daily
turn can rule on each message, and checks the turn's rulings against GitHub.

  collect <dir>   writes messages.json, the messages no run has ruled on, and prints "waiting: N"
  check <dir>     reads rulings.json beside it, keeps the good rulings and prints "unruled: N"
  try <dir>       the same count, keeping nothing
  recent          prints the rulings that opened a ticket, for Chart Review

A message is read until a ruling is kept for it, so a computer that was asleep is caught up on the next
run. The turn's word is not taken for anything: a ruling that names a ticket counts only if the ticket
is on GitHub under the right title and names a system in systems.json.

A message sent in a Claude Project reaches a computer inside the app's own tags: in a `wake` when it starts a
thread, and as a `cited` copy in the `relay` beside it. Both are read, each message once by its own id."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import SystemRegistryService as register  # noqa: E402
STATE = os.environ.get("CORRECTIONS_STATE", os.path.expanduser("~/owner-corrections/corrections.jsonl"))
REPO = "bradley-t-t/intelligence"
LOOKBACK = 7    # days of chats read each run
KEEP = 21       # days a ruling is kept; longer than LOOKBACK, or a message would be ruled on twice
BATCH = 500     # messages one run takes, oldest first
TICKETS = 5     # tickets one run may name that no earlier run did
MACHINES = (("MacBook", "trenton-mac", "python3 -"), ("Mac mini", "trenton-mini", "python3 -"),
            ("PC", "trentons-desktop", "python -"))
PREFIX = "Owner correction: "
KINDS = ("none", "once", "covered", "later", "ticket")

EXTRACT = r'''
import glob, html, json, os, re, sys, textwrap, time
since = time.time() - %d * 86400
floor = time.strftime("%%Y-%%m-%%dT%%H:%%M:%%S", time.gmtime(since))
def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
def own(text):
    text = re.sub(r"<([a-z_-]+)\b[^>]*>.*?</\1\b[^>]*>", " ", text, flags=re.S)
    return re.sub(r"<[a-z_-]+\b[^>]*/>", " ", text).strip()
def sent(text):
    """The owner's messages from a project, each with the reply he was answering when that came along too."""
    found, replies = [], {}
    for tag, head, said in re.findall(r"<(message|cited)\b([^>]*)>(.*?)</\1>", text, re.S):
        has = dict(re.findall(r'([\w-]+)="([^"]*)"', head))
        said = html.unescape(textwrap.dedent(said.strip("\n"))).strip()
        if has.get("author") == "coordinator":
            replies[has.get("id")] = said
        elif has.get("author") == "user" or (has.get("from"), has.get("trust")) == ("human", "principal"):
            at = has.get("sent-at") or has.get("at") or ""
            if said and has.get("id") and at >= floor:
                found.append({"at": at, "said": said[:3000], "message": has["id"],
                              "before": replies.get(has.get("in_reply_to"), "")[-900:]})
    return found
out = []
for path in glob.glob(os.path.join(os.path.expanduser("~"), ".claude", "projects", "*", "*.jsonl")):
    if os.path.getmtime(path) < since:
        continue
    said = title = ""
    rows = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            kind = row.get("type")
            if kind in ("ai-title", "custom-title"):
                title = row.get("customTitle") or row.get("aiTitle") or title
            if kind in ("user", "attachment") and not row.get("isSidechain"):
                body = text_of((row.get("message") or {}).get("content") or (row.get("attachment") or {}).get("prompt"))
                if re.search(r"^\s*<(?:wake|relay)\b", body, re.M):
                    rows.extend(sent(body))
            if row.get("isSidechain") or row.get("isMeta") or row.get("isCompactSummary"):
                continue
            if kind == "assistant":
                said = text_of((row.get("message") or {}).get("content")).strip() or said
                continue
            if kind == "user":
                source, text = row, text_of((row.get("message") or {}).get("content"))
            elif kind == "attachment" and (row.get("attachment") or {}).get("type") == "queued_command":
                source, text = row["attachment"], text_of(row["attachment"].get("prompt"))
            else:
                continue
            if not str(row.get("entrypoint", "")).startswith("sdk") \
                    and (source.get("origin") or {}).get("kind") == "human" and row.get("timestamp", "") >= floor:
                text = own(text)
                if text:
                    rows.append({"at": row["timestamp"], "said": text[:3000], "before": said[-900:]})
    for r in rows:
        r.update(session=os.path.basename(path)[:-6], chat=title)
        out.append(r)
sys.stdout.buffer.write(json.dumps(out).encode())
'''


def load(path, empty):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return empty


def kept():
    try:
        with open(STATE, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def ident(row):
    # A resumed chat copies its earlier messages into a new file, so the file is no part of the name.
    return hashlib.sha256((row.get("message") or row["at"] + row["said"]).encode()).hexdigest()[:10]


def collect(folder):
    seen, found, away = {r["id"] for r in kept()}, {}, []
    for label, host, python in MACHINES:
        try:
            run = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host, python],
                                 input=(EXTRACT % LOOKBACK).encode(), capture_output=True, timeout=300)
            rows = json.loads(run.stdout.decode("utf-8", "replace")) if run.returncode == 0 else None
        except (subprocess.SubprocessError, OSError, ValueError):
            rows = None
        if rows is None:
            away.append(label)
            continue
        print("%s: %d messages in %d days" % (label, len(rows), LOOKBACK))
        for row in rows:
            row["id"], row["machine"] = ident(row), label
            if row["id"] not in seen:
                # A copy that came with the reply he was answering is the one worth ruling on.
                if row["id"] not in found or (row["before"] and not found[row["id"]]["before"]):
                    found[row["id"]] = row
    batch = sorted(found.values(), key=lambda r: r["at"])[:BATCH]
    with open(os.path.join(folder, "messages.json"), "w", encoding="utf-8") as fh:
        json.dump(batch, fh, indent=1, ensure_ascii=False)
    if away:
        print("not read: " + ", ".join(away))
    if len(away) == len(MACHINES):
        sys.exit("no computer could be read")
    print("waiting: %d" % len(batch))


def ticket_fault(number, systems):
    run = subprocess.run(["tickets", "issue", "view", str(number), "--repo", REPO, "--json", "title,labels,state"],
                         capture_output=True, text=True, timeout=60)
    if run.returncode:
        return "ticket %s could not be read" % number
    issue = json.loads(run.stdout)
    title, labels = issue["title"], {label["name"] for label in issue["labels"]}
    if not any(title.startswith(PREFIX + name + ": ") for name in systems):
        return "ticket %s is not titled \"%s<System Name>: <rule>\"" % (number, PREFIX)
    if issue["state"] == "OPEN" and not labels & {"tooling", "needs-approval"}:
        return "ticket %s has a label nothing works" % number
    return ""


def check(folder, keeping=True):
    batch = load(os.path.join(folder, "messages.json"), [])
    rulings = load(os.path.join(folder, "rulings.json"), {})
    systems = [s["name"] for s in register.registry()["systems"]]
    keep, faults, unruled, later, checked = [], [], 0, 0, {}
    for row in batch:
        ruling = rulings.get(row["id"]) if isinstance(rulings, dict) else None
        kind = ruling.get("kind") if isinstance(ruling, dict) else None
        why = " ".join(str((ruling or {}).get("why", "")).split()) if kind else ""
        if kind not in KINDS or (kind != "none" and not why):
            unruled += 1
            continue
        if kind == "later":
            later += 1
            continue
        entry = {"id": row["id"], "at": row["at"], "kind": kind, "why": why[:300]}
        if kind == "ticket":
            number = ruling.get("ticket")
            if number not in checked:
                checked[number] = ticket_fault(number, systems)
            if checked[number]:
                faults.append(checked[number])
                unruled += 1
                continue
            entry.update(ticket=number, said=row["said"][:300])
        keep.append(entry)
    fresh = set(checked) - {r.get("ticket") for r in kept()}
    if len(fresh) > TICKETS:
        faults.append("the run opened %d tickets, over its cap of %d" % (len(fresh), TICKETS))
    if keeping:
        floor = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - KEEP * 86400))
        temp = STATE + ".tmp"
        with open(temp, "w", encoding="utf-8") as fh:
            fh.writelines(json.dumps(r) + "\n" for r in kept() + keep if r["at"] >= floor)
        os.replace(temp, STATE)
    counts = {kind: sum(1 for r in keep if r["kind"] == kind) for kind in KINDS if kind != "later"}
    print(" ".join("%s: %d" % pair for pair in counts.items()) + " later: %d" % later)
    for fault in dict.fromkeys(faults):
        print("fault: " + fault)
    print("unruled: %d" % unruled)


def recent():
    for r in kept():
        if r["kind"] == "ticket":
            print("#%s %s %s | %s" % (r["ticket"], r["at"][:10], r["why"], r["said"]))


if __name__ == "__main__":
    if sys.argv[1:2] == ["collect"] and len(sys.argv) == 3:
        collect(sys.argv[2])
    elif sys.argv[1:2] == ["check"] and len(sys.argv) == 3:
        check(sys.argv[2])
    elif sys.argv[1:2] == ["try"] and len(sys.argv) == 3:
        check(sys.argv[2], keeping=False)
    elif sys.argv[1:] == ["recent"]:
        recent()
    else:
        sys.exit(__doc__)
