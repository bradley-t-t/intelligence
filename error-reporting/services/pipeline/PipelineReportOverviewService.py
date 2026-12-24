"""Page 1 of the Pipeline Report: the totals, the Needs you panel and the Next up list."""
from pipelib import nomoney, parse_day
from PipelineReportPenService import clip, hexc, mix, mix_dark, names_that_fit, phrase_fits, stat_card, wrap
from PipelineReportPhraseUtility import _short_clause
from PipelineReportStyleConstants import (AMBER, BG, CIRCLE_A, CIRCLE_B, CORAL, CORAL_D, CW, F, FAINT, GRAY, INDIGO,
                                          INK, M, MUTED, NAVY, NAVY2, PH, PW, STAGE_COLORS, STAGES, TEAL, TEAL_D)
from reportlab.lib import colors


def due_text(l, asof):
    dd = l["_days"]; due = l["_due"]
    if due is None: return "No date", "", True
    if dd < 0: return "Overdue \u00b7 " + due.strftime("%b %-d"), f"{-dd} day{'s' if dd != -1 else ''} late", True
    if dd == 0: return "Today", "due today", True
    if dd == 1: return "Tomorrow", "in 1 day", True
    return due.strftime("%a, %b %-d"), f"in {dd} days", False

NEED_STYLE = {"due": ("Due today", CORAL), "overdue": ("Overdue", CORAL_D),
              "paid": ("Payment", TEAL_D), "expiring": ("Proposal expiring", AMBER), "routine": ("Routine", GRAY)}

def needs_panel(p, ctx, top):
    """What needs attention today: who, why, and the next step. No reply drafts."""
    items = [i for i in ctx["needs"].get("items", [])]
    health = ctx["needs"].get("health", [])
    x = M; w = CW
    if not items and not health:
        h = 40
        p.card(x, top - h, w, h, 12)
        p.dot(x + 22, top - h / 2, 6, mix(TEAL, 0.82)); p.dot(x + 22, top - h / 2, 2.6, TEAL)
        p.text(x + 36, top - h / 2 - 3.5, "Needs you", 10, "b", INK)
        p.text(x + 36 + p.w("Needs you", 10, "b") + 10, top - h / 2 - 3.2, "Nothing today: no follow-up due, no replies, no payments, no proposal expiring this week.", 7.8, "r", MUTED)
        return top - h
    tx = x + 112; tw = x + w - 18 - tx
    blocks = []
    for it in items:
        nm = it.get("name", "") + ((" \u00b7 " + it["company_short"]) if it.get("company_short") else "")
        why = nomoney(it.get("why") or "")
        step = nomoney(it.get("next_step") or "")
        name_lines = wrap(nm, tw, 8.6, F["sb"], 2)
        why_lines = wrap(why, tw, 7.4, F["r"], 2)
        step_lines = wrap("Next: " + step, tw, 7.2, F["m"]) if step else []
        if len(step_lines) > 2:
            # shorten the next-step phrase rather than cut it off
            step_lines = wrap("Next: " + _short_clause(step, lo=4, hi=12), tw, 7.2, F["m"], 2)
        blocks.append((it, name_lines, why_lines, step_lines))
    def block_h(b):
        it, nl, wl, sl = b
        lines = len(nl) + len(wl) + len(sl)
        return 6 + 9.6 * lines + 4
    budget = 200 - 34 - (14 * len(health) if health else 0)
    shown, used = [], 0
    for b in blocks:
        bh = block_h(b)
        if used + bh > budget and shown: break
        shown.append(b); used += bh
    more = len(blocks) - len(shown)
    h = 34 + used + (14 * len(health) if health else 0) + (12 if more else 0) + 6
    y0 = top - h
    p.card(x, y0, w, h, 14)
    p.text(x + 18, top - 22, "Needs you", 12.5, "b", INK)
    p.text(x + 18 + p.w("Needs you", 12.5, "b") + 10, top - 21.5, "Follow-ups, replies, payments and proposals expiring this week. Tell Sunday what happened to record it.", 7.6, "r", MUTED)
    yy = top - 40
    for it, name_lines, why_lines, step_lines in shown:
        lab, col = NEED_STYLE.get(it["kind"], ("Note", GRAY))
        p.pill(x + 18, yy - 1, lab, col, 6.6, solid=it["kind"] in ("due", "overdue"))
        for j, ln in enumerate(name_lines):
            p.text(tx, yy - j * 9.6, ln, 8.6, "sb", INK)
        yy -= 9.6 * len(name_lines)
        for j, ln in enumerate(why_lines):
            p.text(tx, yy - j * 9.6, ln, 7.4, "r", MUTED)
        yy -= 9.6 * len(why_lines) if why_lines else 0
        for j, ln in enumerate(step_lines):
            p.text(tx, yy - j * 9.6, ln, 7.2, "m", mix_dark(col, 0.1))
        yy -= 9.6 * len(step_lines) if step_lines else 0
        yy -= 4
    if more:
        p.text(tx, yy, f"+{more} more: see each lead's card on {lead_pages(ctx)}.", 7, "m", MUTED); yy -= 12
    for hl in health:
        lines = wrap("Routine: " + hl, w - 36, 6.8, F["r"], 2)
        for j, ln in enumerate(lines):
            p.text(x + 18, yy - j * 10, ln, 6.8, "r", FAINT)
        yy -= 10 * max(len(lines), 1)
    return y0

