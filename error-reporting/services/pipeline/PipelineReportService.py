#!/usr/bin/env python3
"""Pipeline Report.pdf from ~/pipeline/leads.json; text that will not fit is shortened, never an error.
Usage: build_report.py [--leads leads.json] [--out "Pipeline Report.pdf"] [--asof YYYY-MM-DD]"""
import sys, argparse, calendar, datetime, json, os, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pipelib import nomoney, parse_day

from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfbase.pdfmetrics import stringWidth

HERE = os.path.dirname(os.path.abspath(__file__))
FONT_DIR = os.path.join(HERE, "fonts")
F = {"r": "Inter", "m": "Inter-Medium", "sb": "Inter-SemiBold", "b": "Inter-Bold", "xb": "Inter-ExtraBold"}
_files = {"r": "Inter-Regular.ttf", "m": "Inter-Medium.ttf", "sb": "Inter-SemiBold.ttf", "b": "Inter-Bold.ttf", "xb": "Inter-ExtraBold.ttf"}
for k, fn in _files.items():
    pdfmetrics.registerFont(TTFont(F[k], os.path.join(FONT_DIR, fn)))

INK = "#0E1530"; NAVY = "#111B47"; NAVY2 = "#1E2A6B"; MUTED = "#6B7393"; FAINT = "#A3A9C2"
BG = "#F4F6FB"; CARD = "#FFFFFF"; TRACK = "#EEF1F7"
INDIGO = "#5B5BF0"; TEAL = "#12B8A6"; TEAL_D = "#0A8F82"; CORAL = "#FF6B5E"; CORAL_D = "#E24A3D"
AMBER = "#F5A623"; BLUE = "#38A3F5"; PURPLE = "#9B6BF2"; GRAY = "#B6BBD0"
CIRCLE_A = "#393EA3"; CIRCLE_B = "#113D5B"
LEAD_COLORS = [INDIGO, TEAL, CORAL, AMBER, BLUE, PURPLE]
STAGES = ["New", "Talking", "Proposal out", "Waiting on timing"]
STAGE_COLORS = {"New": BLUE, "Talking": INDIGO, "Proposal out": AMBER, "Waiting on timing": PURPLE,
                "Won": TEAL, "Lost": GRAY}

PW, PH = letter
M = 36
CW = PW - 2 * M

def hexc(h): return colors.HexColor(h)

def mix(h, t):
    h = h.lstrip("#"); r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    r, g, b = (round(v + (255 - v) * t) for v in (r, g, b))
    return f"#{r:02X}{g:02X}{b:02X}"

def mix_dark(h, t=0.28):
    h = h.lstrip("#"); r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    r, g, b = (round(v * (1 - t)) for v in (r, g, b))
    return f"#{r:02X}{g:02X}{b:02X}"

ELL = "\u2026"

def sw(text, size, font):
    return stringWidth(text or "", font, size)

def clip(text, width, size, font, cut=False):
    """Text that fits width, ending in an ellipsis when some of it was cut (or cut is set)."""
    text = text or ""
    if not cut and sw(text, size, font) <= width:
        return text
    while text and sw(text.rstrip() + ELL, size, font) > width:
        text = text[:-1]
    return text.rstrip() + ELL

def wrap(text, width, size, font, max_lines=None):
    """Word-wrap to width, breaking a word wider than the column. Past max_lines,
    the last kept line ends in an ellipsis."""
    text = text or ""
    if not text:
        return []
    words = text.split()
    lines, cur = [], ""
    def flush():
        nonlocal cur
        if cur:
            lines.append(cur); cur = ""
    def pieces_of(w):
        if sw(w, size, font) <= width:
            return [w]
        parts, buf = [], ""
        for ch in w:
            t = buf + ch
            if sw(t, size, font) <= width:
                buf = t
            else:
                if buf: parts.append(buf)
                buf = ch
        if buf: parts.append(buf)
        return parts or [w]
    for w in words:
        for piece in pieces_of(w):
            t = (cur + " " + piece).strip()
            if sw(t, size, font) <= width:
                cur = t
            else:
                flush(); cur = piece
    flush()
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = clip(lines[-1], width, size, font, cut=True)
    return lines

def phrase_fits(text, width, size, font):
    return sw(text or "", size, font) <= width + 0.05

def names_that_fit(names, width, size, font, empty=""):
    """As many names as will fit in full, then '+N' if some are left off."""
    names = [n for n in names if n]
    if not names:
        return empty
    for k in range(len(names), 0, -1):
        s = ", ".join(names[:k]) + (f" +{len(names) - k}" if k < len(names) else "")
        if phrase_fits(s, width, size, font):
            return s
    return f"{len(names)}"

