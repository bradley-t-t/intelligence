"""Job Watch's sources for live sites: which are down, and which a check's list leaves out."""
import datetime
import json
import os
import re
import socket
import subprocess
import time
import urllib.parse

import owner_config
from JobWatchConfig import UTC
from JobWatchReadService import Unreadable, gh, http_json, management_token
from JobWatchTextUtility import bare, clean_error, local, span
from JobWatchTicketService import finding


def outages(conf, notes):
    """A site or server the uptime monitor has had down for longer than `down_minutes`."""
    folder = os.path.expanduser(conf["dir"])
    try:
        with open(os.path.join(folder, "state.json")) as handle:
            state = json.load(handle)
        with open(os.path.join(folder, "config.json")) as handle:
            sites = {s["url"]: s for s in json.load(handle)["sites"]}
        age = time.time() - os.path.getmtime(os.path.join(folder, "state.json"))
    except (OSError, ValueError, KeyError) as error:
        raise Unreadable("the uptime monitor's records: %s" % error)
    details = {}
    try:
        with open(os.path.join(folder, "failures.jsonl"), "rb") as handle:
            handle.seek(max(0, os.path.getsize(handle.name) - 262144))
            for line in handle.read().decode("utf-8", "replace").splitlines()[1:]:
                try:
                    row = json.loads(line)
                    details[row["url"]] = row.get("detail", "")
                except (ValueError, KeyError):
                    continue
    except OSError:
        pass
    results = []
    if age > conf["stale_minutes"] * 60:
        results.append(finding("uptime-monitor-stopped", "The uptime monitor has stopped recording",
                               "checks every site and server from outside once a minute; the status page reads it",
                               ["Its state file was last written %s ago." % span(age)],
                               ["`systemctl status uptime-monitor.timer` on the Pi", "`%s/state.json`" % conf["dir"]]))
    by_host = {}
    for url, entry in state.items():
        if not entry.get("down") or entry.get("paused") or url not in sites:
            continue
        since = entry.get("down_since") or time.time()
        if time.time() - since < conf["down_minutes"] * 60:
            continue
        by_host.setdefault(urllib.parse.urlsplit(url).hostname, []).append((url, entry, since))
    for host, down in by_host.items():
        try:
            addresses = socket.gethostbyname_ex(host)[2]
        except OSError:
            addresses = []
        since = min(s for _, _, s in down)
        facts = ["%s (%s) has failed every check since %s, %s ago; last answer: `%s`."
                 % (sites[url]["name"], url, local(datetime.datetime.fromtimestamp(s, UTC)), span(time.time() - s),
                    clean_error(details.get(url, "unknown"))) for url, _, s in down]
        if addresses:
            facts.append("%s resolves to %s." % (host, ", ".join(addresses)))
        names = " and ".join(sites[url]["name"] for url, _, _ in down)
        results.append(finding("outage-%s" % host.replace(".", "-"), "%s down for %s" % (names, span(time.time() - since)),
                               "a site or server the uptime monitor checks every minute",
                               facts, ["`%s/failures.jsonl` and `history.jsonl` on the Pi" % conf["dir"]],
                               [host] + addresses))
    notes.append("outages: %d sites, %d hosts down over %d min" % (len(sites), len(by_host), conf["down_minutes"]))
    return results


SITE_REPOS = """query($o: String!, $after: String) { repositoryOwner(login: $o) { repositories(first: 100,
  after: $after, isArchived: false, ownerAffiliations: OWNER) { pageInfo { hasNextPage endCursor }
  nodes { nameWithOwner homepageUrl deployments { totalCount } } } } }"""


