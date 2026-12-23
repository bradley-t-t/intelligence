#!/usr/bin/env python3
"""Adds taylorurl.com chat visitors who left an email or a phone to leads.json (merging into a card,
reopening a dropped one), logs each change and rebuilds the report. Never contacts anyone."""
import datetime, http.client, json, os, re, shutil, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipelib as P

SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
UA = "sunday-pipeline-intake/1.0"
CT = ZoneInfo("America/Chicago")
FAILS_KEY = "chat_read_fails"
# A chat that left a contact is filed as a new card or onto a matching one, again only when its
# contact changes. Flagged chats are skipped so someone probing the widget never becomes a card.
CHAT_KEY = "live_chat"
CHAT_SOURCE = "live-chat"

# A read takes under a second, so a stall is the network: retry. Times are seconds; READ_BUDGET
# stays well inside the ten-minute tick so a stalled run never overlaps the next one.
READ_TRIES = 3
READ_SECONDS = 20       # per try
READ_PAUSE = 2          # before the second try; doubled before the third
READ_BUDGET = 240       # for every read of one run together
RETRY_CODES = (429, 500, 502, 503, 504)
# Failed reads in a row before `attention` (about half an hour of ten-minute ticks). A failed read
# loses nothing: `live_chat` advances only on a read that worked.
FAILS_BEFORE_ATTENTION = 3

_read_until = None      # the monotonic instant this run's reads stop being tried again


def say(*parts):
    print(datetime.datetime.now(CT).strftime("%Y-%m-%d %H:%M:%S"), *parts, flush=True)


def get(path, params):
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    url = SB + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"apikey": key, "Authorization": "Bearer " + key, "User-Agent": UA})
    for n in range(1, READ_TRIES + 1):
        left = READ_SECONDS if _read_until is None else min(READ_SECONDS, _read_until - time.monotonic())
        try:
            with urllib.request.urlopen(req, timeout=max(left, 5)) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            # A refused or malformed request is a fault to report at once; only a busy or broken
            # server is worth asking again.
            if e.code not in RETRY_CODES:
                raise
            err, why = e, "HTTP %d" % e.code
        except (OSError, http.client.HTTPException) as e:
            err, why = e, e       # a timed-out handshake, a timed-out read, a reset connection
        if n == READ_TRIES or (_read_until is not None and time.monotonic() >= _read_until):
            raise err
        say("the Supabase read stalled (%s); trying again, %d of %d" % (why, n + 1, READ_TRIES))
        time.sleep(READ_PAUSE * n)


def day_of(iso):
    """The day an instant falls on in Central, as YYYY-MM-DD."""
    if not iso:
        return None
    at = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    return at.astimezone(CT).date().isoformat()


def phone_of(text):
    d = P.digits(text)
    return "%s-%s-%s" % (d[:3], d[3:6], d[6:]) if len(d) == 10 else (text or "").strip()


def slug(text, taken):
    base = re.sub(r"[^a-z0-9]+", "-", (text or "lead").lower()).strip("-")[:48] or "lead"
    out, n = base, 2
    while out in taken:
        out, n = "%s-%d" % (base, n), n + 1
    return out


def chat_leads():
    """The newest 500 chat sessions on taylorurl.com that left an email or a phone. Ten minutes apart,
    no run meets more than that."""
    global _read_until
    _read_until = time.monotonic() + READ_BUDGET
    return get("live_chat_sessions", {"select": "id,created_at,last_at,entry_path,lead_email,lead_phone,flagged,flag_labels",
                                      "or": "(lead_email.not.is.null,lead_phone.not.is.null)",
                                      "order": "created_at.desc", "limit": "500"})


def chat_mark(chat):
    return "%s|%s" % ((chat.get("lead_email") or "").lower(), P.digits(chat.get("lead_phone")))


def chat_summary(chat):
    left = " and ".join(x for x in (chat.get("lead_email"), phone_of(chat.get("lead_phone")) if chat.get("lead_phone") else None) if x)
    return "Left %s in the taylorurl.com chat on %s. The transcript is in the lead email and in live_chat_messages (session %s)." % (
        left, chat.get("entry_path") or "the site", chat["id"][:8])


