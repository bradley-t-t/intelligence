"""Page 2 of the Pipeline Report and the pages after it: lead cards, possible new leads and the charts' place."""
from pipelib import nomoney, parse_day
from PipelineReportChartService import chart_stage, chart_starts
from PipelineReportPenService import clip, footer, mix_dark, page_header, sw, wrap
from PipelineReportPhraseUtility import _short_clause, short_contact, short_last_touch, suggestion_label, suggestion_why
from PipelineReportStyleConstants import CW, F, FAINT, GRAY, INDIGO, INK, M, MUTED, PH, STAGE_COLORS


def suggestions_panel(p, ctx, y, h, shown=None, more=0):
    sug = ctx["suggestions"]
    p.card(M, y, CW, h, 14)
    p.text(M + 18, y + h - 22, "Possible new leads", 11, "b", INK)
    sub = "Spotted in Supabase. Not added: say yes to add one, or no to drop it."
    p.text(M + 18 + p.w("Possible new leads", 11, "b") + 10, y + h - 21.5, sub, 7.4, "r", MUTED)
    show = shown if shown is not None else sug
    date_w = 36
    name_w = 250
    why_w = CW - 46 - 28 - 8
    yy = y + h - 38
    bottom = y + 10 + (12 if more else 0)
    for s_ in show:
        label = suggestion_label(s_)
        why = suggestion_why(s_)
        seen = s_.get("first_seen") or ""
        date_s = parse_day(seen).strftime("%b %-d") if seen and parse_day(seen) else ""
        nl = wrap(label, name_w, 7.4, F["sb"], 2)
        yl = wrap(why, why_w, 7, F["r"], 2)
        if date_s:
            p.text(M + CW - 18, yy, date_s, 6.6, "r", FAINT, "r")
        p.dot(M + 21, yy + 2.5, 2, INDIGO)
        for j, ln in enumerate(nl):
            p.text(M + 28, yy - j * 9.4, ln, 7.4, "sb", INK)
        yy -= 9.4 * len(nl)
        for j, ln in enumerate(yl):
            p.text(M + 28, yy - j * 9.4, ln, 7, "r", MUTED)
        yy -= 9.4 * len(yl) + 2
        if yy < bottom:
            break
    if more:
        p.text(M + 28, y + 10, f"+{more} more waiting in leads.json", 7, "m", MUTED)

def suggestion_row_h(s_):
    label = suggestion_label(s_)
    why = suggestion_why(s_)
    nl = wrap(label, 250, 7.4, F["sb"])
    yl = wrap(why, CW - 46 - 28 - 8, 7, F["r"])
    return 9.4 * (len(nl) + len(yl)) + 2

def pack_suggestions(sug, max_h):
    """Fit as many full suggestion rows as will go in max_h, leaving room for '+N more'."""
    if not sug:
        return [], 0, 0
    header = 36
    more_h = 14
    # try to show all, then drop from the end until the block fits
    for n in range(len(sug), 0, -1):
        show = sug[:n]
        more = len(sug) - n
        body = sum(suggestion_row_h(s_) for s_ in show)
        h = header + body + (more_h if more else 0) + 4
        if h <= max_h:
            return show, more, h
    # even one is too tall: still return one
    show, more = sug[:1], max(0, len(sug) - 1)
    h = header + suggestion_row_h(show[0]) + (more_h if more else 0) + 4
    return show, more, h

CARD_FIELDS = [("Referred by", "referred_by"), ("Wants", "wants"), ("Timing", "timing"), ("Last touch", None), ("Next step", "next_step"), ("Contact", None)]

def card_rows(l):
    rows = []
    for lab, key in CARD_FIELDS:
        if key == "timing":
            val = l.get("_timing") or "\u2014"
        elif key:
            val = nomoney(l.get(key) or "") or "\u2014"
        elif lab == "Last touch":
            val = short_last_touch(l) or "\u2014"
        else:
            val = short_contact(l)
        rows.append((lab, val))
    return rows

def card_lines(rows, vw, size, tight):
    """Each field wrapped at size (shorter phrases when tight), and their total height."""
    lh = size + 2.2
    out, total = [], 0
    for lab, val in rows:
        src = val
        if tight and lab in ("Wants", "Last touch", "Next step", "Timing", "Referred by") and len(wrap(val, vw, size, F["r"])) > 3:
            src = _short_clause(val, lo=5, hi=12) or val
        lines = wrap(src, vw, size, F["m"] if lab == "Next step" else F["r"])
        out.append((lab, lines))
        total += lh * len(lines) + 2.6
    return out, total

def card_head(l, kw):
    """The card's name and company lines, and how far below the card's top its fields start."""
    pw_ = sw(l["stage"], 6.6, F["sb"]) + 10
    name_lines = wrap(l["name"], kw - 48 - pw_ - 24, 10, F["b"], 2)
    co_lines = wrap(l.get("_company") or "", kw - 48 - 18, 7.2, F["r"], 2)
    co_top = 44 if len(name_lines) > 1 else 34
    return name_lines, co_lines, max(54, co_top + 8.6 * max(len(co_lines), 1) + 6)

def card_need(l, kw):
    """The card height that shows every field in full at the smallest size."""
    _, _, head = card_head(l, kw)
    _, total = card_lines(card_rows(l), kw - 78 - 16, 6.4, True)
    return head + 10 + total - (6.4 + 2.2)

