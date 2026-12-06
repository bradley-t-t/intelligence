#!/usr/bin/env python3
"""Work out what needs Trenton today and write it for the document. Sends nothing.

The routine maintains Client Work.pdf and never messages anyone, Trenton
included. What would otherwise be an alert is the "Needs you" panel on page 1,
built from runs/<stamp>/needs.json, which this writes:

  routine  a source or step that failed this run (from runs/<stamp>/problems.txt)
  clients  the client list still to confirm: anyone whose confidence isn't high,
           or who Trenton hasn't confirmed, with where the name came from
  stale    the oldest open requests, and any open request with no next step

Nothing here is sent: the panel is how he hears.
"""
import argparse, datetime, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cwlib as C

SOURCE_NAMES = [
    (r"^Supabase client_sites", lambda m, s: "Supabase"),
    (r"^Stripe customer \S+ \((.*)\)$", lambda m, s: "Stripe (%s)" % m.group(1)),
    (r"^repo and Vercel project from (.*)$", lambda m, s: m.group(1)),
    (r"^Mac Contacts, matched by [^(]*\((.*)\)$", lambda m, s: "Contacts (%s)" % m.group(1)),
]

def source_summary(sources):
    """The sources a person can read: where the name came from, not the row ids."""
    out = []
    for s in sources or []:
        txt = s
        for pat, fn in SOURCE_NAMES:
            m = re.match(pat, s)
            if m: txt = fn(m, s); break
        if txt not in out: out.append(txt)
    return ", ".join(out) or "no source"

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    cdoc = C.load(C.CLIENTS, {}) or {}
    rdoc = C.load(C.REQUESTS, {}) or {}
    today = C.today()
    clients = C.clients_by_id(cdoc)
    opens = C.open_requests(rdoc)

    health = []
    pf = os.path.join(a.run, "problems.txt")
    if os.path.exists(pf):
        # the log keeps the exception class; the page says what went wrong in words
        health = [re.sub(r"\b[A-Za-z]*(?:Error|Exception):\s*", "", ln.strip())
                  for ln in open(pf) if ln.strip()][:4]

    items = []
    # the client list, which only the owner can settle
    unsure = [c for c in cdoc.get("clients", [])
              if c.get("confidence") != "high" or not c.get("confirmed_by_trenton")]
    if unsure:
        items.append({"kind": "clients", "title": "Confirm the client list",
                      "why": "%d of %d client%s still need%s a yes from you" % (
                          len(unsure), len(cdoc.get("clients", [])), "s" if len(unsure) != 1 else "",
                          "" if len(unsure) != 1 else "s"),
                      "detail": ", ".join(C.client_label(c) for c in unsure[:6]) +
                                (" and %d more" % (len(unsure) - 6) if len(unsure) > 6 else "")})
    # the oldest open work
    for r in opens[:4]:
        age = C.age(r.get("asked_on"), today)
        c = clients.get(r["client_id"], {})
        items.append({"kind": "stale", "client": r["client_id"], "request": r["id"],
                      "title": C.client_label(c) if c else r["client_id"],
                      "why": "asked %s%s and still %s" % (r.get("asked_on") or "at some point",
                                                           " (%d days)" % age if age is not None else "",
                                                           (r.get("status") or "open").lower()),
                      "detail": C.short(r.get("next_step") or r.get("what"), 120)})
    out = {"date": str(today), "items": items, "health": health,
           "unsure": [{"id": c["id"], "label": C.client_label(c), "confidence": c.get("confidence"),
                       "sources": c.get("sources") or [], "source_summary": source_summary(c.get("sources")),
                       "note": C.short(c.get("note"), 150), "phones": c.get("phones") or [],
                       "confirmed": bool(c.get("confirmed_by_trenton"))} for c in unsure]}
    C.save(os.path.join(a.run, "needs.json"), out)
    print(json.dumps({"needs": [(i["kind"], i.get("title")) for i in items], "health": health}))

if __name__ == "__main__":
    main()