def site_lists(conf):
    """Each check's own hand list of sites, as bare hosts."""
    lists = {}
    try:
        with open(os.path.expanduser(conf["uptime"])) as handle:
            lists["the uptime monitor (`%s`)" % conf["uptime"]] = {bare(s["url"]) for s in json.load(handle)["sites"]}
        with open(os.path.expanduser(conf["reporter"])) as handle:
            lists["the error reporter's allowed origins (`%s`)" % conf["reporter"]] = {
                bare(o) for o in json.load(handle)["allowed_origins"]}
        with open(os.path.expanduser(conf["roster"])) as handle:
            roster = {bare(v.get("origin") or k) for k, v in json.load(handle)["sites"].items()}
    except (OSError, ValueError, KeyError, AttributeError) as error:
        raise Unreadable("a site list: %s" % error)
    repo, path = conf["portfolio"]["repo"], conf["portfolio"]["path"]
    done = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github.raw",
                           "repos/%s/contents/%s" % (repo, path)], capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise Unreadable("the portfolio rows in %s: %s" % (repo, (done.stderr or done.stdout).strip()[-200:]))
    portfolio = {bare(u) for u in re.findall(r"""url:\s*['"]([^'"]+)""", done.stdout)}
    lists["Daily Maintenance (the roster `%s` and the portfolio rows in %s)" % (conf["roster"], repo)] = roster | portfolio
    return lists


def sites(conf, notes):
    """A live site missing from a check's hand list or leaving GitHub no deployment record (so the live check
    passes it without loading it after a merge), and Supabase edge functions the uptime monitor never loads."""
    lists = site_lists(conf)
    ignored = conf.get("ignore_hosts") or {}
    served = {}
    for owner in owner_config.get("github.owners") or []:
        after = None
        while True:
            args = ["api", "graphql", "-f", "query=" + SITE_REPOS, "-f", "o=" + owner]
            if after:
                args += ["-f", "after=" + after]
            page = gh(*args)["data"]["repositoryOwner"]["repositories"]
            for repo in page["nodes"]:
                host = bare(repo.get("homepageUrl") or "")
                if host and not any(host == i or host.endswith("." + i) for i in ignored):
                    served.setdefault(host, []).append((repo["nameWithOwner"], repo["deployments"]["totalCount"]))
            if not page["pageInfo"]["hasNextPage"]:
                break
            after = page["pageInfo"]["endCursor"]
    results = []
    links = ["The lists: %s" % "; ".join(lists), "Live sites are read from each repository's website field on GitHub; "
             "a host that is not one of the owner's sites goes under `sites.ignore_hosts` in `jobs.json`, with why"]
    for host, repos in sorted(served.items()):
        names = ", ".join(r for r, _ in repos)
        missing = [name for name, hosts in lists.items() if host not in hosts]
        if missing:
            results.append(finding("site-unlisted-%s" % host.replace(".", "-"),
                                   "Live site %s is missing from %d of the site lists" % (host, len(missing)),
                                   "every live site is on each check's list, so its errors, outages and slow "
                                   "pages are seen", ["%s (the website of %s) is not on: %s." % (host, names, "; ".join(missing))],
                                   links))
        # A host with no deployment record is only counted: Ship Watch loads these after each
        # green push and files its own `ship:` ticket (SHIP.md step 7).
    uptime = next(hosts for name, hosts in lists.items() if name.startswith("the uptime monitor"))
    notes.append("sites: %d live, %d lists, %d hosts with no deployment record" % (
        len(served), len(lists), sum(1 for r in served.values() if not any(c for _, c in r))))
    try:
        token = management_token()
        projects, _ = http_json("https://api.supabase.com/v1/projects", {"Authorization": "Bearer " + token})
        served_functions = 0
        for project in projects or []:
            functions, _ = http_json("https://api.supabase.com/v1/projects/%s/functions" % project["id"],
                                     {"Authorization": "Bearer " + token})
            active = [f["slug"] for f in functions or [] if f.get("status") == "ACTIVE"]
            if not active:
                continue
            served_functions += 1
            host = "%s.supabase.co" % project["id"]
            if host not in uptime:
                results.append(finding("functions-unwatched-%s" % project["id"],
                                       "Edge functions of %s are loaded by no check" % project["name"],
                                       "an edge function deploys with no deployment record, so only the uptime "
                                       "monitor loading its project shows it is answering",
                                       ["Supabase project %s (%s) serves %d active edge functions, and the uptime "
                                        "monitor has no row on %s." % (project["name"], project["id"], len(active), host)],
                                       ["`%s` on the Pi" % conf["uptime"]]))
        notes.append("sites: %d Supabase projects serve edge functions" % served_functions)
    except Unreadable as error:
        raise Unreadable("edge functions: %s" % error.args[0], results)
    return results
