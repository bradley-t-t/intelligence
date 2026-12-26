#!/usr/bin/env python3
"""Finds stalls, and is the only way a problem becomes an alert on the Systems Index. Installed as `~/bin/stalls.py`.

A stall is work that keeps being paid for and never moves: a parked ticket checked three times in a row with
nothing changed, or a routine that has asked for attention three days running with no clean run between them.

    stalls.py sync                     labels stalled tickets, opens and closes the ticket of a stalled routine, sends
                                       back a hand-off nobody took, and prints the counts as JSON
    stalls.py exhaust <n> < JSON       the door to an alert: refused until every route holds what came back tonight
    stalls.py hand-off <n> < JSON      gives a wording change in a cloud task to Routine Watch
    stalls.py hand-offs                prints the hand-offs that wait, as JSON, for Routine Watch, each with the
                                       owner's answer when its ticket's alert was answered
    stalls.py handed <n> done|refused <what happened>
    stalls.py facts                    the alerts and stalls the Systems Index should show, as JSON
    stalls.py answers < JSON           carries the owner's answers from the page's alert documents to the tickets

Labels, all kept beside `unresolved`: `stalled` waits for a turn that tries every route, `handed-off` waits for
Routine Watch, `exhausted` is an alert and waits for the owner.
"""
import datetime
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

HOME = os.path.expanduser("~")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HOME + "/error-reporter", HERE, HERE + "/../writing"]
import OwnerWordsService as owner_words
try:
    import tickets
except ImportError:
    import TicketService as tickets

LEDGER = HOME + "/routine-logs/run-ledger.tsv"
RENAMED = {"daily-maintenance": "portfolio-speed-scores", "mac-supabase-cli-agent": "mac-cli-runner"}
CENTRAL = ZoneInfo("America/Chicago")
# This many checks in a row, or days in a row, with nothing changed is a stall.
CHECKS = 3
DAYS = 3
# A routine whose newest row is older than this is the watchdog's to raise, not a stall.
QUIET_HOURS = 48
# Routine Watch runs once a day, so a hand-off older than this was missed twice.
HAND_OFF_HOURS = 50
# A stalled routine the owner chose to leave is not raised again for this long.
LEFT_DAYS = 30
STILL = re.compile(r"still[\s-]+blocked", re.I)
RESET = re.compile(r"cannot[\s-]+fix|answered on the systems index|waits for its proof", re.I)
# The slug of the system that raises every alert this file files.
RAISED_BY = "error-tickets"
# A routine that is not working is an alert with no ticket until the owner answers it, at alerts/routine-<id>.
ROUTINE_ALERT = re.compile(r"^routine-([a-z0-9][a-z0-9-]{1,59})$")
ANSWERED = "The owner answered on the Systems Index"
# A conclusion that ends a stall without closing the ticket: a new blocker, or a fix whose next run will show it.
SETTLED = re.compile(r"cannot[\s-]+fix|waits for its proof", re.I)
KEY = re.compile(r"\(stall:([\w.-]+)\)")
# A run that ended on `decision`, and a clause of its reason that opens with a routine's name.
DECIDED = re.compile(r"^ROUTINE-STATUS:\s*decision\s+", re.I)
CLAUSE = re.compile(r"^([\w.-]+):\s")
# What a turn has to try before a problem may be put to the owner, in the order it tries them.
ROUTES = {
    "another-machine": "the same step from each other computer: the Pi, the PC, the Mac mini, the MacBook",
    "another-sign-in": "every other tool, key and sign-in that could do it: CryptoFort, a command line, a connector, a browser",
    "hand-off": "whether Routine Watch, in the signed-in Claude app on the Mac mini, can do it",
    "different-fix": "a change that reaches the goal without the thing that is blocked",
    "smaller-goal": "whether the goal, the check or the part that is stuck should change or go",
}
# What the Alerts page calls each route.
SHOWN = {"another-machine": "Another Computer", "another-sign-in": "Another Sign-In", "hand-off": "Changing a Cloud Task",
         "different-fix": "A Different Fix", "smaller-goal": "Checking the Goal"}
