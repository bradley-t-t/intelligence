#!/usr/bin/env python3
"""Runs after the Claude turn and undoes any change to leads.json the owner's rules don't allow.
Writes runs/<stamp>/validation.json; exits 2 only if the file was unusable and was restored."""
import argparse, copy, datetime, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pipelib as P

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    before = P.load(os.path.join(a.run, "leads.before.json"))
    pend = P.load(os.path.join(a.run, "instructions.json"), []) or []
    files = {p["file"] for p in pend}
    digest = P.load(os.path.join(a.run, "digest.json"), {}) or {}
    charges = {c["id"] for c in digest.get("stripe", []) or []}
    fixes, undone = [], set()    # undone: the leads where a change the turn made was put back
    try:
        doc = P.load(P.LEADS)
        assert isinstance(doc, dict) and isinstance(doc.get("leads"), list)
    except Exception as e:
        P.save(P.LEADS, before)
        P.save(os.path.join(a.run, "validation.json"), {"restored": True, "why": str(e)})
        print("leads.json was unusable after the turn (%s); restored the pre-run copy" % e); sys.exit(2)
    for k in ("won", "lost", "dropped", "suggestions", "instructions_log"):
        doc.setdefault(k, [])
    today = str(P.today())
    log = doc["instructions_log"]
    known = {str(l.get("id")) for d in (before, doc) for b in ("leads", "won", "lost", "dropped") for l in d.get(b) or []}
    def undo(lid, why):
        undone.add(str(lid)); fixes.append(why)
    def by(lid, *actions):
        return any(x.get("lead_id") == lid and x.get("action") in actions and x.get("source") in files for x in log)

    bid = {l["id"]: l for l in before["leads"]}
    nid = {l["id"]: l for l in doc["leads"]}
    closed = {l["id"]: b for b in ("won", "lost", "dropped") for l in doc[b]}
    dropped_before = {l["id"]: l for l in before.get("dropped", [])}
    def keep_dropped(lid):
        if not any(x["id"] == lid for b in ("won", "lost", "dropped") for x in doc[b]):
            doc["dropped"].append(dropped_before[lid])

    for lid, l in list(nid.items()):
        if lid in bid: continue
        if lid in dropped_before and not by(lid, "undrop", "add"):
            doc["leads"].remove(l); keep_dropped(lid); undo(lid, "removed %s: dropped leads stay dropped" % lid); continue
        if not by(lid, "add"):
            doc["leads"].remove(l)
            doc["suggestions"].append({"name": l.get("name"), "company": l.get("company"), "why": "the run tried to add this lead on its own; suggested instead",
                                       "first_seen": today, "status": "new"})
            undo(lid, "turned unrequested new lead %s into a suggestion" % lid)
    for lid, l in bid.items():
        if lid not in nid and lid not in closed:
            doc["leads"].append(l); undo(lid, "put back %s (it vanished without being won, lost or dropped)" % lid)
    for lid in dropped_before:
        if lid not in nid and lid not in closed:
            keep_dropped(lid); undo(lid, "put back %s in dropped (it vanished)" % lid)
    for l in list(doc["won"]):
        if l["id"] in bid:
            via = str(l.get("won_via") or "")
            ok = (via.startswith("stripe:") and via[7:] in charges) or (via.startswith("trenton:") and via[8:] in files)
            if not ok:
                doc["won"].remove(l); doc["leads"].append(bid[l["id"]]); undo(l["id"], "undid Won for %s: no Stripe charge or instruction backs it (%s)" % (l["id"], via))
            else:
                l.setdefault("won_on", today)
    for b in ("lost", "dropped"):
        for l in list(doc[b]):
            if l["id"] in bid and not by(l["id"], "drop", "lost", "lose"):
                doc[b].remove(l); doc["leads"].append(bid[l["id"]])
                undo(l["id"], "undid %s for %s: only Trenton closes a lead that way" % (b, l["id"]))
    nid = {l["id"]: l for l in doc["leads"]}
    for lid, l in nid.items():
        o = bid.get(lid)
        if l.get("stage") not in P.OPEN:
            if o:
                if l.get("stage") != o["stage"]: undone.add(str(lid))
                l["stage"] = o["stage"]; fixes.append("%s: stage %r is not an open stage; kept %s" % (lid, l.get("stage"), o["stage"]))
        if o:
            of, nf = o.get("next_followup") or {}, l.get("next_followup") or {}
            if of.get("set_by") == "trenton" and of.get("date") and nf.get("date") != of.get("date"):
                lt = (l.get("last_touch") or {}).get("date") or ""
                if not (by(lid, "followup", "reschedule") or lt >= of["date"]):
                    l["next_followup"] = copy.deepcopy(of)
                    undo(lid, "%s: kept Trenton's follow-up date %s (the run tried %s)" % (lid, of["date"], nf.get("date")))
            ow, nw = o.get("worth") or {}, l.get("worth") or {}
            core = lambda w: (w.get("one_time"), w.get("monthly"), json.dumps(w.get("recurring") or [], sort_keys=True))
            if core(ow) != core(nw) and not (nw.get("evidence") and nw.get("evidence") != ow.get("evidence")) and not by(lid, "worth"):
                l["worth"] = copy.deepcopy(ow); undo(lid, "%s: worth change reverted (no quoted evidence)" % lid)
        if not (l.get("next_followup") or {}).get("date"):
            prev = (o or {}).get("next_followup") or {}
            if prev.get("date"):
                l["next_followup"] = copy.deepcopy(prev)
                if by(lid, "followup", "reschedule"): undone.add(str(lid))
            else:
                d = P.today() + datetime.timedelta(days=2)
                while d.weekday() >= 5: d += datetime.timedelta(days=1)
                l["next_followup"] = {"date": str(d), "set_by": "routine"}
            fixes.append("%s: open lead had no next date; set %s" % (lid, l["next_followup"]["date"]))
    doc["updated"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    P.save(P.LEADS, doc)
    P.save(os.path.join(a.run, "validation.json"), {"restored": False, "fixes": fixes,
                                                           "refused": P.refused(before, doc, "lead_id", undone, known)})
    print(json.dumps({"fixes": fixes}))

if __name__ == "__main__":
    main()
