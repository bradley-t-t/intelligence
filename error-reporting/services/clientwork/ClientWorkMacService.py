#!/usr/bin/env python3
"""Everything the client work routine needs from a Mac, as one JSON document. Runs on the Mac mini, and
on the MacBook for its Claude sessions only (python3 3.9), shipped over `ssh trenton-mini /usr/bin/python3 -` by collect.py on Sunday."""
# Standard library only, and it reads, never writes: it needs nothing else on the Mac.
import datetime, glob, json, os, re, sqlite3, subprocess, sys, time

H = os.path.expanduser("~")
APPLE = 978307200
# The request comes in CLIENT_WORK_REQ, which cwlib.mac_program sets.
REQ = json.loads(os.environ.get("CLIENT_WORK_REQ") or "{}")
KEYS = REQ.get("keys", {})
OUT = {"errors": {}, "generated": time.time()}

def ro(p):
    return sqlite3.connect("file:" + p + "?mode=ro", uri=True, timeout=20)

def digits(s):
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else d

def iso(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")

def hits_for(text="", handles=()):
    """Which clients a piece of text or a set of handles belongs to."""
    out = set()
    hd = {digits(h) for h in handles if h} | {str(h).lower() for h in handles if h and "@" in str(h)}
    t = (text or "").lower()
    for cid, k in KEYS.items():
        if any(p and p in hd for p in k.get("phones", [])) or any(e and e in hd for e in k.get("emails", [])):
            out.add(cid); continue
        for w in k.get("words", []):
            if w and len(w) >= 4 and re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t):
                out.add(cid); break
    return sorted(out)

def contacts():
    """Every contact card with a name, phone or email, for matching clients."""
    paths = glob.glob(H + "/Library/Application Support/AddressBook/Sources/*/AddressBook-v22.abcddb")
    paths += glob.glob(H + "/Library/Application Support/AddressBook/AddressBook-v22.abcddb")
    cards = {}
    for p in paths:
        db = ro(p)
        recs = {}
        for pk, fn, ln, org in db.execute("select Z_PK, ZFIRSTNAME, ZLASTNAME, ZORGANIZATION from ZABCDRECORD"):
            nm = " ".join(x for x in (fn, ln) if x)
            if nm or org: recs[pk] = {"name": nm, "company": org or "", "phones": [], "emails": []}
        for owner, num in db.execute("select ZOWNER, ZFULLNUMBER from ZABCDPHONENUMBER"):
            if owner in recs and num: recs[owner]["phones"].append(num.strip())
        for owner, addr in db.execute("select ZOWNER, ZADDRESS from ZABCDEMAILADDRESS"):
            if owner in recs and addr: recs[owner]["emails"].append(addr.strip().lower())
        for r in recs.values():
            key = (r["name"].lower(), r["company"].lower())
            c = cards.setdefault(key, r)
            if c is not r:
                c["phones"] = sorted(set(c["phones"] + r["phones"]))
                c["emails"] = sorted(set(c["emails"] + r["emails"]))
    OUT["contacts"] = [c for c in cards.values() if c["phones"] or c["emails"]]

def handle_hits(handles):
    """Which clients a text belongs to, by phone or email only, never by a word."""
    hd = {digits(h) for h in handles if h} | {str(h).lower() for h in handles if h and "@" in str(h)}
    return sorted(cid for cid, k in KEYS.items()
                  if any(p and p in hd for p in k.get("phones", [])) or any(e and e in hd for e in k.get("emails", [])))

def decode_ab(ab):
    """The text of a message stored only in attributedBody."""
    if not ab: return None
    try:
        i = ab.find(b"NSString")
        if i < 0: return None
        j = ab.find(b"\x01+", i)
        if j < 0: return None
        k = j + 2
        ln = ab[k]
        if ln == 0x81: ln = int.from_bytes(ab[k + 1:k + 3], "little"); k += 3
        elif ln == 0x82: ln = int.from_bytes(ab[k + 1:k + 4], "little"); k += 4
        else: k += 1
        return ab[k:k + ln].decode("utf-8", "replace")
    except Exception:
        return None

def messages():
    """Every text to or from a client since the Mac cursor, oldest first."""
    # So a request a client texts reaches the list without the owner writing it down.
    db = ro(H + "/Library/Messages/chat.db")
    since = REQ.get("since_messages", time.time() - 86400 * 2)
    # A client new to the list has a start of its own, before the last read.
    late = {cid: k["texts_since"] for cid, k in KEYS.items() if k.get("texts_since")}
    since_ns = int((min([since, *late.values()]) - APPLE) * 1e9)
    cap = int(REQ.get("per_client_cap", 4000))
    parts = {}
    for cid, hid in db.execute("select chj.chat_id, h.id from chat_handle_join chj join handle h on h.ROWID=chj.handle_id"):
        parts.setdefault(cid, []).append(hid)
    rows = db.execute("""select m.ROWID, m.date, m.is_from_me, m.text, m.attributedBody, h.id, c.ROWID,
                                m.cache_has_attachments
                         from message m left join handle h on h.ROWID=m.handle_id
                         left join chat_message_join cmj on cmj.message_id=m.ROWID
                         left join chat c on c.ROWID=cmj.chat_id
                         where m.date > ? order by m.date""", (since_ns,)).fetchall()
    out, per = [], {}
    for rid, dt, me, text, ab, hid, chat, att in rows:
        ps = parts.get(chat, [])
        hits = [c for c in handle_hits([hid] + ps) if dt / 1e9 + APPLE > late.get(c, since)]
        if not hits: continue
        body = (text or decode_ab(ab) or ("[attachment]" if att else "")).replace("\ufffc", "[attachment]").strip()
        if not body: continue
        hits = [c for c in hits if per.get(c, 0) < cap]
        if not hits: continue
        for c in hits: per[c] = per.get(c, 0) + 1
        out.append({"id": rid, "at": iso(dt / 1e9 + APPLE), "from_me": bool(me), "from": None if me else hid,
                    "group": len(ps) > 1, "text": body[:1200], "clients": hits})
    OUT["messages"] = out

