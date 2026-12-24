#!/usr/bin/env python3
"""Records the owner's answer about a lead (won, lost, dropped, call back on a date, a note) as one
file in ~/pipeline/instructions/pending/ for the 6 AM turn to apply, and prints one line."""
import datetime
import json
import os
import re
import sys

# pipeline-run.sh raises any file the turn did not apply and leaves it pending for the next run.
PENDING = os.path.expanduser("~/pipeline/instructions/pending")
DONE = os.path.expanduser("~/pipeline/instructions/done")
LIMIT = 4000  # pipeline-run.sh hands the turn no file longer than this
SPEECH = os.path.expanduser("~/voice-assistant/data/speech.jsonl")
CURSOR = os.path.expanduser("~/pipeline/speech.cursor")
FIRST = datetime.datetime(2026, 9, 1).timestamp()  # the first scan reads back as far as the collector's first run


def lead_words():
    """Each open lead's names, companies, domains and phone numbers, as the collector matches them."""
    sys.path.insert(0, os.path.expanduser("~/pipeline"))
    import pipelib
    return pipelib.all_keys(pipelib.load(pipelib.LEADS))


def names_lead(keys, text):
    t = text.lower()
    hits = []
    for lid, k in keys.items():
        if any(re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t) for w in k["words"]) or \
           any(len(p) == 10 and re.search(r"\(?%s\)?[\s.-]?%s[\s.-]?%s" % (p[:3], p[3:6], p[6:]), t) for p in k["phones"]):
            hits.append(lid)
    return hits


def write(name, body):
    tmp = os.path.join(PENDING, "." + name)
    with open(tmp, "w") as handle:
        handle.write(body)
    os.replace(tmp, os.path.join(PENDING, name))


def from_speech():
    """One pending file per request to Sunday since the cursor that names an open lead."""
    try:
        since = float(open(CURSOR).read().strip())
    except (OSError, ValueError):
        since = FIRST
    keys = lead_words()
    asks, last = {}, since
    with open(SPEECH, errors="ignore") as handle:
        for line in handle:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            at = rec.get("at") or 0
            if not isinstance(at, (int, float)) or at <= since or not rec.get("qid"):
                continue
            last = max(last, at)
            ask = asks.setdefault(rec["qid"], {"at": at, "question": "", "reply": ""})
            if rec.get("question") and not ask["question"]:
                ask["question"] = str(rec["question"])
            reply = rec.get("intended") if rec.get("kind") == "said" else rec.get("text") if rec.get("kind") in ("gate", "tether") else None
            if reply:
                ask["reply"] = str(reply)
    seen = " ".join(os.listdir(PENDING) + (os.listdir(DONE) if os.path.isdir(DONE) else []))
    made = 0
    for qid, ask in sorted(asks.items(), key=lambda kv: kv[1]["at"]):
        leads = names_lead(keys, ask["question"])
        tag = re.sub(r"[^0-9a-z-]", "", qid.lower())
        if not leads or "speech-" + tag in seen:
            continue
        when = datetime.datetime.fromtimestamp(ask["at"]).astimezone()
        name = "%s-speech-%s-%s.txt" % (when.astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), tag, leads[0])
        write(name, ("From the owner, heard by Sunday at %s (read from Sunday's speech log, request %s):\n%s\n"
                     "Sunday answered: %s\n" % (when.isoformat(timespec="minutes"), qid, ask["question"], ask["reply"] or "(no answer logged)"))[:LIMIT])
        made += 1
    tmp = CURSOR + ".tmp"
    with open(tmp, "w") as handle:
        handle.write("%f\n" % last)
    os.replace(tmp, CURSOR)
    print("speech: %d request(s) to Sunday naming a lead since %s filed as pending answers" % (
        made, datetime.datetime.fromtimestamp(since).isoformat(timespec="minutes")))


# Usage: pipeline-answer.py "<the owner's words, naming the lead>"
def main(argv):
    # A quick answer runs no tool, so pipeline-run.sh also runs --from-speech before each turn: every
    # request to Sunday since the last scan naming an open lead becomes a pending file, with Sunday's reply.
    if argv[:1] == ["--from-speech"]:
        os.makedirs(PENDING, exist_ok=True)
        from_speech()
        return
    text = " ".join(argv).strip()
    if not text:
        sys.exit("usage: pipeline-answer.py \"<the owner's words, naming the lead>\"")
    body = "From the owner, said to Sunday at %s:\n%s\n" % (
        datetime.datetime.now().astimezone().isoformat(timespec="minutes"), text)
    if len(body) > LIMIT:
        sys.exit("the answer is %d characters; the pipeline reads at most %d" % (len(body), LIMIT))
    os.makedirs(PENDING, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    slug = "-".join(re.findall(r"[a-z0-9]+", text.lower())[:6])[:48] or "answer"
    name = "%s-%s.txt" % (stamp, slug)
    write(name, body)
    print("recorded for the next 6 AM pipeline run as %s" % name)


if __name__ == "__main__":
    main(sys.argv[1:])
