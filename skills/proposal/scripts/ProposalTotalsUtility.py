"""Adds up a sheet, and what it saves against a typical agency."""


from ProposalFormatUtility import money
from ProposalPriceService import PER_YEAR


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
