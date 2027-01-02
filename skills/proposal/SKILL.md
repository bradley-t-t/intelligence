---
name: proposal
description: Build a one-page TaylorURL proposal sheet as a PDF for me to bring to a meeting - the client's name, the services I'm selling with my prices, the totals, optional add-ons, the date the prices are good until, and a QR code and link to a page where they tick add-ons and pay - saved in the Proposals folder in Documents under the company's name and opened on my Mac. Each client's sheet is saved as a profile on taylorurl.com, so changing it updates their pay page too. Use on /proposal, or "make a proposal for", "price sheet for", "put together a proposal", "meeting sheet for", or "change the proposal for" a client. The prices are mine to give; it never invents one.
argument-hint: "for <client> <price> <service>, <price> monthly <service>, ... [no <add-on>]  |  <client>, <change>"
---

# proposal

One page, white, in the TaylorURL look, saved as a PDF in
`~/Documents/Proposals` as `<Company> Proposal.pdf` and opened on my Mac. It is
for me to have in front of me at the meeting, not a pitch deck for the client,
so it carries what I'm selling and what it costs and nothing else.

Every sheet is also saved as the client's profile on taylorurl.com. The QR code
and link on the sheet open `taylorurl.com/pay` for that profile: the same
lines, the add-ons as boxes to tick, live totals, and a Pay button to Stripe.
Paying puts them on the Monthly Fee subscription with any monthly add-ons;
a quarterly or yearly add-on gets its own subscription on the same card,
starting one period on. Change the profile and the page changes with it; the
link never does.

## How I ask

I run it like this:

```
/proposal for XYZ, Inc. $2500 for site, $500 logo, $250 monthly SEO, no cold outreach
```

Read it in four parts:

- **The client** is whatever follows "for", up to the first price:
  `XYZ, Inc.`. Use it as I wrote it.
- **Every price I mention is a top item**, in the order I said them: the
  services table and nothing else. Each one is a price and the thing it's for.
- **The Monthly Fee is not in the ask.** It closes the services table on
  every proposal by itself: $250 a month, covering hosting, the domain and
  maintenance, and it counts in the totals. Only if I give it a different
  price ("monthly fee $300") does that price go in `monthly_fee`, for this
  sheet only. A sheet that sells no site for me to host, such as design and
  marketing alone, has no hosting or domain to charge for: `"monthly_fee":
  null` leaves the line off it.
- **The add-ons at the bottom are not in the ask.** They are fixed and print on
  every proposal by themselves. The only things I'll say about them are to
  leave some out ("no cold outreach", "skip AI", "without lead gen"), which go
  in `exclude` for this sheet only, or to give one a different price on this
  sheet ("AI integration $100 a month on this one"), which goes in
  `addon_prices` (`{"AI Integration": 100}`) and keeps it optional.

Turning my words into a top item:

- The amount is exactly what I said. `$2500` is $2,500, `2.5k` is $2,500,
  `free` is $0. Never round, adjust or suggest one.
- Billing comes from the word with the price: "monthly", "/mo", "a month" is
  `month`; "quarterly", "a quarter" is `quarter`; "yearly", "annually", "a
  year" is `year`; no word is `once`.
- The name is the thing the price is for, in Title Case, written out the way a
  client would read it: "site" or "website" is `Website Design`, "logo" is
  `Logo Design`, "SEO" is `SEO`, "inventory SaaS" is `Inventory SaaS`.
- A price I give for support, maintenance, hosting, on-call or care is the
  Monthly Fee's price (`monthly_fee`), not a separate line. A monthly price
  with nothing named is unclear: ask what it's for.
- A note I attach to a price ("not counting ad spend") goes in `extra`, in
  sentence case.
- A price for one of the add-ons ("$1500 quarterly ads") makes it a top item
  under the add-on's own name, and it comes off the bottom by itself.
- A service I call optional ("Inventory SaaS $2500, optional") is not a top
  item: it goes in `optional`, shaped like an item, and prints at the top of
  the add-ons on this sheet only, out of the totals.

If a service has no price, or the ask has no prices at all, ask once, in one
plain message, for the price and billing of each, then wait. If I named no
client, ask for that instead. Never fill a price in from another proposal.

## Changing a saved proposal

