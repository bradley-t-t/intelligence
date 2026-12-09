#!/usr/bin/env python3
"""Client Work.pdf: what clients asked for and haven't got yet.

    build_report.py [--requests requests.json] [--clients clients.json]
                    [--needs needs.json] [--out "Client Work.pdf"] [--asof YYYY-MM-DD]

The look is the Pipeline Report's. The drawing code - the cards, the pills, the
avatars, the footer and the fonts - is shared from ~/pipeline/build_report.py,
because it takes its colours as arguments. The palette and the page metrics are
this document's own, in cwstyle.py, so a change to the Pipeline Report's colours
can no longer stop this document building. Two pages normally; a third only when
there is more open work than two pages hold.

Page 1   how much is open, what needs him, and every open request oldest first
Page 2   the client list to confirm, what was finished lately with its proof,
         and a line per client
"""
import argparse, datetime, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cwlib as C

R = C.pipeline_module("build_report")         # the Pipeline Report's own drawing code
Pen, F, wrap, mix, mix_dark, hexc, stat_card = (R.Pen, R.F, R.wrap, R.mix, R.mix_dark,
                                                R.hexc, R.stat_card)


def fit(text, width, size, font=None):
    """One line cut to width with an ellipsis. The Pipeline Report dropped its own
    fit() when it stopped cutting text off, so this document keeps the copy it uses."""
    from reportlab.pdfbase.pdfmetrics import stringWidth
    font = font or F["r"]
    text = text or ""
    if stringWidth(text, font, size) <= width: return text
    while text and stringWidth(text + "\u2026", font, size) > width: text = text[:-1]
    return text.rstrip(" ,;\u00b7-") + "\u2026"

from cwstyle import (PW, PH, M, CW, INK, NAVY, NAVY2, MUTED, FAINT, HAIR, BG, CARD, TRACK,
                     INDIGO, TEAL, TEAL_D, CORAL, CORAL_D, AMBER, BLUE, PURPLE, GRAY,
                     CIRCLE_A, CIRCLE_B)
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas as rl_canvas

CLIENT_COLORS = [INDIGO, TEAL, CORAL, AMBER, BLUE, PURPLE, TEAL_D, CORAL_D]
STATUS_COLORS = {"Open": CORAL, "Partly done": AMBER, "Done": TEAL, "Dropped": GRAY}

def age_color(days):
    if days is None: return GRAY
    return CORAL if days > 14 else AMBER if days > 7 else TEAL

def age_label(days):
    if days is None: return "no date"
    if days <= 0: return "today"
    return "%d day%s" % (days, "s" if days != 1 else "")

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

# chrome
def footer(p, ctx, page, total):
    p.text(M, 22, "TaylorURL Client Work", 7, "m", FAINT)
    p.text(PW / 2, 22, "Generated %s from texts, GitHub, Claude sessions and Supabase"
           % ctx["asof"].strftime("%b %-d, %Y"), 7, "r", FAINT, "c")
    p.text(PW - M, 22, "%d / %d" % (page, total), 7, "m", FAINT, "r")

def page_header(p, title, sub):
    p.c.setFillColor(hexc(BG)); p.c.rect(0, 0, PW, PH, fill=1, stroke=0)
    p.text(M, PH - 50, title, 20, "xb", INK)
    p.text(M, PH - 66, sub, 8.5, "r", MUTED)
    p.rrect(PW - M - 86, PH - 56, 86, 18, 9, NAVY)
    p.text(PW - M - 43, PH - 50.5, "CLIENT WORK", 7, "b", "#FFFFFF", "c")

