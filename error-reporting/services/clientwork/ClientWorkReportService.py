#!/usr/bin/env python3
"""Client Work.pdf: what clients asked for and haven't got yet."""
import argparse, datetime, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cwlib as C

# Drawing code is shared from ~/pipeline/build_report.py, because it takes its colours as arguments.
R = C.pipeline_module("build_report")         # the Pipeline Report's own drawing code
Pen, F, hexc = R.Pen, R.F, R.hexc


def fit(text, width, size, font=None):
    """One line cut to width with an ellipsis. The Pipeline Report dropped its own
    fit() when it stopped cutting text off, so this document keeps the copy it uses."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    font = font or F["r"]
    text = text or ""
    if stringWidth(text, font, size) <= width: return text
    while text and stringWidth(text + "\u2026", font, size) > width: text = text[:-1]
    return text.rstrip(" ,;\u00b7-") + "\u2026"

# Palette and page metrics are this document's own (cwstyle.py), so the Pipeline Report's can't break it.
from cwstyle import (PW, PH, M, CW, INK, NAVY, MUTED, FAINT, HAIR, BG,
                     INDIGO, TEAL, TEAL_D, CORAL, CORAL_D, AMBER, BLUE, PURPLE, GRAY,
                     CIRCLE_A, CIRCLE_B)
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas as rl_canvas

CLIENT_COLORS = [INDIGO, TEAL, CORAL, AMBER, BLUE, PURPLE, TEAL_D, CORAL_D]

# data
def ctx_from(rdoc, cdoc, needs, asof):
    clients = cdoc.get("clients", [])
    for i, c in enumerate(clients):
        c["_color"] = CLIENT_COLORS[i % len(CLIENT_COLORS)]
    by = {c["id"]: c for c in clients}
    reqs = [r for r in rdoc.get("requests", []) if r.get("status") != "Dropped" or r.get("done_on")]
    for r in rdoc.get("requests", []):
        r["_client"] = by.get(r.get("client_id")) or {"id": r.get("client_id"), "name": r.get("client_id"),
                                                      "company": "", "_color": GRAY}
        r["_label"] = C.client_label(r["_client"])
        r["_age"] = C.age(r.get("asked_on"), asof)
    allr = rdoc.get("requests", [])
    opens = sorted([r for r in allr if r.get("status") in C.OPEN],
                   key=lambda r: (-(r["_age"] if r["_age"] is not None else -1), r["_label"]))
    done = [r for r in allr if r.get("status") == "Done"]
    recent = sorted([r for r in done if (C.d(r.get("done_on")) or C.d(r.get("updated")) or asof) >= asof - datetime.timedelta(days=30)],
                    key=lambda r: (r.get("done_on") or r.get("updated") or ""), reverse=True)
    waiting = sorted({r["client_id"] for r in opens})
    counts = {}
    for r in allr:
        s = counts.setdefault(r.get("client_id"), {"Open": 0, "Partly done": 0, "Done": 0, "Dropped": 0})
        s[r.get("status", "Open")] = s.get(r.get("status", "Open"), 0) + 1
    oldest = max([r["_age"] for r in opens if r["_age"] is not None] or [None]) if opens else None
    return dict(asof=asof, clients=clients, by=by, requests=allr, opens=opens, recent=recent,
                open_only=[r for r in opens if r["status"] == "Open"],
                partly=[r for r in opens if r["status"] == "Partly done"],
                done30=recent, waiting=waiting, counts=counts, oldest=oldest, needs=needs or {})

OVERRIDES = os.path.join(HERE, "overrides.json")

def load_overrides(path=OVERRIDES):
    """overrides.json: the owner's word on an item, above every other judgment. A bare string
    ("done") is accepted for the status too."""
    try:
        # {"<request id or todo text>": {"status": "done"|"open", "date": "YYYY-MM-DD", "note": "..."}}
        raw = json.load(open(path))
    except FileNotFoundError:
        return {}
    raw = raw.get("items", raw) if isinstance(raw, dict) else {}
    out = {}
    for k, v in raw.items():
        v = {"status": v} if isinstance(v, str) else dict(v or {})
        st = (v.get("status") or "").strip().lower()
        if st in ("done", "open"): out[k.strip().lower()] = dict(v, status=st)
    return out

def apply_overrides(rdoc, ov):
    for r in rdoc.get("requests", []):
        o = ov.get(r["id"].lower()) or ov.get((r.get("todo") or "").strip().lower())
        if not o: continue
        if o["status"] == "done":
            r["status"] = "Done"; r["done_on"] = r.get("done_on") or o.get("date"); r["_override"] = "done"
        elif r.get("status") != "Open":
            r["status"] = "Open"; r["_override"] = "open"; r.pop("skip_todo", None)
    return rdoc

def todo_groups(ctx):
    g = {}
    for r in ctx["opens"]:
        if r.get("skip_todo") and r.get("_override") != "open": continue
        g.setdefault(r["_label"], []).append(r)
    return sorted(g.items(), key=lambda kv: kv[0].lower())

def todo_hero(p, n, asof):
    c = p.c
    hx, hh = M, 112; hy = PH - M - hh
    p.rrect(hx, hy, CW, hh, 18, NAVY)
    c.saveState(); pth = c.beginPath(); pth.roundRect(hx, hy, CW, hh, 18); c.clipPath(pth, stroke=0, fill=0)
    for (cx, cy, r, col, al) in ((hx + CW - 40, hy + hh + 10, 120, CIRCLE_A, 0.85),
                                 (hx + CW - 150, hy - 40, 95, CIRCLE_B, 0.9)):
        cc = hexc(col); c.setFillColor(colors.Color(cc.red, cc.green, cc.blue, alpha=al)); c.circle(cx, cy, r, fill=1, stroke=0)
    c.restoreState()
    p.text(hx + 24, hy + hh - 30, "TAYLORURL  ·  CLIENT TO-DO", 7.8, "sb", "#AEB6E3")
    p.text(hx + 22, hy + hh - 74, str(n), 40, "xb", "#FFFFFF")
    p.text(hx + 30 + p.w(str(n), 40, "xb"), hy + hh - 74, "open item%s" % ("s" if n != 1 else ""), 15, "sb", "#DDE2FF")
    p.text(hx + 24, hy + 18, asof.strftime("%A, %B %-d, %Y"), 8.4, "r", "#AEB6E3")
    return hy

ROW, HEAD, GAP = 17.0, 24.0, 10.0

def todo_card(p, chunks, top, bottom, title):
    """Draw one white card of to-do groups; chunks is [(client, rows, continued)]."""
    p.card(M, bottom, CW, top - bottom, 14)
    p.text(M + 18, top - 24, title, 11.5, "b", INK)
    y = top - 52
    for k, (name, rows, cont) in enumerate(chunks):
        p.text(M + 18, y, name + ("  (continued)" if cont else ""), 9.2, "sb", INK)
        p.c.setStrokeColor(hexc(HAIR)); p.c.setLineWidth(0.6); p.c.line(M + 18, y - 6, M + CW - 18, y - 6)
        y -= HEAD - 4
        for r in rows:
            p.c.setStrokeColor(hexc(FAINT)); p.c.setLineWidth(0.8)
            p.c.roundRect(M + 22, y - 1.5, 8, 8, 1.6, stroke=1, fill=0)
            t = C.nomoney((r.get("todo") or "").strip() or C.short(r.get("what") or "", 70)).rstrip(".")
            tag = ""                      # no status tags: an item is on the list or not
            room = CW - 74 - (p.w(tag, 7.6, "m") + 8 if tag else 0)
            t = fit(t, room, 8.6, F["r"])
            p.text(M + 38, y, t, 8.6, "r", INK)
            if tag: p.text(M + 38 + p.w(t, 8.6, "r") + 6, y, tag, 7.6, "m", AMBER)
            y -= ROW
        y -= GAP

def paginate(groups, first_room, room):
    """Split groups into pages by height; a client too long for the rest of a page splits there."""
    pages, cur, left = [], [], first_room
    for name, rows in groups:
        cont = False; rows = list(rows)
        while rows:
            fit_n = int((left - HEAD - GAP) // ROW)
            if fit_n < min(2, len(rows)):
                pages.append(cur); cur, left = [], room; continue
            take = rows[:fit_n]; rows = rows[fit_n:]
            cur.append((name, take, cont)); left -= HEAD + GAP + ROW * len(take); cont = True
    pages.append(cur)
    return [pg for pg in pages if pg] or [[]]

def page_num(p, page, total):
    p.text(PW / 2, 26, "%d / %d" % (page, total) if total > 1 else "", 7, "r", FAINT, "c")

# Page 1 is the hero with the open count and date, then one card with the to-do list by client;
# later pages continue the card. No stats, ages, evidence or sources.
def build(requests_path, clients_path, out, asof, needs_path=None):
    rdoc = apply_overrides(json.load(open(requests_path)), load_overrides())
    cdoc = json.load(open(clients_path))
    ctx = ctx_from(rdoc, cdoc, {}, asof)
    groups = todo_groups(ctx)
    n = sum(len(rs) for _, rs in groups)
    hero_bottom = PH - M - 112
    top1 = hero_bottom - 12; topn = PH - M
    pages = paginate(groups, top1 - 44 - 52, topn - 44 - 52)
    tmp = out + ".tmp"
    c = rl_canvas.Canvas(tmp, pagesize=letter)
    c.setTitle("Client To-Do"); c.setAuthor("TaylorURL Client Work")
    p = Pen(c)
    for i, chunks in enumerate(pages):
        c.setFillColor(hexc(BG)); c.rect(0, 0, PW, PH, fill=1, stroke=0)
        if i == 0:
            todo_hero(p, n, asof)
        top = top1 if i == 0 else topn
        used = 52 + sum(HEAD + GAP + ROW * len(r) for _, r, _ in chunks) + 8
        bottom = max(44, top - used) if i == len(pages) - 1 else 44
        if chunks:
            todo_card(p, chunks, top, bottom, "To-do by client" if i == 0 else "To-do by client, continued")
        else:
            p.card(M, top - 90, CW, 90, 14)
            p.text(M + 18, top - 24, "To-do by client", 11.5, "b", INK)
            p.text(M + 18, top - 56, "Nothing outstanding.", 9, "r", MUTED)
        page_num(p, i + 1, len(pages)); c.showPage()
    c.save(); os.replace(tmp, out)
    return {"out": out, "items": n, "clients": len(groups), "pages": len(pages)}


if __name__ == "__main__":
    # Usage: build_report.py [--requests requests.json] [--clients clients.json]
    #        [--needs needs.json] [--out "Client Work.pdf"] [--asof YYYY-MM-DD]
    a = argparse.ArgumentParser()
    a.add_argument("--requests", default=C.REQUESTS)
    a.add_argument("--clients", default=C.CLIENTS)
    a.add_argument("--needs", help="needs.json from needs.py: the Needs you panel")
    a.add_argument("--out", default=os.path.join(C.CW, "Client Work.pdf"))
    a.add_argument("--asof")
    args = a.parse_args()
    asof = datetime.date.fromisoformat(args.asof) if args.asof else datetime.date.today()
    print(json.dumps(build(args.requests, args.clients, args.out, asof, args.needs), indent=1))