def chat_built(chat, taken):
    email, phone = chat.get("lead_email"), phone_of(chat.get("lead_phone")) if chat.get("lead_phone") else ""
    who = email or phone or "Chat visitor"
    when = day_of(chat.get("last_at") or chat.get("created_at")) or str(P.today())
    summary = chat_summary(chat)
    return {
        "id": slug("chat-" + (email.split("@")[0] if email else P.digits(phone) or "visitor"), taken),
        "name": who,
        "company": "Chat visitor (%s)" % who,
        "company_short": who,
        "location": "",
        "phones": [{"number": phone, "label": "visitor", "primary": True}] if phone else [],
        "emails": [email] if email else [],
        "websites": [],
        "referred_by": "Live chat on taylorurl.com",
        "wants": "Not said yet",
        "worth": {"one_time": 0, "monthly": 0, "recurring": [], "quoted": False, "note": "Not quoted"},
        "timing": "Not said yet",
        "expected_start": None,
        "stage": "New",
        "last_touch": {"date": when, "how": "chat", "summary": summary},
        "next_step": "Read the chat and reach back out.",
        "next_followup": {"date": str(P.today()), "set_by": "routine"},
        "followup_script": "Read the chat (session %s), then reach %s." % (chat["id"][:8], who),
        "proposal": None,
        "keys": {"names": [], "companies": [], "domains": []},
        "history": [{"date": when, "how": "chat", "summary": summary, "source": "Live chat"}],
        "console": {"chat_session": chat["id"]},
    }


def chat_refile(l, chat):
    when = day_of(chat.get("last_at") or chat.get("created_at")) or str(P.today())
    summary = chat_summary(chat)
    l.setdefault("history", []).append({"date": when, "how": "chat", "summary": summary, "source": "Live chat"})
    if when >= ((l.get("last_touch") or {}).get("date") or ""):
        l["last_touch"] = {"date": when, "how": "chat", "summary": summary}
    keys = P.lead_keys(l)
    email, phone = chat.get("lead_email"), P.digits(chat.get("lead_phone"))
    if email and email.lower() not in keys["emails"]:
        l.setdefault("emails", []).append(email)
    if phone and phone not in keys["phones"]:
        l.setdefault("phones", []).append({"number": phone_of(phone), "label": "chat", "primary": not l.get("phones")})


def find(doc, chat):
    """The pipeline lead this chat visitor already is, by phone or email."""
    phones = {P.digits(chat.get("lead_phone"))} - {""}
    emails = {chat["lead_email"].lower()} if chat.get("lead_email") else set()
    for bucket in ("leads", "won", "lost", "dropped"):
        for l in doc.get(bucket, []):
            k = P.lead_keys(l)
            if phones & set(k["phones"]) or emails & set(k["emails"]):
                return bucket, l
    return None, None


def deliver():
    """The report, as the morning run's last step builds it."""
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(here, "runs", "intake-report.pdf")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    r = subprocess.run(["python3", os.path.join(here, "build_report.py"), "--leads", P.LEADS, "--out", out], capture_output=True, text=True)
    pages = subprocess.run(["pdfinfo", out], capture_output=True, text=True).stdout if r.returncode == 0 else ""
    if not re.search(r"^Pages:\s+2\s*$", pages, re.M):
        say("report did not build as two pages; the last one stays.", (r.stderr or "")[-400:])
        return False
    path, mac = P.publish(out, "Pipeline Report.pdf")
    say("Pipeline Report.pdf saved to %s; %s" % (path, mac))
    return True