def needs_inset(p, ctx, x, y, w, h):
    """What needs him, inside the hero. Short lines; page 2 holds the detail.

    Each line takes a second row only when its text won't fit on one and there
    is room for it, so a long routine failure stays readable and a short one
    doesn't waste the panel.
    """
    p.rrect(x, y, w, h, 12, NAVY2)
    p.text(x + 14, y + h - 17, "NEEDS YOU", 7, "b", "#AEB6E3")
    items = ctx["needs"].get("items", [])
    health = ctx["needs"].get("health", [])
    lines = []
    for hl in health[:2]:
        head = hl.split(", so ")[0].split(" (")[0]
        lines.append(("Routine", C.short(head, 90), "#FF9A90"))
    for it in items:
        if it["kind"] == "clients":
            lines.append(("Client list", C.short(it["why"], 90), "#FFD38A"))
        elif it["kind"] == "quiet":
            lines.append(("No number", C.short("%s: %s" % (it["title"], it["why"]), 90), "#FFD38A"))
        else:
            lines.append((C.short(it["title"], 24), C.short(it["why"], 90), "#DDE2FF"))
    if not lines:
        lines = [("All clear", "nothing open is older than a week", "#5EEAD4")]
    tw = w - 28
    wrapped = [(lab, wrap(txt, tw, 6.9, F["r"], 2), col) for lab, txt, col in lines]
    top = y + h - 32; floor = y + 13
    def height(ws): return sum(10.4 + 8.4 * len(l) + 2.6 for _, l, _ in ws)
    shown = list(wrapped)
    while shown and height(shown) > top - floor:
        long = [i for i, (_, l, _) in enumerate(shown) if len(l) > 1]
        if long:
            i = long[-1]
            lab, l, col = shown[i]
            shown[i] = (lab, [fit(" ".join(l), tw, 6.9, F["r"])], col)
        else:
            shown.pop()
    yy = top
    for lab, ls, col in shown:
        p.text(x + 14, yy, fit(lab, tw, 8, F["sb"]), 8, "sb", col)
        for j, ln in enumerate(ls):
            p.text(x + 14, yy - 9.4 - j * 8.4, ln, 6.9, "r", "#AEB6E3")
        yy -= 10.4 + 8.4 * len(ls) + 2.6
    if len(wrapped) > len(shown):
        p.text(x + 14, yy + 3.5, "+%d more on page 2" % (len(wrapped) - len(shown)), 6.6, "m", "#8F98CC")

def hero(p, ctx):
    c = p.c; asof = ctx["asof"]
    hx, hy, hw, hh = M, PH - M - 150, CW, 150
    p.rrect(hx, hy, hw, hh, 18, NAVY)
    c.saveState(); pth = c.beginPath(); pth.roundRect(hx, hy, hw, hh, 18); c.clipPath(pth, stroke=0, fill=0)
    for (cx, cy, r, col, al) in ((hx + hw - 40, hy + hh + 10, 120, CIRCLE_A, 0.85),
                                 (hx + hw - 150, hy - 40, 95, CIRCLE_B, 0.9)):
        cc = hexc(col); c.setFillColor(colors.Color(cc.red, cc.green, cc.blue, alpha=al)); c.circle(cx, cy, r, fill=1, stroke=0)
    c.restoreState()
    p.text(hx + 24, hy + hh - 30, "TAYLORURL  ·  CLIENT WORK", 7.8, "sb", "#AEB6E3")
    n = len(ctx["opens"]); m = len(ctx["waiting"])
    p.text(hx + 24, hy + hh - 50, "What clients are still waiting on", 10, "m", "#DDE2FF")
    p.text(hx + 22, hy + hh - 92, str(n), 40, "xb", "#FFFFFF")
    tail = "open request%s" % ("s" if n != 1 else "")
    p.text(hx + 30 + p.w(str(n), 40, "xb"), hy + hh - 92, tail, 15, "sb", "#DDE2FF")
    p.text(hx + 24, hy + hh - 110, "%d client%s waiting  ·  as of %s" % (m, "s" if m != 1 else "",
           asof.strftime("%A, %b %-d, %Y")), 8, "r", "#AEB6E3")
    bits = ["%d open" % len(ctx["open_only"]), "%d partly done" % len(ctx["partly"]),
            "%d finished in 30 days" % len(ctx["done30"]), "%d client%s on the list" % (len(ctx["clients"]), "s" if len(ctx["clients"]) != 1 else "")]
    p.text(hx + 24, hy + 16, fit("  ·  ".join(bits), hw - 250, 7.8, F["m"]), 7.8, "m", "#8F98CC")
    needs_inset(p, ctx, hx + hw - 240, hy + 16, 216, 118)
    return hy

