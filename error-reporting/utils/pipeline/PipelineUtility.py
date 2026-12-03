"""Shared helpers for the TaylorURL pipeline routine (runs on the Pi)."""
import datetime, json, os, re, shutil, subprocess, time

HOME = os.path.expanduser("~")
PIPE = os.path.join(HOME, "pipeline")
LEADS = os.path.join(PIPE, "leads.json")
STATE = os.path.join(PIPE, "state.json")
MAC = os.environ.get("PIPELINE_MAC", "trenton-mac")
STAGES = ["New", "Talking", "Proposal out", "Waiting on timing", "Won", "Lost"]
OPEN = ["New", "Talking", "Proposal out", "Waiting on timing"]

def digits(s):
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else d

def load(p, default=None):
    try:
        with open(p) as f: return json.load(f)
    except FileNotFoundError:
        return default

def save(p, obj):
    tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=2, ensure_ascii=False); f.write("\n")
    os.replace(tmp, p)

def today():
    return datetime.date.today()

def lead_keys(lead):
    k = lead.get("keys") or {}
    words = list(k.get("names", [])) + list(k.get("companies", [])) + list(k.get("domains", []))
    return {"phones": [digits(p["number"]) for p in lead.get("phones", []) if digits(p.get("number"))],
            "emails": [e.lower() for e in lead.get("emails", [])],
            "words": [w for w in words if w and len(w) >= 4]}

def all_keys(doc):
    return {l["id"]: lead_keys(l) for l in doc.get("leads", [])}

# The Mac only gets a copy of the report; the Mac being off is normal, never a failure.
_MAC_UP = None

def mac_up(timeout=6):
    """Whether the Mac answers ssh right now. Asked once per process."""
    global _MAC_UP
    if _MAC_UP is None:
        try:
            r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % timeout, MAC, "true"],
                               capture_output=True, timeout=timeout + 10)
            _MAC_UP = r.returncode == 0
        except Exception:
            _MAC_UP = False
    return _MAC_UP

# The reports live on the Pi, one file each, replaced in place.
REPORTS = os.path.join(HOME, "Documents", "Business")