_UNKNOWN = re.compile(r"^(?:n/?a|unknown|not known yet|unnamed|\?|-|—|\u2014)?$", re.I)
_SUFFIX = re.compile(r"[,\s]+(llc|l\.l\.c\.|inc\.?|incorporated|co\.?|corp\.?|company|ltd\.?|pllc|p\.c\.|pc)\.?$", re.I)
_REFERRAL = re.compile(r"^(?:unnamed\s+)?referral from\s+(.+)$", re.I)
_OF_PLACE = re.compile(r"^(.+?)\s+of\s+.+$")

def _blank(s):
    return not (s or "").strip() or bool(_UNKNOWN.match((s or "").strip()))

def clean_company(s):
    s = (s or "").strip()
    s = s.split("(")[0].strip()
    s = _SUFFIX.sub("", s).strip(" ,;-")
    if _blank(s):
        return ""
    if len(s) > 28:
        m = _OF_PLACE.match(s)
        if m:
            s = m.group(1).strip()
    return s

def suggestion_label(s):
    if (s.get("label") or "").strip() and not _blank(s.get("label")):
        return s["label"].strip()
    name = (s.get("name") or "").strip()
    company = clean_company(s.get("company") or "")
    m = _REFERRAL.match(name)
    if m:
        return "Referral from " + m.group(1).strip()
    if _blank(name):
        return company or "Unnamed"
    if not company or company.lower() in name.lower():
        return name
    return f"{name} \u00b7 {company}"

def _short_clause(text, lo=6, hi=10):
    """A complete short phrase, never cut off mid-thought."""
    text = nomoney(text or "")
    text = re.sub(r"\s+", " ", text).strip().rstrip(".")
    if not text:
        return ""
    words = text.split()
    if len(words) <= hi:
        return text
    sent = re.split(r"(?<=[.!?])\s+", text)[0].strip().rstrip(".")
    if lo <= len(sent.split()) <= hi + 2:
        return sent
    # Grow on semicolons; a bare comma often splits too early ("Nov 11, text").
    parts = [part.strip() for part in re.split(r";\s+", text) if part.strip()]
    acc = parts[0]
    for part in parts[1:]:
        cand = acc + "; " + part
        if len(cand.split()) <= hi + 2:
            acc = cand
        else:
            break
    if lo <= len(acc.split()) <= hi + 2:
        return acc
    if ":" in acc:
        left = acc.split(":", 1)[0].strip()
        if lo <= len(left.split()) <= hi + 2:
            return left
    w = words[:hi]
    hang = set("a an the to for and or of on in at as by with from after before "
               "he she they it his her their its said than then".split())
    while len(w) > lo and w[-1].lower().strip(".,;:!?") in hang:
        w.pop()
    return " ".join(w)

def suggestion_why(s):
    if (s.get("why_short") or "").strip():
        return _short_clause(s["why_short"], lo=1, hi=12)
    why = nomoney(s.get("why") or "")
    m = re.search(r"replied to (?:the )?.+?\bon\s+(\w+ \d+).+never logged", why, re.I)
    if m:
        return "Replied %s, never logged" % m.group(1)
    m = re.search(r"wrote in\b.+\bon\s+(\w+ \d+).+never (?:logged|worked)", why, re.I)
    if m:
        return "Wrote in %s, never logged" % m.group(1)
    if re.search(r"/start|start form", why, re.I):
        return "Came through the start form, still open"
    if re.search(r"QR pay|membership", why, re.I):
        m = re.search(r"\bon\s+(\w+ \d+)", why)
        when = (" " + m.group(1)) if m else ""
        return "Asked%s for a QR pay sign" % when
    if re.search(r"referr", why, re.I):
        return "Referral, expected to call"
    return _short_clause(why)

def display_company(l):
    return (l.get("company_short") or "").strip() or clean_company(l.get("company") or "") or (l.get("company") or "")

def short_timing(l):
    t = nomoney((l.get("timing") or "").strip())
    if not t:
        return "Not set"
    if len(t.split()) <= 10:
        return t
    start = l.get("expected_start") or ""
    try:
        y, m = [int(x) for x in start.split("-")[:2]]
        month = datetime.date(y, m, 1).strftime("%B %Y")
    except Exception:
        month = ""
    if re.search(r"army corps|delay", t, re.I) and month:
        return "Army Corps delays; start " + month
    if month:
        return month
    return _short_clause(t)

def short_last_touch(l):
    lt = l.get("last_touch") or {}
    ld = parse_day(lt.get("date"))
    how = (lt.get("how") or "").strip()
    head = ((ld.strftime("%b %-d") if ld else "") + ((", " + how) if how else "")).strip(", ")
    summary = _short_clause(nomoney(lt.get("summary") or ""), lo=4, hi=14)
    if head and summary:
        return head + ": " + summary
    return head or summary or "\u2014"

def short_contact(l):
    phones = []
    for ph in l.get("phones") or []:
        num = (ph.get("number") or "").strip()
        if num:
            phones.append(num)
    emails = [e for e in (l.get("emails") or []) if e]
    parts = phones[:3] + emails[:1]
    return "  \u00b7  ".join(parts) or "\u2014"

