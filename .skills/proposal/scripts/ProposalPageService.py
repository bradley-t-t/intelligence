"""The sheet as a page of HTML."""

import os

from ProposalFormatUtility import esc, generated, long_date, money, month_later
from ProposalPriceService import addons, services
from ProposalProfileService import qr_svg
from ProposalTotalsUtility import agency_totals, saving_line, totals

ASSETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "assets")
ASSETS = os.path.abspath(ASSETS)
BILLING = {"once": "One time", "month": "Monthly", "quarter": "Quarterly", "year": "Yearly"}
CONTACT = "TaylorURL LLC · (936) 391-1956 · taylorurl.com"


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
