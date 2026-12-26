#!/usr/bin/env python3
"""Build ~/client-work/clients.json, the paying clients, from sources none trusted on its own and
never from the pipeline's leads.json. Usage: build_clients.py [--out clients.json] [--dry-run]"""
import argparse, datetime, glob, json, os, re, subprocess, sys, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cwlib as C
sys.path.insert(0, os.path.expanduser("~/lib"))
import owner_config  # noqa: E402  the owner's names and settings

SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
UA = "sunday-client-work/1.0"
MINE = set(owner_config.get("user.own_emails", []))       # Stripe records that are the owner's own, never a client
ORGS = ["TaylorURL", "bradley-t-t"]
STOP = {"com", "org", "app", "website", "the", "inc", "llc", "and"}

def get(url, headers):
    req = urllib.request.Request(url, headers=dict(headers, **{"User-Agent": UA}))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())

def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")

def words(s):
    return {w for w in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(w) > 2 and w not in STOP}

def supabase():
    # Every site the studio runs, its Stripe customer and the business name in `note`.
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    h = {"apikey": key, "Authorization": "Bearer " + key}
    q = urllib.parse.urlencode({"select": "domain,stripe_customer,exempt,note,updated_at", "limit": "500"})
    return get(SB + "client_sites?" + q, h)

def stripe():
    # Name, email, phone, and whether a plan is live.
    h = {"Authorization": "Bearer " + os.environ["STRIPE_API_KEY"]}
    def page(path, params):
        out, after = [], None
        while True:
            p = dict(params, limit=100)
            if after: p["starting_after"] = after
            d = get("https://api.stripe.com/v1/%s?%s" % (path, urllib.parse.urlencode(p)), h)
            out += d["data"]
            if not d.get("has_more"): break
            after = d["data"][-1]["id"]
        return out
    cus = page("customers", {})
    subs = page("subscriptions", {"status": "all"})
    live = {}
    for s in subs:
        cid = s["customer"] if isinstance(s["customer"], str) else s["customer"]["id"]
        live.setdefault(cid, []).append(s["status"])
    return cus, live

def github():
    # With the Mac's checkout links: which repo and which Vercel project each site is.
    repos = []
    for org in ORGS:
        try:
            r = subprocess.run(["gh", "repo", "list", org, "--limit", "200", "--json", "name,pushedAt"],
                               capture_output=True, text=True, timeout=120)
            if r.returncode == 0:
                repos += [{"org": org, **x} for x in json.loads(r.stdout)]
        except Exception:
            continue
    return repos

def mac():
    # The phone numbers texts actually arrive on, from the Mac's Contacts.
    req = {"mode": "contacts", "keys": {}}
    prog = C.mac_program(open(os.path.join(C.CW, "mac_work.py")).read(), req)
    r = C.ssh("/usr/bin/python3 -", inp=prog, timeout=600)
    return json.loads(r.stdout)

def find_contact(cards, name, emails, phones):
    """The contact card for a client: by email, then by phone, then by name."""
    em = {e.lower() for e in emails if e}
    ph = {C.digits(p) for p in phones if C.digits(p)}
    for c in cards:
        if em & set(c["emails"]) or ph & {C.digits(p) for p in c["phones"]}:
            return c, "email or number"
    want = words(name)
    if want:
        best, score = None, 0
        for c in cards:
            s = len(want & (words(c["name"]) | words(c["company"])))
            if s > score: best, score = c, s
        if best and score >= 2 or (best and score == 1 and len(want) == 1):
            return best, "name"
    return None, None

def plan_payments():
    """Every paid plan charge the pipeline's kept runs hold, oldest first. It reads Stripe each morning, so this needs no key."""
    found, read = {}, 0
    for f in sorted(glob.glob(os.path.join(C.PIPE, "runs", "*", "digest.json"))):
        d = C.load(f, {}) or {}
        read += "stripe" in d
        for c in d.get("stripe") or []:
            # Only a plan makes a payer a client; a one-off payment does not.
            if c.get("paid") and (c.get("description") or "").startswith("Subscription"): found[c["id"]] = c
    if not read:
        raise RuntimeError("no kept pipeline run holds a Stripe reading, so new payers cannot be seen")
    return sorted(found.values(), key=lambda c: c["at"])

