#!/usr/bin/env python3
"""Delivery clock for an orchestrate run, kept in <run folder>/clock.json on the Pi.

  RunClockService.py start <run folder> [--limit 2h] [--requested <ISO time>]
      Written once. Records when he asked and the delivery limit. The kinds he
      asked for (test, rehearsal, polish, extra-review) are read from his own
      words in <run folder>/request.md.
  RunClockService.py task <run folder> <id> <kind> <title>
      Run before a task's brief goes to an agent. Kinds: work, review,
      delivery, test, rehearsal, polish, extra-review. Exit 1 refuses it:
      a test, rehearsal, polish or extra-review task that request.md does not
      ask for, or any task but delivery from the cut (three quarters of the
      limit) on. A task taken prints the time it must return by, finished or
      not: the cut for every kind but delivery, the limit for delivery.
  RunClockService.py status <run folder>
      "Xh Ym of <limit> to delivery", with tasks taken and refused. From the
      cut it says to deliver what has landed; at the limit, to stop every
      running task that is not delivery.
  RunClockService.py deliver <run folder>
      Records the moment the asked result is in his hands.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

KINDS = ("work", "review", "delivery", "test", "rehearsal", "polish", "extra-review")
GATED = {
    "test": r"\btest|\bcrash|\bqa\b",
    "rehearsal": r"rehears|dry[ -]?run",
    "polish": r"polish|\bscor(e|ing)\b|\bredo\b|refine",
    "extra-review": r"\b(full|whole|entire|extra|second|another|final)\b[\w -]{0,20}review|review (of )?(the )?(whole|full|entire)|re-?review|audit",
}
DEFAULT_LIMIT = 120
CUT = 0.75


def now():
    return datetime.now(timezone.utc)


def parse_limit(text):
    m = re.fullmatch(r"(?:(\d+)h)?\s*(?:(\d+)m)?", text.strip())
    if not m or not any(m.groups()):
        sys.exit(f"bad limit {text!r}: use forms like 2h, 90m, 1h30m")
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def hm(minutes):
    minutes = max(0, int(minutes))
    return f"{minutes // 60}h {minutes % 60}m"


def load(folder):
    path = Path(folder) / "clock.json"
    if not path.exists():
        sys.exit(f"no clock in {folder}: run RunClockService.py start {folder} first")
    return path, json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def elapsed(data):
    end = datetime.fromisoformat(data["deliveredAt"]) if data.get("deliveredAt") else now()
    return (end - datetime.fromisoformat(data["requested"])).total_seconds() / 60


def cut_minutes(data):
    return data["limitMinutes"] * CUT


def at(data, minutes):
    return (datetime.fromisoformat(data["requested"]) + timedelta(minutes=minutes)).strftime("%H:%M UTC")


def line(data):
    spent = elapsed(data)
    text = f"{hm(spent)} of {hm(data['limitMinutes'])} to delivery"
    if data.get("deliveredAt"):
        return f"delivered {hm(spent)} after the request (limit {hm(data['limitMinutes'])})"
    if spent >= data["limitMinutes"]:
        text += ", limit spent: stop every running task that is not delivery, and deliver what has landed"
    elif spent >= cut_minutes(data):
        text += f", past the cut at {at(data, cut_minutes(data))}: only delivery tasks are taken, deliver what has landed"
    return text


def kind_of(kind, title):
    """A task named like a gated kind is that kind, whatever it was filed as."""
    if kind in GATED or kind == "delivery":
        return kind
    for gated, pattern in GATED.items():
        if re.search(pattern, title, re.I):
            return gated
    return kind


def start(folder, args):
    path = Path(folder) / "clock.json"
    if path.exists():
        data = json.loads(path.read_text())
        print(line(data))
        return 0
    request = Path(folder) / "request.md"
    if not request.exists():
        sys.exit(f"write his request to {request} first")
    words = request.read_text()
    limit, requested = DEFAULT_LIMIT, now()
    if "--limit" in args:
        limit = parse_limit(args[args.index("--limit") + 1])
    if "--requested" in args:
        requested = datetime.fromisoformat(args[args.index("--requested") + 1].replace("Z", "+00:00"))
    said = [s for s in re.split(r"(?<=[.!?\n])\s*", words)
            if s and not re.search(r"\b(stop|don'?t|do not|no|never|without|skip)\b", s, re.I)]
    asked = [k for k, p in GATED.items() if any(re.search(p, s, re.I) for s in said)]
    data = {
        "requested": requested.isoformat(),
        "limitMinutes": limit,
        "asked": asked,
        "tasks": [],
        "refused": [],
    }
    save(path, data)
    print(line(data))
    print(f"cut at {at(data, cut_minutes(data))}, limit at {at(data, limit)}")
    print("asked for: " + (", ".join(asked) if asked else "none of test, rehearsal, polish, extra-review"))
    return 0


def task(folder, task_id, kind, title):
    if kind not in KINDS:
        sys.exit(f"kind must be one of {', '.join(KINDS)}")
    path, data = load(folder)
    real = kind_of(kind, title)
    reason = None
    if real in GATED and real not in data["asked"]:
        reason = f"{real} was not asked for in request.md"
    elif elapsed(data) >= cut_minutes(data) and real != "delivery":
        reason = f"past the cut ({hm(elapsed(data))} of {hm(data['limitMinutes'])}, cut at {hm(cut_minutes(data))}), only delivery tasks are taken"
    entry = {"id": task_id, "kind": real, "title": title, "at": now().isoformat()}
    if reason:
        entry["reason"] = reason
        data["refused"].append(entry)
        save(path, data)
        print(f"refused {task_id} ({real}): {reason}. Put the asked result in his hands: install, land or open it.")
        print(line(data))
        return 1
    entry["returnBy"] = at(data, data["limitMinutes"] if real == "delivery" else cut_minutes(data))
    data["tasks"].append(entry)
    save(path, data)
    print(f"taken {task_id} ({real}), return by {entry['returnBy']}, finished or not")
    print(line(data))
    return 0


def status(folder):
    _, data = load(folder)
    print(line(data))
    print(f"tasks taken {len(data['tasks'])}, refused {len(data['refused'])}")
    return 0


def deliver(folder):
    path, data = load(folder)
    if not data.get("deliveredAt"):
        data["deliveredAt"] = now().isoformat()
        save(path, data)
    print(line(data))
    return 0


def main(argv):
    if len(argv) < 3:
        sys.exit(__doc__)
    cmd, folder, rest = argv[1], argv[2], argv[3:]
    if cmd == "start":
        return start(folder, rest)
    if cmd == "task" and len(rest) >= 3:
        return task(folder, rest[0], rest[1], " ".join(rest[2:]))
    if cmd == "status":
        return status(folder)
    if cmd == "deliver":
        return deliver(folder)
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