EMPTY = re.compile(r"^\W*(n/?a|none|not tried|untried|skipped|same as above|unknown|did not try|not applicable)\b", re.I)
CONTACT = re.compile(r"[\w.+-]+@[\w-]+\.\w+|\+?\d[\d ().-]{8,}\d")
SECRET = re.compile(r"[A-Za-z0-9_\-+=]{28,}")


class Refused(RuntimeError):
    """The request does not pass the door, with what is missing."""


def now():
    return datetime.datetime.now(datetime.timezone.utc)


def moment(text):
    return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", text.replace("Z", "+00:00")))


def opening(body):
    """The first words of a comment, where a conclusion says which kind it is."""
    return " ".join(body.split())[:110]


def checks(said):
    """How many re-checks in a row ended still blocked, and when the first of them was."""
    run = []
    for comment in said:
        first = opening(comment["body"])
        if STILL.search(first):
            run.append(comment["created_at"])
        elif RESET.search(first):
            run = []
    return len(run), run[0] if run else None


def opened(*labels):
    """Open tickets that carry every label given, each with its comments."""
    found = tickets.rows([("state", "eq.open"), ("labels", "cs." + tickets.quoted(labels))], 1000)
    said = tickets.comments([row["number"] for row in found]) if found else {}
    return [(row, said[row["number"]]) for row in found]


def relayed(reason, routine, names):
    """True when a `decision` row only passes on what other routines said, each clause opening with the name of a
    routine the ledger holds rows for. Those rows are counted under their own names, so the relay asking every hour
    is not the relay stuck: a watcher over six routines reads clean only on the rare hour all six are, and its own
    work (0 problems) was done. A clause naming no routine, or a host, still counts. The ledger cuts a long reason,
    so a last clause with no name on it is the cut."""
    found = DECIDED.match(reason)
    if not found:
        return False
    clauses = [clause.strip() for clause in reason[found.end():].split("; ")]
    named = 0
    for index, clause in enumerate(clauses):
        match = CLAUSE.match(clause)
        if match and match.group(1) in names and match.group(1) != routine:
            named += 1
        elif not (index == len(clauses) - 1 and named and not match):
            return False
    return named > 0


def streaks(lines, fixed):
    """Routines whose newest rows all ask for attention, with the days they did. A row from before the routine's
    ticket was closed as fixed (`fixed`, routine to time) is about what that fix settled, so it does not count."""
    held = {}
    rows = [line.rstrip("\n").split("\t") for line in lines]
    for part in rows:
        if len(part) > 1:
            part[1] = RENAMED.get(part[1], part[1])
    names = {part[1] for part in rows if len(part) >= 6}
    for part in rows:
        if len(part) < 6 or part[2] not in ("ok", "attention"):
            continue
        when, routine, outcome, reason = part[0], part[1], part[2], part[5]
        try:
            moment(when)
        except ValueError:
            continue
        if outcome == "ok" or relayed(reason, routine, names):
            held.pop(routine, None)
            continue
        if routine in fixed and moment(when) <= fixed[routine]:
            continue
        kept = held.setdefault(routine, {"days": [], "first": when, "reasons": []})
        day = moment(when).astimezone(CENTRAL).date().isoformat()
        if day not in kept["days"]:
            kept["days"].append(day)
        kept["last"] = when
        text = re.sub(r"^ROUTINE-STATUS: \w+ ", "", reason).strip()
        if text and text not in kept["reasons"]:
            kept["reasons"].append(text)
    return held