def newcomers(doc, sites, payments):
    """The sites and plan payers that no client on the list covers, each with the time its texts are read from."""
    on = doc.get("clients") or []
    domains = {d.lower() for c in on for d in c.get("sites") or []}
    emails = {e.lower() for c in on for e in c.get("emails") or []} | {e.lower() for e in MINE}
    names = {norm(n) for c in on for n in (c.get("name"), c.get("company")) if n}
    out = []
    for s in sites:
        dom = (s.get("domain") or "").strip().lower()
        if not dom or dom in domains: continue
        since = datetime.datetime.fromisoformat(s["updated_at"].replace("Z", "+00:00")).timestamp()
        out.append({"label": (s.get("note") or "").split(",")[0].strip() or dom, "site": dom, "email": "", "since": since,
                    "source": "Supabase client_sites (%s)" % dom})
    for p in payments:
        email, name = (p.get("email") or "").lower(), (p.get("name") or "").strip()
        if email in emails or norm(name) in names or not (email or name): continue
        emails.add(email); names.add(norm(name))
        out.append({"label": name or email, "site": "", "email": email, "source": "a paid plan (%s)" % p["at"][:10],
                    "since": datetime.datetime.strptime(p["at"], "%Y-%m-%d %H:%M").timestamp()})
    return out

def sure_card(cards, new):
    """The one contact card a newcomer must be, by its email or by every word of a name of two words or more. A guess
    would put a stranger's texts in a client's file, so two people who fit, or a card with no number, is no match."""
    hits = [c for c in cards if new["email"] and new["email"] in c["emails"]]
    if not hits:
        want = words(new["label"])
        hits = [c for c in cards if len(want) > 1 and want <= (words(c["name"]) | words(c["company"]))]
    return hits[0] if len(hits) == 1 and hits[0]["phones"] else None

def place(doc, found, cards, links, now):
    """Puts each newcomer whose card is certain on the list. Returns the ids added or extended, and the labels nobody could place."""
    added, unplaced = [], []
    for new in found:
        card = sure_card(cards, new)
        if not card:
            unplaced.append(new["label"]); continue
        numbers = {C.digits(p) for p in card["phones"]}
        c = next((c for c in doc["clients"] if numbers & {C.digits(p) for p in c.get("phones") or []}), None)
        if not c:
            cid = slug(new["site"].rsplit(".", 1)[0] or new["label"])[:40]
            if any(o["id"] == cid for o in doc["clients"]):
                unplaced.append(new["label"]); continue
            c = {"id": cid, "name": card["name"] or new["label"], "company": card["company"] or new["label"], "phones": list(card["phones"]),
                 "emails": [], "sites": [], "repos": [], "vercel_projects": [], "keywords": [], "sources": [], "confidence": "medium",
                 "confirmed_by_trenton": False, "first_seen": str(C.today()), "texts_since": new["since"], "listed_at": now,
                 "note": "Added by the daily check of the client list, from %s." % new["source"]}
            doc["clients"].append(c)
        repo, vproj, _ = pick_repo([], links, new["site"], "") if new["site"] else (None, None, None)
        for field, value in (("sites", new["site"]), ("emails", new["email"]), ("repos", repo), ("vercel_projects", vproj)):
            if value and value not in c.setdefault(field, []): c[field].append(value)
        c.setdefault("sources", []).append(new["source"])
        added.append(c["id"])
    doc["clients"].sort(key=lambda c: (C.client_label(c) or "").lower())
    return added, unplaced