def tiles(p, ctx, y):
    gap = 10; kw = (CW - 4 * gap) / 5
    oldest = ctx["oldest"]
    names = lambda rs: ", ".join(dict.fromkeys(r["_label"].split()[0] for r in rs)) or "none"
    oldest_req = ctx["opens"][0] if ctx["opens"] else None
    t = [("Open", str(len(ctx["open_only"])), CORAL if ctx["open_only"] else TEAL_D,
          C.short(names(ctx["open_only"]), 40)),
         ("Partly done", str(len(ctx["partly"])), AMBER if ctx["partly"] else INDIGO,
          C.short(names(ctx["partly"]), 40)),
         ("Done last 30 days", str(len(ctx["done30"])), TEAL_D,
          C.short(names(ctx["done30"]), 40) if ctx["done30"] else ctx["asof"].strftime("%B") + " · none yet"),
         ("Clients waiting", str(len(ctx["waiting"])), INDIGO,
          "of %d on the list" % len(ctx["clients"])),
         ("Oldest open", age_label(oldest) if oldest is not None else "—", age_color(oldest),
          C.short(oldest_req["_label"], 40) if oldest_req else "nothing open")]
    for i, (lab, val, col, note) in enumerate(t):
        stat_card(p, M + i * (kw + gap), y, kw, 62, lab, val, col, note, vsize=14)
    return y

