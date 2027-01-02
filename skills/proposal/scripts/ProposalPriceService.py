"""The fixed prices, the agency estimates, and the check a spec has to pass."""

import re

from ProposalFormatUtility import die

PER_LABEL = {"once": "one time", "month": "per month", "quarter": "per quarter", "year": "per year"}
PER_YEAR = {"once": 0, "month": 12, "quarter": 4, "year": 1}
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
# printed beside the sheet's price as "Agency est." Each is the low end of the range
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
