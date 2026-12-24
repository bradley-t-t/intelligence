#!/usr/bin/env python3
"""Build a one-page TaylorURL proposal sheet as a PDF.

Reads a JSON spec, lays it out on the sheet, prints it to PDF with Chrome, and
refuses the result unless it is exactly one page. The totals are worked out
here from the prices, never typed in, so the sheet cannot disagree with itself.

    build.py <spec.json> --save-sql
    build.py <spec.json> [--key <key>] [--pay-base <url>] [--out <file.pdf>] [--no-open]
    build.py --past <rows.json>

The spec:

    {
      "client": "Acme Repair and Supply Inc.",
      "short": "Acme",
      "date": "November 2, 2026",
      "items": [
        {"name": "Website Design", "price": 2500, "per": "once"},
        {"name": "Inventory SaaS", "price": 0}
      ]
    }

The Monthly Fee is not in the spec. It closes the services on every sheet by
itself, at MONTHLY_FEE below, and counts in the totals; `monthly_fee` changes
its price for one sheet, `"monthly_fee": null` leaves it off a sheet that sells
no site to host, and a spec that lists it as an item is refused.

`extra` puts a short line under a price's billing, and `totals_note` one under
the totals, for something a price leaves out.

`per` is once, month, quarter or year. A service is its name and price and
nothing more: there is no line of description under it, and a spec that
carries a `note` is refused. The optional add-ons are the same on
every proposal, so they live in ADDONS below rather than in the spec, and a
spec that brings its own is refused. `exclude` lists add-ons by name to leave
off this one sheet, `addon_prices` ({"AI Integration": 100}) gives one a
different price on this one sheet, and an add-on that is already priced among
the services is left off by itself. `optional` lists services offered on this
sheet only as add-ons, shaped like items, and prints them above the fixed
ones. They all stay out of the totals.

Every line carries what a typical agency would charge for it, printed in the
"Agency est." column, and the services' estimates are totalled beside the
sheet's own totals. The fixed lines carry theirs; a service takes its estimate
from AGENCY by name, or from `agency` (and `agency_setup`, a one-time setup an
agency adds) on the item, in the item's own billing. A line with no estimate
is refused. The prices are good
for one month from the day the sheet is built, and the foot of the page says
until when; `generated` (YYYY-MM-DD) backdates that day. `date` defaults to
the day it was built. The PDF lands at ~/Documents/Proposals/<short>
Proposal.pdf, replacing an earlier one for the same client, unless --out names
another file, and is opened on the Mac unless --no-open is given. A PNG of the
page is written next to the temp HTML and its path printed, so the page can be
looked at before it is handed over.

Every sheet is also a profile on taylorurl.com, which is what the QR code on
it opens: a page with the same lines, the add-ons as boxes to tick, and a Pay
button to Stripe. `--save-sql` prints the one SQL statement that saves the
sheet as that profile (run it through the Supabase connection, project
gujgtjqqurildqurpffh); it answers with the profile's key, the same key for the
same `short` every time, so a rebuilt sheet keeps its link. `--key` then
builds the sheet with the QR code and a clickable link to
<pay-base>/pay?p=<key>, but only once that page answers: a sheet is never
printed pointing at a page that is not there. `reopen: true` in the spec opens
a paid profile for a new sale; without it a paid profile stays paid.
"""

import collections
import datetime
import difflib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import secrets
import tempfile
import urllib.request

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
ASSETS = os.path.abspath(ASSETS)
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PER_LABEL = {"once": "one time", "month": "per month", "quarter": "per quarter", "year": "per year"}
PER_YEAR = {"once": 0, "month": 12, "quarter": 4, "year": 1}
BILLING = {"once": "One time", "month": "Monthly", "quarter": "Quarterly", "year": "Yearly"}
CONTACT = "TaylorURL LLC · (936) 391-1956 · taylorurl.com"
PAY_BASE = "https://www.taylorurl.com"
QR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qr", "qr.mjs")

# The fee every client pays to keep the site running, last of the services on
# every sheet. It covers the costs of running the site, so the line says so.
MONTHLY_FEE = {"name": "Monthly Fee", "price": 250, "per": "month",
               "extra": "Hosting, domain and maintenance", "agency": 300}