def lead_card(p, l, x, y, kw, kh):
    p.card(x, y, kw, kh, 14)
    col = l["_color"]
    p.avatar(x + 28, y + kh - 26, 12, l["name"], col)
    sc = STAGE_COLORS.get(l["stage"], GRAY)
    p.pill(x + kw - 16, y + kh - 25, l["stage"], sc, 6.6, align="r")
    name_lines, co_lines, head = card_head(l, kw)
    p.text(x + 48, y + kh - 23, name_lines[0] if name_lines else "", 10, "b", INK)
    co_y = y + kh - 34
    if len(name_lines) > 1:
        p.text(x + 48, y + kh - 34, name_lines[1], 8.5, "b", INK)
        co_y = y + kh - 44
    for j, ln in enumerate(co_lines):
        p.text(x + 48, co_y - j * 8.6, ln, 7.2, "r", MUTED)
    fx = x + 16; vx = x + 78; vw = kw - 78 - 16
    yy = min(y + kh - 54, co_y - 8.6 * max(len(co_lines), 1) - 6)
    bottom = y + 10
    rows = card_rows(l)
    plan = None
    for size in (7.3, 6.8, 6.4):
        lh = size + 2.2
        plan, total = card_lines(rows, vw, size, False)
        if total <= (yy - bottom) + lh: break
        # try shorter phrases before dropping a size
        plan, total = card_lines(rows, vw, size, True)
        if total <= (yy - bottom) + lh: break
    for lab, lines in (plan or []):
        room = int((yy - bottom) / lh) + 1
        if room < 1: break
        if len(lines) > room:
            lines = lines[:room]
            lines[-1] = clip(lines[-1], vw, size, F["m"] if lab == "Next step" else F["r"], cut=True)
        p.text(fx, yy, lab.upper(), 6.2, "b", FAINT)
        for j, ln in enumerate(lines):
            p.text(vx, yy - j * lh, ln, size, "m" if lab == "Next step" else "r", mix_dark(col, 0.1) if lab == "Next step" else INK)
        yy -= lh * len(lines) + 2.6

LEADS_TOP = PH - 86; CARD_GAP = 12

def leads_plan(ctx):
    """Where page 2's cards, suggestions and charts go. Each card gets its full height;
    cards that do not fit go onto later pages."""
    leads = ctx["leads"]; top = LEADS_TOP; g = CARD_GAP
    ncol = 2; nrows = max(1, (len(leads) + ncol - 1) // ncol)
    sug = ctx["suggestions"]
    # Reserve space: charts first (a floor), then as many full suggestion rows as remain.
    chart_min = 165 if nrows <= 2 else 150 if nrows <= 3 else 140
    # Cards need enough height for every field to wrap in full. Estimate a floor per card.
    card_floor = 168 if nrows <= 2 else 150 if nrows <= 3 else 136
    cards_h = nrows * card_floor + (nrows - 1) * g
    rem = top - 44 - chart_min - 14 - cards_h
    show_sug, more_sug, sug_h = ([], 0, 0)
    if sug and rem >= 60:
        show_sug, more_sug, sug_h = pack_suggestions(sug, rem)
    elif sug:
        # give suggestions a little of the chart floor rather than skip them entirely
        show_sug, more_sug, sug_h = pack_suggestions(sug, max(70, rem + 20))
        chart_min = max(140, chart_min - 20)
    avail = top - 44 - chart_min - 14 - (sug_h + 14 if sug_h else 0)
    kh = min(206, (avail - (nrows - 1) * g) / nrows)
    kw = (CW - g) / 2
    need = max([card_need(l, kw) for l in leads] or [0])
    pages = [leads]
    if need > kh:
        # every card whole: page 2 keeps the charts and suggestions and as many rows as fit
        kh = min(need, top - 44)
        nrows = max(0, int((avail + g) // (kh + g)))
        per = max(1, int((top - 44 + g) // (kh + g))) * ncol
        rest = leads[nrows * ncol:]
        pages = [leads[:nrows * ncol]] + [rest[k:k + per] for k in range(0, len(rest), per)]
    chart_h = top - 44 - 14 - nrows * kh - max(nrows - 1, 0) * g - (sug_h + 14 if sug_h else 0)
    return dict(kh=kh, kw=kw, pages=pages, chart_h=chart_h, sug_h=sug_h, show_sug=show_sug, more_sug=more_sug)

def card_grid(p, leads, kh, kw):
    for i, l in enumerate(leads):
        r, cidx = divmod(i, 2)
        lead_card(p, l, M + cidx * (kw + CARD_GAP), LEADS_TOP - (r + 1) * kh - r * CARD_GAP, kw, kh)

def page_leads(p, ctx):
    asof = ctx["asof"]; lp = ctx["plan"]; total = 1 + len(lp["pages"])
    page_header(p, "Leads", f"One card per open lead  \u00b7  leads by stage and expected starts  \u00b7  as of {asof.strftime('%b %-d, %Y')}")
    card_grid(p, lp["pages"][0], lp["kh"], lp["kw"])
    chart_h, sug_h = lp["chart_h"], lp["sug_h"]
    if sug_h:
        suggestions_panel(p, ctx, 44 + chart_h + 14, sug_h, lp["show_sug"], lp["more_sug"])
    cy = 44; hw = (CW - 14) / 2
    p.card(M, cy, hw, chart_h); p.card(M + hw + 14, cy, hw, chart_h)
    chart_stage(p, M, cy, hw, chart_h, ctx)
    chart_starts(p, M + hw + 14, cy, hw, chart_h, ctx)
    for k, leads in enumerate(lp["pages"][1:], start=3):
        footer(p, ctx, k - 1, total); p.c.showPage()
        page_header(p, "Leads, continued", f"One card per open lead  \u00b7  as of {asof.strftime('%b %-d, %Y')}")
        card_grid(p, leads, lp["kh"], lp["kw"])
    footer(p, ctx, total, total)
