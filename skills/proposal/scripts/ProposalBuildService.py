#!/usr/bin/env python3
"""Build a one-page TaylorURL proposal sheet as a PDF.

Reads a JSON spec, lays it out on the sheet, prints it to PDF with Chrome, and
refuses the result unless it is exactly one page. The totals are worked out
here from the prices, never typed in, so the sheet cannot disagree with itself.

    ProposalBuildService.py <spec.json> --save-sql
    ProposalBuildService.py <spec.json> [--key <key>] [--pay-base <url>] [--out <file.pdf>] [--no-open]
    ProposalBuildService.py --past <rows.json>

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
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from ProposalFormatUtility import die, generated, long_date, money, month_later
from ProposalPDFService import CHROME, overflows, pages
from ProposalPageService import ASSETS, page
from ProposalPastService import past
from ProposalPriceService import check, services
from ProposalProfileService import PAY_BASE, pay_live, pay_url, save_sql
from ProposalTotalsUtility import agency_totals, savings, totals

if any(a in ("--help", "-h", "help") for a in sys.argv[1:]):
    sys.stdout.write(__doc__)
    raise SystemExit(0)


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
