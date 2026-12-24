#!/usr/bin/env python3
"""Runs right after the Claude turn: puts back whatever in requests.json the rules don't allow,
compared with the copy taken before the turn. Writes runs/<stamp>/validation.json."""
import argparse, copy, datetime, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cwlib as C
from pipelib import refused
BASELINE = "2026-11-05"
try:
    _o = json.load(open(os.path.join(C.CW, "overrides.json")))
    _o = _o.get("items", _o)
except Exception:
    _o = {}
OVR = {k.strip().lower(): ({"status": v} if isinstance(v, str) else dict(v)) for k, v in _o.items() if isinstance(v, (str, dict))}
for _v in OVR.values(): _v["status"] = (_v.get("status") or "").lower()

def clean(s, drop=False):
    return C.nomoney(s or "", drop)

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    before = C.load(os.path.join(a.run, "requests.before.json"))
    clients = C.clients_by_id(C.load(C.CLIENTS, {}) or {})
    fixes, undone = [], set()    # undone: the requests where a change the turn made was put back
    # An unusable file: the pre-run copy goes back and the run says so; the only exit 2.
    try:
        doc = C.load(C.REQUESTS)
        assert isinstance(doc, dict) and isinstance(doc.get("requests"), list)
        for r in doc["requests"]: assert isinstance(r, dict) and r.get("id")
    except Exception as e:
        C.save(C.REQUESTS, before)
        C.save(os.path.join(a.run, "validation.json"), {"restored": True, "why": str(e)})
        print("requests.json was unusable after the turn (%s); restored the pre-run copy" % e); sys.exit(2)
    doc.setdefault("instructions_log", [])
    doc["rules"] = (before or {}).get("rules", doc.get("rules", {}))
    today = str(C.today())
    bid = {r["id"]: r for r in (before or {}).get("requests", [])}
    known = set(map(str, bid)) | {str(r["id"]) for r in doc["requests"]}
    seen = set()

    for r in list(doc["requests"]):
        o = bid.get(r["id"])
        if r["id"] in seen:
            doc["requests"].remove(r); undone.add(str(r["id"])); fixes.append("removed a second copy of %s" % r["id"]); continue
        seen.add(r["id"])
        # Partly done is kept as Open on purpose, so it is not an undo.
        asked, asked_client = "Open" if r.get("status") == "Partly done" else r.get("status"), r.get("client_id")
        # A request with no client in clients.json takes its pre-turn client, else is dropped from the page.
        orphan = False
        if r.get("client_id") not in clients:
            if o: r["client_id"] = o.get("client_id")
            if r.get("client_id") not in clients:
                orphan = True
                r["status"] = "Dropped"
                r["next_step"] = "No client in clients.json matches this; confirm the client list."
                fixes.append("%s: no such client %r, so it is held out of the page" % (r["id"], r.get("client_id")))
        # nothing from before the baseline becomes an item
        if not o and (r.get("asked_on") or "") < BASELINE:
            doc["requests"].remove(r); undone.add(str(r["id"])); fixes.append("%s: asked before the %s baseline, so it is not an item" % (r["id"], BASELINE)); continue
        # the owner's overrides are final
        ovr = OVR.get(r["id"].lower()) or OVR.get((r.get("todo") or "").strip().lower())
        if ovr and ovr["status"] == "done" and r.get("status") != "Done":
            r["status"] = "Done"; r["done_on"] = r.get("done_on") or ovr.get("date") or today
            r.setdefault("evidence", []).append({"type": "trenton", "ref": "overrides.json", "url": "", "date": ovr.get("date") or today, "note": "Trenton says it is done"})
            fixes.append("%s: Trenton marked it done; kept Done" % r["id"])
        elif ovr and ovr["status"] == "open" and r.get("status") != "Open":
            r["status"] = "Open"; fixes.append("%s: Trenton says it is open; kept Open" % r["id"])
        if r.get("status") == "Partly done":
            r["status"] = "Open"; fixes.append("%s: Partly done is not a status any more; Open" % r["id"])
        if not orphan and r.get("status") not in C.STATUSES:
            bad = r.get("status")
            r["status"] = (o or {}).get("status") or "Open"
            fixes.append("%s: status %r is not one of the four; kept %s" % (r["id"], bad, r["status"]))
        # Evidence that names no reference at all is removed, since it proves nothing.
        ev = []
        for e in (r.get("evidence") or []):
            if not isinstance(e, dict): continue
            if not (e.get("ref") or e.get("url")):
                fixes.append("%s: dropped an evidence item that named no commit, deploy, session or file" % r["id"]); continue
            e["note"] = clean(e.get("note"))
            ev.append(e)
        r["evidence"] = ev
        if r["status"] == "Done" and not ev:
            r["status"] = "Open"
            fixes.append("%s: Done with no evidence, so it stays Open" % r["id"])
        if r["status"] == "Dropped" and not orphan and not o and not ev and not r.get("dropped_quote"):
            r["status"] = "Open"
            fixes.append("%s: a new request cannot start out Dropped; left Open" % r["id"])
        if o: lost = asked != o.get("status") and r["status"] != asked
        else: lost = r["status"] != asked and (asked in ("Done", "Dropped") or r["status"] == "Dropped")
        if lost or r.get("client_id") != asked_client: undone.add(str(r["id"]))
        if not C.d(r.get("asked_on")):
            r["asked_on"] = (o or {}).get("asked_on") or today
            fixes.append("%s: no asked_on date; used %s" % (r["id"], r["asked_on"]))
        if C.d(r["asked_on"]) and C.d(r["asked_on"]) > C.today():
            r["asked_on"] = today; fixes.append("%s: asked_on was in the future; used today" % r["id"])
        # Money in a quote, a line, a note or a next step is scrubbed with pipelib's scrubber.
        for f in ("quote", "what", "next_step", "note"):
            if r.get(f) and C.has_money(r[f]):
                r[f] = clean(r[f], f == "quote"); fixes.append("%s: a price was taken out of %s" % (r["id"], f))
        r["what"] = (r.get("what") or "").strip() or (o or {}).get("what") or "Asked for something; the text needs reading."
        r["quote"] = (r.get("quote") or "")[:400]
        r["updated"] = r.get("updated") or C.now()
        if r["status"] == "Done" and not r.get("done_on"):
            r["done_on"] = max([e.get("date", "")[:10] for e in ev] + [today])

    # A request that disappeared comes back as it was.
    for rid, o in bid.items():
        if rid not in seen:
            doc["requests"].append(o); undone.add(str(rid))
            fixes.append("put back %s (a request cannot be deleted, only its status changes)" % rid)
    doc["requests"].sort(key=lambda r: (r.get("asked_on") or "", r.get("client_id") or ""))
    doc["updated"] = C.now()
    C.save(C.REQUESTS, doc)
    C.save(os.path.join(a.run, "validation.json"), {"restored": False, "fixes": fixes,
                                                           "refused": refused(before, doc, "request_id", undone, known)})
    print(json.dumps({"fixes": fixes, "requests": len(doc["requests"])}))

if __name__ == "__main__":
    main()
