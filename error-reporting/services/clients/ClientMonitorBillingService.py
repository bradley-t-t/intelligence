"""Finds what needs a look in each client's Stripe billing: late bills, declines, plans in trouble,
cards about to expire, disputes and refunds."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ClientMonitorSourceService import Unreachable, stripe_get, stripe_list

DASHBOARD = "https://dashboard.stripe.com"
CENTRAL = ZoneInfo("America/Chicago")

ENDED_WITHIN = timedelta(days=60)
# Declines, refunds and lost disputes are events rather than states, so each is
# looked for this far back; one older than this has had its three emails.
EVENTS_WITHIN = timedelta(days=30)

# A plan in any of these has not ended, so its customer is a client.
LIVE = {"active", "trialing", "past_due", "unpaid", "incomplete", "paused"}
OPEN_DISPUTE = {"needs_response", "under_review", "warning_needs_response", "warning_under_review"}
PLAN_TROUBLE = {
    "past_due": "the plan is past due: its latest bill hasn't been paid",
    "unpaid": "the plan is marked unpaid: Stripe has stopped retrying its bills",
    "incomplete": "the plan's first payment hasn't gone through",
    "incomplete_expired": "the plan's first payment never went through, so Stripe let it expire",
}
CANCELED_FOR = {
    "payment_failed": "Stripe canceled the plan because its payments failed",
    "payment_disputed": "Stripe canceled the plan because a payment was disputed",
}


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
    spent = roster.get("letters_spent") or {}   # an older stored list has none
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
            letters = spent.get(bill.get("number") or bill["id"])
            if letters:
                # A fresh key, so the bill is emailed again once its letters stop.
                flags["letters-spent:%s" % bill["id"]] = flag(
                    client, "%s; the site wrote %d late payment letters, the last on %s, and "
                    "sends no more, so it is yours to chase"
                    % (problem, letters["letters"], letters["last_sent"]),
                    money(bill.get("amount_remaining"), bill.get("currency")),
                    "due %s" % day(due), "%s/invoices/%s" % (DASHBOARD, bill["id"]))
                continue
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
                problem = PLAN_TROUBLE[status]
                if status == "past_due":
                    # Stripe retries only a bill it charges; an emailed invoice waits for the client to pay it.
                    problem += (" and Stripe is retrying it"
                                if plan.get("collection_method") == "charge_automatically"
                                else " and it was sent as an invoice, so nothing retries it")
                flags["plan:%s:%s" % (plan["id"], status)] = flag(
                    client, problem, plan_amount(plan),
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
