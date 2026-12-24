#!/usr/bin/env python3
"""Pipeline Report.pdf from ~/pipeline/leads.json; text that will not fit is shortened, never an error.
Usage: build_report.py [--leads leads.json] [--out "Pipeline Report.pdf"] [--asof YYYY-MM-DD]"""
import sys, argparse, datetime, json, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
HERE = os.path.dirname(os.path.abspath(__file__))
# Installed, every module sits beside this file; in a checkout these two layers have folders of their own.
sys.path += [os.path.join(HERE, "..", "..", layer, "pipeline") for layer in ("constants", "utils")]
from pipelib import parse_day

from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas as rl_canvas

from PipelineReportLeadsService import leads_plan, page_leads
from PipelineReportOverviewService import page_overview
# ClientWorkReportService.py takes its drawing code from this module: F, hexc, mix, mix_dark, Pen, stat_card, wrap.
from PipelineReportPenService import Pen, footer, hexc, mix, mix_dark, stat_card, wrap
from PipelineReportPhraseUtility import display_company, short_timing
from PipelineReportStyleConstants import F, LEAD_COLORS

def ctx_from(data, asof):
    leads = [l for l in data.get("leads", []) if l.get("stage") not in ("Won", "Lost")]
    for i, l in enumerate(data.get("leads", [])):
        l["_color"] = LEAD_COLORS[i % len(LEAD_COLORS)]
    for l in leads:
        w = l.get("worth") or {}
        l["_one"] = float(w.get("one_time") or 0)
        rec = w.get("recurring") or []
        if rec:
            annual = sum(float(r.get("amount") or 0) * 12 / {"month": 1, "quarter": 3, "year": 12}.get(r.get("per", "month"), 1) for r in rec)
        else:
            annual = 12 * float(w.get("monthly") or 0)
        l["_annual"] = annual; l["_mo"] = annual / 12
        l["_val"] = l["_one"] + annual
        nf = (l.get("next_followup") or {}).get("date")
        l["_due"] = parse_day(nf)
        l["_days"] = (l["_due"] - asof).days if l["_due"] else 9999
        l["_company"] = display_company(l)
        l["_timing"] = short_timing(l)
    leads.sort(key=lambda l: (l["_days"], l["name"]))
    one = sum(l["_one"] for l in leads); annual = sum(l["_annual"] for l in leads); mo = annual / 12
    won = [w for w in data.get("won", []) if (w.get("won_date") or "")[:7] == asof.strftime("%Y-%m")]
    due7 = [l for l in leads if 0 <= l["_days"] <= 7]
    overdue = [l for l in leads if l["_days"] < 0]
    expiring = []
    for l in leads:
        p = l.get("proposal") or {}
        gu = parse_day(p.get("good_until"))
        if gu and 0 <= (gu - asof).days <= 7: expiring.append((l, gu))
    sug = [s_ for s_ in data.get("suggestions", []) if s_.get("status", "new") in ("new", "pending")]
    sug.sort(key=lambda s_: s_.get("first_seen") or "", reverse=True)
    return dict(leads=leads, one=one, mo=mo, total=one + annual, won=won, due7=due7, overdue=overdue,
                expiring=expiring, asof=asof, all=data.get("leads", []), suggestions=sug, needs={})

def build(leads_path, out, asof, needs_path=None):
    data = json.load(open(leads_path))
    ctx = ctx_from(data, asof)
    if not needs_path:
        # Rebuilt between morning runs (e.g. by intake.py): keep today's Needs you panel.
        import glob
        for f in sorted(glob.glob(os.path.join(HERE, "runs", "*", "needs.json")), reverse=True):
            try:
                if json.load(open(f)).get("date") == str(asof): needs_path = f
            except Exception: continue
            break
    if needs_path and os.path.exists(needs_path):
        ctx["needs"] = json.load(open(needs_path))
    tmp = out + ".tmp"
    c = rl_canvas.Canvas(tmp, pagesize=letter); c.setTitle("Pipeline Report"); c.setAuthor("TaylorURL Pipeline")
    p = Pen(c)
    ctx["plan"] = leads_plan(ctx); pages = 1 + len(ctx["plan"]["pages"])
    page_overview(p, ctx); footer(p, ctx, 1, pages); c.showPage()
    page_leads(p, ctx); c.showPage()
    c.save()
    os.replace(tmp, out)
    return {"out": out, "open_leads": len(ctx["leads"]), "due_7": [l["name"] for l in ctx["due7"]], "overdue": [l["name"] for l in ctx["overdue"]],
            "expiring": [l["name"] for l, _ in ctx["expiring"]], "pages": pages, "needs": [i.get("name") for i in ctx["needs"].get("items", [])]}

if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--leads", default=os.path.join(HERE, "leads.json"))
    a.add_argument("--out", default=os.path.join(HERE, "Pipeline Report.pdf"))
    a.add_argument("--asof")
    a.add_argument("--needs", help="needs.json from needs.py: the Needs you panel")
    args = a.parse_args()
    asof = datetime.date.fromisoformat(args.asof) if args.asof else datetime.date.today()
    print(json.dumps(build(args.leads, args.out, asof, args.needs), indent=1))
