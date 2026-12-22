#!/usr/bin/env python3
"""Whether the Pi is alive, judged by how old its status feed is and when its routine watchdog last ran.
Off the tailnet the feed's name does not resolve, so a failed read is retried on the Pi over ssh.

  HeartbeatService.py check [--url U] [--max-age-minutes N]

Exits 0 when the feed is fresh, 1 when it is stale or unreachable. STATUS_FEED overrides the URL.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from pathlib import Path
from urllib.request import Request, urlopen


def _profile():
    """The owner's profile reader (owner_config.py): constants/profiles in the checkout,
    or ~/lib or ~/bin on the host."""
    import importlib.util
    here = Path(__file__).resolve().parent
    for path in (here.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 Path.home() / "lib" / "owner_config.py",
                 Path.home() / "bin" / "owner_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("owner_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


def setting(key, default=None):
    """One value from the owner's profile, or the default where none is set."""
    module = _profile()
    return module.get(key, default) if module else default


# The host's public feed (host.url in the profile).
FEED = (setting("host.url") or "").rstrip("/") + "/status.json" if setting("host.url") else ""

# A read taken on the Pi crosses the network twice, so it is slower than the
# direct one by the width of a round trip rather than of a fetch.
HOP_TIMEOUT = 120

# The Pi over ssh, for the read that has to happen on the tailnet itself.
PI_HOST = os.environ.get("PI_HOST") or setting("host.ssh", "")

# The reporter rebuilds the feed every two minutes. Fifteen leaves room for a
# slow rebuild or two without leaving room for an outage.
MAX_AGE_MINUTES = 15

# The routine watchdog runs every fifteen minutes. An hour leaves room for three missed runs.
MAX_WATCHDOG_MINUTES = 60


def read_feed(url, timeout=20):
    request = Request(url, headers={"User-Agent": "status-heartbeat/1.0"})
    with urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def read_feed_via_pi(url, timeout=HOP_TIMEOUT):
    """The same feed, fetched on the Pi (PI_HOST) and handed back over ssh,
    because the feed's MagicDNS name only resolves on the tailnet."""
    command = "curl -fsS --max-time 20 %s" % shlex.quote(url)
    done = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", PI_HOST, command],
        capture_output=True, text=True, timeout=timeout,
    )
    if done.returncode != 0:
        raise OSError(done.stderr.strip() or "the Pi did not answer")
    return json.loads(done.stdout)


def age_minutes(stamp):
    when = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - when).total_seconds() / 60.0


def check(url, limit):
    route = "directly"
    try:
        feed = read_feed(url)
    except HTTPError as error:
        # The server answered, so the machine is up and the answer is its own.
        return 1, "the feed answered HTTP %d" % error.code
    except ValueError as error:
        return 1, "the feed is unreadable: %s" % error
    except (URLError, OSError) as error:
        direct = getattr(error, "reason", error)
        try:
            feed = read_feed_via_pi(url)
        except (URLError, OSError, ValueError, subprocess.SubprocessError) as hop:
            return 1, ("the feed is unreachable: %s directly, and %s through "
                       "the Pi. Both routes failed, so this is the machine "
                       "rather than the route." % (direct, hop))
        route = "through the Pi"
    stamp = feed.get("updated_at")
    if not stamp:
        return 1, "the feed carries no updated_at, so its age cannot be read"
    try:
        age = age_minutes(stamp)
    except ValueError:
        return 1, "the feed's updated_at is unreadable: %r" % stamp
    sites = len(feed.get("sites") or [])
    if age > limit:
        return 1, ("the feed, read %s, was last rebuilt %.0f minutes ago, past "
                   "the %d minute mark. The collector and the monitor both "
                   "run on that machine, so an empty ticket queue right now "
                   "says nothing about the sites." % (route, age, limit))
    watched = feed.get("routines_checked_at")
    try:
        gap = age_minutes(watched)
    except (TypeError, ValueError):
        return 1, "the feed does not say when the routine watchdog last ran: %r" % watched
    if gap > MAX_WATCHDOG_MINUTES:
        return 1, ("the routine watchdog last ran %.0f minutes ago, past the %d minute mark, "
                   "so a missed routine would not be caught" % (gap, MAX_WATCHDOG_MINUTES))
    return 0, ("the feed rebuilt %.0f minute(s) ago over %d site(s), read %s; the routine watchdog ran "
               "%.0f minute(s) ago" % (age, sites, route, gap))


def main():
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("verb", nargs="?", default="")
    parser.add_argument("--url", default=os.environ.get("STATUS_FEED") or FEED)
    parser.add_argument("--max-age-minutes", type=int, default=MAX_AGE_MINUTES)
    args = parser.parse_args()
    if args.verb != "check":
        print(__doc__.strip(), file=sys.stderr)
        return 2
    code, message = check(args.url, args.max_age_minutes)
    print(message, file=sys.stderr if code else sys.stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