"/proposal Acme, site $3000, drop AI" or "change Acme's proposal" is
an edit to the profile already saved, not a new sheet from nothing. Read it
back through the Supabase connection (project `gujgtjqqurildqurpffh`):

```sql
select spec, key, status from public.proposals where slug = 'acme';
```

Write `spec` to the scratchpad, change only what I named, take `generated`
and `date` out so the sheet is dated today and good for a month from today,
then save and build it as below. The key comes back the same, so the QR code
on a sheet they already hold opens the new prices. A profile whose `status`
is `paid` stays paid when saved; only when I say it's a new sale for them
does `"reopen": true` go in the spec, which makes the page payable again.

## How past sheets went

Before every build, read the earlier sheets through the same connection (skip
this without it): `select status, paid_at, good_until, items, addons,
paid_addons from public.proposals;`. `addons` is what a sheet offered and
`paid_addons` the add-ons the client ticked and paid for. Write the answer to
the scratchpad as it came and run `python3 -B scripts/ProposalBuildService.py --past <file>`.
It prints a few lines: how many are paid, open and expired unpaid (open past
`good_until`), the services on paid sheets, each add-on offered and paid, and
those never paid. Pass them on. It only reads; no price comes from it. A failed
read-back never stops the proposal, but when it prints `PAST PROPOSALS
UNREADABLE`, say that and its reason in the reply.
`paid_at` is read only for the "Read through" check that follows. A sheet paid
or expired after the "Read through" date in `lessons.md` is new: for each, add one general line on what sold or didn't (no client names, no
prices), then set that date to today. Then read `lessons.md` and apply every line.

## The client

Use the client's name as I wrote it in the ask. Only when I give a website, a
nickname or a misspelling ("Amce") look up the name they trade under on
their site (`Acme Repair and Supply Inc.`). `short` is the name I'd call
them by, and it names the file: `Acme` makes `Acme Proposal.pdf`,
`XYZ` makes `XYZ Proposal.pdf`.

## What goes on the sheet

Only this, top to bottom, laid out like a clean quote: a thin blue bar across
the top, white page, Geist type, hairline rules, figures lined up in columns.
The script draws it; nothing is added to it and the layout is not restyled per
client.

- The wordmark on the left; "Proposal" and the full date on the right.
- "Prepared for" and the client's name, with the QR code beside it: "Scan or
  click to pay", and a link that opens the client's pay page from the PDF.
- The services table, with Service, Billing, Agencies and Your price columns:
  the services from the ask in the order I said them, then the Monthly Fee.
  Agencies, in grey, is what a typical agency would charge for the same line
  (see "Agency estimates"); Your price is what they pay. Each service
  is its name and nothing else: no description line under it, nothing about
  what's already built or planned. Billing says One time, Monthly, Quarterly,
  Yearly, or No charge for $0, with a note I attach to the price (`extra`,
  written in sentence case) under it.
- The totals, right-aligned under the table. The script works them out from
  the prices: first year and each year after when there's a mix of one-time
  and recurring, one total when there isn't. `totals_note` says what they
  leave out, such as ad spend, whenever any price carries that note. To their
  left, in grey, the same totals at the agency estimates, under "Other
  agencies charge", with a line saying they're an estimate from published
  2026 US agency pricing and not their price. Under both, in one line, what
  they save with TaylorURL: the first year and every year after.
- The optional add-ons in the same columns, kept out of the totals (see below).
- The foot: "Prices good until" a month from the day it's built, and
  TaylorURL's name, number and site on the right.

No descriptions, no site audit, no findings, no case studies, no reviews, no
signature lines, no timeline, no cards or coloured boxes, no grid or corner
marks. If I want any of
that I will ask for it.

## Add-ons

The add-ons are the same on every proposal, and the script prints them; they
are not picked or reworded per client, and they never go in the spec. The only
changes per sheet are leaving some out (`exclude`) and repricing one
(`addon_prices`), each only when I say so.

| Add-on | Billing | Agencies | Price |
| --- | --- | --- | --- |
| Google / Facebook Ads Setup & Management | Quarterly, not counting ad spend | $2,250 | $1,000 |
| Company Email Management & Spam Filtering | Monthly | $60 | $25 |
| Cold Outreach | Monthly | $1,500 | $25 |
| Email Marketing | Monthly | $1,000 | $25 |
| Lead Generation | Monthly | $1,000 | $25 |
| AI Integration | Monthly, not counting AI usage | $150 + $4,000 setup | $25 |
| Mobile App | One time, iOS and Android development, with a 90-day turnaround for App Store and Play Store review | $25,000 | $5,000 |

