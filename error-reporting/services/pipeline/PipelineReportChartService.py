"""The Pipeline Report's two charts: leads by stage and expected starts by month."""
import datetime

from PipelineReportPenService import clip, hexc, mix, mix_dark, phrase_fits, wrap
from PipelineReportStyleConstants import F, FAINT, INDIGO, INK, MUTED, STAGE_COLORS, STAGES, TEAL, TRACK


def months_from(start, n):
    out = []; y, m = start.year, start.month
    for _ in range(n):
        out.append((y, m)); m += 1
        if m > 12: y, m = y + 1, 1
    return out

def chart_stage(p, x, y, w, h, ctx):
    p.card_title(x + 18, y + h - 24, "Leads by stage", "Open leads in each stage today")
    rows = []
    for s in STAGES:
        rows.append((s, sum(1 for l in ctx["leads"] if l["stage"] == s)))
    if ctx["won"]: rows.append(("Won this month", len(ctx["won"])))
    mx = max([v for _, v in rows] + [1])
    top = y + h - 58; bw = w - 36
    rh = min(36, (top - (y + 40)) / len(rows))
    for i, (s, v) in enumerate(rows):
        yy = top - i * rh
        col = STAGE_COLORS.get(s, TEAL)
        p.text(x + 18, yy, s, 8.3, "m", INK)
        p.text(x + 18 + bw, yy, f"{v} lead{'s' if v != 1 else ''}", 8.3, "sb", INK if v else FAINT, "r")
        p.rrect(x + 18, yy - 9.5, bw, 5, 2.5, TRACK)
        if v: p.rrect(x + 18, yy - 9.5, max(5, bw * v / mx), 5, 2.5, col)
    n = len(ctx["leads"]); nst = len({l["stage"] for l in ctx["leads"]})
    foot = f"{n} open lead{'s' if n != 1 else ''} across {nst} stage{'s' if nst != 1 else ''}  \u00b7  {len(ctx['won'])} won this month"
    if not phrase_fits(foot, w - 56, 7.3, F["m"]):
        foot = f"{n} open  \u00b7  {nst} stages  \u00b7  {len(ctx['won'])} won this month"
    foot = clip(foot, w - 56, 7.3, F["m"])
    p.rrect(x + 18, y + 14, w - 36, 22, 8, mix(INDIGO, 0.9))
    p.text(x + 28, y + 21.5, foot, 7.3, "m", mix_dark(INDIGO, 0.2))

def chart_starts(p, x, y, w, h, ctx):
    """How many open leads should get going each month, from their timing."""
    c = p.c
    p.card_title(x + 18, y + h - 24, "Expected starts by month", "When each open lead should get going, from their timing")
    keys = months_from(ctx["asof"], 6)
    rows = {k: [] for k in keys}; later, undated = [], []
    for l in ctx["leads"]:
        st = l.get("expected_start")
        if not st: undated.append(l); continue
        try: k = tuple(int(v) for v in st.split("-")[:2])
        except Exception: undated.append(l); continue
        if k < keys[0]: k = keys[0]
        (rows[k] if k in rows else later).append(l)
    mx = max([len(v) for v in rows.values()] + [1])
    # legend: at most two lines, then "+N"; a second line moves the bars' top down
    names = []
    for k in keys:
        for l in rows[k]:
            if (l["name"], l["_color"]) not in names: names.append((l["name"], l["_color"]))
    legend = []; lx = x + 18; ly = y + h - 50
    for nm, col in names:
        tw = p.w(nm, 6.8, "m")
        if lx + tw + 12 > x + w - 18:
            if ly - 10 < y + h - 62: break
            lx = x + 18; ly -= 10
        legend.append((lx, ly, nm, col)); lx += tw + 20
    left = len(names) - len(legend)
    while left and legend and legend[-1][0] + p.w(legend[-1][2], 6.8, "m") + 20 + p.w(f"+{left + 1}", 6.8, "m") > x + w - 18:
        legend.pop(); left += 1
    base = y + 40; top = y + h - 66 - (10 if any(l[1] < y + h - 50 for l in legend) else 0); ch = top - base
    n = len(keys); slot = (w - 36) / n; bw = slot * 0.56
    c.setStrokeColor(hexc("#C9CEDF")); c.setLineWidth(0.8); c.line(x + 18, base, x + w - 18, base)
    unit = ch / max(mx, 2)
    for i, k in enumerate(keys):
        cx = x + 18 + slot * i + slot / 2
        p.text(cx, base - 12, datetime.date(k[0], k[1], 1).strftime("%b"), 7.6, "m", INK if i else INDIGO, "c")
        ls = rows[k]
        if not ls:
            p.text(cx, base + 5, "0", 6.8, "sb", FAINT, "c"); continue
        yy = base
        for l in ls:
            p.rrect(cx - bw / 2, yy + 1, bw, unit - 3, min(5, bw * 0.25), l["_color"])
            ini = l["name"].split()[0]
            if p.w(ini, 6.8, "b") > bw - 4: ini = "".join(wd[0] for wd in l["name"].split()[:2]).upper()
            if unit >= 16: p.text(cx, yy + unit / 2 - 2.5, ini, 6.8, "b", "#FFFFFF", "c")
            yy += unit
        p.text(cx, yy + 4, str(len(ls)), 7.4, "sb", INK, "c")
    notes = []
    if later: notes.append("Later: " + ", ".join(l["name"] for l in later))
    if undated: notes.append("No start date yet: " + ", ".join(l["name"] for l in undated))
    if notes:
        note = "  \u00b7  ".join(notes)
        if not phrase_fits(note, w - 36, 6.8, F["r"]):
            lines = wrap(note, w - 36, 6.8, F["r"], 2)
            for j, ln in enumerate(lines):
                p.text(x + 18, y + 12 - j * 8, ln, 6.8, "r", MUTED)
        else:
            p.text(x + 18, y + 12, note, 6.8, "r", MUTED)
    for lx, ly, nm, col in legend:
        p.dot(lx + 3, ly + 2.4, 3, col); p.text(lx + 9, ly, nm, 6.8, "m", MUTED)
    if left:
        lx, ly, nm, _ = legend[-1] if legend else (x + 18 - 20, y + h - 50, "", None)
        p.text(lx + p.w(nm, 6.8, "m") + 20, ly, f"+{left}", 6.8, "m", MUTED)
