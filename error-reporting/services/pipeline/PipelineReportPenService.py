"""Draws on a report's PDF canvas: text measured and wrapped to fit, cards, pills and the page furniture."""
import os
import re

from pipelib import nomoney
from PipelineReportStyleConstants import BG, CARD, F, FAINT, FONT_DIR, INDIGO, INK, M, MUTED, NAVY, PH, PW, _files
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfbase.ttfonts import TTFont

for k, fn in _files.items():
    pdfmetrics.registerFont(TTFont(F[k], os.path.join(FONT_DIR, fn)))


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
