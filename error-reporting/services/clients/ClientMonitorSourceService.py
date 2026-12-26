"""Reads the client monitor's two sources: Stripe, with a read-only key, and the client list in Supabase."""
import json
import os
import time
import urllib.parse
import urllib.request
from urllib.error import HTTPError, URLError

STRIPE = "https://api.stripe.com/v1"
SUPABASE = "https://gujgtjqqurildqurpffh.supabase.co"
USER_AGENT = "sunday-client-monitor/1.0"   # Cloudflare refuses urllib's own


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
    """Who to leave out, the business name for each customer with a site, and the bills
    that have had all their late payment letters."""
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not key:
        raise Unreachable("its Supabase key wasn't available")
    headers = {"apikey": key, "Authorization": "Bearer %s" % key}
    # The site's Monday letters read the same view, so both leave out the same customers.
    alone = fetch(SUPABASE + "/rest/v1/billing_left_alone?select=stripe_customer", headers)
    spent = fetch(SUPABASE + "/rest/v1/billing_letters_spent?select=invoice,letters,last_sent",
                  headers)
    sites = fetch(SUPABASE + "/rest/v1/client_sites?select=domain,stripe_customer,note", headers)
    skip = {row["stripe_customer"].strip().lower() for row in alone if row.get("stripe_customer")}
    names = {}
    for site in sites:
        customer = site.get("stripe_customer")
        if not customer or customer.lower() in skip:
            continue
        # The note opens with the business name and sometimes goes on after a comma.
        name = (site.get("note") or "").split(",")[0].strip() or site["domain"]
        names.setdefault(customer, [])
        if name not in names[customer]:
            names[customer].append(name)
    return {"skip": sorted(skip), "names": {c: " / ".join(n) for c, n in names.items()},
            "letters_spent": {row["invoice"]: row for row in spent if row.get("invoice")}}