class Pen:
    def __init__(self, c): self.c = c
    def text(self, x, y, s, size=9, font="r", color=INK, align="l"):
        s = "" if s is None else str(s)
        if "$" in s or "dollar" in s.lower(): s = nomoney(s).replace("$", "")   # no money on the page, ever
        c = self.c; c.setFont(F[font], size); c.setFillColor(hexc(color))
        {"l": c.drawString, "r": c.drawRightString, "c": c.drawCentredString}[align](x, y, s)
    def w(self, s, size, font="r"): return stringWidth(s, F[font], size)
    def rrect(self, x, y, w, h, r, fill, stroke=None, sw=0.6):
        c = self.c; c.setFillColor(hexc(fill))
        if stroke: c.setStrokeColor(hexc(stroke)); c.setLineWidth(sw)
        c.roundRect(x, y, w, h, min(r, h / 2, w / 2), fill=1, stroke=1 if stroke else 0)
    def card(self, x, y, w, h, r=14, fill=CARD):
        for i, a in enumerate((0.035, 0.03, 0.025)):
            self.c.setFillColor(colors.Color(0.07, 0.1, 0.28, alpha=a))
            self.c.roundRect(x - 0.5 - i * 0.3, y - 1.5 - i * 0.9, w + 1 + i * 0.6, h + 1, r + 1, fill=1, stroke=0)
        self.rrect(x, y, w, h, r, fill)
    def pill(self, x, y, s, color, size=6.8, align="l", solid=False):
        tw = self.w(s, size, "sb"); pw, ph = tw + 10, size + 5.5
        if align == "r": x -= pw
        self.rrect(x, y - 2.2, pw, ph, ph / 2, color if solid else mix(color, 0.86))
        self.text(x + 5, y + 0.4, s, size, "sb", "#FFFFFF" if solid else mix_dark(color))
        return pw
    def dot(self, x, y, r, color):
        self.c.setFillColor(hexc(color)); self.c.circle(x, y, r, fill=1, stroke=0)
    def card_title(self, x, y, title, sub=None):
        self.text(x, y, title, 11.5, "b", INK)
        if sub: self.text(x, y - 13, sub, 7.8, "r", MUTED)
    def avatar(self, x, y, r, name, color):
        self.dot(x, y, r, mix(color, 0.82))
        ini = "".join(w[0] for w in re.sub(r"[^A-Za-z ]", " ", name).split()[:2]).upper() or "?"
        self.text(x, y - r * 0.36, ini, r * 0.82, "b", mix_dark(color), "c")
    def label(self, x, y, s, color=FAINT, size=6.6):
        self.text(x, y, s.upper(), size, "b", color)


def months_from(start, n):
    out = []; y, m = start.year, start.month
    for _ in range(n):
        out.append((y, m)); m += 1
        if m > 12: y, m = y + 1, 1
    return out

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

def footer(p, ctx, page, total):
    p.text(M, 22, "TaylorURL Pipeline", 7, "m", FAINT)
    p.text(PW / 2, 22, f"Generated {ctx['asof'].strftime('%b %-d, %Y')} from Supabase, Stripe and Pi sessions", 7, "r", FAINT, "c")
    p.text(PW - M, 22, f"{page} / {total}", 7, "m", FAINT, "r")

def page_header(p, title, sub):
    p.c.setFillColor(hexc(BG)); p.c.rect(0, 0, PW, PH, fill=1, stroke=0)
    p.text(M, PH - 50, title, 20, "xb", INK)
    p.text(M, PH - 66, sub, 8.5, "r", MUTED)
    p.rrect(PW - M - 72, PH - 56, 72, 18, 9, NAVY)
    p.text(PW - M - 36, PH - 50.5, "PIPELINE", 7, "b", "#FFFFFF", "c")

def stat_card(p, x, y, w, h, label, value, color, note=None, vsize=15.5):
    p.card(x, y, w, h, 12)
    p.dot(x + 18, y + h - 19, 6, mix(color, 0.82)); p.dot(x + 18, y + h - 19, 2.6, color)
    ls = 7.8
    while ls > 5.9 and p.w(label, ls, "sb") > w - 38: ls -= 0.1
    p.text(x + 30, y + h - 22, clip(label, w - 38, ls, F["sb"]), ls, "sb", MUTED)
    p.text(x + 14, y + h - (46 if h >= 70 else 40), clip(str(value), w - 24, vsize, F["b"]), vsize, "b", color if color != INDIGO else INK)
    if note:
        note_s = clip(note, w - 22, 6.9, F["r"])
        p.text(x + 14, y + (12 if h >= 70 else 9), note_s, 6.9, "r", MUTED)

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

def lead_pages(ctx):
    """'page 2', or 'pages 2-N' when the cards flow onto more pages."""
    n = 1 + len(ctx["plan"]["pages"])
    return "page 2" if n == 2 else "pages 2-%d" % n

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
