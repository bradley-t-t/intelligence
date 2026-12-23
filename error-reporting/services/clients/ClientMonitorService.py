#!/usr/bin/env python3
"""Emails sales@ at most once a day when a client's Stripe billing needs a look.
Stripe is only read, with a read-only key; each problem is emailed at most three times."""
import copy
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from zoneinfo import ZoneInfo

STRIPE = "https://api.stripe.com/v1"
DASHBOARD = "https://dashboard.stripe.com"
SUPABASE = "https://gujgtjqqurildqurpffh.supabase.co"
SUPABASE_DASHBOARD = "https://supabase.com/dashboard/project/gujgtjqqurildqurpffh"
RESEND = "https://api.resend.com/emails"
RECIPIENT = "sales@taylorurl.com"
FROM = "TaylorURL Website <website@taylorurl.com>"
USER_AGENT = "sunday-client-monitor/1.0"   # Cloudflare refuses urllib's own
STATE = Path(__file__).resolve().parent / "state.json"
CENTRAL = ZoneInfo("America/Chicago")

ENDED_WITHIN = timedelta(days=60)
# Declines, refunds and lost disputes are events rather than states, so each is
# looked for this far back; one older than this has had its three emails.
EVENTS_WITHIN = timedelta(days=30)
EMAILS_PER_FLAG = 3

# A plan in any of these has not ended, so its customer is a client.
LIVE = {"active", "trialing", "past_due", "unpaid", "incomplete", "paused"}
OPEN_DISPUTE = {"needs_response", "under_review", "warning_needs_response", "warning_under_review"}
PLAN_TROUBLE = {
    "past_due": "the plan is past due: its latest bill hasn't been paid and Stripe is retrying it",
    "unpaid": "the plan is marked unpaid: Stripe has stopped retrying its bills",
    "incomplete": "the plan's first payment hasn't gone through",
    "incomplete_expired": "the plan's first payment never went through, so Stripe let it expire",
}
CANCELED_FOR = {
    "payment_failed": "Stripe canceled the plan because its payments failed",
    "payment_disputed": "Stripe canceled the plan because a payment was disputed",
}


class Unreachable(Exception):
    """A source that could not be read, with the reason in words."""