NEXT_ROW_MIN = 40   # the shortest "Next up" row that still holds a two-line name and company

def page_overview(p, ctx):
    c = p.c; asof = ctx["asof"]
    c.setFillColor(hexc(BG)); c.rect(0, 0, PW, PH, fill=1, stroke=0)
    hx, hy, hw, hh = M, PH - M - 150, CW, 150
    p.rrect(hx, hy, hw, hh, 18, NAVY)
    c.saveState(); pth = c.beginPath(); pth.roundRect(hx, hy, hw, hh, 18); c.clipPath(pth, stroke=0, fill=0)
    for (cx, cy, r, col, a) in ((hx + hw - 40, hy + hh + 10, 120, CIRCLE_A, 0.85), (hx + hw - 150, hy - 40, 95, CIRCLE_B, 0.9)):
        cc = hexc(col); c.setFillColor(colors.Color(cc.red, cc.green, cc.blue, alpha=a)); c.circle(cx, cy, r, fill=1, stroke=0)
    c.restoreState()
    p.text(hx + 24, hy + hh - 30, "TAYLORURL  \u00b7  SALES PIPELINE", 7.8, "sb", "#AEB6E3")
    n = len(ctx["leads"])
    p.text(hx + 24, hy + hh - 50, "Customers in the pipeline", 10, "m", "#DDE2FF")
    p.text(hx + 22, hy + hh - 92, str(n), 40, "xb", "#FFFFFF")
    p.text(hx + 30 + p.w(str(n), 40, "xb"), hy + hh - 92, f"open lead{'s' if n != 1 else ''}", 15, "sb", "#DDE2FF")
    p.text(hx + 24, hy + hh - 110, f"as of {asof.strftime('%A, %b %-d, %Y')}", 8, "r", "#AEB6E3")
    by = [f"{sum(1 for l in ctx['leads'] if l['stage'] == st)} {st}" for st in STAGES if any(l['stage'] == st for l in ctx['leads'])]
    nw = len(ctx["won"])
    stage_line = "  \u00b7  ".join(by + [f"{nw} won this month"])
    stage_w = hw - 250
    if not phrase_fits(stage_line, stage_w, 7.8, F["m"]):
        stage_line = "  \u00b7  ".join(by)  # drop the won clause if tight; it's also a tile
    p.text(hx + 24, hy + 16, clip(stage_line, stage_w, 7.8, F["m"]), 7.8, "m", "#8F98CC")
    px, pw_ = hx + hw - 196, 172; py = hy + hh - 128; ph_ = 108
    p.rrect(px, py, pw_, ph_, 12, NAVY2)
    p.text(px + 14, py + ph_ - 18, "NEXT 7 DAYS", 7, "b", "#AEB6E3")
    rows = (("Follow-ups due", len(ctx["due7"]), "#5EEAD4"), ("Overdue", len(ctx["overdue"]), "#FF9A90" if ctx["overdue"] else "#DDE2FF"),
            ("Proposals expiring", len(ctx["expiring"]), "#FFD38A" if ctx["expiring"] else "#DDE2FF"))
    for i, (lab, val, col) in enumerate(rows):
        yy = py + ph_ - 40 - i * 20
        p.text(px + 14, yy, lab, 8.5, "m", "#DDE2FF")
        p.text(px + pw_ - 14, yy, str(val), 11, "b", col, "r")
    c.setStrokeColor(colors.Color(1, 1, 1, alpha=0.15)); c.setLineWidth(0.6); c.line(px + 14, py + 24, px + pw_ - 14, py + 24)
    nxt = ctx["leads"][0] if ctx["leads"] else None
    if nxt and nxt["_due"]:
        p.text(px + 14, py + 10, "Next", 8, "m", "#DDE2FF")
        nxt_s = f"{nxt['name']} \u00b7 {nxt['_due'].strftime('%a %b %-d')}"
        if not phrase_fits(nxt_s, pw_ - 50, 8.5, F["b"]):
            nxt_s = f"{nxt['name'].split()[0]} \u00b7 {nxt['_due'].strftime('%b %-d')}"
        p.text(px + pw_ - 14, py + 10, clip(nxt_s, pw_ - 50, 8.5, F["b"]), 8.5, "b", "#FFFFFF", "r")

    ky = hy - 12 - 62; gap = 10; kw = (CW - 4 * gap) / 5
    nst = len({l["stage"] for l in ctx["leads"]})
    props = [l for l in ctx["leads"] if l["stage"] == "Proposal out"]
    ov = ctx["overdue"]
    note_w = kw - 22
    tiles = [("Open leads", str(n), INDIGO, f"across {nst} stage{'s' if nst != 1 else ''}" if n else "none open"),
             ("Follow-ups this week", str(len(ctx["due7"])), CORAL_D if ctx["due7"] else INDIGO,
              names_that_fit([l["name"].split()[0] for l in ctx["due7"]], note_w, 6.9, F["r"], "next 7 days")),
             ("Overdue", str(len(ov)), CORAL_D if ov else TEAL_D,
              names_that_fit([l["name"].split()[0] for l in ov], note_w, 6.9, F["r"], "nobody waiting on you")),
             ("Proposals out", str(len(props)), AMBER if props else INDIGO,
              (f"{len(ctx['expiring'])} expiring this week" if ctx["expiring"]
               else names_that_fit([l["name"].split()[0] for l in props], note_w, 6.9, F["r"], "none out"))),
             ("Won this month", str(len(ctx["won"])), TEAL_D,
              names_that_fit([w["name"] for w in ctx["won"]], note_w, 6.9, F["r"], asof.strftime("%B") + " \u00b7 none yet"))]
    for i, (lab, val, col, note) in enumerate(tiles):
        stat_card(p, M + i * (kw + gap), ky, kw, 62, lab, val, col, note, vsize=14)

    top = needs_panel(p, ctx, ky - 12)
    top = top - 12; cb = 44; ch = top - cb
    p.card(M, cb, CW, ch)
    p.card_title(M + 18, top - 22, "Next up", "Every open lead, soonest follow-up first")
    x0 = M + 18
    c_stage = M + 158; c_worth = M + 262; c_last = M + 338; c_due = M + CW - 18
    due_reserve = 78  # room for the right-aligned follow-up pill
    hy_ = top - 50
    p.label(x0 + 34, hy_, "Lead"); p.label(c_stage, hy_, "Stage"); p.label(c_worth, hy_, "Timing")
    p.label(c_last, hy_, "Last touch")
    p.text(c_due, hy_, "FOLLOW-UP", 6.6, "b", FAINT, "r")
    leads = ctx["leads"]; room = hy_ - 14 - cb - 6
    fit = int(room // NEXT_ROW_MIN)
    if len(leads) > fit:                     # keep a line for "+N more"
        fit = max(1, int((room - 12) // NEXT_ROW_MIN))
    more = max(0, len(leads) - fit); leads = leads[:fit]
    nrow = max(len(leads), 1)
    rh = min(88, (room - (12 if more else 0)) / nrow)
    compact = rh < 40
    name_w = c_stage - (x0 + 34) - 10
    timing_w = c_last - c_worth - 8
    lw_ = c_due - due_reserve - c_last
    for i, l in enumerate(leads):
        yc = hy_ - 14 - rh * i - rh / 2          # row centre
        if i % 2 == 0: p.rrect(M + 10, yc - rh / 2 + 2, CW - 20, rh - 4, 10, "#F8F9FD")
        col = l["_color"]
        p.avatar(x0 + 13, yc, 12 if not compact else 9.5, l["name"], col)
        nx = x0 + 34
        timing_lines_max = 3 if rh >= 48 else 2
        touch_lines_max = 3 if rh >= 52 else 2
        nm_lines = wrap(l["name"], name_w, 9.5, F["sb"], 2)
        co_lines = wrap(l.get("_company") or "", name_w, 7.2, F["r"], 2)
        tl = wrap(l.get("_timing") or "Not set", timing_w, 7, F["m"])
        if len(tl) > timing_lines_max:
            tl = wrap(_short_clause(l.get("_timing") or "Not set", lo=3, hi=8), timing_w, 7, F["m"], timing_lines_max)
        lt = l.get("last_touch") or {}
        ld = parse_day(lt.get("date"))
        how_line = (ld.strftime("%b %-d") if ld else "—") + " · " + (lt.get("how") or "")
        if not phrase_fits(how_line, lw_, 7.8, F["sb"]):
            how_line = (ld.strftime("%b %-d") if ld else "—") + ", " + (lt.get("how") or "")
        if not phrase_fits(how_line, lw_, 7.8, F["sb"]):
            how_line = (ld.strftime("%b %-d") if ld else "—")
        how_line = clip(how_line, lw_, 7.8, F["sb"])
        summary = nomoney(lt.get("summary") or "")
        sum_lines = wrap(summary, lw_, 6.9, F["r"]) if summary else []
        if len(sum_lines) > touch_lines_max:
            sum_lines = wrap(_short_clause(summary, lo=4, hi=10), lw_, 6.9, F["r"], touch_lines_max)
        left_blocks = nm_lines + co_lines
        left_h = 9.5 + (8.6 * (len(left_blocks) - 1) if left_blocks else 0)
        ly = yc + left_h / 2 - 9.5
        if nm_lines:
            p.text(nx, ly, nm_lines[0], 9.5, "sb", INK)
            ly -= 10
        for ln in nm_lines[1:]:
            p.text(nx, ly, ln, 8.2, "sb", INK); ly -= 9
        for ln in co_lines:
            p.text(nx, ly, ln, 7.2, "r", MUTED); ly -= 8.6
        sc = STAGE_COLORS.get(l["stage"], GRAY)
        p.pill(c_stage, yc + 1, l["stage"], sc, 6.6)
        for j, ln in enumerate(tl):
            p.text(c_worth, yc + 4.5 * (len(tl) - 1) - 1 - j * 8.6, ln, 7, "m", INK if l.get("timing") else FAINT)
        p.text(c_last, yc + 6, how_line, 7.8, "sb", INK)
        for j, ln in enumerate(sum_lines):
            p.text(c_last, yc - 5 - j * 8.6, ln, 6.9, "r", MUTED)
        lab, sub, hot = due_text(l, asof)
        p.pill(c_due, yc + 2, lab, CORAL if hot else TEAL, 7.2, align="r", solid=hot)
        if sub: p.text(c_due, yc - 11, sub, 6.6, "r", FAINT, "r")
    if more:
        p.text(x0 + 34, hy_ - 14 - rh * nrow - 8, f"+{more} more open lead{'s' if more != 1 else ''} on {lead_pages(ctx)}.", 7, "m", MUTED)
    if not leads:
        p.text(M + CW / 2, cb + ch / 2, "No open leads.", 9, "m", FAINT, "c")

def lead_pages(ctx):
    """'page 2', or 'pages 2-N' when the cards flow onto more pages."""
    n = 1 + len(ctx["plan"]["pages"])
    return "page 2" if n == 2 else "pages 2-%d" % n
