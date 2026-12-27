#!/usr/bin/env python3
"""Carries the owner's answers from the Alerts page of the Systems Index to the tickets, for `stalls.py answers`, and
reads an alert and its answer back off a ticket's comments. Installed beside `~/bin/stalls.py`."""
import json
import re

try:
    import tickets
except ImportError:
    import TicketService as tickets

# A routine that is not working is an alert with no ticket until the owner answers it, at alerts/routine-<id>.
ROUTINE_ALERT = re.compile(r"^routine-([a-z0-9][a-z0-9-]{1,59})$")
ANSWERED = "The owner answered on the Systems Index"
# The note left when the owner answered an alert with nothing but a question, which sends it back to be worded again.
ASKED_BACK = "The owner asked a question on the Systems Index"


class NotCarried(ValueError):
    """An answer on the page did not reach its ticket, with which one and why."""


def block(body, name):
    match = re.search(r"```json %s\n(.*?)\n```" % name, body, re.S)
    try:
        return json.loads(match.group(1)) if match else None
    except ValueError:
        return None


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


def answer_routine(routine, document):
    """Opens the ticket for a fix the owner asked for on a routine's alert, never for words that only ask a question.
    The ticket names the ask it answers, so one answer opens one ticket however often it is read."""
    answer, words = (" ".join(str(document.get(key) or "").split())[:most] for key, most in (("answer", 60), ("words", 1000)))
    asked = str(document.get("asked") or "")
    if not asked or not answer or answer == "Do Nothing" or answer != "Fix It" and (not words or words.endswith("?")):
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
    if answer != "Do Nothing" and not picked and words.endswith("?"):
        return asked_back(row, said[asked:], words)
    if not noted:
        tickets.note(ident, "%s: %s.%s%s" % (ANSWERED, answer, " " + picked["does"] if picked else "",
                                             "\n\nIn the owner's words: " + words if words else ""))
    if answer == "Do Nothing":
        tickets.relabel(ident, add=["answered"], drop=["exhausted", "stalled", "handed-off", "unresolved"])
        tickets.change(ident, {"state": "closed", "state_reason": "not_planned"})
    else:
        tickets.relabel(ident, add=["answered", "tooling"], drop=["exhausted", "stalled", "handed-off", "unresolved"])
    return True


def asked_back(row, since, words):
    """A question in place of an answer, such as "What?", is no order to act on: the alert was not plain enough, so the
    question goes on the ticket and the ticket goes back to be worked as a stall, whose next alert is worded again."""
    if "exhausted" not in row["labels"]:
        return False
    if not any(comment["body"].startswith(ASKED_BACK) for comment in since):
        tickets.note(row["number"], "%s, so the alert was not plain enough to answer and is asked again.\n\nIn the "
                     "owner's words: %s\n\nAnswer that question in the next alert's words before asking again." % (ASKED_BACK, words))
    tickets.relabel(row["number"], add=["stalled", "unresolved"], drop=["exhausted", "handed-off"])
    return False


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
        raise NotCarried("not carried: " + "; ".join(failed))
