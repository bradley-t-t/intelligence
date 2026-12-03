#!/usr/bin/env python3
"""Prints a Stripe Checkout link for one agreed build. Without --confirm it only prints the price.

    ~/bin/payment-link.py <email> --business <name> [--build <dollars>] [--confirm]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

SITE = os.environ.get("TAYLORURL_SITE") or "https://www.taylorurl.com"
SUPABASE_URL = os.environ.get("SUPABASE_URL") or "https://gujgtjqqurildqurpffh.supabase.co"

# The account the link is opened as. The site checks this account's admin role,
# so a wrong value here is refused, not trusted.
ADMIN_EMAIL = os.environ.get("TAYLORURL_ADMIN_EMAIL") or "trenton@taylorurl.com"

TIMEOUT = 20

EMAIL = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


def fail(message):
    print(message, file=sys.stderr)
    raise SystemExit(1)


def cents(text, what):
    """Dollars from the command line as whole cents. Uses Decimal, not float:
    a float can turn 1800.10 into 180009 cents and charge a penny short."""
    cleaned = str(text).strip().lstrip("$").replace(",", "")
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        fail(f"The {what} has to be an amount in dollars, not {text!r}.")
    if amount != amount.quantize(Decimal("0.01")):
        fail(f"The {what} has to land on a whole cent, not {text!r}.")
    if amount <= 0:
        fail(f"The {what} has to be more than nothing.")
    return int(amount * 100)


def dollars(amount_cents):
    """Cents as somebody reads them aloud."""
    return "${:,.2f}".format(Decimal(amount_cents) / 100)


def post(url, payload, headers):
    """One JSON POST. On an error it reads the response body, because urllib's
    error alone only says `HTTP Error 400: Bad Request`."""
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read().decode() or "{}"), answer.status
    except urllib.error.HTTPError as refused:
        raw = refused.read().decode(errors="replace")
        try:
            return json.loads(raw or "{}"), refused.code
        except json.JSONDecodeError:
            return {"error": raw.strip()[:400] or refused.reason}, refused.code
    except urllib.error.URLError as unreachable:
        fail(f"{url} could not be reached: {unreachable.reason}")


def admin_session():
    """An access token for the admin account. The service role key gets a one-time
    sign-in token and trades it for a session, so no password is stored and no email is sent."""
    service_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not service_key:
        fail(
            "SUPABASE_SERVICE_ROLE_KEY is not set. Run this through\n"
            "  ~/bin/with-credential.py "
            "supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY -- ..."
        )

    keyed = {"apikey": service_key, "Authorization": f"Bearer {service_key}"}
    made, status = post(
        f"{SUPABASE_URL}/auth/v1/admin/generate_link",
        {"type": "magiclink", "email": ADMIN_EMAIL},
        keyed,
    )
    if status >= 400:
        fail(
            f"The auth server would not open a session for {ADMIN_EMAIL}: "
            f"{made.get('msg') or made.get('error_description') or made.get('error') or status}"
        )

    # Newer releases nest the token under `properties`, older ones leave it at
    # the top level. Both are read rather than one being assumed.
    held = made.get("properties") or made
    token = held.get("hashed_token")
    if not token:
        fail("The auth server answered without a token to exchange.")

    session, status = post(
        f"{SUPABASE_URL}/auth/v1/verify",
        {"type": "magiclink", "token_hash": token},
        {"apikey": service_key},
    )
    access = session.get("access_token")
    if status >= 400 or not access:
        fail(
            "The one-time token would not exchange for a session: "
            f"{session.get('msg') or session.get('error') or status}"
        )
    return access


def ask(payload, token):
    """One question or one instruction, put to the site's own endpoint."""
    answer, status = post(
        f"{SITE}/api/checkout-link", payload, {"Authorization": f"Bearer {token}"}
    )
    if status >= 400:
        fail(f"The checkout was refused: {answer.get('error') or status}")
    return answer


def print_quote(who, priced):
    """What is about to be charged, in the words somebody agreed to it in."""
    build, monthly = priced["build_cents"], priced["monthly_cents"]
    print("")
    print(f"  {who}")
    print("")
    for label, amount, quoted in (
        ("Build, once", build, priced.get("build_quoted")),
        ("Care, monthly", monthly, priced.get("monthly_quoted")),
    ):
        note = "quoted" if quoted else "the published figure"
        print(f"  {label:<16}{dollars(amount):>12}   {note}")
    print("")
    print(
        f"  {'Charged today':<16}{dollars(build + monthly):>12}   "
        f"plus tax, then {dollars(monthly)} a month"
    )
    print("")


def rerun_command(args):
    """The same run with `--confirm` on it, ready to be read and typed."""
    tail = []
    if args.business:
        tail.append(f"--business {args.business!r}")
    if args.website:
        tail.append(f"--website {args.website!r}")
    if args.build:
        tail.append(f"--build {args.build}")
    if args.monthly:
        tail.append(f"--monthly {args.monthly}")
    tail.append("--confirm")
    return [
        "~/bin/with-credential.py \\",
        "    supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY \\",
        f"    -- ~/bin/payment-link.py {args.email} \\",
        "    " + " ".join(tail),
    ]


def when(stamp):
    """An expiry as a person reads a clock, and how long that leaves."""
    moment = datetime.datetime.fromtimestamp(stamp).astimezone()
    left = moment - datetime.datetime.now().astimezone()
    hours, seconds = divmod(max(int(left.total_seconds()), 0), 3600)
    return moment.strftime("%a %-d %b at %-I:%M %p %Z"), f"{hours}h {seconds // 60}m"


def main():
    parser = argparse.ArgumentParser(
        description="Open a TaylorURL checkout for one prospect.",
    )
    parser.add_argument("email", help="the address the receipt and the build attach to")
    parser.add_argument("--business", default="", help="the business the site is for")
    parser.add_argument("--website", default="", help="the site they have now, if any")
    parser.add_argument("--build", default="",
                        help="the build in dollars, when quoted above the floor")
    parser.add_argument("--monthly", default="",
                        help="the monthly in dollars, when quoted above the floor")
    parser.add_argument("--confirm", action="store_true",
                        help="open the checkout; without it nothing is created")
    args = parser.parse_args()

    email = args.email.strip().lower()
    if not EMAIL.match(email):
        fail(f"{args.email!r} is not an address a receipt could reach.")
    args.email = email

    payload = {"email": email}
    if args.business:
        payload["business_name"] = args.business
    if args.website:
        payload["website"] = args.website
    if args.build:
        payload["build_cents"] = cents(args.build, "build")
    if args.monthly:
        payload["monthly_cents"] = cents(args.monthly, "monthly")

    who = f"{args.business} <{email}>" if args.business else email
    token = admin_session()

    if not args.confirm:
        # Asking the price only reads: the site answers before it calls Stripe,
        # so nothing is created.
        print_quote(who, ask({**payload, "preview": True}, token))
        print("Nothing has been created. To open this checkout:")
        print("")
        for line in rerun_command(args):
            print("  " + line)
        print("")
        return

    opened = ask(payload, token)
    print_quote(who, opened)
    print(f"  {opened['url']}")
    print("")
    clock, left = when(opened["expires_at"])
    print(f"Good until {clock}, {left} from now. Run this again for a fresh one.")
    print("")


if __name__ == "__main__":
    main()