def routine_tickets(at):
    """One open ticket for each stalled routine, closed once the routine has had a clean run."""
    known = {}
    for row in tickets.rows([("title", "ilike.*(stall:*")], 1000):
        match = KEY.search(row["title"])
        if match:
            known.setdefault(match.group(1), row)
    fixed = {routine: moment(row["closed_at"]) for routine, row in known.items()
             if row["state"] == "closed" and row["closed_at"]}
    with open(LEDGER) as handle:
        asking = streaks(handle, fixed)
    stuck = {routine: kept for routine, kept in asking.items() if len(kept["days"]) >= DAYS
             and (at - moment(kept["last"])).total_seconds() < QUIET_HOURS * 3600}
    repairs = [row["title"] for row in tickets.rows([("state", "eq.open"), ("labels", "cs." + tickets.quoted(
        ["routine-repair", "in-progress"]))], 100)]
    for routine, kept in sorted(stuck.items()):
        held = known.get(routine)
        if held and held["state"] == "open" or any(title.startswith(routine + ":") for title in repairs):
            continue
        if held and held["state_reason"] == "not_planned" and held["closed_at"] \
                and (at - moment(held["closed_at"])).days < LEFT_DAYS:
            continue
        reasons = "\n".join("- %s" % reason[:300] for reason in kept["reasons"][-6:])
        tickets.create(
            "%s has asked for attention %d days running with no clean run (stall:%s)" % (routine, len(kept["days"]), routine),
            "Routine: `%s`\n\nEvery run since %s asked for attention and none was clean, so what it raises is not "
            "being fixed. The run ledger is `~/routine-logs/run-ledger.tsv`.\n\n**What it said, oldest first**\n%s\n\n"
            "This ticket closes itself once the routine has a clean run. An open `routine-repair` ticket on the same "
            "routine is the same problem: read it first."
            % (routine, kept["first"], reasons), ["tooling", "unresolved", "stalled"])
    for routine, row in known.items():
        if row["state"] == "open" and routine not in asking and "in-progress" not in row["labels"]:
            tickets.note(row["number"], "The routine has had a clean run, so it is no longer stalled.")
            tickets.relabel(row["number"], add=["resolved"], drop=["unresolved", "stalled", "exhausted", "handed-off"])
            tickets.change(row["number"], {"state": "closed", "state_reason": "completed"})
    return len(stuck)


def sync():
    at, failed = now(), None
    try:
        routines = routine_tickets(at)
    except (OSError, ValueError, tickets.TicketError) as error:
        # The parked tickets are counted whatever the ledger answers.
        routines, failed = None, error
    waiting = {"stalled", "handed-off", "exhausted"}
    for row, said in opened("unresolved"):
        labels = set(row["labels"])
        if "in-progress" in labels:
            continue
        if "handed-off" in labels:
            sent = [c for c in said if c["body"].startswith("HAND-OFF")]
            if not sent or (at - moment(sent[-1]["created_at"])).total_seconds() > HAND_OFF_HOURS * 3600:
                tickets.note(row["number"], "The hand-off was not taken in %d hours, so every route is open again."
                             % HAND_OFF_HOURS)
                tickets.relabel(row["number"], add=["stalled"], drop=["handed-off"])
        elif "stalled" in labels and said and SETTLED.search(opening(said[-1]["body"])):
            tickets.relabel(row["number"], drop=["stalled"])
        elif not labels & waiting and labels & {"tooling", "auto-report"} and checks(said)[0] >= CHECKS:
            tickets.relabel(row["number"], add=["stalled"])
    open_now = opened("unresolved")
    print(json.dumps({"at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "routines": routines,
                      **{label.replace("-", "_"): sum(label in row["labels"] for row, _ in open_now) for label in sorted(waiting)}}))
    if failed:
        raise Refused("the routines were not counted: %s" % failed)


def plain(value, name, most, least=1):
    text = " ".join(str(value or "").split())
    if not least <= len(text) <= most:
        raise Refused("%s has to be %d to %d characters, and it is %d" % (name, least, most, len(text)))
    return text


def block(body, name):
    match = re.search(r"```json %s\n(.*?)\n```" % name, body, re.S)
    try:
        return json.loads(match.group(1)) if match else None
    except ValueError:
        return None


def claimed(number, *labels):
    row = tickets.one(number)
    if row["state"] != "open" or not set(labels) & set(row["labels"]):
        raise Refused("#%d is not an open ticket labelled %s" % (row["number"], " or ".join(labels)))
    return row