def open_rows(p, ctx, reqs, top, bottom, title, sub):
    """The open requests as rows, oldest first. Returns how many were drawn.

    Rows never squeeze below the height their two lines need: when there are
    more than the card holds, the rest go to a third page rather than being
    packed in until nothing can be read.
    """
    h = top - bottom
    p.card(M, bottom, CW, h, 14)
    p.card_title(M + 18, top - 22, title, sub)
    x0 = M + 18
    c_what = M + 176; c_next = M + 346; c_age = M + CW - 18
    hy = top - 50
    room = hy - 14 - bottom - 8
    if not reqs:
        p.label(x0 + 34, hy, "Client"); p.label(c_what, hy, "What they asked for")
        p.text(M + CW / 2, bottom + h / 2 - 10, "Nothing open: every request a client has made is done.",
               9, "m", FAINT, "c")
        return 0
    MAX_RH, TIGHT = 64.0, 27.0
    n = max(1, int(room // TIGHT))
    show = reqs[:n]
    rh = min(MAX_RH, room / len(show))
    compact = rh < 34
    p.label(x0 + 34, hy, "Client")
    p.label(c_what, hy, "What they asked for")
    p.label(c_next, hy, "Next step")
    p.text(c_age, hy, "WAITING", 6.6, "b", FAINT, "r")
    wright = c_next - 12
    for i, r in enumerate(show):
        yc = hy - 14 - rh * i - rh / 2
        if i % 2 == 0: p.rrect(M + 10, yc - rh / 2 + 1.5, CW - 20, rh - 3, 9, "#F8F9FD")
        col = r["_client"].get("_color") or INDIGO
        st = r.get("status", "Open")
        p.avatar(x0 + 12, yc, 10.5 if not compact else 8.4, r["_label"], col)
        nx = x0 + 30
        nw = c_what - nx - 10
        if compact:
            pw = p.pill(nx, yc - 2.6, st, STATUS_COLORS.get(st, GRAY), 6.0) + 4 if st != "Open" else 0
            p.text(nx + pw, yc - 2, fit(r["_label"], nw - pw, 7.6, F["sb"]), 7.6, "sb", INK)
        else:
            p.text(nx, yc + 2.5, fit(r["_label"], nw, 8.4, F["sb"]), 8.4, "sb", INK)
            if st != "Open":
                p.pill(nx, yc - 11, st, STATUS_COLORS.get(st, GRAY), 6.2)
            else:
                p.text(nx, yc - 8, fit(r["_client"].get("name") or "", nw, 6.8, F["r"]), 6.8, "r", MUTED)
        wl = wrap(C.nomoney(r.get("what") or ""), wright - c_what, 7.6, F["m"], 2)
        for j, ln in enumerate(wl):
            p.text(c_what, yc + (4.6 * (len(wl) - 1)) - 2 - j * 8.8, ln, 7.6, "m", INK)
        if True:
            nl = wrap(C.nomoney(r.get("next_step") or ""), c_age - 78 - c_next, 7.1, F["r"], 1 if compact else 2)
            for j, ln in enumerate(nl):
                p.text(c_next, yc + (4.4 * (len(nl) - 1)) - 2 - j * 8.6, ln, 7.1, "r", MUTED)
        days = r["_age"]
        p.pill(c_age, yc + (1.5 if not compact else -2.2), age_label(days), age_color(days), 6.9,
               align="r", solid=days is not None and days > 14)
        asked = C.d(r.get("asked_on"))
        if asked and not compact:
            p.text(c_age, yc - 10.5, "since " + asked.strftime("%b %-d"), 6.4, "r", FAINT, "r")
    return len(show)

def page_one(p, ctx, carry):
    p.c.setFillColor(hexc(BG)); p.c.rect(0, 0, PW, PH, fill=1, stroke=0)
    hy = hero(p, ctx)
    ty = hy - 12 - 62
    tiles(p, ctx, ty)
    top = ty - 12
    sub = "Oldest first  ·  every request a client is still waiting on"
    drawn = open_rows(p, ctx, ctx["opens"], top, 44, "Open by client", sub)
    carry.extend(ctx["opens"][drawn:])

def clients_card(p, ctx, top, h):
    unsure = ctx["needs"].get("unsure") or []
    p.card(M, top - h, CW, h, 14)
    p.text(M + 18, top - 22, "Needs you: confirm the client list", 11.5, "b", INK)
    p.text(M + 18 + p.w("Needs you: confirm the client list", 11.5, "b") + 10, top - 21.5,
           "Built from Supabase, Stripe and your Contacts. Say which of these are really clients.",
           7.4, "r", MUTED)
    if not unsure:
        p.text(M + 28, top - 44, "Every client on the list is confirmed.", 8, "m", TEAL_D)
        return
    rows = int((h - 40) // 11.2)
    show = unsure[:rows] if len(unsure) <= rows else unsure[:rows - 1]
    pitch = min(17.0, max(11.2, (h - 46) / max(len(show), 1)))
    yy = top - 42
    for u in show:
        col = (ctx["by"].get(u["id"], {}) or {}).get("_color") or INDIGO
        p.dot(M + 22, yy + 2.5, 2.4, col)
        nm = fit(u["label"] or u["id"], 150, 7.6, F["sb"])
        p.text(M + 30, yy, nm, 7.6, "sb", INK)
        p.pill(M + 190, yy - 0.6, u.get("confidence") or "low",
               {"high": TEAL, "medium": AMBER}.get(u.get("confidence"), CORAL), 6.2)
        srcs = u.get("source_summary") or ", ".join(s.split(" (")[0] for s in (u.get("sources") or [])[:3]) or "no source"
        extra = (" · no number" if not u.get("phones") else "")
        p.text(M + 250, yy, fit(srcs + extra, M + CW - 18 - (M + 250), 6.9, F["r"]), 6.9, "r", MUTED)
        yy -= pitch
    if len(unsure) > len(show):
        p.text(M + 30, yy, "+%d more in clients.json" % (len(unsure) - len(show)), 7, "m", MUTED)

def done_card(p, ctx, top, h):
    rs = ctx["recent"]
    p.card(M, top - h, CW, h, 14)
    p.text(M + 18, top - 22, "Recently done", 11.5, "b", INK)
    p.text(M + 18 + p.w("Recently done", 11.5, "b") + 10, top - 21.5,
           "Finished in the last 30 days, with what shows it", 7.4, "r", MUTED)
    if not rs:
        p.text(M + 28, top - 44, "Nothing has been marked done in the last 30 days.", 8, "m", MUTED)
        return
    rows = int((h - 40) // 13.5)
    show = rs[:rows] if len(rs) <= rows else rs[:rows - 1]
    pitch = min(19.0, max(13.5, (h - 46) / max(len(show), 1)))
    yy = top - 42
    for r in show:
        col = r["_client"].get("_color") or TEAL
        p.dot(M + 22, yy + 2.5, 2.4, col)
        nm = fit(r["_label"], 140, 7.6, F["sb"])
        p.text(M + 30, yy, nm, 7.6, "sb", INK)
        p.text(M + 174, yy, fit(C.nomoney(r.get("what") or ""), 216, 7.3, F["r"]), 7.3, "r", INK)
        ev = r.get("evidence") or []
        if ev:
            e = ev[0]
            refs = "%s %s" % (e.get("type", "ref"), str(e.get("ref") or e.get("url") or "")[:12])
            if len(ev) > 1: refs += "  +%d" % (len(ev) - 1)
        else:
            refs = ""
        p.text(M + 396, yy, fit(refs or "no reference", 128, 6.9, F["m"]),
               6.9, "m", mix_dark(TEAL, 0.1) if refs else FAINT)
        dn = C.d(r.get("done_on")) or C.d(r.get("updated"))
        p.text(M + CW - 18, yy, dn.strftime("%b %-d") if dn else "—", 6.9, "r", FAINT, "r")
        yy -= pitch
    if len(rs) > len(show):
        p.text(M + 30, yy, "+%d more done this month" % (len(rs) - len(show)), 7, "m", MUTED)

def per_client_card(p, ctx, top, h):
    p.card(M, top - h, CW, h, 14)
    p.text(M + 18, top - 22, "Every client", 11.5, "b", INK)
    p.text(M + 18 + p.w("Every client", 11.5, "b") + 10, top - 21.5,
           "Open, partly done and finished, per client", 7.4, "r", MUTED)
    cs = sorted(ctx["clients"], key=lambda c: (-(ctx["counts"].get(c["id"], {}).get("Open", 0)
                                                + ctx["counts"].get(c["id"], {}).get("Partly done", 0)),
                                               C.client_label(c).lower()))
    ncol = 2; gap = 14
    cw = (CW - 36 - gap) / ncol
    cap = max(1, int((h - 40) // 11.4))
    rows = min(cap, max(1, (len(cs) + ncol - 1) // ncol))
    pitch = min(16.0, max(11.4, (h - 46) / rows))
    yy0 = top - 42
    for i, c in enumerate(cs[: rows * ncol]):
        col_i, row_i = i // rows, i % rows
        x = M + 18 + col_i * (cw + gap); yy = yy0 - row_i * pitch
        s_ = ctx["counts"].get(c["id"], {})
        o, pd, dn = s_.get("Open", 0), s_.get("Partly done", 0), s_.get("Done", 0)
        p.dot(x + 4, yy + 2.5, 2.4, c.get("_color") or GRAY)
        p.text(x + 12, yy, fit(C.client_label(c), cw - 120, 7.4, F["sb"]), 7.4, "sb", INK if o or pd else MUTED)
        bits = []
        if o: bits.append("%d open" % o)
        if pd: bits.append("%d partly" % pd)
        if dn: bits.append("%d done" % dn)
        p.text(x + cw - 4, yy, "  ·  ".join(bits) or "nothing asked", 6.9, "m",
               CORAL_D if o else AMBER if pd else FAINT, "r")
    if len(cs) > rows * ncol:
        p.text(M + 18, top - h + 12, "+%d more clients in clients.json" % (len(cs) - rows * ncol), 6.8, "r", MUTED)

def page_two(p, ctx):
    """The client list to confirm, what shipped lately, and a line per client.

    The three cards are sized by what they hold and then grown to fill the page,
    the one hiding the most rows growing first, so no card sits half empty while
    another is cut short.
    """
    asof = ctx["asof"]
    page_header(p, "Clients and what's finished",
                "The client list to confirm  ·  what shipped lately, with its proof  ·  as of %s"
                % asof.strftime("%b %-d, %Y"))
    top = PH - 86; bottom = 44; gap = 12
    unsure = len(ctx["needs"].get("unsure") or [])
    recent = len(ctx["recent"])
    rows_needed = max(1, (len(ctx["clients"]) + 1) // 2)
    space = top - bottom - 2 * gap
    want = [42 + 11.2 * max(unsure, 1) + 8, 42 + 13.5 * max(recent, 1) + 8, 42 + 11.4 * rows_needed + 10]
    want = [max(58.0, w) for w in want]
    total = sum(want)
    if total > space:                                   # cut the tallest back first
        while sum(want) > space:
            i = want.index(max(want))
            want[i] -= 2
            if want[i] <= 58: break
        want = [max(58.0, w) for w in want]
        while sum(want) > space:
            want = [w * space / sum(want) for w in want]
    else:                                               # grow to fill, the fullest card first
        hidden = [max(unsure - int((want[0] - 42) // 11.2), 0),
                  max(recent - int((want[1] - 42) // 13.5), 0),
                  max(rows_needed - int((want[2] - 42) // 11.4), 0)]
        # a card with rows waiting outside grows first, then the one with most in it
        weight = [h * 4 + n + 1 for h, n in zip(hidden, [unsure, recent, rows_needed])]
        extra = space - total
        want = [w + extra * wt / sum(weight) for w, wt in zip(want, weight)]
    clients_card(p, ctx, top, want[0])
    done_card(p, ctx, top - want[0] - gap, want[1])
    per_client_card(p, ctx, top - want[0] - want[1] - 2 * gap, want[2])

def page_three(p, ctx, carry):
    page_header(p, "More open work", "The rest of the open requests, oldest first  ·  as of %s"
                % ctx["asof"].strftime("%b %-d, %Y"))
    open_rows(p, ctx, carry, PH - 86, 44, "Open by client, continued",
              "Carried over from page 1")

def build(requests_path, clients_path, out, asof, needs_path=None):
    rdoc = json.load(open(requests_path))
    cdoc = json.load(open(clients_path))
    needs = {}
    if needs_path and os.path.exists(needs_path):
        needs = json.load(open(needs_path))
    elif not needs_path:
        import glob
        for f in sorted(glob.glob(os.path.join(C.CW, "runs", "*", "needs.json")), reverse=True):
            try:
                j = json.load(open(f))
            except Exception:
                continue
            if j.get("date") == str(asof): needs = j
            break
    ctx = ctx_from(rdoc, cdoc, needs, asof)
    tmp = out + ".tmp"
    # a throwaway pass first, only to learn whether the open rows need a third page
    probe = []
    pc = rl_canvas.Canvas(tmp + ".probe", pagesize=letter)
    page_one(Pen(pc), ctx, probe)
    pc.save()
    os.remove(tmp + ".probe")
    pages = 3 if probe else 2
    carry = []
    c = rl_canvas.Canvas(tmp, pagesize=letter)
    c.setTitle("Client Work"); c.setAuthor("TaylorURL Client Work")
    p = Pen(c)
    page_one(p, ctx, carry); footer(p, ctx, 1, pages); c.showPage()
    page_two(p, ctx); footer(p, ctx, 2, pages); c.showPage()
    if pages == 3:
        page_three(p, ctx, carry); footer(p, ctx, 3, pages); c.showPage()
    c.save()
    os.replace(tmp, out)
    return {"out": out, "open": len(ctx["opens"]), "partly": len(ctx["partly"]),
            "done_30": len(ctx["done30"]), "clients": len(ctx["clients"]),
            "waiting": len(ctx["waiting"]), "carried": len(carry),
            "pages": 3 if carry else 2}

# The second build() below replaces the one above, so editing the first build() or the page
# functions only it calls changes nothing.
OVERRIDES = os.path.join(HERE, "overrides.json")

def load_overrides(path=OVERRIDES):
    """overrides.json: Trenton's word on an item, above every other judgment.
    {"<request id or todo text>": {"status": "done"|"open", "date": "YYYY-MM-DD", "note": "..."}}
    A bare string ("done") is accepted for the status too."""
    try:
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
    a = argparse.ArgumentParser()
    a.add_argument("--requests", default=C.REQUESTS)
    a.add_argument("--clients", default=C.CLIENTS)
    a.add_argument("--needs", help="needs.json from needs.py: the Needs you panel")
    a.add_argument("--out", default=os.path.join(C.CW, "Client Work.pdf"))
    a.add_argument("--asof")
    args = a.parse_args()
    asof = datetime.date.fromisoformat(args.asof) if args.asof else datetime.date.today()
    print(json.dumps(build(args.requests, args.clients, args.out, asof, args.needs), indent=1))
