"""Shared helpers for the TaylorURL client work routine on Sunday. The money pattern, atomic save
and publishing come from ~/pipeline/pipelib.py; ssh() and the sentence-dropping scrubber live here."""
import datetime, json, os, re, sys

HOME = os.path.expanduser("~")
CW = os.path.join(HOME, "client-work")
PIPE = os.path.join(HOME, "pipeline")
# Appended, never inserted: this routine shares file names with the pipeline (collect.py,
# needs.py, ...), and the one being run has to win.
if PIPE not in sys.path: sys.path.append(PIPE)
from pipelib import digits, has_money, load, save, MONEY, MAC, mac_up, publish   # noqa: E402
import pipelib as _pl   # noqa: E402
import subprocess   # noqa: E402

# The pipeline dropped ssh() and nomoney(drop_sentences) on Dec 1 when it stopped
# using the Mac calendar; this routine still needs both, so they live here now.
def ssh(cmd, inp=None, timeout=300, check=True):
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", MAC, cmd],
                       input=inp, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError("ssh %s: rc=%s %s" % (cmd[:60], r.returncode, (r.stderr or r.stdout)[-400:]))
    return r

def nomoney(s, drop_sentences=False):
    """Text with every price gone. With drop_sentences a sentence that names a
    price is left out whole, unless that would leave nothing."""
    if not s or not has_money(s): return s or ""
    if drop_sentences:
        parts = re.split(r"(?<=[.!?])\s+|\n+", s)
        keep = [x for x in parts if x.strip() and not has_money(x)]
        if keep: return " ".join(keep).strip()
    return _pl.nomoney(s)

def pipeline_module(name):
    """A module from ~/pipeline, loaded from its own file whatever sys.path says."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("pipeline_" + name, os.path.join(PIPE, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("pipeline_" + name, mod)
    spec.loader.exec_module(mod)
    return mod

CLIENTS = os.path.join(CW, "clients.json")
REQUESTS = os.path.join(CW, "requests.json")
STATE = os.path.join(CW, "state.json")
LEADS = os.path.join(PIPE, "leads.json")

STATUSES = ["Open", "Partly done", "Done", "Dropped"]
OPEN = ["Open", "Partly done"]
EVIDENCE = ["commit", "pr", "deploy", "session", "file", "text", "supabase", "note"]

def today():
    return datetime.date.today()

def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

def d(s):
    try: return datetime.date.fromisoformat((s or "")[:10])
    except Exception: return None

def age(s, asof=None):
    """Days since an asked_on date, or None."""
    dt = d(s)
    return ((asof or today()) - dt).days if dt else None

def client_keys(c):
    """What marks a text, a commit or a session as this client's."""
    words = [c.get("name"), c.get("company")] + list(c.get("sites") or []) + \
            list(c.get("repos") or []) + list(c.get("vercel_projects") or []) + list(c.get("keywords") or [])
    out = []
    for w in words:
        if not w: continue
        w = str(w).strip()
        if len(w) >= 4: out.append(w)
        for part in re.split(r"[.\-_/]", w):
            if len(part) >= 5 and part.lower() not in ("https", "http", "www", "index", "taylorurl"): out.append(part)
    return {"phones": [digits(p) for p in c.get("phones", []) if digits(p)],
            "emails": [e.lower() for e in c.get("emails", []) if e],
            "words": sorted(set(out), key=lambda s: -len(s))}

def all_keys(doc):
    return {c["id"]: client_keys(c) for c in doc.get("clients", [])}

def clients_by_id(doc):
    return {c["id"]: c for c in doc.get("clients", [])}

def client_label(c):
    return c.get("company") or c.get("name") or c.get("id")

def short(s, n=90):
    s = re.sub(r"\s+", " ", nomoney(s or "")).strip()
    return s if len(s) <= n else s[: n - 1].rstrip(" ,;:-") + "…"

def open_requests(doc, clients=None):
    """Open and partly done requests, oldest asked first."""
    out = [r for r in doc.get("requests", []) if r.get("status") in OPEN]
    out.sort(key=lambda r: (r.get("asked_on") or "9999", r.get("client_id") or ""))
    return out

def req_id(client_id, asked_on, what, taken=()):
    base = "%s-%s-%s" % (client_id, (asked_on or "")[:10].replace("-", ""),
                         re.sub(r"[^a-z0-9]+", "-", (what or "").lower())[:28].strip("-"))
    rid, n = base, 2
    while rid in taken:
        rid = "%s-%d" % (base, n); n += 1
    return rid

def mac_program(extra, req):
    """A program for `ssh trenton-mini /usr/bin/python3 -`: `extra`, this routine's Mac-side code,
    with its request in CLIENT_WORK_REQ. It needs nothing installed on the Mac."""
    return ("import os, json\n"
            "os.environ['CLIENT_WORK_REQ'] = %r\n" % json.dumps(req)) + extra