def pick_repo(repos, links, domain, company):
    """The repo and Vercel project for a domain, from the Mac's checkouts first."""
    base = norm(domain.rsplit(".", 1)[0]) if domain else ""
    cands = []
    for l in links:
        if base and (norm(l["repo"]).startswith(base) or base.startswith(norm(l["repo"]))):
            cands.append((l.get("remote") or l["repo"], l.get("vercel_project"), "the Mac's checkout"))
    for r in repos:
        if base and (norm(r["name"]).startswith(base) or base.startswith(norm(r["name"]))):
            cands.append(("%s/%s" % (r["org"], r["name"]), None, "GitHub"))
    if not cands and company:
        cw = words(company)
        for r in repos:
            if len(cw & words(r["name"])) >= 1 and len(norm(r["name"])) > 6:
                cands.append(("%s/%s" % (r["org"], r["name"]), None, "GitHub, by name"))
                break
    repo = next((c[0] for c in cands if c[0]), None)
    vproj = next((c[1] for c in cands if c[1]), None)
    how = next((c[2] for c in cands), None)
    if repo and "/" not in repo:
        hit = next((r for r in repos if norm(r["name"]) == norm(repo)), None)
        if hit: repo = "%s/%s" % (hit["org"], hit["name"])
    return repo, vproj, how