def publish(src, name):
    """Puts a report in ~/Documents/Business on the Pi and copies it to the Mac if it answers.
    Never raises for the Mac. Returns (path on the Pi, "copied to the Mac" | "Mac off" | why)."""
    os.makedirs(REPORTS, exist_ok=True)
    dst = os.path.join(REPORTS, name)
    tmp = os.path.join(REPORTS, "." + name + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    if not mac_up():
        return dst, "Mac off"
    try:
        o = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
        ok = subprocess.run(["ssh"] + o + [MAC, "mkdir -p ~/Documents/Business"], capture_output=True, timeout=60).returncode == 0 \
            and subprocess.run(["scp", "-q"] + o + [dst, "%s:Documents/Business/.%s.tmp" % (MAC, name)], capture_output=True, timeout=180).returncode == 0 \
            and subprocess.run(["ssh"] + o + [MAC, 'mv -f ~/Documents/Business/".%s.tmp" ~/Documents/Business/"%s"' % (name, name)],
                               capture_output=True, timeout=60).returncode == 0
        return dst, "copied to the Mac" if ok else "the Mac did not take the copy"
    except Exception as e:
        return dst, "the Mac did not take the copy (%s)" % type(e).__name__

# No money amounts may appear on the page.
import re as _re
_AMT = r"(?:US)?\$\s?\d[\d,]*(?:\.\d+)?\s?(?:k|K|m|M)?\b"
MONEY = _re.compile(_AMT + r"(?:\s?(?:-|–|to)\s?(?:\$\s?)?\d[\d,]*(?:\.\d+)?\s?(?:k|K)?)?"
                    r"(?:\s?(?:a|an|per|/)\s?(?:month|mo|quarter|qtr|year|yr|week|wk)\b)?"
                    r"|\b\d[\d,]*(?:\.\d+)?\s?(?:dollars|bucks|USD)\b", _re.I)

def has_money(s):
    return bool(MONEY.search(s or ""))

def nomoney(s):
    """Text with every price gone: the amounts are cut out of the sentence."""
    if not s or not has_money(s): return s or ""
    t = _re.sub(r"\b(?:at|for|around|about|of|from|costs?|is|was)\s+(?:" + MONEY.pattern + ")", "", s, flags=_re.I)
    t = _re.sub(r":\s*(?:" + MONEY.pattern + r")\s*", ": a ", t, flags=_re.I)
    t = MONEY.sub("", t)
    t = _re.sub(r"\(\s*\)|\s+([,.;:])", r"\1", t)
    t = _re.sub(r"[,;:]\s*([.!?)])", r"\1", t)
    t = _re.sub(r"\s{2,}", " ", t).strip(" ,;:-–")
    return t


# The stale step runs after the Claude turn and validate.py. It never moves a lead.
LEAD_DAYS = 60          # a lead with no recorded touch this long is flagged on the report
RELIST_DAYS = 14        # at most one flag per lead in this many days
SUGGESTION_DAYS = 30

def parse_day(s):
    """The date in s (YYYY-MM-DD...), or None when it does not read as one."""
    try:
        return datetime.date.fromisoformat(str(s or "")[:10])
    except ValueError:
        return None

def mail_failed(digest):
    """Whether this run's mail read failed (no digest, or an Outlook error in it)."""
    return not digest or any(k == "outlook" or k.startswith("outlook.") for k in (digest.get("errors") or {}))

def stale(run):
    """Flags open leads untouched for LEAD_DAYS (at most every RELIST_DAYS) and expires old
    suggestions, writing runs/<stamp>/stale.json. Returns None when the mail read failed."""
    digest = load(os.path.join(run, "digest.json"), {}) or {}
    if mail_failed(digest):
        return None
    with open(LEADS) as f: doc = json.load(f)
    if not isinstance(doc, dict) or not isinstance(doc.get("leads"), list):
        raise ValueError("leads.json has no leads list")
    state = load(STATE, {}) or {}
    if not isinstance(state, dict):
        raise ValueError("state.json is not an object")
    listed = state.get("stale_listed")
    listed = listed if isinstance(listed, dict) else {}
    on = today()
    out = {"flagged": [], "no_date": []}
    expired = 0
    for l in [x for x in doc["leads"] if isinstance(x, dict)]:
        lt = l.get("last_touch")
        touch = parse_day(lt.get("date")) if isinstance(lt, dict) else None
        if touch and touch > on:
            touch = None            # a touch dated in the future reads as no date
        if touch and (on - touch).days <= LEAD_DAYS:
            continue
        last = parse_day(listed.get(l.get("id")))
        if last and 0 < (on - last).days < RELIST_DAYS:
            continue
        listed[l.get("id")] = str(on)
        nf = l.get("next_followup")
        nfd = nf.get("date") if isinstance(nf, dict) else nf
        why = "no recorded touch in %d days" % (on - touch).days if touch else "no recorded touch date"
        tail = "say drop to close it" + (" (follow-up %s)" % nfd if nfd else "")
        out["flagged" if touch else "no_date"].append({"id": l.get("id"), "why": "%s: %s" % (why, tail)})
    for s in doc.get("suggestions") or []:
        if not isinstance(s, dict): continue
        seen = parse_day(s.get("first_seen"))
        if s.get("status", "new") in ("new", "pending") and seen and (on - seen).days > SUGGESTION_DAYS:
            s["status"] = "expired"; expired += 1
    if expired:
        save(LEADS, doc)
    open_ids = {l.get("id") for l in doc["leads"] if isinstance(l, dict)}
    out["listed"] = {k: v for k, v in listed.items() if k in open_ids}
    save(os.path.join(run, "stale.json"), out)
    return out, expired


if __name__ == "__main__":
    # pipelib.py publish <file> <name> | pipelib.py stale <run>: used by the run scripts.
    import sys
    if sys.argv[1:2] == ["publish"] and len(sys.argv) == 4:
        path, mac = publish(sys.argv[2], sys.argv[3])
        print("%s saved to %s; %s" % (sys.argv[3], path, mac))
    elif sys.argv[1:2] == ["stale"] and len(sys.argv) == 3:
        try:
            res = stale(sys.argv[2])
        except (ValueError, OSError) as e:
            print("stale: skipped, leads.json or state.json could not be read or written (%s)" % e); sys.exit(1)
        if res is None:
            print("stale: skipped, mail could not be read"); sys.exit(0)
        out, expired = res
        print("stale: flagged=%d no_date=%d suggestions expired=%d" % (len(out["flagged"]), len(out["no_date"]), expired))
    else:
        sys.exit("usage: pipelib.py publish <file> <name> | pipelib.py stale <run>")