# The optional add-ons, fixed across every proposal: the same seven, at the same
# prices, in the same order. Change them here and every sheet after follows;
# `addon_prices` in a spec reprices one for that sheet only.
ADDONS = [
    {"name": "Google / Facebook Ads Setup & Management", "price": 1000, "per": "quarter",
     "extra": "Not counting ad spend", "agency": 2250},
    {"name": "Company Email Management & Spam Filtering", "price": 25, "per": "month", "agency": 60},
    {"name": "Cold Outreach", "price": 25, "per": "month", "agency": 1500},
    {"name": "Email Marketing", "price": 25, "per": "month", "agency": 1000},
    {"name": "Lead Generation", "price": 25, "per": "month", "agency": 1000},
    {"name": "AI Integration", "price": 25, "per": "month", "extra": "Not counting AI usage",
     "agency": 150, "agency_setup": 4000},
    {"name": "Mobile App", "price": 5000, "per": "once",
     "extra": "iOS and Android development, with a 90-day turnaround for App Store and Play Store review",
     "agency": 25000},
]

# What a typical US agency charges for the services that come up in the ask,
# printed beside my price as "Agency est." Each is the low end of the range
# published 2026 agency pricing gives, so a client who checks finds the same
# or more. Keyed by the service's name in lower case, with its own billing; a
# line billed another way is converted when both are recurring. A service
# missing here is looked up and added before the sheet is built, or given as
# `agency` in the spec for that sheet alone.
AGENCY = {
    "website design": {"agency": 5000, "per": "once"},
    "website redesign": {"agency": 5000, "per": "once"},
    "logo design": {"agency": 1000, "per": "once"},
    "seo": {"agency": 500, "per": "month"},
    "inventory saas": {"agency": 30000, "per": "once"},
    "digital design & marketing retainer": {"agency": 1000, "per": "month"},
}

if any(a in ("--help", "-h", "help") for a in sys.argv[1:]):
    sys.stdout.write(__doc__)
    raise SystemExit(0)


def die(msg):
    sys.stderr.write(f"REFUSE: {msg}\n")
    raise SystemExit(1)


def money(n):
    if n is None:
        return "Quoted"
    if float(n).is_integer():
        return f"${int(n):,}"
    return f"${n:,.2f}"


def month_later(d):
    """The same day a month on, or the last day of that month when it is shorter."""
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    last = (datetime.date(y + (m == 12), m % 12 + 1, 1) - datetime.timedelta(days=1)).day
    return datetime.date(y, m, min(d.day, last))


def long_date(d):
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def generated(spec):
    g = spec.get("generated")
    return datetime.date.fromisoformat(g) if g else datetime.date.today()


def esc(s):
    return html.escape(str(s or ""))


def args():
    a = sys.argv[1:]
    if not a:
        die("no spec given; run with --help")
    opts = {"out": None, "key": None, "pay_base": PAY_BASE}
    for flag, name in (("--out", "out"), ("--key", "key"), ("--pay-base", "pay_base")):
        if flag in a:
            i = a.index(flag)
            if i + 1 >= len(a):
                die(f"{flag} needs a value")
            opts[name] = a[i + 1]
            del a[i:i + 2]
    if opts["out"]:
        opts["out"] = os.path.expanduser(opts["out"])
    if opts["key"] and not re.fullmatch(r"[A-Za-z0-9_-]{24}", opts["key"]):
        die("--key takes the 24-character key proposal_save answered with")
    opts["pay_base"] = opts["pay_base"].rstrip("/")
    opts["show"] = "--no-open" not in a
    opts["save_sql"] = "--save-sql" in a
    a = [x for x in a if x not in ("--no-open", "--save-sql")]
    if not a:
        die("no spec given; run with --help")
    return a[0], opts