def build(prev, sites, cus, live, repos, cards, links, errors):
    by_cus = {c["id"]: c for c in cus}
    cand = {}       # key -> record being assembled

    def rec(key):
        return cand.setdefault(key, {"name": "", "company": "", "phones": [], "emails": [], "sites": [],
                                     "repos": [], "vercel_projects": [], "sources": [], "note": ""})

    for s in sites:
        dom = (s.get("domain") or "").strip().lower()
        if not dom: continue
        cu = by_cus.get(s.get("stripe_customer") or "")
        key = (s.get("stripe_customer") or "site:" + dom)
        r = rec(key)
        note = (s.get("note") or "").split(",")[0].strip()
        company = re.sub(r"\s*\b(exempt|no Stripe billing|billed yearly by hand)\b.*$", "", note, flags=re.I).strip(" ,")
        r["company"] = r["company"] or company or dom
        if dom not in r["sites"]: r["sites"].append(dom)
        r["sources"].append("Supabase client_sites (%s)" % dom)
        if s.get("exempt"): r["note"] = (r["note"] + " Marked exempt from billing in client_sites.").strip()
        if s.get("note") and s["note"] != company: r["note"] = (r["note"] + " client_sites note: %s." % s["note"]).strip()
        if cu:
            r["name"] = r["name"] or (cu.get("name") or "")
            for e in [cu.get("email")]:
                if e and e.lower() not in r["emails"]: r["emails"].append(e.lower())
            for p in [cu.get("phone")]:
                if p and p not in r["phones"]: r["phones"].append(p)
            r["sources"].append("Stripe customer %s (%s)" % (cu["id"], ", ".join(sorted(set(live.get(cu["id"], [])))) or "no plan"))

    # A client is a client_sites row, or a Stripe customer with a plan that hasn't been canceled.
    for c in cus:
        email = (c.get("email") or "").lower()
        if email in MINE: continue
        st = set(live.get(c["id"], []))
        if not (st - {"canceled", "incomplete_expired"}): continue
        if c["id"] in cand: continue
        r = rec(c["id"])
        r["name"] = r["name"] or (c.get("name") or "")
        if not r["company"]:
            meta = (c.get("metadata") or {}).get("contact_name")
            r["company"] = c.get("description") and re.sub(r"^Contact:\s*", "", c["description"]) or (c.get("name") or "")
            if meta: r["name"] = meta
        if email and email not in r["emails"]: r["emails"].append(email)
        if c.get("phone") and c["phone"] not in r["phones"]: r["phones"].append(c["phone"])
        r["sources"].append("Stripe customer %s (%s)" % (c["id"], ", ".join(sorted(st))))

    out = []
    for key, r in cand.items():
        dom = r["sites"][0] if r["sites"] else ""
        repo, vproj, how = pick_repo(repos, links, dom, r["company"])
        if repo: r["repos"].append(repo)
        if vproj: r["vercel_projects"].append(vproj)
        if how: r["sources"].append("repo and Vercel project from %s" % how)
        card, matched = find_contact(cards, r["name"] or r["company"], r["emails"], r["phones"])
        if card:
            for p in card["phones"]:
                if C.digits(p) not in [C.digits(x) for x in r["phones"]]: r["phones"].append(p)
            for e in card["emails"]:
                if e not in r["emails"]: r["emails"].append(e)
            r["name"] = r["name"] or card["name"]
            r["sources"].append("Mac Contacts, matched by %s (%s)" % (matched, card["name"] or card["company"]))
        r["id"] = slug(dom.rsplit(".", 1)[0] if dom else (r["company"] or r["name"]))[:40] or slug(key)
        nsrc = len({s.split(" (")[0] for s in r["sources"]})
        if r["phones"] and nsrc >= 3 and r["name"] and r["company"]:
            r["confidence"] = "high"
        elif r["phones"] and nsrc >= 2:
            r["confidence"] = "medium"
        else:
            r["confidence"] = "low"
        if not r["phones"]:
            r["note"] = (r["note"] + " No phone number found, so texts can't be matched to this client yet.").strip()
        r["confirmed_by_trenton"] = False
        out.append(r)

    old = {c["id"]: c for c in (prev.get("clients") or [])}
    merged = []
    # Re-running is safe: every field a person changed, and any added phone or email, is kept.
    for r in out:
        o = old.pop(r["id"], None)
        if o:
            r["confirmed_by_trenton"] = bool(o.get("confirmed_by_trenton"))
            for f in ("phones", "emails", "sites", "repos", "vercel_projects", "keywords"):
                r[f] = list(dict.fromkeys(list(o.get(f) or []) + list(r.get(f) or [])))
            for f in ("name", "company", "note"):
                if o.get(f) and o.get(f) != r.get(f) and o.get("edited_by_hand"):
                    r[f] = o[f]
            if o.get("edited_by_hand"): r["edited_by_hand"] = True
            if o.get("confirmed_by_trenton"): r["confidence"] = o.get("confidence", r["confidence"])
            r["first_seen"] = o.get("first_seen") or str(C.today())
        else:
            r["first_seen"] = str(C.today())
        r.setdefault("keywords", [])
        merged.append(r)
    for o in old.values():                      # a client that dropped out of every source stays, flagged
        o["note"] = ((o.get("note") or "") + " Not in Supabase or Stripe on this run; kept from the last list.").strip()
        o["confidence"] = "low" if not o.get("confirmed_by_trenton") else o.get("confidence", "low")
        merged.append(o)
    merged.sort(key=lambda c: (C.client_label(c) or "").lower())
    order = ["id", "name", "company", "phones", "emails", "sites", "repos", "vercel_projects",
             "keywords", "sources", "confidence", "confirmed_by_trenton", "first_seen", "note"]
    merged = [{k: c.get(k) for k in order if k in c or k in ("keywords", "note")} | {k: v for k, v in c.items() if k not in order} for c in merged]
    return {"version": 1, "updated": C.now(), "built_from": {"supabase": len(sites), "stripe_customers": len(cus),
            "contacts": len(cards), "repos": len(repos)}, "errors": errors, "clients": merged}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=C.CLIENTS)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    errors = {}
    sites, cus, live, repos, cards, links = [], [], {}, [], [], []
    try: sites = supabase()
    except Exception as e: errors["supabase"] = "%s: %s" % (type(e).__name__, e)
    try: cus, live = stripe()
    except Exception as e: errors["stripe"] = "%s: %s" % (type(e).__name__, e)
    try: repos = github()
    except Exception as e: errors["github"] = "%s: %s" % (type(e).__name__, e)
    try:
        if not C.mac_up():
            raise RuntimeError("the Mac is off; Contacts and its checkout links are added next time it is on")
        m = mac(); cards = m.get("contacts") or []; links = m.get("links") or []
        for k, v in (m.get("errors") or {}).items(): errors["mac." + k] = v
    except Exception as e: errors["mac"] = "%s: %s" % (type(e).__name__, e)
    prev = C.load(a.out, {}) or {}
    doc = build(prev, sites, cus, live, repos, cards, links, errors)
    if a.dry_run:
        print(json.dumps(doc, indent=1)); return
    C.save(a.out, doc)
    print(json.dumps({"clients": len(doc["clients"]), "errors": errors,
                      "by_confidence": {k: sum(1 for c in doc["clients"] if c["confidence"] == k) for k in ("high", "medium", "low")}}, indent=1))

if __name__ == "__main__":
    main()
