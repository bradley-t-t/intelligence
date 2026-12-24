#!/usr/bin/env python3
"""Job Watch: reads what the owner's timed jobs left behind and files one `tooling` ticket for each job
that keeps failing or misses its goal. Hourly on Sunday, no Claude turn: job_watch.py [--dry-run]."""
import json
import os
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
# Installed, every module sits beside this file; in a checkout each is in its own layer's folder.
sys.path[:0] = [BASE, os.path.expanduser("~/bin")] + [
    os.path.join(BASE, os.pardir, os.pardir, layer, "jobs") for layer in ("constants", "models", "utils")]
from JobWatchConfig import DRY  # noqa: E402
from JobWatchFeedService import feeds, live_chat, live_sites  # noqa: E402
from JobWatchGitHubService import github  # noqa: E402
from JobWatchInstallService import installs  # noqa: E402
from JobWatchPgCronService import pg_cron  # noqa: E402
from JobWatchReadService import Unreadable  # noqa: E402
from JobWatchSiteService import outages, sites  # noqa: E402
from JobWatchSpeedService import speed  # noqa: E402
from JobWatchTicketService import file_tickets  # noqa: E402
from JobWatchVercelService import jobs, site_runs, vercel  # noqa: E402

CONFIG = next((p for p in (os.path.join(BASE, "jobs.json"),
                           os.path.join(BASE, os.pardir, os.pardir, "constants", "jobs", "jobs.json"))
               if os.path.isfile(p)), None)


def main():
    try:
        with open(CONFIG) as handle:
            conf = json.load(handle)
    except (OSError, TypeError, ValueError) as error:
        print("job watch: no readable jobs.json beside the script (%s)" % error)
        print("ROUTINE-STATUS: attention Job Watch has no readable jobs.json")
        return 0
    found, notes, unread = [], [], []
    # Each source is read on its own, so one that cannot be read does not stop the rest.
    for name, source in (("jobs", jobs), ("site_runs", site_runs), ("vercel", vercel),
                         ("pg_cron", pg_cron), ("github", github), ("outages", outages), ("speed", speed),
                         ("live_chat", live_chat), ("live_sites", live_sites), ("feeds", feeds),
                         ("sites", sites), ("installs", installs)):
        try:
            got = source(conf[name], notes)
            found += got
        except Unreadable as error:
            if len(error.args) > 1:
                found += error.args[1]
            unread.append("%s: %s" % (name, error.args[0]))
        except (subprocess.TimeoutExpired, KeyError, ValueError, TypeError, OSError) as error:
            unread.append("%s: %s" % (name, error or type(error).__name__))
    try:
        file_tickets(found, conf, notes)
    except (Unreadable, subprocess.TimeoutExpired) as error:
        unread.append("tickets: %s" % error)
    print("job watch%s: %d findings" % (" (dry run)" if DRY else "", len(found)))
    for line in notes:
        print("  " + line)
    for item in found:
        print("  found: " + item["title"])
    for line in unread:
        print("  could not read " + line)
    # Attention when a source could not be read; a finding is not attention.
    if unread:
        print("ROUTINE-STATUS: attention Job Watch could not read %s" % ", ".join(u.split(":", 1)[0] for u in unread))
    else:
        print("ROUTINE-STATUS: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