def check(spec):
    for key in ("client", "short"):
        if not spec.get(key):
            die(f"spec has no {key}")
    if not isinstance(spec.get("items"), list):
        die("spec has no items list")
    if any(it.get("name", "").lower() == MONTHLY_FEE["name"].lower() for it in spec["items"]):
        die("the Monthly Fee is added by itself; take it out of items and use monthly_fee to change its price")
    if spec.get("monthly_fee") is not None and not isinstance(spec["monthly_fee"], (int, float)):
        die("monthly_fee has to be a number, or null to leave it off")
    for it in spec["items"]:
        if not it.get("name"):
            die("an item has no name")
        if not isinstance(it.get("price"), (int, float)):
            die(f"{it['name']} has no price; ask for it rather than guessing")
        if it.get("per", "once") not in PER_LABEL:
            die(f"{it['name']} has per={it.get('per')!r}; use once, month, quarter or year")
    if any("note" in it for it in spec["items"]):
        die("services carry no description line; take note out of the spec")
    if "addons" in spec:
        die("the add-ons are fixed on every proposal; take addons out of the spec")
    if not isinstance(spec.get("optional", []), list):
        die("optional is a list of services, shaped like items")
    for it in spec.get("optional", []):
        if not it.get("name"):
            die("an optional service has no name")
        if not isinstance(it.get("price"), (int, float)) or isinstance(it.get("price"), bool):
            die(f"{it['name']} has no price; ask for it rather than guessing")
        if it.get("per", "once") not in PER_LABEL:
            die(f"{it['name']} has per={it.get('per')!r}; use once, month, quarter or year")
        if "note" in it:
            die("services carry no description line; take note out of the spec")
    for it in spec["items"] + spec.get("optional", []):
        for field in ("agency", "agency_setup"):
            if field in it and (not isinstance(it[field], (int, float)) or isinstance(it[field], bool) or it[field] < 0):
                die(f"{it['name']} has {field}={it[field]!r}; it has to be a price in dollars")
    taken = [it["name"].lower() for it in spec["items"] + spec.get("optional", [])]
    if len(set(taken)) != len(taken) or MONTHLY_FEE["name"].lower() in taken:
        die("a service is named twice across items, optional and the Monthly Fee")
    known = {ad["name"].lower() for ad in ADDONS}
    for name in spec.get("exclude", []):
        if name.lower() not in known:
            die(f"no add-on is called {name!r}; exclude takes one of: " + ", ".join(ad["name"] for ad in ADDONS))
    prices = spec.get("addon_prices", {})
    if not isinstance(prices, dict):
        die("addon_prices maps an add-on's name to its price on this sheet")
    for name, price in prices.items():
        if name.lower() not in known:
            die(f"no add-on is called {name!r}; addon_prices takes one of: " + ", ".join(ad["name"] for ad in ADDONS))
        if not isinstance(price, (int, float)) or isinstance(price, bool) or price < 0:
            die(f"addon_prices gives {name} {price!r}; it has to be a price in dollars")
    if "reopen" in spec and not isinstance(spec["reopen"], bool):
        die("reopen is true or false")
    if not slug(spec["short"]):
        die(f"short {spec['short']!r} has no letters or digits to name the profile by")


def slug(short):
    """The profile's name in the database: `XYZ` is `xyz`, `Smith & Sons` is `smith-sons`."""
    return re.sub(r"[^a-z0-9]+", "-", str(short).lower()).strip("-")


def save_sql(spec):
    """The statement that saves this sheet as the client's profile, and answers its key.

    Dollar-quoted under a tag nothing in the sheet can contain, so a name with
    an apostrophe or a quote in it goes in as written.
    """
    made = generated(spec)
    body = json.dumps(spec) + json.dumps(services(spec)) + json.dumps(addons(spec)) + spec["client"]
    tag = "$p" + secrets.token_hex(4) + "$"
    while tag in body:
        tag = "$p" + secrets.token_hex(4) + "$"
    q = lambda text: f"{tag}{text}{tag}"
    return (
        "select key, status, created from public.proposal_save(\n"
        f"  p_slug => '{slug(spec['short'])}',\n"
        f"  p_client => {q(spec['client'])},\n"
        f"  p_spec => {q(json.dumps(spec))}::jsonb,\n"
        f"  p_items => {q(json.dumps(services(spec)))}::jsonb,\n"
        f"  p_addons => {q(json.dumps(addons(spec)))}::jsonb,\n"
        f"  p_generated => '{made.isoformat()}',\n"
        f"  p_good_until => '{month_later(made).isoformat()}',\n"
        f"  p_reopen => {'true' if spec.get('reopen') else 'false'}\n"
        ");"
    )


def pay_url(base, key):
    return f"{base}/pay?p={key}"


