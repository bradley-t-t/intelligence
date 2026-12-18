#!/usr/bin/env python3
"""Writes runs/<stamp>/needs.json, the report's "Needs you" panel: due, overdue, paid, expiring,
stale and routine items. Sends nothing, and never includes a draft or what to say."""
import argparse, datetime, json, os, sys, time, traceback
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipelib as P

def amount(v):
    """A money field as a number. A plan is written {amount, per, ...}, as worth.recurring is,
    so read the amount out of a dict as well as off a bare number or a numeric string."""
    if isinstance(v, dict):
        v = v.get("amount")
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0

def pretty_day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10]).strftime("%b %-d")
    except Exception:
        return str(s or "").strip()

def triggers(doc, digest, today):
    T = []
    ts = str(today)
    leads = {l["id"]: l for l in doc["leads"]}
    for l in doc["leads"]:
        nf = (l.get("next_followup") or {}).get("date"); lt = (l.get("last_touch") or {}).get("date") or ""
        if nf == ts: T.append(("due", l["id"], "Follow-up due today"))
        elif nf and nf < ts and lt < nf: T.append(("overdue", l["id"], "Follow-up was due %s, nothing since" % pretty_day(nf)))
        gu = P.parse_day((l.get("proposal") or {}).get("good_until"))
        if gu and 0 <= (gu - today).days <= 7:
            days = (gu - today).days
            T.append(("expiring", l["id"], "Proposal good until %s (%d day%s)" % (pretty_day(gu), days, "" if days == 1 else "s")))
    everyone = {l["id"]: l for b in ("leads", "won") for l in doc.get(b, [])}
    for ch in digest.get("stripe", []) or []:
        if not ch.get("paid") or ch.get("refunded"): continue
        try: cts = time.mktime(time.strptime(ch["at"], "%Y-%m-%d %H:%M"))
        except Exception: continue
        if cts <= time.time() - 7 * 86400: continue
        for lid in ch.get("leads", []):
            l = everyone.get(lid)
            if not l: continue
            if l.get("existing_client") and abs(amount(l.get("existing_billing")) - amount(ch.get("amount"))) < 0.01: continue
            T.append(("paid", lid, "Payment on %s" % pretty_day(ch["at"])))
    return T

ORDER = ["paid", "due", "stale", "overdue", "expiring"]

def collect(run, doc, digest, today):
    T = triggers(doc, digest, today)
    st = P.load(os.path.join(run, "stale.json"), {}) or {}
    flags = {x["id"]: x["why"] for x in st.get("flagged", []) + st.get("no_date", [])}
    T = [t for t in T if not (t[0] == "overdue" and t[1] in flags)]
    T += [("stale", lid, why[0].upper() + why[1:]) for lid, why in flags.items()]
    T.sort(key=lambda t: ORDER.index(t[0]))
    everyone = {l["id"]: l for b in ("leads", "won") for l in doc.get(b, [])}
    items = []
    for kind, lid, why in T:
        l = everyone.get(lid)
        if not l: continue
        items.append({
            "kind": kind, "lead": lid, "name": l["name"],
            "company_short": l.get("company_short") or "",
            "why": why,
            "next_step": "" if kind == "stale" else P.nomoney(l.get("next_step") or ""),
        })
    return items

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    doc = P.load(P.LEADS); digest = P.load(os.path.join(a.run, "digest.json"), {}) or {}
    today = P.today()
    health = []
    pf = os.path.join(a.run, "problems.txt")
    if os.path.exists(pf):
        health = [ln.strip() for ln in open(pf) if ln.strip()]
    # The panel is where this run's problems reach the page, so an unreadable lead must not take
    # the whole panel down with it: write the page its health lines and say the list is missing,
    # then exit non-zero so the run still records that this step failed.
    try:
        items = collect(a.run, doc, digest, today)
    except Exception:
        traceback.print_exc()
        health = (["the Needs you list could not be built from the leads file"] + health)[:3]
        P.save(os.path.join(a.run, "needs.json"), {"date": str(today), "items": [], "health": health})
        print(json.dumps({"needs": None, "health": health}))
        sys.exit(1)
    health = health[:3]
    out = {"date": str(today), "items": items, "health": health}
    P.save(os.path.join(a.run, "needs.json"), out)
    print(json.dumps({"needs": [(i["kind"], i["name"]) for i in items], "health": health}))

if __name__ == "__main__":
    main()