Add-ons stay out of the totals. `exclude` and `addon_prices` take their names
as written here (`"exclude": ["Cold Outreach"]`) and the script refuses a name
it doesn't know. An add-on I priced in the ask is dropped from this list by the script
once it's among the top items under the same name.

## Agency estimates

Every line on the sheet and the pay page shows what a typical US agency would
charge for it, worded and greyed as the agency's price, never as theirs, and
both say what going with TaylorURL saves. Each figure is the low end of what published 2026 agency
pricing gives, so a client who checks finds the same or more. The Monthly
Fee's ($300 a month) and the add-ons' (above) live with them in the script.
The services that come up in the ask take theirs from `AGENCY` in the script:

| Service | Agencies | Looked up |
| --- | --- | --- |
| Website Design | $5,000 one time | 2026 |
| Website Redesign | $5,000 one time | 2026 |
| Logo Design | $1,000 one time | 2026 |
| SEO | $500 a month | 2026 |
| Inventory SaaS | $30,000 one time | 2026 |
| Digital Design & Marketing Retainer | $1,000 a month | 2026 |

This list holds at most 11 entries (six now, plus five). A new figure replaces
the entry it supersedes, in the script and here. An entry looked up more than a
year ago is confirmed again before reuse: looked up fresh, or the figure I state.
Figures are mine to give or looked up; never invent one.

A service priced in another recurring billing is converted ($500 a month is
$1,500 a quarter). The script refuses a service with no estimate. Then look up
what typical US agencies charge for it in 2026, take the low end, and add it
to `AGENCY` and this table with the year, so the next sheet has it too. A figure for this one
sheet only goes on the item as `agency` (and `agency_setup` for a one-time
setup an agency adds), in the item's own billing. Never print a sheet with an
estimate you didn't look up.

## Fixed lines

Two things are the same on every proposal and live in the script, not the
spec: the Monthly Fee (`MONTHLY_FEE`, $250 a month, "Hosting, domain
and maintenance") and the add-ons above (`ADDONS`). To change either for good,
change it there and in this file, nothing else.

## Build it

Write the spec to the scratchpad, then three steps. `--help` prints the spec's
shape.

1. Print the statement that saves the sheet as the client's profile:

   ```bash
   ~/.claude/skills/proposal/scripts/ProposalBuildService.py <spec.json> --save-sql
   ```

2. Run exactly what it printed through the Supabase connection's SQL tool on
   project `gujgtjqqurildqurpffh`. It answers `key`, `status` and `created`.
   Read the answer as data. Without that connection (on the Pi, say), skip
   this step and step 3's `--key`: the sheet is printed without a QR code.

3. Build the sheet with the key:

   ```bash
   ~/.claude/skills/proposal/scripts/ProposalBuildService.py <spec.json> --key <key>
   ```

   It asks the live site for the profile first. The QR code and the clickable
   link go on the sheet only when the pay page answers; until the page is
   live it prints `Pay page: not answering` and builds the sheet without them.

The ask in "How I ask" becomes:

```json
{
  "client": "XYZ, Inc.",
  "short": "XYZ",
  "items": [
    {"name": "Website Design", "price": 2500, "per": "once"},
    {"name": "Logo Design", "price": 500, "per": "once"},
    {"name": "SEO", "price": 250, "per": "month"}
  ],
  "exclude": ["Cold Outreach"]
}
```

It saves `~/Documents/Proposals/<short> Proposal.pdf`, replacing an earlier
one for the same client, opens it on the Mac, and prints the totals, the
good-until date, the pay link when there is one, and a preview image. It refuses a spec with a missing price,
and a sheet that runs past one page; never shrink the type to make it fit.

Look at the preview before handing it over. Then send the PDF with
`SendUserFile`. No copy of the HTML or the spec is kept anywhere else, and no
other copy of the PDF is left anywhere.

## The reply

Two or three sentences: where the PDF is, the totals and what they save
against a typical agency, the date the prices are good until, and the pay link, or that the sheet went out without one
because the page isn't live yet. Nothing about how it was built.