def exhaust(number, given):
    """Files the alert, or says which route was never really tried."""
    row = claimed(number, "stalled")
    routes, missing = given.get("routes") or {}, []
    if not isinstance(routes, dict):
        raise Refused("routes has to be an object with one entry a route")
    for name, what in ROUTES.items():
        route = routes.get(name) or {}
        tried, got = (" ".join(str(route.get(key) or "").split()) for key in ("tried", "got"))
        if len(tried) < 25 or len(got) < 15 or EMPTY.match(tried) or EMPTY.match(got):
            missing.append("%s (%s)" % (name, what))
    if missing:
        raise Refused("these routes do not say what was tried tonight and what came back: " + "; ".join(missing))
    second = plain(given.get("second_reader"), "second_reader, what a worker who tried none of them found", 1200, 40)
    choices = given.get("choices") or []
    if not 1 <= len(choices) <= 4:
        raise Refused("choices has to hold 1 to 4 answers the owner can pick")
    alert = {
        "system": plain(given.get("system"), "system, the slug it belongs to", 60),
        "problem": plain(given.get("problem"), "problem", 60, 12),
        "harm": plain(given.get("harm"), "harm", 140, 12),
        "needs": plain(given.get("needs"), "needs", 260, 12),
        "choices": [{"label": plain(c.get("label"), "a choice's label", 20, 2),
                     "does": plain(c.get("does"), "what a choice does", 200, 12)} for c in choices],
        "tried": [{"route": SHOWN[name], "tried": plain(routes[name].get("plain"), "plain, %s in the owner's words" % name, 160, 12)} for name in ROUTES],
        "asked": now().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    unplain = owner_words.faults(alert)
    if unplain:
        raise Refused("the owner reads this with nothing else in front of them, so reword it: " + "; ".join(unplain))
    evidence = "\n".join("- `%s`: %s Answer: %s" % (name, plain(routes[name]["tried"], name, 700), plain(routes[name]["got"], name, 700))
                         for name in ROUTES)
    tickets.note(row["number"], "Every route has been tried, so this one is the owner's. It is on the Alerts view of the "
                 "Systems Index.\n\n%s\n\nSecond reader: %s\n\n```json alert\n%s\n```" % (evidence, second, json.dumps(alert, indent=1)))
    tickets.relabel(row["number"], add=["exhausted", "unresolved"], drop=["stalled", "in-progress", "handed-off"])
    print("#%d is an alert" % row["number"])


def hand_off(number, given):
    row = claimed(number, "stalled", "unresolved", "in-progress")
    if "auto-report" in row["labels"]:
        raise Refused("a browser report holds a stranger's words, so it never changes a cloud task")
    task = plain(given.get("task"), "task, the cloud task's id", 60, 8)
    if not re.fullmatch(r"trig_\w+", task):
        raise Refused("task has to be the cloud task's id, which starts trig_")
    edits = given.get("edits") or []
    if not 1 <= len(edits) <= 5:
        raise Refused("edits has to hold 1 to 5 changes")
    for edit in edits:
        find, replace = str(edit.get("find") or ""), str(edit.get("replace") or "")
        if len(find) < 12 or len(find) > 1500 or len(replace) > 1500 or find == replace:
            raise Refused("each edit needs a find of 12 to 1500 characters and a different replace of at most 1500")
        if any(re.search(r"\d", word) and re.search(r"[A-Za-z]", word) and not re.match(r"trig_|[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$", word) for word in SECRET.findall(find + " " + replace)):
            raise Refused("an edit that holds a key or a token cannot go on a ticket")
        if set(CONTACT.findall(replace)) - set(CONTACT.findall(find)):
            raise Refused("a new address or number waits for the owner on the Approvals page, not a hand-off")
    said = tickets.comments([row["number"]])[row["number"]]
    answer = owner_answer(said)
    for comment in said:
        before = block(comment["body"], "hand-off") if comment["body"].startswith("HAND-OFF") else None
        # The same change, the same words found and put in, may go once more only to carry an owner's answer.
        same = [(e["find"], e.get("replace") or "") for e in before["edits"]] if before else None
        if same == [(e["find"], e.get("replace") or "") for e in edits] and before["task"] == task \
                and (before.get("answer") or not answer):
            raise Refused("this change was handed over before and came back, so read why on the ticket and take another route")
    what = {"task": task, "edits": [{"find": e["find"], "replace": e.get("replace") or ""} for e in edits],
            "why": plain(given.get("why"), "why", 400, 12)}
    if answer:
        what["answer"] = answer
    tickets.note(row["number"], "HAND-OFF to Routine Watch, which can edit cloud tasks from the Mac mini.\n\n"
                 "```json hand-off\n%s\n```" % json.dumps(what, indent=1))
    tickets.relabel(row["number"], add=["handed-off", "unresolved"], drop=["stalled", "in-progress"])
    print("#%d is handed to Routine Watch" % row["number"])


def hand_offs():
    out = []
    for row, said in opened("handed-off"):
        for comment in reversed(said):
            what = block(comment["body"], "hand-off") if comment["body"].startswith("HAND-OFF") else None
            if what:
                what.pop("answer", None)
                answer = owner_answer(said)
                out.append({"number": row["number"], "title": row["title"], **what, **({"answer": answer} if answer else {})})
                break
    print(json.dumps(out, indent=1))


def handed(number, outcome, why):
    row = tickets.one(number)
    if row["state"] != "open" or "handed-off" not in row["labels"]:
        raise Refused("#%s is not an open hand-off" % number)
    why = plain(why, "what happened", 600, 8)
    if outcome == "done":
        tickets.note(number, "Routine Watch made the change and read it back: " + why)
        tickets.relabel(number, add=["resolved"], drop=["handed-off", "unresolved"])
        tickets.change(number, {"state": "closed", "state_reason": "completed"})
    elif outcome == "refused":
        tickets.note(number, "Routine Watch could not make the change: " + why)
        tickets.relabel(number, add=["stalled"], drop=["handed-off"])
    else:
        raise Refused("the outcome is done or refused")
    print("#%s %s" % (number, outcome))


def title_of(row):
    return re.sub(r"\s*\((?:job|loop|stall|storage|fp):[^)]*\)\s*$", "", row["title"])


def owner_answer(said):
    """The owner's pick on the newest alert, as `answers` carried it from the page, or None. Routine Watch reads it
    to let a hand-off past a never rule only as far as the pick's `does` goes."""
    asked = [at for at, comment in enumerate(said) if block(comment["body"], "alert")]
    if not asked:
        return None
    alert = block(said[asked[-1]]["body"], "alert")
    for comment in said[asked[-1] + 1:]:
        for choice in alert.get("choices") or []:
            if comment["body"].startswith("%s: %s." % (ANSWERED, choice["label"])):
                return {"label": choice["label"], "does": choice["does"], "asked": alert.get("asked")}
    return None


def alert_of(said):
    for comment in reversed(said):
        found = block(comment["body"], "alert")
        if found:
            return found
    return None


def facts():
    """What the page should hold: `alerts/<ticket>` for each exhausted ticket and `stalls/latest` for the rest."""
    alerts, stalls = {}, []
    for row, said in opened("unresolved"):
        labels, (count, since) = set(row["labels"]), checks(said)
        alert = alert_of(said) if "exhausted" in labels else None
        if alert:
            # The system whose chart carries the card, when the alert is about another one.
            raised = {} if alert.get("system") == RAISED_BY else {"by": RAISED_BY}
            alerts[str(row["number"])] = {"number": row["number"], **alert, **raised}
        elif labels & {"stalled", "handed-off", "exhausted"} or KEY.search(row["title"]):
            system = re.search(r"^Systems?:\s*([\w-]+)", row["body"], re.M)
            key = KEY.search(row["title"])
            first = re.search(r"^Every run since (\S+) asked for attention", row["body"], re.M)
            stalls.append({"number": row["number"], "title": title_of(row), "checks": count,
                           "system": system.group(1) if system else "", "routine": key.group(1) if key else "",
                           "since": (first.group(1) if first else tickets.stamp(since or row["created_at"]))[:10],
                           "state": "handed-off" if "handed-off" in labels else "stalled"})
    return {"alerts": alerts, "stalls": {"items": sorted(stalls, key=lambda item: item["since"])}}


def answer_routine(routine, document):
    """Opens the ticket for a fix the owner asked for on a routine's alert. The ticket names the ask it answers, so one
    answer opens one ticket however often it is read."""
    answer, words = (" ".join(str(document.get(key) or "").split())[:most] for key, most in (("answer", 60), ("words", 1000)))
    asked = str(document.get("asked") or "")
    if not asked or not answer or answer == "Do Nothing" or answer != "Fix It" and not words:
        return False
    # Words that are only a question ask what the alert means: the Index words it again and asks again, and a fix
    # ticket would set an agent to work on a choice the owner never made.
    if answer != "Fix It" and words.endswith("?"):
        return False
    line, key = "Answers the alert of %s." % asked, "(alert:%s)" % routine
    if any(row["title"].endswith(key) and line in row["body"] for row in tickets.rows([("title", "ilike.*(alert:*")], 1000)):
        return False
    problem, harm = (" ".join(str(document.get(name) or "").split())[:400] for name in ("problem", "harm"))
    tickets.create("%s is not working and the owner asked for a fix %s" % (routine, key),
                   "Routine: `%s`\n\n%s. %s\n\n%s: %s.%s\n\n%s\n\nRead its latest runs in `~/routine-logs` first, and any open "
                   "`routine-repair` ticket on it. Fix the cause, never the reading, and prove it with a clean run, which is what "
                   "takes the alert off the page." % (routine, problem, harm, ANSWERED, answer,
                                                       "\n\nIn the owner's words: " + words if words else "", line), ["tooling", "answered"])
    return True


def answer_one(ident, document):
    """Carries one answer, and says whether there was one to carry."""
    routine = ROUTINE_ALERT.match(ident)
    if routine:
        return answer_routine(routine.group(1), document)
    answer = " ".join(str(document.get("answer") or "").split())[:60]
    if not answer or not ident.isdigit():
        return False
    row = tickets.one(ident)
    said = tickets.comments([row["number"]])[row["number"]]
    alert = alert_of(said)
    # An answer to an earlier ask is not an answer to this one.
    if row["state"] != "open" or not alert or document.get("asked") != alert["asked"] \
            or document.get("answered_ask", alert["asked"]) != alert["asked"]:
        return False
    asked = max(at for at, comment in enumerate(said) if block(comment["body"], "alert"))
    noted = any(comment["body"].startswith(ANSWERED) for comment in said[asked:])
    if noted and "exhausted" not in row["labels"]:
        return False
    picked = next((c for c in alert["choices"] if c["label"] == answer), None)
    words = " ".join(str(document.get("words") or "").split())[:1000]
    if answer != "Do Nothing" and not picked and not words:
        return False
    if not noted:
        tickets.note(ident, "%s: %s.%s%s" % (ANSWERED, answer, " " + picked["does"] if picked else "",
                                             "\n\nIn the owner's words: " + words if words else ""))
    if answer == "Do Nothing":
        tickets.relabel(ident, add=["answered"], drop=["exhausted", "stalled", "handed-off", "unresolved"])
        tickets.change(ident, {"state": "closed", "state_reason": "not_planned"})
    else:
        tickets.relabel(ident, add=["answered", "tooling"], drop=["exhausted", "stalled", "handed-off", "unresolved"])
    return True


def answers(documents):
    """Puts each new answer on its ticket and sends the ticket back to be worked, or closes it when nothing is to be
    done. One that fails never holds up the rest."""
    carried, failed = 0, []
    for ident, document in sorted(documents.items()):
        try:
            carried += answer_one(ident, document)
        except (ValueError, KeyError, tickets.TicketError) as error:
            failed.append("#%s: %s" % (ident, error))
    print("%d answers carried" % carried)
    if failed:
        raise Refused("not carried: " + "; ".join(failed))


def main(argv):
    verb, rest = (argv or [""])[0], argv[1:]
    if verb == "sync":
        sync()
    elif verb == "exhaust" and len(rest) == 1:
        exhaust(rest[0], json.load(sys.stdin))
    elif verb == "hand-off" and len(rest) == 1:
        hand_off(rest[0], json.load(sys.stdin))
    elif verb == "hand-offs":
        hand_offs()
    elif verb == "handed" and len(rest) >= 3:
        handed(rest[0], rest[1], " ".join(rest[2:]))
    elif verb == "facts":
        print(json.dumps(facts(), indent=1))
    elif verb == "answers":
        answers(json.load(sys.stdin))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (Refused, ValueError, AttributeError, tickets.TicketError) as error:
        sys.exit("stalls: %s" % error)