def fetch(url, headers):
    """JSON from a GET, tried three times when the failure might pass."""
    problem = None
    for attempt in range(3):
        if attempt:
            time.sleep(10 * attempt)
        try:
            request = urllib.request.Request(url, headers={**headers, "User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode())
        except HTTPError as error:
            try:
                detail = json.loads(error.read().decode()).get("error", {})
                detail = detail.get("message", "") if isinstance(detail, dict) else str(detail)
            except (ValueError, AttributeError):
                detail = ""
            problem = ("HTTP %d %s" % (error.code, detail)).strip()
            # A refused key or a bad request is refused the same way again;
            # only a rate limit or the server's own failure is worth a retry.
            if error.code != 429 and error.code < 500:
                break
        except (URLError, OSError, ValueError) as error:
            problem = str(getattr(error, "reason", error))
    raise Unreachable(problem)


def stripe_headers():
    key = os.environ.get("STRIPE_API_KEY")
    if not key:
        raise Unreachable("its Stripe key wasn't available")
    return {"Authorization": "Bearer %s" % key}


def stripe_get(path, params=()):
    return fetch("%s/%s?%s" % (STRIPE, path, urllib.parse.urlencode(list(params))),
                 stripe_headers())


def stripe_list(path, params=()):
    """Every object a Stripe list holds, a page of 100 at a time."""
    found, after = [], None
    while True:
        query = list(params) + [("limit", 100)] + ([("starting_after", after)] if after else [])
        page = stripe_get(path, query)
        found += page.get("data", [])
        if not page.get("has_more") or not page.get("data"):
            return found
        after = page["data"][-1]["id"]


def read_roster():
    """Who to leave out, and the business name for each customer with a site."""
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise Unreachable("its Supabase key wasn't available")
    headers = {"apikey": key, "Authorization": "Bearer %s" % key}
    roster = fetch(SUPABASE + "/rest/v1/stripe_roster?select=ref&kind=eq.not_client", headers)
    sites = fetch(SUPABASE + "/rest/v1/client_sites?select=domain,stripe_customer,exempt,note",
                  headers)
    skip = {row["ref"].strip().lower() for row in roster if row.get("ref")}
    names = {}
    for site in sites:
        customer = site.get("stripe_customer")
        if not customer:
            continue
        if site.get("exempt"):
            skip.add(customer.lower())
            continue
        # The note opens with the business name and sometimes goes on after a comma.
        name = (site.get("note") or "").split(",")[0].strip() or site["domain"]
        names.setdefault(customer, [])
        if name not in names[customer]:
            names[customer].append(name)
    return {"skip": sorted(skip), "names": {c: " / ".join(n) for c, n in names.items()}}


def stamp(when):
    return datetime.fromtimestamp(when, timezone.utc).astimezone(CENTRAL)


def day(when):
    moment = stamp(when)
    return "%s %d, %d" % (moment.strftime("%b"), moment.day, moment.year)


def money(cents, currency="usd"):
    if cents is None:
        return "not shown"
    if (currency or "usd").lower() == "usd":
        return "$%s" % format(cents / 100, ",.2f")
    return "%s %s" % (format(cents / 100, ",.2f"), currency.upper())


def plan_price(plan):
    """What the plan charges each period, its currency and the period, read
    from its items; the total is None for a price with no flat amount."""
    total, currency, interval = 0, "usd", None
    for item in plan.get("items", {}).get("data", []):
        price = item.get("price") or {}
        if price.get("unit_amount") is None:
            return None, currency, interval
        total += price["unit_amount"] * (item.get("quantity") or 1)
        currency = price.get("currency") or currency
        interval = (price.get("recurring") or {}).get("interval") or interval
    return total, currency, interval


def plan_amount(plan):
    """'$49.99 a month'."""
    total, currency, interval = plan_price(plan)
    amount = money(total, currency)
    return "%s a %s" % (amount, interval) if total is not None and interval else amount


def charge_amount(plan):
    total, currency, _ = plan_price(plan)
    return money(total, currency)


def next_charge(plan, now):
    """When the plan next charges, or None when it won't."""
    if plan.get("cancel_at_period_end") or plan.get("pause_collection"):
        return None
    ends = [item.get("current_period_end") for item in plan.get("items", {}).get("data", [])]
    ends = [end for end in ends if end] or [plan.get("current_period_end")]
    when = min(end for end in ends if end) if any(ends) else None
    if plan.get("trial_end") and plan["trial_end"] > now:
        when = plan["trial_end"]
    if when and plan.get("cancel_at") and plan["cancel_at"] <= when:
        return None
    return when


def card_lasts_until(card):
    """The first moment a card is no longer good: the start of the month after
    the one printed on it, in Central time."""
    year, month = card["exp_year"], card["exp_month"]
    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return datetime(year, month, 1, tzinfo=CENTRAL).timestamp()


def first_sentence(text):
    text = " ".join((text or "").split())
    return text.split(". ")[0].rstrip(".") if text else "no reason given"


def flag(client, problem, amount, date, link):
    return {"client": client, "problem": problem, "amount": amount, "date": date, "link": link}


def read_billing(roster, now):
    """Every billing flag Stripe shows today, keyed so a flag keeps its key from
    one day to the next and a new problem gets a new one."""
    skip = set(roster["skip"])
    plans = stripe_list("subscriptions", [("status", "all")])
    customers = {c["id"]: c for c in stripe_list("customers")}

    def left_out(customer_id):
        email = (customers.get(customer_id, {}).get("email") or "").strip().lower()
        return customer_id.lower() in skip or (email and email in skip)

    def name(customer_id):
        customer = customers.get(customer_id, {})
        return (roster["names"].get(customer_id) or customer.get("name")
                or customer.get("email") or customer_id)

    ended_since = (now - ENDED_WITHIN).timestamp()
    clients = sorted({plan["customer"] for plan in plans
                      if not left_out(plan["customer"])
                      and (plan["status"] in LIVE
                           or (plan.get("ended_at") or 0) >= ended_since)})
    flags = {}
    events_since = int((now - EVENTS_WITHIN).timestamp())
    now_ts = now.timestamp()

    for customer_id in clients:
        client = name(customer_id)
        bills = stripe_list("invoices", [("customer", customer_id), ("expand[]", "data.payments")])
        charges = stripe_list("charges", [("customer", customer_id),
                                          ("created[gte]", events_since)])
        bill_by_id = {bill["id"]: bill for bill in bills}

        for bill in bills:
            if bill["status"] not in ("open", "uncollectible"):
                continue
            due = bill.get("due_date") or (bill.get("status_transitions") or {}).get("finalized_at")
            if not due or due > now_ts:
                continue
            # An automatic bill has no due date and is charged when it is
            # finalized; until that first try it isn't late.
            if not bill.get("due_date") and not bill.get("attempted"):
                continue
            if bill["status"] == "uncollectible":
                problem = "a bill was marked uncollectible and was never paid"
            else:
                problem = "a bill is still unpaid after its due date"
            flags["unpaid:%s" % bill["id"]] = flag(
                client, problem, money(bill.get("amount_remaining"), bill.get("currency")),
                "due %s" % day(due), "%s/invoices/%s" % (DASHBOARD, bill["id"]))

        # Stripe retries one payment several times, each try its own charge,
        # so declines are counted per payment rather than flagged one by one.
        settled = {charge.get("payment_intent") for charge in charges
                   if charge["status"] == "succeeded" and charge.get("payment_intent")}
        for bill in bills:
            if bill["status"] == "paid":
                for payment in (bill.get("payments") or {}).get("data", []):
                    settled.add((payment.get("payment") or {}).get("payment_intent"))
        declined = {}
        for charge in charges:
            if charge["status"] != "failed" or charge.get("payment_intent") in settled:
                continue
            declined.setdefault(charge.get("payment_intent") or charge["id"], []).append(charge)
        for payment, tries in declined.items():
            latest = max(tries, key=lambda charge: charge["created"])
            reason = first_sentence(latest.get("failure_message")
                                    or (latest.get("outcome") or {}).get("seller_message"))
            problem = ("a charge was declined: %s" % reason if len(tries) == 1 else
                       "a payment was declined %d times, most recently: %s" % (len(tries), reason))
            flags["declined:%s" % payment] = flag(
                client, problem, money(latest["amount"], latest.get("currency")),
                day(latest["created"]), "%s/payments/%s" % (DASHBOARD, payment))

        mine = [plan for plan in plans if plan["customer"] == customer_id]
        for plan in mine:
            status = plan["status"]
            link = "%s/subscriptions/%s" % (DASHBOARD, plan["id"])
            ended_recently = (plan.get("ended_at") or 0) >= ended_since
            if status in ("past_due", "unpaid", "incomplete") or (
                    status == "incomplete_expired" and ended_recently):
                bill = bill_by_id.get(plan.get("latest_invoice")) or {}
                when = bill.get("due_date") or bill.get("created") or plan.get("created")
                flags["plan:%s:%s" % (plan["id"], status)] = flag(
                    client, PLAN_TROUBLE[status], plan_amount(plan),
                    "latest bill %s" % day(when), link)
            reason = (plan.get("cancellation_details") or {}).get("reason")
            if status == "canceled" and reason in CANCELED_FOR and ended_recently:
                # A client who has started a newer plan since is paying again,
                # and the old cancellation is history rather than a problem.
                replaced = any(other["status"] in ("active", "trialing")
                               and other["created"] > plan["created"] for other in mine)
                if not replaced:
                    flags["canceled:%s" % plan["id"]] = flag(
                        client, CANCELED_FOR[reason], plan_amount(plan),
                        "ended %s" % day(plan["ended_at"]), link)

            if (status not in LIVE or plan.get("collection_method") != "charge_automatically"):
                continue
            charges_at = next_charge(plan, now_ts)
            if not charges_at:
                continue
            customer = customers.get(customer_id, {})
            method_id = (plan.get("default_payment_method") or plan.get("default_source")
                         or (customer.get("invoice_settings") or {}).get("default_payment_method")
                         or customer.get("default_source"))
            method = None
            if method_id and not str(method_id).startswith("src_"):
                try:
                    method = stripe_get("payment_methods/%s" % method_id)
                except Unreachable as problem:
                    if not str(problem).startswith("HTTP 404"):
                        raise
                # A method taken off the customer is still readable, but the
                # next charge can't use it.
                if not method or method.get("customer") != customer_id:
                    method_id = None
            if not method_id:
                flags["no-method:%s" % plan["id"]] = flag(
                    client, "the plan is set to charge automatically but no payment method is saved",
                    charge_amount(plan), "next charge %s" % day(charges_at), link)
                continue
            card = (method or {}).get("card") if (method or {}).get("type") == "card" else None
            if card and card.get("exp_year") and card_lasts_until(card) <= charges_at:
                flags["card:%s:%s" % (plan["id"], method_id)] = flag(
                    client, "the saved card (%s ending %s) expires %02d/%d, before the next charge"
                    % ((card.get("brand") or "card").title(), card.get("last4"),
                       card["exp_month"], card["exp_year"]),
                    charge_amount(plan), "next charge %s" % day(charges_at), link)

    clients = set(clients)
    for dispute in stripe_list("disputes", [("expand[]", "data.charge")]):
        charge = dispute.get("charge") if isinstance(dispute.get("charge"), dict) else {}
        if charge.get("customer") not in clients:
            continue
        payment = dispute.get("payment_intent") or charge.get("id")
        reason = (dispute.get("reason") or "general").replace("_", " ")
        if dispute["status"] in OPEN_DISPUTE:
            due_by = (dispute.get("evidence_details") or {}).get("due_by")
            problem = "a payment is disputed (%s)" % reason
            if dispute["status"] in ("needs_response", "warning_needs_response") and due_by:
                problem += "; respond by %s" % day(due_by)
            else:
                problem += "; the bank is reviewing it"
            key = "dispute:%s" % dispute["id"]
        elif dispute["status"] == "lost" and dispute["created"] >= events_since:
            problem, key = "a disputed payment was lost (%s)" % reason, "dispute-lost:%s" % dispute["id"]
        else:
            continue
        flags[key] = flag(name(charge["customer"]), problem,
                          money(dispute.get("amount"), dispute.get("currency")),
                          "opened %s" % day(dispute["created"]),
                          "%s/payments/%s" % (DASHBOARD, payment))

    for refund in stripe_list("refunds", [("created[gte]", events_since),
                                          ("expand[]", "data.charge")]):
        charge = refund.get("charge") if isinstance(refund.get("charge"), dict) else {}
        if charge.get("customer") not in clients or refund.get("status") == "canceled":
            continue
        problem = "a refund was issued"
        if refund.get("status") == "failed":
            problem = "a refund was issued and then failed"
        payment = refund.get("payment_intent") or charge.get("id")
        flags["refund:%s" % refund["id"]] = flag(
            name(charge["customer"]), problem, money(refund.get("amount"), refund.get("currency")),
            day(refund["created"]), "%s/payments/%s" % (DASHBOARD, payment))
    return flags, len(clients)


def look(state, now):
    """Today's flags, whether billing was read, and a line for the log."""
    flags, notes = {}, []
    try:
        roster = read_roster()
        state["roster"] = dict(roster, read_on=now.strftime("%Y-%m-%d"))
    except Unreachable as problem:
        roster = state.get("roster")
        fallback = (" It used the client list it read on %s instead."
                    % day(datetime.strptime(roster["read_on"], "%Y-%m-%d")
                          .replace(hour=12, tzinfo=CENTRAL).timestamp())
                    if roster else " Without a client list, billing wasn't checked.")
        flags["reach:supabase"] = flag(
            "The monitor itself", "it couldn't read the client list from Supabase (%s).%s"
            % (problem, fallback), "none", day(now.timestamp()), SUPABASE_DASHBOARD)
        notes.append("supabase unreachable: %s" % problem)
    if not roster:
        return flags, False, notes
    try:
        billing, count = read_billing(roster, now)
    except Unreachable as problem:
        flags["reach:stripe"] = flag(
            "The monitor itself", "it couldn't reach Stripe (%s), so billing wasn't checked today"
            % problem, "none", day(now.timestamp()), DASHBOARD)
        notes.append("stripe unreachable: %s" % problem)
        return flags, False, notes
    notes.append("%d clients read" % count)
    flags.update(billing)
    return flags, True, notes


def reconcile(state, flags, billing_read, today):
    """Bring state.json up to today and return the flags still owed an email.
    A flag missing today is forgotten, unless Stripe could not be read: then flags stay as they are."""
    known = state.setdefault("flags", {})
    for key in list(known):
        if key not in flags and (billing_read or key.startswith("reach:")):
            del known[key]
    for key in flags:
        known.setdefault(key, {"first_seen": today, "send_count": 0, "last_sent": None})
    return [key for key in flags
            if known[key]["send_count"] < EMAILS_PER_FLAG and known[key]["last_sent"] != today]


def compose(flags, due, known):
    order = sorted(due, key=lambda key: (not key.startswith("reach:"), flags[key]["client"], key))
    count = len(order)
    subject = "Client billing: %d %s" % (count, "thing needs a look" if count == 1
                                         else "things need a look")
    lines = ["%d %s in client billing today." % (count, "thing needs a look" if count == 1
                                                 else "things need a look"), ""]
    for number, key in enumerate(order, 1):
        item, seen = flags[key], known[key]
        first = datetime.strptime(seen["first_seen"], "%Y-%m-%d")
        lines += [
            "%d. %s" % (number, item["client"]),
            "   What's wrong: %s%s" % (item["problem"][0].upper(), item["problem"][1:]),
            "   Amount: %s" % item["amount"],
            "   Date: %s" % item["date"],
            "   %s: %s" % ("Link" if key == "reach:supabase" else "Stripe", item["link"]),
            "   First noticed %s %d. This is email %d of %d about it."
            % (first.strftime("%b"), first.day, seen["send_count"] + 1, EMAILS_PER_FLAG),
            "",
        ]
    lines.append("Each item comes up in at most %d daily emails and then goes quiet. If it "
                 "clears and comes back later, it starts over." % EMAILS_PER_FLAG)
    return subject, "\n".join(lines)


def send(subject, text):
    key = os.environ.get("RESEND_API_KEY")
    if not key:
        raise RuntimeError("RESEND_API_KEY is not set; run under with-credential.py")
    body = json.dumps({"from": FROM, "to": [RECIPIENT], "subject": subject, "text": text}).encode()
    request = urllib.request.Request(RESEND, data=body, method="POST", headers={
        "Authorization": "Bearer %s" % key, "Content-Type": "application/json",
        "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode()).get("id")


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    temporary = STATE.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, STATE)


def past_emails(flags, known):
    """Problems still open after their last email, which the email no longer mentions."""
    return ["%s: %s (open since %s)" % (flags[key]["client"], flags[key]["problem"], known[key]["first_seen"])
            for key in sorted(flags) if known[key]["send_count"] >= EMAILS_PER_FLAG]


def said(notes, flags, due, known):
    """Say what the run did, so a ticket filed for an earlier run can close on it. Every clean ending
    prints one of these, or it reads as unreadable output and no clean run can close that ticket."""
    quiet = past_emails(flags, known)
    if quiet:
        # Its emails have run out, so the run stays in attention every morning until the problem clears.
        notes = notes + ["%d still open after %d emails: %s" % (len(quiet), EMAILS_PER_FLAG, "; ".join(quiet))]
    unread = any("unreachable" in note for note in notes)
    if not quiet and not unread:
        print("ROUTINE-STATUS: ok %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    elif not unread:
        # A bill only the owner can chase: a repair turn would have nothing in it to edit.
        print("ROUTINE-STATUS: decision %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    else:
        # An unread Stripe or client list is a day the billing went unchecked: somebody looks at it.
        print("ROUTINE-STATUS: attention %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))


def main():
    dry = "--dry-run" in sys.argv
    now = datetime.now(CENTRAL)
    today = now.strftime("%Y-%m-%d")
    print("%s %s" % (now.strftime("%Y-%m-%d %H:%M %Z"), "dry run" if dry else "run"))

    if "--test" in sys.argv:
        print("sent test", send("Client billing monitor: test",
                                "A test from the client billing monitor on the Pi: delivery works."))
        print("ROUTINE-STATUS: ok sent a delivery test")
        return 0

    stored = load_state()
    state = copy.deepcopy(stored) if dry else stored
    flags, billing_read, notes = look(state, now)
    due = reconcile(state, flags, billing_read, today)
    known = state["flags"]
    print("  %s; %d open, %d due" % ("; ".join(notes), len(flags), len(due)))
    for key in sorted(flags):
        seen = known[key]
        print("  %s %s: %s (%d sent, first seen %s)" % (
            "DUE  " if key in due else "quiet", flags[key]["client"], flags[key]["problem"],
            seen["send_count"], seen["first_seen"]))

    if not due:
        print("  nothing to report")
    elif state.get("last_email") == today:
        print("  already emailed today")
        due = []
    else:
        subject, text = compose(flags, due, known)
        if dry:
            print("\n--- would send to %s\nSubject: %s\n\n%s\n---" % (RECIPIENT, subject, text))
            said(notes, flags, due, known)
            return 0
        try:
            print("  sent", send(subject, text))
        except Exception as problem:
            # Nothing is counted as sent, so tomorrow's run tries again.
            print("  email failed: %s" % problem)
            save_state(state)
            return 1
        for key in due:
            known[key]["send_count"] += 1
            known[key]["last_sent"] = today
        state["last_email"] = today
    if not dry:
        save_state(state)
    said(notes, flags, due, known)
    return 0


if __name__ == "__main__":
    sys.exit(main())