def main():
    now = datetime.datetime.now(CT)
    if "--now" not in sys.argv and now.hour == 6 and now.minute >= 50:
        return 75  # the 7:00 run takes the lock; exit 75 records a skip, not a clean run
    try:
        chats = chat_leads()
    except Exception as e:
        state = P.load(P.STATE, {}) or {}
        runs = int(state.get(FAILS_KEY) or 0) + 1
        state[FAILS_KEY] = runs
        P.save(P.STATE, state)
        say("could not read the site chat from Supabase (%d run(s) in a row):" % runs, e)
        # A refused or malformed request will not heal on its own, so it is reported straight away.
        refused = isinstance(e, urllib.error.HTTPError) and e.code not in RETRY_CODES
        if runs < FAILS_BEFORE_ATTENTION and not refused:
            print("ROUTINE-STATUS: ok the site chat read failed (%d of %d runs in a row); the next run "
                  "in ten minutes files anything this one missed: %s" % (runs, FAILS_BEFORE_ATTENTION, str(e)[:120]))
        elif refused:
            print("ROUTINE-STATUS: attention Supabase refused the site chat read: %s" % str(e)[:120])
        else:
            print("ROUTINE-STATUS: attention could not read the site chat from Supabase on %d runs "
                  "in a row, about %d minutes: %s" % (runs, runs * 10, str(e)[:120]))
        return 0
    state = P.load(P.STATE, {}) or {}
    if state.get(FAILS_KEY):
        say("the site chat read worked again after %s failed run(s)." % state[FAILS_KEY])
        state[FAILS_KEY] = 0
        P.save(P.STATE, state)
    # Only sessions the read still returns are remembered, so the record stays as small as the read.
    chats_seen = {c["id"]: m for c in chats for m in [state.get(CHAT_KEY, {}).get(c["id"])] if m}
    chats_fresh = [c for c in chats if chats_seen.get(c["id"]) != chat_mark(c)]
    if not chats_fresh:
        print("ROUTINE-STATUS: ok nothing new filed from the site chat")
        return 0

    doc = P.load(P.LEADS)
    for k in ("leads", "won", "lost", "dropped", "suggestions", "instructions_log"):
        doc.setdefault(k, [])
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    shutil.copy(P.LEADS, os.path.join(P.PIPE, "backups", "leads-intake-%s.json" % stamp))
    today = str(P.today())
    filed_chats = 0
    for chat in reversed(chats_fresh):
        chats_seen[chat["id"]] = chat_mark(chat)
        if chat.get("flagged"):
            say("left out chat", chat["id"][:8], ": flagged by the screen", ",".join(chat.get("flag_labels") or []))
            continue
        filed_chats += 1
        bucket, held = find(doc, chat)
        if bucket == "leads":
            chat_refile(held, chat)
            doc["instructions_log"].append({"date": today, "from": "Live chat", "action": "followup", "lead_id": held["id"], "source": CHAT_SOURCE,
                                            "text": "%s wrote in the site chat." % held.get("company")})
            say("chat added to", held["id"])
        elif bucket in ("lost", "dropped"):
            doc[bucket].remove(held)
            chat_refile(held, chat)
            held["stage"] = "Talking"
            held["next_followup"] = {"date": today, "set_by": "routine"}
            doc["leads"].append(held)
            doc["instructions_log"].append({"date": today, "from": "Live chat", "action": "add", "lead_id": held["id"], "source": CHAT_SOURCE,
                                            "text": "Reopened %s from the site chat (it was %s)." % (held.get("company"), bucket)})
            say("reopened", held["id"], "from", bucket, "by a chat")
        elif bucket == "won":
            chat_refile(held, chat)
            say("chat added to", held["id"], ": already won")
        else:
            taken = {l["id"] for b in ("leads", "won", "lost", "dropped") for l in doc[b]}
            new = chat_built(chat, taken)
            doc["leads"].append(new)
            doc["instructions_log"].append({"date": today, "from": "Live chat", "action": "add", "lead_id": new["id"], "source": CHAT_SOURCE,
                                            "text": "Added %s from the site chat; follow up %s." % (new["name"], new["next_followup"]["date"])})
            say("added", new["id"], "from the site chat")
    doc["updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    P.save(P.LEADS, doc)
    state = P.load(P.STATE, {}) or {}
    state[CHAT_KEY] = chats_seen
    P.save(P.STATE, state)
    if not filed_chats:
        print("ROUTINE-STATUS: ok left out %d flagged chat(s); nothing new filed" % len(chats_fresh))
        return 0
    if not deliver():
        print("ROUTINE-STATUS: attention filed %d from the site chat, but the report did not "
              "build as two pages" % filed_chats)
        return 0
    print("ROUTINE-STATUS: ok filed %d from the site chat and rebuilt the report" % filed_chats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