def pay_live(base, key):
    """Whether the pay page answers for this key, which is the only time a sheet may point at it."""
    try:
        with urllib.request.urlopen(f"{base}/api/proposal?p={key}", timeout=10) as r:
            return r.status == 200 and json.load(r).get("client") is not None
    except Exception:
        return False


def qr_svg(text):
    node = shutil.which("node")
    if not node:
        die("node is needed to draw the QR code")
    r = subprocess.run([node, QR_SCRIPT, text], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.startswith("<svg"):
        die(f"the QR code could not be drawn: {r.stderr.strip()}")
    return r.stdout


def estimated(it):
    """The line with what a typical agency charges for it, in the line's own billing."""
    if "agency" in it:
        return it
    known = AGENCY.get(it["name"].lower())
    if not known:
        die(f"no agency estimate for {it['name']}; look up what a typical US agency charges, "
            "add it to AGENCY in this script and the skill, or give it as agency in the spec")
    per = it.get("per", "once")
    price = known["agency"]
    if known["per"] != per:
        if "once" in (per, known["per"]):
            die(f"the agency estimate for {it['name']} is billed {known['per']}, not {per}; "
                "give it as agency in the spec")
        price = round(price * PER_YEAR[known["per"]] / PER_YEAR[per], 2)
    line = dict(it, agency=price)
    if known.get("agency_setup"):
        line["agency_setup"] = known["agency_setup"]
    return line


def services(spec):
    """The services as priced in the ask, closed by the Monthly Fee unless the sheet leaves it off."""
    items = [estimated(it) for it in spec["items"]]
    if "monthly_fee" in spec and spec["monthly_fee"] is None:
        return items
    return items + [dict(MONTHLY_FEE, price=spec.get("monthly_fee", MONTHLY_FEE["price"]))]


def addons(spec):
    """This sheet's own optional services, then the fixed add-ons, less the ones
    excluded or already offered above, at this sheet's prices."""
    own = [estimated(dict(it, per=it.get("per", "once"))) for it in spec.get("optional", [])]
    skip = ({n.lower() for n in spec.get("exclude", [])}
            | {it["name"].lower() for it in spec["items"] + own})
    prices = {n.lower(): p for n, p in spec.get("addon_prices", {}).items()}
    return own + [dict(ad, price=prices.get(ad["name"].lower(), ad["price"]))
                  for ad in ADDONS if ad["name"].lower() not in skip]


def totals(items):
    once = sum(it["price"] for it in items if it.get("per", "once") == "once")
    yearly = sum(it["price"] * PER_YEAR[it["per"]] for it in items if it.get("per", "once") != "once")
    if yearly and once:
        return [("First year", once + yearly), ("Each year after", yearly)]
    if yearly:
        return [("Per year", yearly)]
    return [("Total", once)]


def agency_lines(items):
    """The same services at what a typical agency charges, its setups as one-time lines."""
    setups = sum(it.get("agency_setup", 0) for it in items)
    return ([dict(it, price=it["agency"]) for it in items]
            + ([{"price": setups, "per": "once"}] if setups else []))


def agency_totals(items):
    """What a typical agency would charge for the same services, totalled like the sheet."""
    return totals(agency_lines(items))


def years(items):
    """The first year and each year after, whatever shape the totals take."""
    once = sum(it["price"] for it in items if it.get("per", "once") == "once")
    yearly = sum(it["price"] * PER_YEAR[it["per"]] for it in items if it.get("per", "once") != "once")
    return once + yearly, yearly


def savings(items):
    """What going with me saves against a typical agency: the first year, then each year after."""
    ours, theirs = years(items), years(agency_lines(items))
    return theirs[0] - ours[0], theirs[1] - ours[1]


def saving_line(items):
    """The sentence under the totals that says what they save, or nothing when they save nothing."""
    first, after = savings(items)
    if first > 0 and after > 0:
        saved = f"<b>{money(first)}</b> the first year and <b>{money(after)}</b> every year after"
    elif first > 0:
        saved = f"<b>{money(first)}</b> the first year"
    elif after > 0:
        saved = f"<b>{money(after)}</b> every year after the first"
    else:
        return ""
    return f"With TaylorURL you save {saved}, compared with a typical agency."


def billing(it):
    """What the billing column says: how often, or that it costs nothing."""
    if it.get("price") is None:
        return ""
    if it["price"] == 0:
        return "No charge"
    return BILLING[it.get("per", "once")]


def line(it, cls="row"):
    extra = f'<small>{esc(it["extra"])}</small>' if it.get("extra") else ""
    quoted = it.get("price") is None
    price = '<span class="quoted">Quoted</span>' if quoted else money(it["price"])
    setup = f'<small>+ {money(it["agency_setup"])} setup</small>' if it.get("agency_setup") else ""
    return (
        f'<div class="{cls}"><div><h3>{esc(it["name"])}</h3></div>'
        f'<div class="bill">{billing(it)}{extra}</div>'
        f'<div class="vs">{money(it["agency"])}{setup}</div>'
        f'<div class="amt">{price}</div></div>'
    )


def page(spec, pay=None):
    rows = "".join(line(it) for it in services(spec))
    scan = (
        f'<a class="pay" href="{esc(pay)}"><span class="qr">{qr_svg(pay)}</span>'
        '<span class="paytext"><b>Scan or click to pay</b>Choose add-ons and pay securely online'
        '<u>taylorurl.com/pay</u></span></a>'
    ) if pay else ""

    note = spec.get("totals_note", "")
    sums = "".join(
        f'<div class="sum{" lead" if i == 0 else ""}"><span>{label}</span><b>{money(value)}</b></div>'
        for i, (label, value) in enumerate(totals(services(spec)))
    )
    if note:
        sums += f'<p class="sumnote">{esc(note)}</p>'
    save = saving_line(services(spec))
    saved = f'<p class="save">{save}</p>' if save else ""
    theirs = "".join(
        f'<div class="sum"><span>{label}</span><b>{money(value)}</b></div>'
        for label, value in agency_totals(services(spec))
    )

    offered = addons(spec)
    extras = (
        '<div class="section table small"><div class="thead mono"><span>Optional add-ons</span><span>Billing</span><span>Agencies</span><span>Your price</span></div>'
        f'{"".join(line(ad) for ad in offered)}</div>'
    ) if offered else ""

    made = generated(spec)
    date = spec.get("date") or long_date(made)
    until = long_date(month_later(made))
    a = "file://" + ASSETS
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(spec['short'])} Proposal | TaylorURL</title>
<style>
@font-face {{ font-family: 'Geist'; src: url('{a}/geist-variable.ttf') format('truetype'); font-weight: 100 900; }}
@font-face {{ font-family: 'Geist Mono'; src: url('{a}/geist-mono-variable.ttf') format('truetype'); font-weight: 100 900; }}
@page {{ size: letter; margin: 0; }}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
:root {{ --ink: #0a0a0a; --soft: rgba(10,10,10,0.68); --mute: rgba(10,10,10,0.5); --hair: rgba(10,10,10,0.1); --blue: #1a4ed8; }}
body {{ font-family: 'Geist', system-ui, sans-serif; color: var(--ink); font-variant-numeric: tabular-nums;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
.page {{ position: relative; width: 816px; height: 1056px; padding: 54px 76px 0; background: #fff; overflow: hidden; }}
.bar {{ position: absolute; top: 0; left: 0; right: 0; height: 6px; background: var(--blue); }}
.mono {{ font-family: 'Geist Mono', monospace; font-size: 9.5px; font-weight: 500; letter-spacing: 0.14em; text-transform: uppercase; color: var(--mute); }}
.head {{ display: flex; justify-content: space-between; align-items: flex-start; }}
.head img {{ height: 22px; display: block; margin-top: 2px; }}
.head .doc {{ text-align: right; }}
.head .doc b {{ display: block; font-size: 13px; font-weight: 500; color: var(--ink); margin-top: 5px; letter-spacing: -0.005em; }}
.client {{ margin-top: 30px; display: flex; justify-content: space-between; align-items: flex-end; gap: 28px; }}
.pay {{ display: flex; align-items: center; gap: 12px; flex-shrink: 0; text-decoration: none; color: var(--ink); }}
.pay .qr {{ display: block; width: 92px; height: 92px; }}
.pay .qr svg {{ display: block; width: 92px; height: 92px; }}
.paytext {{ display: flex; flex-direction: column; gap: 3px; width: 128px; font-size: 10.5px; line-height: 1.35; color: var(--soft); }}
.paytext b {{ font-size: 12px; font-weight: 600; color: var(--ink); letter-spacing: -0.005em; }}
.paytext u {{ color: var(--blue); text-decoration-thickness: 1px; text-underline-offset: 2px; font-weight: 500; }}
.label {{ display: flex; align-items: center; gap: 8px; }}
.label::before {{ content: ''; width: 5px; height: 5px; background: var(--blue); }}
h1 {{ font-size: 31px; font-weight: 600; letter-spacing: -0.03em; line-height: 1.1; margin-top: 12px; }}
.table {{ margin-top: 24px; }}
.thead, .row {{ display: grid; grid-template-columns: 1fr 164px 70px 80px; column-gap: 14px; }}
.thead {{ padding-bottom: 9px; border-bottom: 1px solid var(--ink); }}
.thead span:nth-child(3), .thead span:nth-child(4) {{ text-align: right; }}
.row {{ align-items: baseline; padding: 13px 0; border-bottom: 1px solid var(--hair); }}
.row h3 {{ font-size: 15px; font-weight: 600; letter-spacing: -0.015em; }}
.row .bill {{ font-size: 12.5px; color: var(--soft); }}
.row .bill small {{ display: block; font-size: 11px; color: var(--mute); margin-top: 3px; line-height: 1.35; }}
.row .vs {{ text-align: right; font-size: 12.5px; color: var(--mute); white-space: nowrap; }}
.row .vs small {{ display: block; font-size: 11px; margin-top: 3px; }}
.row .amt {{ text-align: right; font-size: 16px; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; }}
.row .quoted {{ font-size: 12.5px; font-weight: 400; color: var(--mute); letter-spacing: 0; }}
.totals {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 28px; margin-top: 16px; }}
.save {{ margin-top: 10px; text-align: right; font-size: 13px; color: var(--soft); }}
.save b {{ color: var(--blue); font-weight: 600; }}
.agency {{ width: 250px; color: var(--mute); }}
.agency .sum {{ color: var(--mute); padding: 4px 0; font-size: 12px; }}
.agency .sum b {{ color: var(--soft); font-size: 13px; font-weight: 500; }}
.agency .mono {{ display: block; margin-bottom: 4px; }}
.agency p {{ font-size: 10.5px; margin-top: 4px; }}
.sums {{ width: 290px; }}
.sum {{ display: flex; justify-content: space-between; align-items: baseline; padding: 7px 0; font-size: 13px; color: var(--soft); }}
.sum b {{ font-size: 15px; font-weight: 600; color: var(--ink); letter-spacing: -0.01em; }}
.sum.lead {{ border-top: 1px solid var(--ink); padding-top: 11px; color: var(--ink); font-weight: 600; }}
.sum.lead b {{ font-size: 22px; color: var(--blue); letter-spacing: -0.025em; }}
.sumnote {{ font-size: 11px; color: var(--mute); text-align: right; margin-top: 2px; }}
.section {{ margin-top: 20px; }}
.small .row:last-child {{ border-bottom: 0; }}
.small .row {{ padding: 9px 0; }}
.small .row h3 {{ font-size: 13.5px; }}
.small .row .amt {{ font-size: 13.5px; }}
.foot {{ position: absolute; left: 76px; right: 76px; bottom: 52px; display: flex; justify-content: space-between; align-items: baseline;
  padding-top: 12px; border-top: 1px solid var(--hair); font-size: 11px; color: var(--mute); }}
.foot b {{ font-weight: 600; color: var(--ink); }}
</style></head>
<body><section class="page">
<div class="bar"></div>
<div class="head"><img src="{a}/wordmark-blue.png" alt="TaylorURL"><div class="doc"><span class="mono">Proposal</span><b>{esc(date)}</b></div></div>
<div class="client"><div><div class="label mono">Prepared for</div><h1>{esc(spec['client'])}</h1></div>{scan}</div>
<div class="table"><div class="thead mono"><span>Service</span><span>Billing</span><span>Agencies</span><span>Your price</span></div>{rows}</div>
<div class="totals"><div class="agency"><span class="mono">Other agencies charge</span>{theirs}<p>An estimate from published 2026 US agency pricing, for comparison. Not your price.</p></div><div class="sums">{sums}</div></div>
{saved}
{extras}
<div class="foot"><span>Prices good until <b>{until}</b></span><span>{CONTACT}</span></div>
</section></body></html>
"""


def pages(pdf):
    try:
        from pypdf import PdfReader
        return len(PdfReader(pdf).pages)
    except ImportError:
        data = open(pdf, "rb").read()
        return len(re.findall(rb"/Type\s*/Page[^s]", data))


def overflows(tmp, html_path):
    """True when the content runs past the bottom of the sheet.

    The page box is fixed at one letter page and clips what spills, so a PDF
    that counts one page can still have cut rows off the bottom, or run them
    under the line at the foot. Chrome is asked where the content really ends.
    """
    probe = os.path.join(tmp, "probe.html")
    src = open(html_path).read().replace(
        "</body>",
        "<script>const p=document.querySelector('.page'),f=document.querySelector('.foot');"
        "const end=Math.max(...[...p.children].filter(e=>e!==f).map(e=>e.getBoundingClientRect().bottom));"
        "document.title=String(end>f.getBoundingClientRect().top-36)</script></body>",
    )
    open(probe, "w").write(src)
    r = subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--virtual-time-budget=3000", "--dump-dom", "file://" + probe],
        capture_output=True, text=True,
    )
    m = re.search(r"<title>(true|false)</title>", r.stdout)
    return bool(m and m.group(1) == "true")


def _parsed(v):
    """A JSON string decoded; anything else as it is."""
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def _names(v):
    """Add-on or service names from a list of name strings or {name} objects,
    a JSON string of either, or a " | " joined string; None when not recorded."""
    v = _parsed(v)
    if v is None:
        return None
    if isinstance(v, str):
        v = v.split(" | ")
    if isinstance(v, dict):
        v = [v]
    if not isinstance(v, list):
        raise ValueError(f"an add-on list is a {type(v).__name__}")
    out = [x.get("name") if isinstance(x, dict) else x for x in v]
    return [n.strip() for n in out if isinstance(n, str) and n.strip()]


def _rows(v):
    """The row list, bare or wrapped in an object by the SQL tool."""
    v = _parsed(v)
    if isinstance(v, dict):
        if "status" in v:
            return [v]
        for inner in v.values():
            inner = _parsed(inner)
            if isinstance(inner, (list, dict, str)):
                try:
                    return _rows(inner)
                except ValueError:
                    pass
        raise ValueError("no row list inside the answer")
    if isinstance(v, str):
        return _rows(_found(v))
    if not isinstance(v, list) or not all(isinstance(r, dict) for r in v):
        raise ValueError("the answer is not a list of rows")
    return v


def _found(text):
    """The first JSON list of rows in text, such as the SQL tool's answer with
    its note and <untrusted-data-...> tags around the list."""
    for t in (text, text.replace('\\"', '"')):
        for at in (m.start() for m in re.finditer(r"\[", t)):
            try:
                v, _ = json.JSONDecoder().raw_decode(t, at)
            except ValueError:
                continue
            if isinstance(v, list) and all(isinstance(r, dict) for r in v):
                return v
    raise ValueError("no list of rows anywhere in the answer")


def _same(a, b):
    key = lambda n: re.sub(r"[^a-z0-9]", "", n.lower())
    short, long_ = sorted((key(a), key(b)), key=len)
    words = lambda n: re.findall(r"[a-z0-9]+", n.lower())
    sw, lw = sorted((words(a), words(b)), key=len)
    abbreviated = len(short) >= 4 and len(sw) <= len(lw) and all(l.startswith(w) for w, l in zip(sw, lw))
    return (short == long_ or abbreviated or (len(short) >= 10 and long_.startswith(short))
            or difflib.SequenceMatcher(None, short, long_).ratio() >= 0.85)


def past(rows_path):
    """How earlier sheets went, from the rows the outcome select answered: counts,
    the services on paid sheets, and each add-on offered and paid. Names only,
    never a price. Never stops the proposal: anything unreadable is one line."""
    try:
        rows = _rows(open(os.path.expanduser(rows_path)).read())
        today = datetime.date.today().isoformat()
        paid = [r for r in rows if r.get("status") == "paid"]
        open_ = [r for r in rows if r.get("status") == "open"]
        expired = [r for r in open_ if str(r.get("good_until") or "9999")[:10] < today]
        sold = collections.Counter(n for r in paid for n in (_names(r.get("items")) or []))
        offered, taken, unrecorded = collections.Counter(), collections.Counter(), 0
        for r in rows:
            names = set(_names(r.get("addons")) or [])
            if r.get("status") == "paid":
                got = _names(r.get("paid_addons"))
                if got is None:
                    unrecorded += 1
                else:
                    taken.update(set(got))
                    names |= set(got)
            offered.update(names)
        never = sorted(n for n in offered if not taken[n])
        lines = [
            f"Past sheets: {len(paid)} paid, {len(open_) - len(expired)} open, {len(expired)} expired unpaid",
            "Services on paid sheets: " + (", ".join(f"{n} ({c})" for n, c in sold.most_common()) or "none"),
            "Add-ons: " + (", ".join(f"{n} (offered {offered[n]}, paid {taken[n]})"
                                     for n in sorted(offered, key=lambda n: (-taken[n], -offered[n], n))) or "none"),
            "Add-ons offered and never paid: " + (", ".join(never) or "none"),
        ]
        twins = [f"{a} / {b}" for a in never for b in taken if _same(a, b)]
        if twins:
            lines.append("Maybe one add-on under two names: " + ", ".join(twins))
        if unrecorded:
            lines.append(f"Paid sheets with no add-on record: {unrecorded}")
    except Exception as e:
        print(f"PAST PROPOSALS UNREADABLE, say so in the reply: {e}")
        return
    print("\n".join(lines))


def main():
    if "--past" in sys.argv:
        i = sys.argv.index("--past")
        past(sys.argv[i + 1] if i + 1 < len(sys.argv) else "")
        return
    spec_path, opts = args()
    out, show = opts["out"], opts["show"]
    spec = json.load(open(os.path.expanduser(spec_path)))
    check(spec)
    if opts["save_sql"]:
        print(save_sql(spec))
        return

    pay = None
    if opts["key"]:
        if pay_live(opts["pay_base"], opts["key"]):
            pay = pay_url(opts["pay_base"], opts["key"])
        else:
            print(f"Pay page: not answering at {opts['pay_base']} yet, so the sheet has no QR code")
    if not os.path.exists(CHROME):
        die(f"Chrome not found at {CHROME}")
    for f in ("geist-variable.ttf", "geist-mono-variable.ttf", "wordmark-blue.png"):
        if not os.path.exists(os.path.join(ASSETS, f)):
            die(f"missing asset {f} in {ASSETS}")

    out = out or os.path.expanduser(f"~/Documents/Proposals/{spec['short']} Proposal.pdf")
    tmp = tempfile.mkdtemp(prefix="proposal-")
    html_path = os.path.join(tmp, "sheet.html")
    pdf_tmp = os.path.join(tmp, "sheet.pdf")
    open(html_path, "w").write(page(spec, pay))

    if overflows(tmp, html_path):
        die("the content runs past one page; there are too many services for one sheet")

    subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer", "--virtual-time-budget=5000",
         f"--print-to-pdf={pdf_tmp}", "file://" + html_path],
        capture_output=True,
    )
    if not os.path.exists(pdf_tmp):
        die("Chrome did not write the PDF")
    n = pages(pdf_tmp)
    if n != 1:
        die(f"the PDF came out at {n} pages; there are too many services for one sheet")

    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.copyfile(pdf_tmp, out)

    preview = None
    if shutil.which("pdftoppm"):
        base = os.path.join(tmp, "preview")
        subprocess.run(["pdftoppm", "-r", "80", "-png", "-singlefile", out, base], capture_output=True)
        if os.path.exists(base + ".png"):
            preview = base + ".png"

    for label, value in totals(services(spec)):
        print(f"{label}: {money(value)}")
    for label, value in agency_totals(services(spec)):
        print(f"Other agencies, {label.lower()}: {money(value)}")
    first, after = savings(services(spec))
    print(f"Saved against an agency: {money(first)} the first year, {money(after)} each year after")
    print(f"Prices good until: {long_date(month_later(generated(spec)))}")
    if pay:
        print(f"Pay link: {pay}")
    print(f"PDF: {out}")
    if preview:
        print(f"Preview: {preview}")
    if show and shutil.which("open"):
        subprocess.run(["open", out], capture_output=True)
        print("Opened on the Mac")


if __name__ == "__main__":
    main()
