"""The Pipeline Report's wording: a lead's or a suggestion's facts as short phrases, with no money in them."""
import datetime
import re

from pipelib import nomoney, parse_day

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