def transcripts(root, since, skip):
    """Claude sessions changed since `since` with the lines that name a client."""
    out = []
    for p in glob.glob(os.path.join(root, "*", "*.jsonl")):
        if any(s in p for s in skip): continue
        try:
            if os.path.getmtime(p) < since: continue
        except OSError:
            continue
        hits = []
        try:
            for line in open(p, errors="ignore"):
                if '"type":"user"' not in line and '"type":"assistant"' not in line and '"type": "user"' not in line: continue
                try: j = json.loads(line)
                except Exception: continue
                msg = j.get("message") or {}
                content = msg.get("content")
                texts = [content] if isinstance(content, str) else [c.get("text", "") for c in (content or []) if isinstance(c, dict) and c.get("type") == "text"]
                for t in texts:
                    m = hits_for(t) if t else []
                    if m:
                        hits.append({"at": j.get("timestamp", ""), "role": msg.get("role") or j.get("type"), "clients": m, "text": t[:600]})
        except Exception:
            continue
        if hits:
            out.append({"session": os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p), "mentions": hits[-8:]})
    return out

def sessions():
    OUT["claude_transcripts"] = transcripts(H + "/.claude/projects",
                                            REQ.get("since_sessions", time.time() - 86400 * 7),
                                            ["outlook-mail-filter", "-home-sunday-pipeline"])

def git(d, *args):
    r = subprocess.run(["/usr/bin/git", "-C", d] + list(args), capture_output=True, text=True, timeout=120)
    return r.stdout if r.returncode == 0 else ""

REPO_ROOTS = ["~/Development/TaylorURL/Clients", "~/Development/TaylorURL/Products", "~/Development/TaylorURL/Studio"]

def roots():
    return [os.path.expanduser(r) for r in REQ.get("repo_roots") or REPO_ROOTS]

def links():
    """Which Vercel project and which GitHub remote each checkout belongs to."""
    out = []
    for root in roots():
        for dd in sorted(glob.glob(os.path.join(root, "*"))):
            if not os.path.isdir(os.path.join(dd, ".git")): continue
            vp = None
            try:
                vp = json.load(open(os.path.join(dd, ".vercel", "project.json"))).get("projectName")
            except Exception:
                pass
            rem = (git(dd, "remote", "get-url", "origin") or "").strip()
            slug = re.sub(r"^.*github\.com[:/]|\.git$", "", rem) if rem else ""
            out.append({"repo": os.path.basename(dd), "vercel_project": vp, "remote": slug})
    OUT["links"] = out
    # A root that is gone or holds no checkout reads as zero repos, which looks like a quiet week.
    bad = [r for r in roots() if not os.path.isdir(r) or not glob.glob(os.path.join(r, "*", ".git"))]
    if bad:
        raise RuntimeError("repo roots missing or holding no git checkout: " + ", ".join(bad))

def repos():
    since = REQ.get("since_repos", time.time() - 86400 * 7)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(since))
    out = []
    for root in roots():
        for g in sorted(glob.glob(os.path.join(root, "*", ".git"))):
            dd = os.path.dirname(g)
            name = os.path.basename(dd)
            log = git(dd, "log", "--all", "--since=" + stamp, "--date=short", "--no-merges",
                      "--pretty=%h%x1f%ad%x1f%an%x1f%s%x1e", "--max-count=400")
            commits = []
            for rec in log.split("\x1e"):
                rec = rec.strip("\n")
                if not rec: continue
                f = rec.split("\x1f")
                if len(f) < 4: continue
                commits.append({"sha": f[0], "date": f[1], "author": f[2], "subject": f[3][:200],
                                "clients": hits_for(name + " " + f[3])})
            who = hits_for(name)
            if not who:
                # a repo that isn't a client's: keep only the commits that name one
                commits = [c for c in commits if c["clients"]]
            if not commits: continue
            out.append({"repo": name, "dir": dd, "clients": who, "commits": commits,
                        "branch": (git(dd, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()})
    OUT["repos"] = out

def run(name, fn):
    # A failed source goes under "errors" and the rest still come back, and collect.py keeps
    # the Mac cursor where it was, so the next run reads the same texts again.
    try: fn()
    except Exception as e: OUT["errors"][name] = "%s: %s" % (type(e).__name__, e)

if __name__ == "__main__":
    # "contacts" for build_clients.py, "digest" for a run.
    mode = REQ.get("mode", "digest")
    # "sessions" for the MacBook, whose Claude sessions are its own.
    if mode != "sessions":
        run("contacts", contacts)
        run("links", links)
    if mode == "digest":
        run("messages", messages)
        run("repos", repos)
    if mode in ("digest", "sessions"):
        run("claude_transcripts", sessions)
    json.dump(OUT, sys.stdout, default=str)
