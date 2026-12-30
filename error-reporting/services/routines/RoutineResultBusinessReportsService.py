"""How much of the business reports' goal was due and met: Client Work and the Pipeline Report."""
import datetime
import glob
import json
import os
import re
import subprocess

from RoutineResultBusinessReadService import (
    CT, CW, LOGS, PIPE, delivered, digits, load, norm, outside_records, pages, pdf_text, run, stamps,
)


def applied_files(rdir, before, after, items):
    """Which instruction files this run applied: it added one more log entry for the file, and validate.py
    accepted the change."""
    old, new = [[e.get("source") for e in doc.get("instructions_log") or [] if isinstance(e, dict)] for doc in (before, after)]
    try:
        refused = load(rdir + "/validation.json").get("refused", [])
    except (OSError, ValueError):
        return set()
    return {i["file"] for i in items if new.count(i["file"]) > old.count(i["file"]) and i["file"] not in refused}


def business_reports(now):
    """Due, for the business-reports run in the 24 hours before `now` (the last one if several):
    Client Work.pdf and Pipeline Report.pdf each built and saved in ~/Documents/Business; every
    collector source read (client work: github, supabase, pi_claude, live_sites, plus the Mac's
    texts whenever the Mac was on that day; pipeline: pi_claude, supabase, stripe); every open
    client request printed on Client Work.pdf; every open request from after the Nov 5 baseline
    re-audited this run (stamped updated on the run day), or closed with real evidence (a cited
    GitHub commit must exist), a dropped_quote or the owner's override, and never newly hidden
    with skip_todo unless that client texted in the run; every owner instruction file logged as
    applied in both routines; every open lead shown on Pipeline Report.pdf with a valid follow-up
    (a routine-set date not in the past, a passed date listed as overdue in Needs you); every new
    suggestion listed; every Supabase enquiry, start-form finish and chat contact that arrived
    since the run before present in leads.json (an email-only vendor pitch counts as handled);
    every paid Stripe charge from an open lead recorded as a win, and every Stripe win still a
    paid charge. Met is each of those confirmed against the files, the PDFs' text, Supabase and
    Stripe, never the Claude turn's reply or status line. No run in the window: everything is
    due and nothing is met. Unreadable evidence raises."""
    BASELINE = "2026-11-05"
    end = now.astimezone(datetime.timezone.utc)
    start = end - datetime.timedelta(hours=24)
    met = due = 0
    misses = []

    def unit(ok, miss):
        nonlocal met, due
        due += 1
        if ok:
            met += 1
        else:
            misses.append(miss[:90])

    day_keys = lambda t: {t.strftime("%Y-%m-%d"), t.astimezone(CT).strftime("%Y-%m-%d")}

    cw_all = stamps(CW)
    cw_in = [x for x in cw_all if start <= x[0] < end]
    ovr_raw = load(CW + "/overrides.json")
    ovr_raw = ovr_raw.get("items", ovr_raw)
    ovr = {}
    for k, v in ovr_raw.items():
        v = {"status": v} if isinstance(v, str) else (dict(v) if isinstance(v, dict) else {})
        st = (v.get("status") or "").strip().lower()
        if st in ("done", "open"):
            ovr[k.strip().lower()] = st

    def override(r):
        return ovr.get(r.get("id", "").lower()) or ovr.get((r.get("todo") or "").strip().lower())

    def printable(r):
        o = override(r)
        if o == "done":
            return False
        if o == "open":
            return True
        return r.get("status") in ("Open", "Partly done") and not r.get("skip_todo")

    def todo_line(r):
        t = (r.get("todo") or "").strip()
        if not t:
            t = re.sub(r"\s+", " ", r.get("what") or "").strip()
        t = re.sub(r"\$\s?\d[\d,]*(\.\d+)?", "", t).rstrip(".")
        return norm(t)[:24]

    mac_read = False
    if not cw_in:
        cur = load(CW + "/requests.json")
        reqs = cur.get("requests", [])
        unit(False, "client work: no run in the window, Client Work.pdf not delivered")
        for s in ("github", "supabase", "pi_claude", "live_sites"):
            unit(False, "client work: %s not read (no run)" % s)
        for r in reqs:
            if printable(r):
                unit(False, "client work: %s not shown (no run)" % r["id"])
            if r.get("status") == "Open" and (r.get("asked_on") or "") >= BASELINE and override(r) != "done":
                unit(False, "client work: %s not re-audited (no run)" % r["id"])
        for f in sorted(os.listdir(CW + "/instructions/pending")):
            if not f.startswith("."):
                unit(False, "client work: instruction %s not applied (no run)" % f)
    else:
        t, stamp = cw_in[-1]
        rdir = os.path.join(CW, "runs", stamp)
        before = load(rdir + "/requests.before.json")
        later = [x for x in cw_all if x[0] > t]
        after = load(os.path.join(CW, "runs", later[0][1], "requests.before.json")) if later else load(CW + "/requests.json")
        bmap = {r["id"]: r for r in before.get("requests", [])}
        amap = {r["id"]: r for r in after.get("requests", [])}
        dg_path = rdir + "/digest.json"
        dg = load(dg_path) if os.path.exists(dg_path) and os.path.getsize(dg_path) else {}
        for x in cw_in:
            p = os.path.join(CW, "runs", x[1], "digest.json")
            if os.path.exists(p) and os.path.getsize(p):
                d = load(p)
                if "mac" in (d.get("ok") or []) and "mac" not in (d.get("errors") or {}):
                    mac_read = True

        pdf = os.path.join(rdir, "Client Work.pdf")
        log = os.path.join(LOGS, "client-work-%s.log" % stamp)
        ok_pdf = os.path.exists(pdf) and 1 <= pages(pdf) <= 3
        unit(ok_pdf and delivered(pdf, "Client Work.pdf", log, end), "client work: Client Work.pdf not built and saved")
        text = pdf_text(pdf) if ok_pdf else ""

        for s in ("github", "supabase", "pi_claude", "live_sites"):
            unit(s in (dg.get("ok") or []) and s not in (dg.get("errors") or {}), "client work: source %s not read" % s)

        for r in after.get("requests", []):
            if printable(r):
                unit(bool(text) and todo_line(r) in text, "client work: %s missing from the PDF" % r["id"])

        # every open post-baseline request re-audited, closed with proof, or hidden with reason
        msgs = set()
        for f in glob.glob(rdir + "/messages/*.json"):
            try:
                if any(not m.get("from_me") for m in load(f)):
                    msgs.add(os.path.basename(f)[:-5])
            except ValueError:
                raise RuntimeError("cannot read " + f)
        days = day_keys(t)
        for rid, b in bmap.items():
            if b.get("status") != "Open" or (b.get("asked_on") or "") < BASELINE or override(b) == "done":
                continue
            a = amap.get(rid)
            if a is None:
                unit(False, "client work: %s vanished" % rid)
                continue
            if a.get("status") == "Done":
                ok = override(a) == "done"
                for e in a.get("evidence") or []:
                    if not isinstance(e, dict) or not (e.get("ref") or e.get("url")):
                        continue
                    m = re.search(r"github\.com/([^/\s]+)/([^/\s]+)/commit/([0-9a-f]{7,40})", e.get("url") or "")
                    if m:
                        p = subprocess.run(["gh", "api", "repos/%s/%s/commits/%s" % m.groups(), "--jq", ".sha"],
                                           capture_output=True, text=True, timeout=60)
                        if p.returncode == 0:
                            ok = True
                        elif not re.search(r"HTTP 4(04|22)|No commit found", p.stderr or ""):
                            raise RuntimeError("gh could not check commit %s: %s" % (m.group(3), p.stderr[-200:]))
                    else:
                        ok = True
                unit(ok, "client work: %s closed Done without real evidence" % rid)
            elif a.get("status") == "Dropped":
                unit(bool((a.get("dropped_quote") or "").strip()), "client work: %s dropped without a quote" % rid)
            else:
                unit((a.get("updated") or "")[:10] in days, "client work: %s not re-audited" % rid)
                if printable(b) and not printable(a):
                    unit(a.get("client_id") in msgs, "client work: %s newly hidden with no new text" % rid)

        try:
            items = load(rdir + "/instructions.json")
        except (OSError, ValueError):
            raise RuntimeError("cannot read client work instructions.json for " + stamp)
        applied = applied_files(rdir, before, after, items)
        for i in items:
            unit(i["file"] in applied, "client work: instruction %s not applied" % i["file"])

    # the Mac's texts, due whenever the Mac was on in the window
    if not mac_read:
        p = run(["tailscale", "status", "--json"], 30)
        peers = json.loads(p.stdout).get("Peer") or {}
        mac = [v for v in peers.values() if (v.get("DNSName") or "").split(".")[0].lower() == "trenton-mini"]
        if not mac:
            raise RuntimeError("tailscale lists no trenton-mini peer")
        v = mac[0]
        seen = []
        for k in ("LastSeen", "LastHandshake"):
            s = v.get(k) or ""
            try:
                seen.append(datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))))
            except ValueError:
                pass
        on = (v.get("Online") and end >= datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)) \
            or any(start <= x <= end for x in seen if x.year > 2000)
        if on:
            unit(False, "client work: the Mac was on but its texts were not read")
    else:
        unit(True, "")

    pl_all = stamps(PIPE)
    pl_in = [x for x in pl_all if start <= x[0] < end]
    cur_leads = load(PIPE + "/leads.json")
    if pl_in:
        t, stamp = pl_in[-1]
        rdir = os.path.join(PIPE, "runs", stamp)
        before = load(rdir + "/leads.before.json")
        later = [x for x in pl_all if x[0] > t]
        after = load(os.path.join(PIPE, "runs", later[0][1], "leads.before.json")) if later else cur_leads
        prev = [x for x in pl_all if x[0] < t]
        w0 = prev[-1][0] if prev else t - datetime.timedelta(hours=24)
        w1 = t
    else:
        t = stamp = rdir = None
        before = after = cur_leads
        prev = [x for x in pl_all if x[0] < end]
        w0 = prev[-1][0] if prev else start
        w1 = end

    def open_leads(doc):
        return [l for l in doc.get("leads", []) if isinstance(l, dict)]

    if not pl_in:
        unit(False, "pipeline: no run in the window, Pipeline Report.pdf not delivered")
        for s in ("pi_claude", "supabase", "stripe"):
            unit(False, "pipeline: %s not read (no run)" % s)
        for l in open_leads(cur_leads):
            unit(False, "pipeline: lead %s not shown (no run)" % l.get("id"))
        for s in cur_leads.get("suggestions") or []:
            if s.get("status", "new") in ("new", "pending"):
                unit(False, "pipeline: suggestion %s not shown (no run)" % (s.get("label") or s.get("name")))
        for f in sorted(os.listdir(PIPE + "/instructions/pending")):
            if not f.startswith("."):
                unit(False, "pipeline: instruction %s not applied (no run)" % f)
    else:
        dg_path = rdir + "/digest.json"
        dg = load(dg_path) if os.path.exists(dg_path) and os.path.getsize(dg_path) else {}
        pdf = os.path.join(rdir, "Pipeline Report.pdf")
        log = os.path.join(LOGS, "pipeline-%s.log" % stamp)
        ok_pdf = os.path.exists(pdf) and pages(pdf) >= 2
        unit(ok_pdf and delivered(pdf, "Pipeline Report.pdf", log, end), "pipeline: Pipeline Report.pdf not built and saved")
        text = pdf_text(pdf) if ok_pdf else ""
        for s in ("pi_claude", "supabase", "stripe"):
            unit(s in (dg.get("ok") or []) and s not in (dg.get("errors") or {}), "pipeline: source %s not read" % s)

        try:
            needs = load(rdir + "/needs.json")
        except (OSError, ValueError):
            needs = {}
        need_ids = {i.get("lead") for i in needs.get("items") or [] if isinstance(i, dict)}
        rday = t.astimezone(CT).strftime("%Y-%m-%d")
        bids = {l.get("id") for l in open_leads(before)}
        added = {e.get("lead_id") for e in after.get("instructions_log") or []
                 if isinstance(e, dict) and e.get("action") in ("add", "undrop")}
        closed = {l.get("id") for k in ("won", "lost", "dropped") for l in after.get(k) or [] if isinstance(l, dict)}
        aids = {l.get("id") for l in open_leads(after)}
        for lid in bids - aids - closed:
            unit(False, "pipeline: lead %s vanished" % lid)
        for l in open_leads(after):
            lid = l.get("id")
            if lid not in bids and lid not in added:
                continue    # filed later by the chat intake, not this run's to show
            names = [norm(x) for x in (l.get("name"), l.get("company_short")) if (x or "").strip()]
            shown = bool(text) and any(n in text for n in names)
            nf = l.get("next_followup")
            nfd = (nf.get("date") if isinstance(nf, dict) else nf) or ""
            by = (nf.get("set_by") if isinstance(nf, dict) else "") or ""
            lt = l.get("last_touch")
            touch = (lt.get("date") if isinstance(lt, dict) else "") or ""
            if not re.match(r"\d{4}-\d{2}-\d{2}$", nfd[:10]):
                fu = False
            elif nfd[:10] >= rday:
                fu = True
            else:
                fu = by == "trenton" and touch[:10] < nfd[:10] and lid in need_ids
            unit(shown and fu, "pipeline: lead %s %s" % (lid, "not on the report" if not shown else "follow-up not kept"))
        sug = [s for s in after.get("suggestions") or [] if isinstance(s, dict) and s.get("status", "new") in ("new", "pending")
               and (s.get("first_seen") or "") <= rday]
        m = re.search(r"\+(\d+) more waiting", text)
        spare = int(m.group(1)) if m else 0
        for s in sug:
            lab = norm(s.get("label") or s.get("name") or s.get("company"))
            if lab and lab in text:
                unit(True, "")
            elif spare > 0:
                spare -= 1
                unit(True, "")
            else:
                unit(False, "pipeline: suggestion %s not on the report" % (s.get("label") or s.get("name")))
        try:
            items = load(rdir + "/instructions.json")
        except (OSError, ValueError):
            raise RuntimeError("cannot read pipeline instructions.json for " + stamp)
        applied = applied_files(rdir, before, after, items)
        for i in items:
            ok = i["file"] in applied or os.path.exists(os.path.join(PIPE, "instructions/done", "%s-%s" % (stamp, i["file"])))
            unit(ok, "pipeline: instruction %s not applied" % i["file"])

    won_ids = []
    for l in after.get("won") or []:
        m = re.match(r"stripe:(ch_\w+|py_\w+)", str(l.get("won_via") or ""))
        if m:
            won_ids.append((l.get("id"), m.group(1)))
    ext = outside_records(w0, w1, won_ids)

    def ts(s):
        if not s:
            return None
        s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
        s = re.sub(r"\.(\d{1,5})(?=[+-])", lambda m: "." + m.group(1).ljust(6, "0"), s)
        return datetime.datetime.fromisoformat(s)

    inwin = lambda s: (lambda x: x is not None and w0 < x <= w1)(ts(s))
    # every contact the record holds, after the run and now (the chat intake files cards within minutes)
    emails, phones = set(), set()
    for doc in (after, cur_leads):
        for k in ("leads", "won", "lost", "dropped"):
            for l in doc.get(k) or []:
                if not isinstance(l, dict):
                    continue
                emails.update(e.lower() for e in l.get("emails") or [] if e)
                phones.update(digits(x.get("number") if isinstance(x, dict) else x) for x in l.get("phones") or [])
        for s in doc.get("suggestions") or []:
            if isinstance(s, dict):
                c = str(s.get("contact") or "") + " " + str(s.get("why") or "")
                emails.update(e.lower() for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", c))
                phones.update(digits(x) for x in re.findall(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", c))
    phones.discard("")
    held = lambda e, ph: (bool(e) and e.lower() in emails) or (bool(digits(ph)) and digits(ph) in phones)
    PITCH = re.compile(r"\b(i|we) (work with|help|offer|specialize|can help|build)\b|\bseo\b|backlink|guest post|"
                       r"partner|outsourc|lead gen|what if you could|funnel|white.?label|rank(ing)? (you|your)|"
                       r"our (team|services|agency)|unsubscribe|you only pay your own|"
                       r"\d ?% of your (net |gross )?(profit|revenue|sales)", re.I)
    for r in ext["leads"]:
        if r.get("dismissed_at") or not (inwin(r.get("created_at")) or inwin(r.get("enquired_at"))):
            continue
        if not (r.get("enquired_at") or r.get("source") in ("contact", "ad", "configurator")):
            continue
        ph = r.get("phone_digits") or r.get("phone")
        ok = held(r.get("email"), ph) or (not digits(ph) and not r.get("business") and bool(PITCH.search(r.get("note") or "")))
        unit(ok, "pipeline: enquiry from %s not in leads.json" % (r.get("name") or r.get("email") or r["id"][:8]))
    for r in ext["start_leads"]:
        if (r.get("enquired_at") or r.get("bought_at")) and (inwin(r.get("enquired_at")) or inwin(r.get("bought_at"))):
            unit(held(r.get("email"), ""), "pipeline: start form from %s not in leads.json" % (r.get("email") or r["id"][:8]))
    for r in ext["chats"]:
        if not r.get("flagged") and inwin(r.get("created_at")):
            unit(held(r.get("lead_email"), r.get("lead_phone")), "pipeline: chat contact %s not in leads.json" % (r.get("lead_email") or r.get("lead_phone")))

    won_charges = {}
    for l in after.get("won") or []:
        if isinstance(l, dict):
            won_charges.setdefault(l.get("id"), "")
            won_charges[l.get("id")] += " " + str(l.get("won_via") or "")
    for c in ext["charges"]:
        if not (c.get("paid") and c.get("status") == "succeeded" and not c.get("refunded")):
            continue
        cphones = {digits(x) for x in c.get("phones") or []} - {""}
        for l in open_leads(before):
            if l.get("existing_client"):
                continue
            lem = {e.lower() for e in l.get("emails") or [] if e}
            lph = {digits(x.get("number") if isinstance(x, dict) else x) for x in l.get("phones") or []} - {""}
            if ((c.get("email") or "").lower() in lem) or (cphones & lph) or \
               (norm(c.get("name")) and norm(c.get("name")) == norm(l.get("name"))):
                unit(c["id"] in won_charges.get(l.get("id"), ""), "pipeline: Stripe charge %s from %s not a win" % (c["id"][-8:], l.get("id")))
    for lid, cid in won_ids:
        unit(ext["won"].get(cid, False), "pipeline: win %s has no paid Stripe charge %s" % (lid, cid[-8:]))

    if len(misses) > 10:
        misses = misses[:9] + ["+%d more" % (len(misses) - 9)]
    return met, due, misses
