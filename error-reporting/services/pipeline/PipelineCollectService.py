#!/usr/bin/env python3
"""Collects Pi transcripts, Supabase rows and Stripe charges into
runs/<stamp>/digest.json. A failed source keeps its cursor, so the next run picks up from there."""
import argparse, datetime, glob, json, os, re, sys, time, traceback, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipelib as P

FIRST = time.mktime((2026, 9, 1, 0, 0, 0, 0, 0, -1))   # first run reads back to Sep 1, 2026 for lead-matched items
SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
TABLES = {"leads": "updated_at", "proposals": "updated_at",
          "client_sites": "updated_at", "start_leads": "updated_at"}
UA = "sunday-pipeline/1.0"

def utc(ts): return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")

def why(e):
    """One line naming the exception type and the line that raised it: a failed source is only
    ever seen as this string, so a bare message would give no way to act on it."""
    tb = traceback.extract_tb(e.__traceback__)
    ours = [f for f in tb if os.path.dirname(os.path.abspath(f.filename)) == P.PIPE]
    f = (ours or tb)[-1] if tb else None
    at = " (%s:%d)" % (os.path.basename(f.filename), f.lineno) if f else ""
    return "%s: %s%s" % (type(e).__name__, str(e)[:420], at)

def get(url, headers):
    req = urllib.request.Request(url, headers=dict(headers, **{"User-Agent": UA}))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

def tag(text, keys, emails=(), phones=()):
    t = (text or "").lower(); hits = []
    for lid, k in keys.items():
        if any(e and e in [x.lower() for x in emails if x] for e in k["emails"]) or \
           any(p and p in [P.digits(x) for x in phones if x] for p in k["phones"]) or \
           any(re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t) for w in k["words"]):
            hits.append(lid)
    return hits

def supabase(since, keys):
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    h = {"apikey": key, "Authorization": "Bearer " + key}
    out = {}
    for t, col in TABLES.items():
        q = urllib.parse.urlencode({"select": "*", col: "gte." + utc(since), "order": col + ".asc", "limit": "500"})
        rows = get(SB + t + "?" + q, h)
        for r in rows:
            for big in ("brief", "spec", "items", "addons", "html", "content"):
                if isinstance(r.get(big), str) and len(r[big]) > 400: r[big] = r[big][:400] + "…"
                elif isinstance(r.get(big), (dict, list)) and len(json.dumps(r[big])) > 1500: r[big] = json.dumps(r[big])[:1500] + "…"
            r["_leads"] = tag(json.dumps(r, default=str), keys, [r.get("email")], [r.get("phone"), r.get("phone_digits")])
        out[t] = rows
    return out

def stripe(since, keys):
    h = {"Authorization": "Bearer " + os.environ["STRIPE_API_KEY"]}
    out, after = [], None
    while True:
        q = {"created[gte]": int(since), "limit": 100, "expand[]": "data.customer"}
        if after: q["starting_after"] = after
        d = get("https://api.stripe.com/v1/charges?" + urllib.parse.urlencode(q), h)
        for c in d["data"]:
            cu = c.get("customer") if isinstance(c.get("customer"), dict) else {}
            bd = c.get("billing_details") or {}
            rec = {"id": c["id"], "at": datetime.datetime.fromtimestamp(c["created"]).strftime("%Y-%m-%d %H:%M"),
                   "amount": c["amount"] / 100, "currency": c["currency"], "status": c["status"], "paid": c["paid"],
                   "refunded": c["refunded"], "description": c.get("description"),
                   "name": bd.get("name") or cu.get("name"), "email": bd.get("email") or c.get("receipt_email") or cu.get("email"),
                   "customer_description": cu.get("description"), "invoice": c.get("invoice"), "metadata": c.get("metadata")}
            rec["leads"] = tag(" ".join(str(rec.get(x) or "") for x in ("name", "email", "description", "customer_description", "metadata")),
                               keys, [rec["email"]], [bd.get("phone"), cu.get("phone")])
            out.append(rec)
        if not d.get("has_more"): break
        after = d["data"][-1]["id"]
    return out

def match(keys, text):
    """Lead ids whose name, company, domain or phone number shows up in text."""
    hits = set()
    t = (text or "").lower()
    for lid, k in keys.items():
        for w in k.get("words", []):
            if w and len(w) >= 4 and re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t):
                hits.add(lid); break
        else:
            for p in k.get("phones", []):
                if p and len(p) == 10 and re.search(r"\(?%s\)?[\s.-]?%s[\s.-]?%s" % (p[:3], p[3:6], p[6:]), t):
                    hits.add(lid); break
    return sorted(hits)

def transcripts(keys, root, since, skip):
    """Claude Code sessions under root, changed since `since`, that mention a lead."""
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
                    if not t: continue
                    m = match(keys, t)
                    if m:
                        hits.append({"at": j.get("timestamp", ""), "role": msg.get("role") or j.get("type"), "leads": m, "text": t[:600]})
        except Exception:
            continue
        if hits:
            out.append({"session": os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p), "mentions": hits[-8:]})
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    os.makedirs(a.run, exist_ok=True)
    stamp = os.path.basename(a.run.rstrip("/"))
    doc = P.load(P.LEADS); state = P.load(P.STATE, {}) or {}
    cur = state.get("cursors", {}); now = time.time()
    since = {s: max(FIRST, cur.get(s, FIRST) - 600) for s in ("pi_claude", "supabase", "stripe")}
    keys = P.all_keys(doc)
    D = {"run": stamp, "now": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "since": {k: datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M") for k, v in since.items()},
         "errors": {}, "ok": []}
    new_cur = {}

    try:
        D["pi_claude"] = transcripts(keys, os.path.join(P.HOME, ".claude/projects"), since["pi_claude"], ["-home-sunday-pipeline"])
        new_cur["pi_claude"] = now; D["ok"].append("pi_claude")
    except Exception as e:
        D["errors"]["pi_claude"] = why(e)[:600]

    for name, fn in (("supabase", supabase), ("stripe", stripe)):
        try:
            D[name] = fn(since[name], keys); new_cur[name] = now; D["ok"].append(name)
        except Exception as e:
            D["errors"][name] = why(e)[:600]

    P.save(os.path.join(a.run, "digest.json"), D)
    P.save(os.path.join(a.run, "cursors.json"), new_cur)
    print(json.dumps({"ok": D["ok"], "errors": D["errors"], "bytes": os.path.getsize(os.path.join(a.run, "digest.json"))}))

if __name__ == "__main__":
    main()
