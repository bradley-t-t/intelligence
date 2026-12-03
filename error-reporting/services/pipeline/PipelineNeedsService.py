#!/usr/bin/env python3
"""Writes runs/<stamp>/needs.json, the report's "Needs you" panel: due, overdue, replied, paid,
expiring, stale and routine items. Sends nothing, and never includes a draft or what to say."""
import argparse, datetime, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipelib as P

def pretty_day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10]).strftime("%b %-d")
    except Exception:
        return str(s or "").strip()

def triggers(doc, digest, since_ts, today):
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
    seen = set()
    def ets(e):
        try: return datetime.datetime.strptime(e["date"][:19].replace("Z", ""), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
        except Exception: return 0
    def ours(e):
        """A mailed pipeline report, not a lead writing in. It quotes the leads it covers, so
        without this it would read as "<lead> emailed you"."""
        return (e.get("from") or "").lower() in ("website@taylorurl.com",) \
            and (e.get("subject") or "").lower().startswith("pipeline:")
    for lid, r in ((digest.get("outlook") or {}).get("leads") or {}).items():
        mail = [e for e in r.get("emails", []) if not ours(e)]
        last_out = max([ets(e) for e in mail if e.get("direction") == "out"] + [0])
        for e in mail:
            if ets(e) and ets(e) < last_out: continue
            try: et = datetime.datetime.strptime(e["date"][:19].replace("Z", ""), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc).timestamp()
            except Exception: continue
            if e.get("direction") == "in" and et > since_ts and lid in leads and lid not in seen:
                seen.add(lid); T.append(("replied", lid, "Emailed you %s" % pretty_day(e.get("date"))))
    everyone = {l["id"]: l for b in ("leads", "won") for l in doc.get(b, [])}
    for ch in digest.get("stripe", []) or []:
        if not ch.get("paid") or ch.get("refunded"): continue
        try: cts = time.mktime(time.strptime(ch["at"], "%Y-%m-%d %H:%M"))
        except Exception: continue
        if cts <= time.time() - 7 * 86400: continue
        for lid in ch.get("leads", []):
            l = everyone.get(lid)
            if not l: continue
            if l.get("existing_client") and abs(float(l.get("existing_billing") or 0) - ch["amount"]) < 0.01: continue
            T.append(("paid", lid, "Payment on %s" % pretty_day(ch["at"])))
    return T

ORDER = ["paid", "replied", "due", "stale", "overdue", "expiring"]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    doc = P.load(P.LEADS); digest = P.load(os.path.join(a.run, "digest.json"), {}) or {}
    today = P.today()
    T = triggers(doc, digest, time.time() - 3 * 86400, today)
    st = P.load(os.path.join(a.run, "stale.json"), {}) or {}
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
    health = []
    pf = os.path.join(a.run, "problems.txt")
    if os.path.exists(pf):
        health = [ln.strip() for ln in open(pf) if ln.strip()][:3]
    out = {"date": str(today), "items": items, "health": health}
    P.save(os.path.join(a.run, "needs.json"), out)
    print(json.dumps({"needs": [(i["kind"], i["name"]) for i in items], "health": health}))

if __name__ == "__main__":
    main()
