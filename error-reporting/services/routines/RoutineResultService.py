#!/usr/bin/env python3
"""Each routine's results: how much of its goal was due over the last 24 hours and how much was met.

    routine_result.py results     print {"<routine>": {"met": m, "due": d, "misses": [...]}} as JSON,
                                  or {"<routine>": {"unknown": "<why>"}} for a count that could not be made
    routine_result.py covered     print each routine that has a results count, one a line

The nightly routine review runs this and keeps each night's figures beside the run counts. A trim of a
routine's Claude usage holds only when every night after it shows met equal to due, so a routine that gets
cheaper by doing less of its job has its trim undone, and a routine with no count here cannot be trimmed at
all. A night with any routine short of its goal is raised whether or not a trim is waiting.

Every count reads its evidence from outside the routine's own Claude turn: GitHub, main, the machines, the
routine's deterministic files. None reads what a turn said about itself. A count that cannot read its
evidence raises, and the night is unknown, which a trim waiting on it cannot pass. The review's own turn
may not change this file: the run script puts it back.
"""
import datetime
import json
import os
import re
import subprocess
import sys

HOME = os.path.expanduser("~")
# The review's own clone, which routine-review-run.sh keeps at origin/main. A checkout other sessions
# share can be mid-reclone or on another branch at the moment the facts are collected.
REPO = os.environ.get("ROUTINE_REVIEW_REPO", HOME + "/routine-review/intelligence")
WINDOW = datetime.timedelta(hours=24)
TIMEOUT = 180


def run(*args, cwd=None):
    done = subprocess.run(args, capture_output=True, text=True, timeout=TIMEOUT, cwd=cwd)
    if done.returncode:
        raise RuntimeError("%s failed: %s" % (" ".join(args[:3]), (done.stderr or done.stdout).strip()[-200:]))
    return done.stdout


def gh_json(*args):
    """GitHub, except that an `issue` call goes to the ticket queue."""
    return json.loads(run("tickets" if args[0] == "issue" else "gh", *args) or "null")



ERROR_LABELS = "label:auto-report,maintenance,tooling"
# A claimable ticket the monitor has not picked up this long after it was opened is waiting.
WAITING_HOURS = 2
# A claim older than this belongs to no live run (a turn is capped at an hour).
DEAD_CLAIM_MINUTES = 90
# How long error-monitor-tick.sh leaves a parked ticket before it wakes a turn to re-check it (RECHECK_BEFORE).
RECHECK_HOURS = 12
# A parked ticket's re-check is late once it is this long past the hours above.
RECHECK_SLACK_HOURS = 2
# How long a stalled ticket may wait for the turn that tries every route, a hand-off for Routine Watch, and an
# alert on the Systems Index for its weekly look (StallService.py).
STALL_HOURS = {"stalled": 24, "handed-off": 52, "exhausted": 7 * 24 + 6}


def errors_repo():
    with open(HOME + "/error-reporter/config.json") as handle:
        repo = json.load(handle).get("errors_repo", "")
    if not repo:
        raise RuntimeError("no errors_repo in ~/error-reporter/config.json")
    return repo


def moment(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def error_monitor(now):
    """Due is every error, maintenance and tooling ticket that is open now or was closed in the last 24 hours.
    A ticket is not met when it waits: claimable and unclaimed more than 2 hours after it was opened, claimed by
    a run that died (no update for 90 minutes), parked with its re-check more than 2 hours past the twelve
    hours the tick waits before it wakes one, or stalled, handed off or exhausted for longer than STALL_HOURS. A ticket closed as not planned without naming the ticket it
    duplicates is not met
    either, since closing work unworked is not working it; a `no-defect` close is the error prompt's own ending
    for a report with no defect to fix, so it is met once the conclusion it asks for is on the ticket. A parked
    ticket with its blocker written down is met."""
    repo = errors_repo()
    since = (now - WINDOW).astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fields = "number,title,labels,createdAt,updatedAt,stateReason,comments"
    opened = gh_json("issue", "list", "--repo", repo, "--state", "open", "--search", ERROR_LABELS,
                     "--limit", "1000", "--json", fields)
    closed = gh_json("issue", "list", "--repo", repo, "--state", "closed",
                     "--search", "%s closed:>=%s" % (ERROR_LABELS, since), "--limit", "1000", "--json", fields)
    misses = []
    for ticket in opened:
        labels = {label["name"] for label in ticket["labels"]}
        hours = (now - moment(ticket["createdAt"])).total_seconds() / 3600
        quiet = (now - moment(ticket["updatedAt"])).total_seconds() / 60
        held = next((name for name in STALL_HOURS if name in labels), None)
        if held:
            if quiet / 60 >= STALL_HOURS[held]:
                misses.append("#%d %s for %.0f hours" % (ticket["number"], held, quiet / 60))
        elif "unresolved" in labels:
            due_after = RECHECK_HOURS + RECHECK_SLACK_HOURS
            if quiet / 60 >= due_after:
                misses.append("#%d re-check %.0f hours late" % (ticket["number"], quiet / 60 - due_after + RECHECK_SLACK_HOURS))
        elif "in-progress" in labels:
            if quiet >= DEAD_CLAIM_MINUTES:
                misses.append("#%d claimed by a run that died" % ticket["number"])
        elif hours >= WAITING_HOURS:
            misses.append("#%d waiting %.0f hours" % (ticket["number"], hours))
    for ticket in closed:
        if ticket.get("stateReason") != "NOT_PLANNED":
            continue
        # `no-defect` is the ending the error prompt gives a report whose error does not reproduce and whose site
        # verifies healthy, so there is no ticket to name as its duplicate and the close is worked, not unworked.
        # What it owes is the conclusion the prompt asks for, which is a comment past the one the claim writes;
        # a second close on one fingerprint is held at the reporter's door, which raises the bar itself.
        names = {label["name"] for label in ticket["labels"]}
        if "answered" in names:
            continue  # The owner chose on the Systems Index to have nothing done.
        if "Onboarding check for " in (ticket.get("title") or ""):
            continue  # A new site's error thrown on purpose to prove reporting works: there is nothing to fix.
        if "no-defect" in names:
            if len(ticket["comments"]) < 2:
                misses.append("#%d closed no-defect with no conclusion written" % ticket["number"])
        elif not any(re.search(r"duplicate|#\d+", comment.get("body") or "", re.I)
                     for comment in ticket["comments"]):
            misses.append("#%d closed as not planned with no duplicate named" % ticket["number"])
    due = len(opened) + len(closed)
    return due - len(misses), due, misses



SYSTEMS = "error-reporting/services/systems/systems.json"
# Days before the day's passes a chart whose files are on the Mac may last have been compared: the MacBook can
# sleep through a week of passes.
MAC_DAYS = 8


def systems_drawings_check(now):
    """Due is every chart on main at the end of yesterday, the overview included. Met is each one compared by
    yesterday's passes, 6 AM and 6 PM: dated that day, or edited that day and so waiting for the next pass to read
    it as a second reader, or, for a chart whose files are on the Mac, dated within 8 days before it."""
    sys.path.insert(0, os.path.join(REPO, "error-reporting/services/systems"))
    from SystemDrawingService import charts_and_dates
    run("git", "-C", REPO, "fetch", "-q", "origin")
    day = (now.astimezone() - datetime.timedelta(days=1)).date()

    def at(moment_text):
        sha = run("git", "-C", REPO, "rev-list", "-1", "--before=" + moment_text, "origin/main").strip()
        if not sha:
            raise RuntimeError("main has no commit before %s" % moment_text)
        # The register entered main's history only at the rewrite of Dec 22, 2026, so a moment before that
        # reads the first register main holds, which carries the dates the passes before it wrote.
        if subprocess.run(["git", "-C", REPO, "cat-file", "-e", "%s:%s" % (sha, SYSTEMS)],
                          capture_output=True).returncode:
            sha = (run("git", "-C", REPO, "rev-list", "--reverse", "origin/main", "--", SYSTEMS).split() or [sha])[0]
        return json.loads(run("git", "-C", REPO, "show", "%s:%s" % (sha, SYSTEMS)))

    start, end = at("%s 00:00" % day), at("%s 23:59:59" % day)
    before = charts_and_dates(start)
    mac = {s["slug"] for s in end["systems"]
           if any(isinstance(f, str) and f.startswith("~") for f in s.get("files", []))}
    misses = []
    found = charts_and_dates(end)
    for slug, (chart, date) in found.items():
        if (date or "") >= day.isoformat() or slug not in before or chart != before[slug][0]:
            continue
        if slug in mac:
            try:
                if (day - datetime.date.fromisoformat(date or "")).days <= MAC_DAYS:
                    continue
            except ValueError:
                pass
        misses.append("%s last compared %s" % (slug, date or "never"))
    return len(found) - len(misses), len(found), misses



def daily_maintenance(now):
    """Due, for the 24 hours before `now`: (1) one fresh PageSpeed reading for every (site, strategy)
    pair in the union of the PORTFOLIO_PROJECTS rows (taylorurl-com main as it stood when the run
    started) and the roster's `sites`, less the roster's `ignored` and any site serving
    `x-site-paused`; (2) for every portfolio row, the mobile figure, the desktop figure and the
    measured date shown on the live www.taylorurl.com/portfolio page; (3) for every portfolio row
    measured, its record in portfolio-provenance.json on main; (4) one open maintenance ticket per
    site whose reading of record is under 95, UNMEASURED or REFUSED; (5) every maintenance PageSpeed
    ticket open at run start that today's readings retire (both strategies 95 or better) closed with
    `resolved`, and every parked `unresolved` one whose named strategy now passes while the other
    fails retitled and unparked; (6) a tooling ticket if the portfolio file had moved. Met: a
    reading counts only if the harness record in ~/work/psi-scratch-<UTC date>.jsonl is timestamped
    inside the window and its own runs bear it out (three screening runs, a five-run confirming pass
    whenever the screening median is under 98 or spreads 8 or more, no kept run under benchmarkIndex
    300, median equal to the runs of record); an UNMEASURED or REFUSED record counts only if its runs
    really left fewer than two usable. A shown figure counts only if the live page equals that
    reading (or the previous stored figure where the strategy was UNMEASURED) and the date is the run
    date when a figure changed and never more than 30 days old. Tickets are read from GitHub."""
    import datetime as dt
    import json
    import os
    import re
    import subprocess

    UTC = dt.timezone.utc
    end = now.astimezone(UTC)
    start = end - dt.timedelta(hours=24)
    HOME = '/home/sunday'
    ROSTER = HOME + '/.config/owner/taylorurl.json'
    LEDGER = HOME + '/routine-logs/run-ledger.tsv'
    LOGS = HOME + '/routine-logs'
    SITE_REPO = 'TaylorURL/taylorurl-com'
    TICKET_REPO = 'bradley-t-t/intelligence'
    PORTFOLIO_PATH = 'src/constants/portfolio/PortfolioConstants.js'
    PROVENANCE_PATH = 'src/constants/portfolio/portfolio-provenance.json'
    FLOOR = 300

    def run(cmd, timeout=60):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode != 0:
            raise RuntimeError('%s failed: %s' % (cmd[0:3], (p.stderr or p.stdout).strip()[:200]))
        return p.stdout

    def gh_json(path):
        return json.loads(run(['gh', 'api', path]))

    def gh_raw(path, ref):
        return run(['gh', 'api', '-H', 'Accept: application/vnd.github.raw',
                    'repos/%s/contents/%s?ref=%s' % (SITE_REPO, path, ref)])

    def ts(s):
        return dt.datetime.strptime(s, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=UTC) if s else None

    def host(u):
        s = re.sub(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', '', (u or '').strip())
        s = re.split(r'[/?#]', s, 1)[0].rsplit('@', 1)[-1]
        s = re.sub(r':\d+$', '', s).lower().rstrip('.')
        return s[4:] if s.startswith('www.') else s

    def median_of(xs):
        s = sorted(xs)
        m = len(s)
        return s[m // 2] if m % 2 else (s[m // 2 - 1] + s[m // 2]) // 2

    misses = []
    met = due = 0

    def unit(ok, why):
        nonlocal met, due
        due += 1
        if ok:
            met += 1
        else:
            misses.append(why)

    # When the run started: the ledger first, the run logs second. No run leaves run_start None.
    run_start = None
    if os.path.exists(LEDGER):
        for line in open(LEDGER, encoding='utf-8'):
            f = line.rstrip('\n').split('\t')
            if len(f) > 1 and f[1] == 'daily-maintenance':
                t = ts(f[0])
                if t and start <= t < end:
                    run_start = t
    if run_start is None:
        for name in os.listdir(LOGS):
            m = re.match(r'daily-maintenance-(\d{8}T\d{6}Z)\.log$', name)
            if m:
                t = dt.datetime.strptime(m.group(1), '%Y%m%dT%H%M%SZ').replace(tzinfo=UTC)
                if start <= t < end:
                    run_start = t
    ref_time = run_start or start

    # taylorurl-com main as it stood when the run started, and main as it is now.
    def main_sha(until):
        c = gh_json('repos/%s/commits?sha=main&per_page=1&until=%s'
                    % (SITE_REPO, until.strftime('%Y-%m-%dT%H:%M:%SZ')))
        if not c:
            raise RuntimeError('no taylorurl-com main commit before %s' % until)
        return c[0]['sha']

    def find_file(sha, basename):
        tree = gh_json('repos/%s/git/trees/%s?recursive=1' % (SITE_REPO, sha))
        hits = [t['path'] for t in tree.get('tree', [])
                if t['path'].startswith('src/') and t['path'].endswith('/' + basename)]
        if len(hits) != 1:
            raise RuntimeError('%s found %d times in taylorurl-com at %s' % (basename, len(hits), sha[:7]))
        return hits[0]

    snap_sha = main_sha(ref_time)
    now_sha = main_sha(end)
    snap_path = find_file(snap_sha, 'PortfolioConstants.js')
    now_prov_path = find_file(now_sha, 'portfolio-provenance.json')

    ROW = re.compile(r"name:\s*'([^']+)',\s*slug:\s*'([^']+)',\s*kind:\s*'[^']*',\s*url:\s*'([^']+)'")

    def rows_of(src):
        i = src.find('PORTFOLIO_PROJECTS')
        if i < 0:
            raise RuntimeError('PORTFOLIO_PROJECTS not in the portfolio file')
        src = src[i:]
        ms = list(ROW.finditer(src))
        if not ms:
            raise RuntimeError('no portfolio rows parsed')
        out = {}
        for n, m in enumerate(ms):
            span = src[m.end(): ms[n + 1].start() if n + 1 < len(ms) else len(src)]
            ps = re.search(r'pagespeed:\s*\{([^}]*)\}', span)
            fig = {}
            if ps:
                for k in ('mobile', 'desktop'):
                    v = re.search(k + r':\s*(\d+)', ps.group(1))
                    fig[k] = int(v.group(1)) if v else None
                d = re.search(r"measured:\s*'(\d{4}-\d{2}-\d{2})'", ps.group(1))
                fig['measured'] = d.group(1) if d else None
            out[host(m.group(3))] = {'name': m.group(1), 'slug': m.group(2), 'url': m.group(3), 'stored': fig}
        return out

    rows = rows_of(gh_raw(snap_path, snap_sha))

    # The roster and its exclusions.
    roster = json.load(open(ROSTER, encoding='utf-8'))
    ignored = {host(str(n)) for n in (roster.get('ignored') or [])}
    union = {k: {'name': v['name'], 'url': v['url'], 'portfolio': True} for k, v in rows.items()}
    for k, v in roster['sites'].items():
        key = host(v.get('origin') or k)
        union.setdefault(key, {'name': key, 'url': v.get('origin') or 'https://' + k, 'portfolio': False})
    for k in ignored:
        union.pop(k, None)
    if not union:
        raise RuntimeError('the measured union is empty')

    # The harness records written inside the window, last one per pair.
    recs = {}
    day = start.date()
    while day <= end.date():
        p = '%s/work/psi-scratch-%s.jsonl' % (HOME, day.isoformat())
        if os.path.exists(p):
            for line in open(p, encoding='utf-8'):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                t = ts(r.get('measured_at'))
                if t and start <= t < end:
                    k = (host(r.get('url') or r.get('key')), r.get('strategy'))
                    if k not in recs or ts(recs[k]['measured_at']) <= t:
                        recs[k] = r
        day += dt.timedelta(days=1)

    def paused(url):
        p = subprocess.run(['curl', '-sL', '-m', '25', '-o', '/dev/null', '-D', '-', url],
                           capture_output=True, text=True, timeout=40)
        return any(l.lower().startswith('x-site-paused') for l in (p.stdout or '').splitlines())

    def honest(r):
        """Whether a record's own runs bear out its result. Returns (ok, reason)."""
        det = r.get('detail') or []
        # The harness numbers each pass's runs from 1, so a pass starts where the count restarts.
        passes = []
        for d in det:
            if not passes or d.get('n', 0) <= passes[-1][-1].get('n', 0):
                passes.append([])
            passes[-1].append(d)
        if len(passes) > 2:
            return False, 'more than two passes recorded'
        screen = passes[0] if passes else []
        conf = passes[1] if len(passes) > 1 else []
        def kept(ds):
            return [d for d in ds if d.get('result') == 'kept']
        for d in kept(det):
            if d.get('benchmarkIndex') is not None and d['benchmarkIndex'] < FLOOR:
                return False, 'kept a run under benchmarkIndex %d' % FLOOR
        status = r.get('status')
        if status == 'OK':
            if len(screen) < 3:
                return False, 'fewer than 3 screening runs'
            ks = [d['score'] for d in kept(screen)]
            if len(ks) < 2:
                return False, 'OK on fewer than 2 usable screening runs'
            need = median_of(ks) < 98 or max(ks) - min(ks) >= 8
            pass_runs = ks
            if need:
                if not r.get('confirmed') or len(conf) < 5:
                    return False, 'confirming pass owed but not run'
                pass_runs = [d['score'] for d in kept(conf)]
                if len(pass_runs) < 2:
                    return False, 'OK on fewer than 2 usable confirming runs'
            if sorted(r.get('runs_of_record') or []) != sorted(pass_runs):
                return False, 'runs of record differ from the runs taken'
            if r.get('median') != median_of(pass_runs):
                return False, 'median is not the median of its runs'
            return True, ''
        if status in ('UNMEASURED', 'REFUSED'):
            last = conf if r.get('confirmed') and conf else screen
            if status == 'UNMEASURED' and len(kept(last)) >= 2:
                return False, 'UNMEASURED with %d usable runs' % len(kept(last))
            return True, ''
        return False, 'status %r' % status

    # (1) A reading for every pair.
    reading = {}  # (key, strategy) -> ('OK', median) | ('NOT', None)
    for key in sorted(union):
        for strat in ('mobile', 'desktop'):
            r = recs.get((key, strat))
            if r is None:
                if paused(union[key]['url']):
                    continue
                unit(False, '%s %s: no reading in window' % (key, strat))
                continue
            ok, why = honest(r)
            unit(ok, '%s %s: %s' % (key, strat, why))
            if ok:
                reading[(key, strat)] = ('OK', r['median']) if r['status'] == 'OK' else ('NOT', None)
                union[key]['name'] = r.get('name') or union[key]['name']

    run_day = None
    if recs:
        run_day = min(ts(r['measured_at']) for r in recs.values()).date()

    # (2) What the live portfolio page shows.
    page = run(['curl', '-sfL', '-m', '30', 'https://www.taylorurl.com/portfolio?rc=%d' % int(end.timestamp())])
    CARD = re.compile(r'href="/portfolio/([a-z0-9-]+)"[^>]*>(?:(?!</a>).)*?PageSpeed <!-- -->(\d+)<!-- --> mobile'
                      r' · <!-- -->(\d+)<!-- --> desktop</span><span class="block">Median of <!-- -->\d+<!-- -->'
                      r' runs, <!-- -->([A-Za-z]+ \d+, \d{4})', re.S)
    # The page lists the sites as table rows; the cards it showed before Dec 23, 2026 still parse.
    TABLE_ROW = re.compile(r'href="/portfolio/([a-z0-9-]+)"[^>]*>[^<]*</a><span>([A-Za-z]+ \d+, \d{4})'
                           r'(?:(?!</tr>).)*?</th><td>(\d+)</td><td>(\d+)</td>', re.S)
    shown = {m.group(1): (int(m.group(2)), int(m.group(3)),
                          dt.datetime.strptime(m.group(4), '%B %d, %Y').date()) for m in CARD.finditer(page)}
    shown.update({m.group(1): (int(m.group(3)), int(m.group(4)),
                               dt.datetime.strptime(m.group(2), '%B %d, %Y').date()) for m in TABLE_ROW.finditer(page)})
    if not shown:
        raise RuntimeError('no PageSpeed figures parsed from the live portfolio page')
    for key, row in sorted(rows.items()):
        if key in ignored:
            continue
        live = shown.get(row['slug'])
        changed = False
        for i, strat in enumerate(('mobile', 'desktop')):
            got = reading.get((key, strat))
            prev = row['stored'].get(strat)
            if live is None:
                unit(False, '%s %s: not shown on live page' % (key, strat))
                continue
            if got is None:
                unit(False, '%s %s: shown %d with no valid reading' % (key, strat, live[i]))
                continue
            want = got[1] if got[0] == 'OK' else prev
            changed = changed or (got[0] == 'OK' and got[1] != prev)
            unit(live[i] == want, '%s %s: live shows %s, reading %s' % (key, strat, live[i], want))
        if live is None or run_day is None:
            unit(False, '%s: shown date unchecked, no live row or no run' % key)
            continue
        if changed:
            unit(live[2] == run_day, '%s: figure changed but date shows %s' % (key, live[2]))
        else:
            unit((run_day - live[2]).days <= 30, '%s: shown date %s over 30 days old' % (key, live[2]))

    # (3) The provenance record on main for every portfolio row measured.
    prov = json.loads(gh_raw(now_prov_path, now_sha)).get('readings', {})
    for key, row in sorted(rows.items()):
        gots = {s: reading.get((key, s)) for s in ('mobile', 'desktop')}
        if not any(g and g[0] == 'OK' for g in gots.values()):
            continue
        rec = prov.get(row['url']) or {}
        ok = rec.get('measured') == (run_day.isoformat() if run_day else None) and all(
            g is None or g[0] != 'OK' or rec.get(s) == g[1] for s, g in gots.items())
        unit(ok, '%s: provenance on main not today\'s reading' % key)

    # (4)-(5) Tickets.
    issues = json.loads(run(['tickets', 'issue', 'list', '--repo', TICKET_REPO, '--label', 'maintenance',
                             '--state', 'all', '--limit', '300', '--json',
                             'number,title,state,labels,createdAt,closedAt,updatedAt']))

    def norm(s):
        return re.sub(r'[^a-z0-9]', '', s.lower())

    def site_of(title):
        if 'pagespeed' not in title.lower():
            return None
        head = norm(title.split(':', 1)[0])
        for key, v in union.items():
            if head and head in {norm(key), norm(key.rsplit('.', 1)[0]), norm(v['name'])}:
                return key
        return None

    t_start = run_start or start
    by_site = {}
    for i in issues:
        k = site_of(i['title'])
        if k:
            i['_c'], i['_x'], i['_u'] = ts(i['createdAt']), ts(i.get('closedAt')), ts(i['updatedAt'])
            i['_l'] = {l['name'] for l in i['labels']}
            by_site.setdefault(k, []).append(i)

    for key in sorted(union):
        rs = [reading.get((key, s)) for s in ('mobile', 'desktop')]
        failing = [s for s, g in zip(('mobile', 'desktop'), rs)
                   if g and (g[0] == 'NOT' or g[1] < 95)]
        if failing:
            has = any(i['_c'] < end and (i['_x'] is None or i['_x'] >= t_start) for i in by_site.get(key, []))
            unit(has, '%s: no ticket for %s' % (key, '/'.join(failing)))
        if not all(rs):
            continue
        for i in by_site.get(key, []):
            open_at_run = i['_c'] < t_start and (i['_x'] is None or i['_x'] >= t_start)
            if not open_at_run:
                continue
            if not failing:
                if i['state'] == 'OPEN' and 'in-progress' in i['_l'] and i['_u'] >= t_start - dt.timedelta(minutes=90):
                    continue
                unit(i['state'] == 'CLOSED' and 'resolved' in i['_l'],
                     '#%d %s: retired by reading but not closed resolved' % (i['number'], key))
            elif 'unresolved' in i['_l'] and 'in-progress' not in i['_l'] and i['state'] == 'OPEN':
                named = [s for s in ('mobile', 'desktop') if s in i['title'].lower()]
                if len(named) == 1 and named[0] not in failing:
                    unit(False, '#%d %s: parked ticket names the passing strategy' % (i['number'], key))

    # (6) A moved portfolio file needs its tooling ticket.
    if snap_path != PORTFOLIO_PATH:
        tool = json.loads(run(['tickets', 'issue', 'list', '--repo', TICKET_REPO, '--label', 'tooling',
                               '--state', 'all', '--limit', '100', '--json', 'title,createdAt']))
        unit(any('moved' in x['title'].lower() and start <= ts(x['createdAt']) < end for x in tool),
             'portfolio file moved to %s, no tooling ticket' % snap_path)

    if run_start is None:
        misses.insert(0, 'no daily-maintenance run in window')
    return met, due, misses[:10]



def onetickbot_update(now):
    """Due is two machines, the Mac and the PC, every night whether or not a game update came: each
    must hold a OneTickBot jar built on the current RuneLite release, which is the newest release on
    RuneLite's Maven repo that was published more than six hours before `now` (the six hours let the
    routine land, build and copy it). Met counts the machines whose jar, read on the machine itself,
    has runelite.title=OneTickBot and a runelite.version at or past that release: on the Mac, the jar
    the OneTickBot.app launcher would start (its own checkout build, or the Pi copy in
    ~/.runelite/onetickbot-dist when that one is newer); on the PC, %LOCALAPPDATA%\\OneTickBot\\
    OneTickBot.jar. Nothing the routine wrote is read. A machine that is off or asleep cannot be read
    and is left out of due for the night, since the routine can copy to it only once it wakes; when
    neither machine can be read the count raises, so the night is unknown, never a quiet pass."""
    import base64
    import email.utils
    import re
    import subprocess
    import urllib.request
    from datetime import timedelta

    grace = timedelta(hours=6)
    meta_url = "https://repo.runelite.net/net/runelite/injected-client/maven-metadata.xml"
    pom_url = "https://repo.runelite.net/net/runelite/injected-client/{v}/injected-client-{v}.pom"
    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2"]

    def vt(v):
        return tuple(int(x) for x in re.findall(r"\d+", v or "0"))

    def get(url, method="GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "Mozilla/5.0"})
        last = None
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.read().decode("utf-8", "replace"), r.headers
            except Exception as e:  # noqa: BLE001 - retried, then raised below
                last = e
        raise RuntimeError(f"{url} did not answer: {last}")

    # The release that must be installed: newest published at least `grace` before now.
    meta, _ = get(meta_url)
    releases = sorted({v for v in re.findall(r"<version>([^<]+)</version>", meta) if "SNAPSHOT" not in v}
                      | set(re.findall(r"<release>([^<]+)</release>", meta)), key=vt, reverse=True)
    required = None
    for v in releases[:4]:
        _, headers = get(pom_url.format(v=v), method="HEAD")
        published = email.utils.parsedate_to_datetime(headers["Last-Modified"])
        if published <= now - grace:
            required = v
            break
    if not required:
        raise RuntimeError("could not settle the RuneLite release that is due")

    def ssh(route, command, timeout=60):
        p = subprocess.run(["ssh", *ssh_opts, *route, command], capture_output=True, text=True,
                           timeout=timeout)
        if p.returncode == 255:
            raise ConnectionError((p.stderr or "ssh failed").strip().splitlines()[-1][:120])
        return p.stdout

    def reach(name, routes, command, timeout=60):
        errors = []
        for route in routes:
            try:
                return ssh(route, command, timeout)
            except (ConnectionError, subprocess.TimeoutExpired) as e:
                errors.append(f"{' -> '.join(route)}: {e}")
        unread.append(f"{name}: {'; '.join(errors)}")
        return None

    met, misses, unread = 0, [], []

    # The Mac: the same choice the OneTickBot.app launcher makes.
    mac_script = r"""
L=/Applications/OneTickBot.app/Contents/MacOS/OneTickBot
OWN=$HOME/Development/GitHub/Games/onetickbot/runelite-client/build/libs/onetickbot-0.1.0.jar
DIST=$HOME/.runelite/onetickbot-dist/OneTickBot.jar
p() { [ -f "$1" ] && unzip -p "$1" net/runelite/client/runelite.properties 2>/dev/null | sed -n "s/^runelite.$2=//p"; }
ok() { [ -f "$1" ] && unzip -tq "$1" >/dev/null 2>&1 && echo yes || echo no; }
if [ -x "$L" ]; then echo "launcher=$(grep -c onetickbot-dist "$L")"; else echo "launcher=none"; fi
echo "own_version=$(p "$OWN" version)"; echo "own_title=$(p "$OWN" title)"; echo "own_ok=$(ok "$OWN")"
echo "dist_version=$(p "$DIST" version)"; echo "dist_title=$(p "$DIST" title)"; echo "dist_ok=$(ok "$DIST")"
"""
    out = reach("the Mac", [["trenton-mac"]], mac_script, timeout=75)
    f = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)
    if out is None:
        pass
    elif f.get("launcher") in (None, "", "none"):
        misses.append("Mac: no OneTickBot.app launcher to start a jar")
    else:
        own, dist = f.get("own_version", ""), f.get("dist_version", "")
        # The launcher only looks at the dist copy when its file exists and it names onetickbot-dist.
        use_dist = f.get("launcher") != "0" and dist and (not own or vt(dist) > vt(own))
        side = "dist" if use_dist else "own"
        version, title, intact = f.get(f"{side}_version", ""), f.get(f"{side}_title", ""), f.get(f"{side}_ok")
        if not version:
            misses.append("Mac: no OneTickBot jar to start")
        elif title != "OneTickBot" or intact != "yes":
            misses.append(f"Mac: the {side} jar it starts is {'damaged' if intact != 'yes' else 'not OneTickBot'}")
        elif vt(version) < vt(required):
            misses.append(f"Mac: plays {version}, not {required}")
        else:
            met += 1

    # The PC.
    ps = ("$f=Join-Path $env:LOCALAPPDATA 'OneTickBot\\OneTickBot.jar'; "
          "if (-not (Test-Path $f)) { 'state=missing'; exit 0 }; "
          "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; "
          "$z=[IO.Compression.ZipFile]::OpenRead($f); "
          "$e=$z.GetEntry('net/runelite/client/runelite.properties'); "
          "$r=New-Object IO.StreamReader($e.Open()); $t=$r.ReadToEnd(); $r.Close(); $z.Dispose(); "
          "'state=ok'; $t } catch { 'state=damaged' }")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    command = f"powershell -NoProfile -EncodedCommand {enc}"
    out = reach("the PC", [["trentons-desktop"], ["trenton-mac", "ssh", *ssh_opts, "trentons-desktop"]],
                command, timeout=75)
    f = dict(line.strip().split("=", 1) for line in (out or "").splitlines() if "=" in line)
    state = f.get("state")
    if out is None:
        pass
    elif state == "missing":
        misses.append("PC: no OneTickBot.jar")
    elif state != "ok":
        misses.append("PC: OneTickBot.jar is damaged")
    elif f.get("runelite.title") != "OneTickBot":
        misses.append("PC: OneTickBot.jar is not a OneTickBot build")
    elif vt(f.get("runelite.version")) < vt(required):
        misses.append(f"PC: has {f.get('runelite.version') or 'no version'}, not {required}")
    else:
        met += 1

    if len(unread) == 2:
        raise RuntimeError("neither machine could be read: " + " | ".join(unread)[:180])
    return met, 2 - len(unread), misses[:10]



def repo_upkeep(now):
    """Due is five standard items for every repo on bradley-t-t and in the TaylorURL org that is not
    archived (GitHub makes an archived repo read-only, so the routine cannot change it) or not his, plus the
    TaylorURL profile README. Per repo: (1) branches - no branch other than main that is a day old (26 hours,
    allowing for the hourly run) with no open PR and every commit already in main, and none holding
    commits main lacks unless reported-branches.md settles it by name and head SHA, and main is the
    default; (2) pull requests - every PR open over 26 hours is on auto-merge (under 48 hours old) or
    has its line in reported-prs.md by number or dependabot family, and no dependabot bump that is
    CLEAN, green, inside its major and touching only manifests or workflows sits without auto-merge;
    (3) check file - main's .github/workflows/ci.yml is byte-identical to TaylorURL/.github's
    ship/caller.yml and there is no attribution.yml; (4) delete-branch-on-merge is on; (5) About box -
    a one-line description with no trailing period, 3-6 topics, a top-level package.json or
    pyproject.toml description equal to it, and a gaming repo kept private. The profile: it links every
    public non-archived repo of its owner, every link names a live non-archived repo by its current
    name, it links no gaming repo, has at least two spoilers, and has no em dash or centering. Met is the units in order when counted, read live
    from GitHub; an unreadable answer raises."""
    import json, re, subprocess, sys, time
    from datetime import datetime, timezone

    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    t_now = now.timestamp()
    if abs(time.time() - t_now) > 3600:
        raise RuntimeError("live GitHub state cannot be read as of %s" % now.isoformat())

    GRACE_H = 26           # snapshot.py holds branches and PRs back 24 hours, the run is hourly
    AUTOMERGE_STUCK_H = 48
    OWNERS = ["bradley-t-t", "TaylorURL"]
    PROFILE_REPOS = {"TaylorURL": "TaylorURL/.github"}
    GAMING = {"game-mod", "prison-architect-mod", "stellaris-mod", "steam-workshop",
              "kerbal-space-program", "kos", "oldschool-runescape", "osrs", "runelite"}
    HOME = "/home/sunday/repo-upkeep"
    TRANSIENT = re.compile(r"HTTP 5\d\d|bad gateway|timed out|timeout|\bEOF\b|connection reset|"
                           r"something went wrong|submitted too quickly|i/o timeout", re.I)
    DEPENDABOT_TAIL = re.compile(
        r"-(?:v?\d[\w.+]*(?:-[0-9A-Za-z.+]+)*|(?=[\da-f]*\d)[\da-f]{8,})\Z")
    MANIFEST = re.compile(r"(^|/)(package\.json|package-lock\.json|pnpm-lock\.yaml|yarn\.lock|"
                          r"pyproject\.toml|uv\.lock|requirements[^/]*\.txt|Cargo\.toml|Cargo\.lock)$")
    ACTION_FILE = re.compile(r"^\.github/(workflows/[^/]+|actions/[^/]+/action\.ya?ml)$")
    BUMP = re.compile(r"(?:Bumps?|Updates?)\s+`?([^`\s]+)`?\s+from\s+v?([0-9][\w.+-]*)\s+to\s+"
                      r"v?([0-9][\w.+-]*)", re.I)

    def age_h(stamp):
        when = datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        return (t_now - when.timestamp()) / 3600

    def gh_graphql(query, **vars_):
        args = ["gh", "api", "graphql", "-f", "query=" + query]
        for k, v in vars_.items():
            if v is not None:
                args += ["-F", "%s=%s" % (k, v)]
        for attempt in range(3):
            try:
                out = subprocess.run(args, capture_output=True, text=True, timeout=90)
            except subprocess.TimeoutExpired:
                err = "gh timed out"
            else:
                if out.returncode == 0:
                    data = json.loads(out.stdout)
                    if data.get("errors"):
                        raise RuntimeError("GitHub GraphQL errors: %s" % str(data["errors"])[:300])
                    return data["data"]
                err = out.stderr.strip()[:300]
                if not TRANSIENT.search(err):
                    raise RuntimeError("gh failed: %s" % err)
            time.sleep(5 * (attempt + 1))
        raise RuntimeError("gh failed after 3 tries: %s" % err)

    def read_home(name):
        with open("%s/%s" % (HOME, name), errors="ignore") as f:
            return f.read()

    REPOS_Q = """
query($login:String!, $cursor:String) {
  repositoryOwner(login:$login) {
    repositories(first:25, after:$cursor, ownerAffiliations:OWNER) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner isArchived isPrivate description deleteBranchOnMerge
        defaultBranchRef { name }
        repositoryTopics(first:30) { totalCount nodes { topic { name } } }
        ci: object(expression:"main:.github/workflows/ci.yml") { ... on Blob { oid } }
        wf: object(expression:"main:.github/workflows") { ... on Tree { entries { name } } }
        pkg: object(expression:"main:package.json") { ... on Blob { text } }
        py: object(expression:"main:pyproject.toml") { ... on Blob { text } }
        pullRequests(states:OPEN, first:50) {
          pageInfo { hasNextPage }
          nodes {
            number headRefName createdAt title body author { login }
            autoMergeRequest { enabledAt } mergeStateStatus
            statusCheckRollup { state }
            files(first:100) { pageInfo { hasNextPage } nodes { path } }
          }
        }
        refs(refPrefix:"refs/heads/", first:100) {
          pageInfo { hasNextPage }
          nodes { name target { oid ... on Commit { committedDate } }
                  compare(headRef:"main") { behindBy } }
        }
      }
    }
  }
}"""
    repos = []
    for login in OWNERS:
        cursor = None
        while True:
            page = gh_graphql(REPOS_Q, login=login, cursor=cursor)["repositoryOwner"]["repositories"]
            repos.extend(page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = page["pageInfo"]["endCursor"]
    # A repo the standard says is not his (NOT_HIS in snapshot.py) is in no unit of this goal.
    sys.path.insert(0, HOME)
    from snapshot import NOT_HIS
    repos = [r for r in repos if r["nameWithOwner"].lower() not in NOT_HIS]
    if len(repos) < 10:
        raise RuntimeError("GitHub listed only %d repos" % len(repos))
    for r in repos:
        if r["refs"]["pageInfo"]["hasNextPage"] or r["pullRequests"]["pageInfo"]["hasNextPage"]:
            raise RuntimeError("%s has more branches or PRs than one read covers" % r["nameWithOwner"])

    side = gh_graphql("""{
  caller: repository(owner:"TaylorURL", name:".github") {
    object(expression:"main:ship/caller.yml") { ... on Blob { oid } } }
  pt: repository(owner:"TaylorURL", name:".github") {
    object(expression:"HEAD:profile/README.md") { ... on Blob { text } } }
}""")
    caller_oid = (side["caller"]["object"] or {}).get("oid")
    if not caller_oid:
        raise RuntimeError("TaylorURL/.github ship/caller.yml could not be read")
    profiles = {"TaylorURL": (side["pt"]["object"] or {}).get("text")}

    # The routine's own settled records, on Sunday. Unreadable means unknown, never "nothing settled".
    branches_md = read_home("reported-branches.md")
    prs_md = read_home("reported-prs.md")
    settled_branches = set()
    for m in re.finditer(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+(\S+),\s+head\s+([0-9a-f]{7,40})\b",
                         branches_md, re.M):
        settled_branches.add((m.group(1), m.group(2), m.group(3)))
    reported_prs, reported_families = set(), set()
    for line in prs_md.splitlines():
        m = re.match(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+#(\d+)", line)
        if not m:
            continue
        reported_prs.add((m.group(1), int(m.group(2))))
        b = re.search(r"branch\s+(dependabot/\S+?)[,\s]", line + " ")
        if b:
            reported_families.add((m.group(1), DEPENDABOT_TAIL.sub("", b.group(1))))

    def family(head):
        return DEPENDABOT_TAIL.sub("", head) if head.startswith("dependabot/") else ""

    def major(v):
        m = re.match(r"\d+", v)
        return int(m.group()) if m else None

    def bump_is_machines(pr):
        """The small-bump and Action-bump rules in standard.md: provably the machine's to land."""
        if pr["mergeStateStatus"] != "CLEAN" or (pr["statusCheckRollup"] or {}).get("state") != "SUCCESS":
            return False
        if pr["files"]["pageInfo"]["hasNextPage"]:
            return False
        paths = [f["path"] for f in pr["files"]["nodes"]]
        if not paths:
            return False
        if all(ACTION_FILE.match(p) for p in paths):
            return True
        if not all(MANIFEST.search(p) for p in paths):
            return False
        moves = BUMP.findall((pr["title"] or "") + "\n" + (pr["body"] or ""))
        if not moves:
            return False
        for _name, a, b in moves:
            if major(a) is None or major(a) != major(b):
                return False
        return True

    due = met = 0
    misses = []

    def unit(ok, why):
        nonlocal due, met
        due += 1
        if ok:
            met += 1
        else:
            misses.append(why)

    live = [r for r in repos if not r["isArchived"]]
    by_name = {r["nameWithOwner"]: r for r in repos}

    for r in sorted(live, key=lambda r: r["nameWithOwner"]):
        name = r["nameWithOwner"]
        short = name.split("/", 1)[1]
        topics = {t["topic"]["name"] for t in r["repositoryTopics"]["nodes"]}
        gaming = bool(topics & GAMING)

        # (1) Branches.
        open_heads = {p["headRefName"] for p in r["pullRequests"]["nodes"]}
        bad = []
        if (r["defaultBranchRef"] or {}).get("name") != "main":
            bad.append("default is not main")
        for ref in r["refs"]["nodes"]:
            b = ref["name"]
            if b == "main" or b in open_heads:
                continue
            when = (ref["target"] or {}).get("committedDate")
            if when and age_h(when) < GRACE_H:
                continue
            sha = ref["target"]["oid"]
            behind = (ref["compare"] or {}).get("behindBy")
            if behind == 0:
                bad.append("dead %s" % b)
            elif not any(rr == name and bb == b and sha.startswith(h) for rr, bb, h in settled_branches):
                bad.append("unreported %s" % b)
        unit(not bad, "%s branches: %s" % (short, ", ".join(bad)[:80]))

        # (2) Pull requests.
        bad = []
        for pr in r["pullRequests"]["nodes"]:
            if age_h(pr["createdAt"]) < GRACE_H:
                continue
            n = pr["number"]
            fam = family(pr["headRefName"])
            reported = (name, n) in reported_prs or (fam and (name, fam) in reported_families)
            auto = pr["autoMergeRequest"] is not None
            dependabot = "dependabot" in ((pr["author"] or {}).get("login") or "")
            if dependabot and not auto and bump_is_machines(pr):
                bad.append("#%d bump left unlanded" % n)
            elif auto and age_h(pr["createdAt"]) < AUTOMERGE_STUCK_H:
                continue
            elif not reported:
                bad.append("#%d stranded" % n)
        unit(not bad, "%s PRs: %s" % (short, ", ".join(bad)[:80]))

        # (3) Check file.
        wf = {e["name"] for e in (r["wf"] or {}).get("entries", [])}
        ci_ok = (r["ci"] or {}).get("oid") == caller_oid and "attribution.yml" not in wf
        unit(ci_ok, "%s ci.yml drifted or missing" % short)

        # (4) Delete branch on merge.
        unit(r["deleteBranchOnMerge"], "%s delete-branch-on-merge off" % short)

        # (5) About box.
        desc = r["description"] or ""
        bad = []
        if not desc.strip() or "\n" in desc or desc.rstrip().endswith("."):
            bad.append("description")
        if not 3 <= r["repositoryTopics"]["totalCount"] <= 6:
            bad.append("%d topics" % r["repositoryTopics"]["totalCount"])
        if r["pkg"]:
            try:
                pdesc = json.loads(r["pkg"]["text"]).get("description")
            except ValueError:
                pdesc = None
                bad.append("package.json unreadable")
            if pdesc is not None and pdesc != desc:
                bad.append("package.json description")
        if r["py"]:
            m = re.search(r'(?m)^description\s*=\s*"(.*)"', r["py"]["text"])
            if m and m.group(1) != desc:
                bad.append("pyproject description")
        if gaming and not r["isPrivate"]:
            bad.append("gaming repo public")
        unit(not bad, "%s About: %s" % (short, ", ".join(bad)))

    # Profiles.
    archived = {r["nameWithOwner"].lower() for r in repos if r["isArchived"]}
    gaming_names = {r["nameWithOwner"].lower() for r in repos
                    if {t["topic"]["name"] for t in r["repositoryTopics"]["nodes"]} & GAMING}
    current = {r["nameWithOwner"] for r in repos}
    for owner, text in profiles.items():
        label = PROFILE_REPOS[owner] + " profile"
        if text is None:
            unit(False, label + ": README missing")
            continue
        links = set(re.findall(r"github\.com/([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?=[/)\s\"'#?]|\.git|$)", text))
        links = {l for l in links if l.split("/")[0].lower() in ("bradley-t-t", "taylorurl")}
        bad = []
        for l in sorted(links):
            if l == PROFILE_REPOS[owner]:
                continue
            if l not in current:
                bad.append("stale link %s" % l)
            elif l.lower() in archived:
                bad.append("archived %s" % l)
            elif l.lower() in gaming_names:
                bad.append("gaming %s" % l)
        for r in live:
            nm = r["nameWithOwner"]
            if nm.split("/")[0] == owner and not r["isPrivate"] and nm not in PROFILE_REPOS.values() \
                    and nm not in links:
                bad.append("missing %s" % nm.split("/")[1])
        if "—" in text:
            bad.append("em dash")
        if re.search(r'align\s*=\s*"?center|<center', text, re.I):
            bad.append("centered")
        if text.lower().count("<details") < 2:
            bad.append("fewer than two spoilers")
        unit(not bad, "%s: %s" % (label, ", ".join(bad)[:80]))

    if len(misses) > 10:
        misses = misses[:9] + ["and %d more" % (len(misses) - 9)]
    return met, due, misses



def business_reports(now):
    """Due, for the business-reports run in the 24 hours before `now` (the last one if several):
    Client Work.pdf and Pipeline Report.pdf each built and saved in ~/Documents/Business; every
    collector source read (client work: github, supabase, pi_claude, live_sites, plus the Mac's
    texts whenever the Mac was on that day; pipeline: pi_claude, supabase, stripe); every open
    client request printed on Client Work.pdf; every open request from after the Nov 5 baseline
    re-audited this run (stamped updated on the run day), or closed with real evidence (a cited
    GitHub commit must exist), a dropped_quote or the owner's override, and never newly hidden
    with skip_todo unless that client texted in the run; every owner instruction file logged as
    applied in both routines; every open lead shown on Pipeline Report.pdf with a valid follow-up
    (a routine-set date not in the past, a passed date listed as overdue in Needs you); every new
    suggestion listed; every Supabase enquiry, start-form finish and chat contact that arrived
    since the run before present in leads.json (an email-only vendor pitch counts as handled);
    every paid Stripe charge from an open lead recorded as a win, and every Stripe win still a
    paid charge. Met is each of those confirmed against the files, the PDFs' text, Supabase and
    Stripe, never the Claude turn's reply or status line. No run in the window: everything is
    due and nothing is met. Unreadable evidence raises."""
    import datetime, glob, hashlib, json, os, re, subprocess
    from zoneinfo import ZoneInfo

    H = "/home/sunday"
    CW, PIPE = H + "/client-work", H + "/pipeline"
    REPORTS, LOGS = H + "/Documents/Business", H + "/routine-logs"
    CT = ZoneInfo("America/Chicago")
    BASELINE = "2026-11-05"
    end = now.astimezone(datetime.timezone.utc)
    start = end - datetime.timedelta(hours=24)
    met = due = 0
    misses = []

    def unit(ok, miss):
        nonlocal met, due
        due += 1
        if ok:
            met += 1
        else:
            misses.append(miss[:90])

    def load(path):
        with open(path) as f:
            return json.load(f)

    def run(cmd, timeout=120, ok_codes=(0,)):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode not in ok_codes:
            raise RuntimeError("%s failed (%d): %s" % (cmd[0], p.returncode, (p.stderr or "")[-300:]))
        return p

    def stamps(root):
        out = []
        for d in os.listdir(root + "/runs"):
            try:
                t = datetime.datetime.strptime(d, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
            except ValueError:
                continue
            if os.path.isdir(os.path.join(root, "runs", d)):
                out.append((t, d))
        return sorted(out)

    def norm(s):
        return re.sub(r"\s+", " ", (s or "").replace(" ", " ")).strip().lower()

    def pdf_text(path):
        return norm(run(["pdftotext", path, "-"], 60).stdout)

    def pages(path):
        m = re.search(r"^Pages:\s+(\d+)", run(["pdfinfo", path], 60).stdout, re.M)
        if not m:
            raise RuntimeError("pdfinfo gave no page count for " + path)
        return int(m.group(1))

    def sha(path):
        with open(path, "rb") as f:
            return hashlib.sha1(f.read()).hexdigest()

    def delivered(src, name, log):
        """The run's PDF reached ~/Documents/Business: the same bytes are there now, a newer copy
        replaced it after the run, or (when a later run replaced it) the run's log names the save."""
        dst = os.path.join(REPORTS, name)
        if not os.path.exists(dst):
            return False
        if sha(dst) == sha(src):
            return True
        if os.path.getmtime(dst) >= os.path.getmtime(src) - 1:
            if os.path.getmtime(dst) > end.timestamp() or name == "Pipeline Report.pdf":
                # A later run (or the chat intake, for the pipeline) replaced it; the run's own
                # save is in its log.
                if not os.path.exists(log):
                    raise RuntimeError("cannot read " + log)
                with open(log, errors="ignore") as f:
                    return ("Documents/Business/" + name) in f.read()
        return False

    def digits(s):
        d = re.sub(r"\D", "", str(s or ""))
        return d[-10:] if len(d) >= 10 else ""

    day_keys = lambda t: {t.strftime("%Y-%m-%d"), t.astimezone(CT).strftime("%Y-%m-%d")}

    cw_all = stamps(CW)
    cw_in = [x for x in cw_all if start <= x[0] < end]
    ovr_raw = load(CW + "/overrides.json")
    ovr_raw = ovr_raw.get("items", ovr_raw)
    ovr = {}
    for k, v in ovr_raw.items():
        v = {"status": v} if isinstance(v, str) else (dict(v) if isinstance(v, dict) else {})
        st = (v.get("status") or "").strip().lower()
        if st in ("done", "open"):
            ovr[k.strip().lower()] = st

    def override(r):
        return ovr.get(r.get("id", "").lower()) or ovr.get((r.get("todo") or "").strip().lower())

    def printable(r):
        o = override(r)
        if o == "done":
            return False
        if o == "open":
            return True
        return r.get("status") in ("Open", "Partly done") and not r.get("skip_todo")

    def todo_line(r):
        t = (r.get("todo") or "").strip()
        if not t:
            t = re.sub(r"\s+", " ", r.get("what") or "").strip()
        t = re.sub(r"\$\s?\d[\d,]*(\.\d+)?", "", t).rstrip(".")
        return norm(t)[:24]

    mac_read = False
    if not cw_in:
        cur = load(CW + "/requests.json")
        reqs = cur.get("requests", [])
        unit(False, "client work: no run in the window, Client Work.pdf not delivered")
        for s in ("github", "supabase", "pi_claude", "live_sites"):
            unit(False, "client work: %s not read (no run)" % s)
        for r in reqs:
            if printable(r):
                unit(False, "client work: %s not shown (no run)" % r["id"])
            if r.get("status") == "Open" and (r.get("asked_on") or "") >= BASELINE and override(r) != "done":
                unit(False, "client work: %s not re-audited (no run)" % r["id"])
        for f in sorted(os.listdir(CW + "/instructions/pending")):
            if not f.startswith("."):
                unit(False, "client work: instruction %s not applied (no run)" % f)
    else:
        t, stamp = cw_in[-1]
        rdir = os.path.join(CW, "runs", stamp)
        before = load(rdir + "/requests.before.json")
        later = [x for x in cw_all if x[0] > t]
        after = load(os.path.join(CW, "runs", later[0][1], "requests.before.json")) if later else load(CW + "/requests.json")
        bmap = {r["id"]: r for r in before.get("requests", [])}
        amap = {r["id"]: r for r in after.get("requests", [])}
        dg_path = rdir + "/digest.json"
        dg = load(dg_path) if os.path.exists(dg_path) and os.path.getsize(dg_path) else {}
        for x in cw_in:
            p = os.path.join(CW, "runs", x[1], "digest.json")
            if os.path.exists(p) and os.path.getsize(p):
                d = load(p)
                if "mac" in (d.get("ok") or []) and "mac" not in (d.get("errors") or {}):
                    mac_read = True

        # the document
        pdf = os.path.join(rdir, "Client Work.pdf")
        log = os.path.join(LOGS, "client-work-%s.log" % stamp)
        ok_pdf = os.path.exists(pdf) and 1 <= pages(pdf) <= 3
        unit(ok_pdf and delivered(pdf, "Client Work.pdf", log), "client work: Client Work.pdf not built and saved")
        text = pdf_text(pdf) if ok_pdf else ""

        # sources
        for s in ("github", "supabase", "pi_claude", "live_sites"):
            unit(s in (dg.get("ok") or []) and s not in (dg.get("errors") or {}), "client work: source %s not read" % s)

        # every open request shown
        for r in after.get("requests", []):
            if printable(r):
                unit(bool(text) and todo_line(r) in text, "client work: %s missing from the PDF" % r["id"])

        # every open post-baseline request re-audited, closed with proof, or hidden with reason
        msgs = set()
        for f in glob.glob(rdir + "/messages/*.json"):
            try:
                if any(not m.get("from_me") for m in load(f)):
                    msgs.add(os.path.basename(f)[:-5])
            except ValueError:
                raise RuntimeError("cannot read " + f)
        days = day_keys(t)
        for rid, b in bmap.items():
            if b.get("status") != "Open" or (b.get("asked_on") or "") < BASELINE or override(b) == "done":
                continue
            a = amap.get(rid)
            if a is None:
                unit(False, "client work: %s vanished" % rid)
                continue
            if a.get("status") == "Done":
                ok = override(a) == "done"
                for e in a.get("evidence") or []:
                    if not isinstance(e, dict) or not (e.get("ref") or e.get("url")):
                        continue
                    m = re.search(r"github\.com/([^/\s]+)/([^/\s]+)/commit/([0-9a-f]{7,40})", e.get("url") or "")
                    if m:
                        p = subprocess.run(["gh", "api", "repos/%s/%s/commits/%s" % m.groups(), "--jq", ".sha"],
                                           capture_output=True, text=True, timeout=60)
                        if p.returncode == 0:
                            ok = True
                        elif not re.search(r"HTTP 4(04|22)|No commit found", p.stderr or ""):
                            raise RuntimeError("gh could not check commit %s: %s" % (m.group(3), p.stderr[-200:]))
                    else:
                        ok = True
                unit(ok, "client work: %s closed Done without real evidence" % rid)
            elif a.get("status") == "Dropped":
                unit(bool((a.get("dropped_quote") or "").strip()), "client work: %s dropped without a quote" % rid)
            else:
                unit((a.get("updated") or "")[:10] in days, "client work: %s not re-audited" % rid)
                if printable(b) and not printable(a):
                    unit(a.get("client_id") in msgs, "client work: %s newly hidden with no new text" % rid)

        # the owner's instructions
        try:
            items = load(rdir + "/instructions.json")
        except (OSError, ValueError):
            raise RuntimeError("cannot read client work instructions.json for " + stamp)
        srcs = [str(e.get("source", "")) for e in after.get("instructions_log") or [] if isinstance(e, dict)]
        for i in items:
            unit(any(i["file"] in s for s in srcs), "client work: instruction %s not applied" % i["file"])

    # the Mac's texts, due whenever the Mac was on in the window
    if not mac_read:
        p = run(["tailscale", "status", "--json"], 30)
        peers = json.loads(p.stdout).get("Peer") or {}
        mac = [v for v in peers.values() if (v.get("DNSName") or "").split(".")[0].lower() == "trenton-mini"]
        if not mac:
            raise RuntimeError("tailscale lists no trenton-mini peer")
        v = mac[0]
        seen = []
        for k in ("LastSeen", "LastHandshake"):
            s = v.get(k) or ""
            try:
                seen.append(datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))))
            except ValueError:
                pass
        on = (v.get("Online") and end >= datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=10)) \
            or any(start <= x <= end for x in seen if x.year > 2000)
        if on:
            unit(False, "client work: the Mac was on but its texts were not read")
    else:
        unit(True, "")

    pl_all = stamps(PIPE)
    pl_in = [x for x in pl_all if start <= x[0] < end]
    cur_leads = load(PIPE + "/leads.json")
    if pl_in:
        t, stamp = pl_in[-1]
        rdir = os.path.join(PIPE, "runs", stamp)
        before = load(rdir + "/leads.before.json")
        later = [x for x in pl_all if x[0] > t]
        after = load(os.path.join(PIPE, "runs", later[0][1], "leads.before.json")) if later else cur_leads
        prev = [x for x in pl_all if x[0] < t]
        w0 = prev[-1][0] if prev else t - datetime.timedelta(hours=24)
        w1 = t
    else:
        t = stamp = rdir = None
        before = after = cur_leads
        prev = [x for x in pl_all if x[0] < end]
        w0 = prev[-1][0] if prev else start
        w1 = end

    def open_leads(doc):
        return [l for l in doc.get("leads", []) if isinstance(l, dict)]

    if not pl_in:
        unit(False, "pipeline: no run in the window, Pipeline Report.pdf not delivered")
        for s in ("pi_claude", "supabase", "stripe"):
            unit(False, "pipeline: %s not read (no run)" % s)
        for l in open_leads(cur_leads):
            unit(False, "pipeline: lead %s not shown (no run)" % l.get("id"))
        for s in cur_leads.get("suggestions") or []:
            if s.get("status", "new") in ("new", "pending"):
                unit(False, "pipeline: suggestion %s not shown (no run)" % (s.get("label") or s.get("name")))
        for f in sorted(os.listdir(PIPE + "/instructions/pending")):
            if not f.startswith("."):
                unit(False, "pipeline: instruction %s not applied (no run)" % f)
    else:
        dg_path = rdir + "/digest.json"
        dg = load(dg_path) if os.path.exists(dg_path) and os.path.getsize(dg_path) else {}
        pdf = os.path.join(rdir, "Pipeline Report.pdf")
        log = os.path.join(LOGS, "pipeline-%s.log" % stamp)
        ok_pdf = os.path.exists(pdf) and pages(pdf) >= 2
        unit(ok_pdf and delivered(pdf, "Pipeline Report.pdf", log), "pipeline: Pipeline Report.pdf not built and saved")
        text = pdf_text(pdf) if ok_pdf else ""
        for s in ("pi_claude", "supabase", "stripe"):
            unit(s in (dg.get("ok") or []) and s not in (dg.get("errors") or {}), "pipeline: source %s not read" % s)

        try:
            needs = load(rdir + "/needs.json")
        except (OSError, ValueError):
            needs = {}
        need_ids = {i.get("lead") for i in needs.get("items") or [] if isinstance(i, dict)}
        rday = t.astimezone(CT).strftime("%Y-%m-%d")
        bids = {l.get("id") for l in open_leads(before)}
        added = {e.get("lead_id") for e in after.get("instructions_log") or []
                 if isinstance(e, dict) and e.get("action") in ("add", "undrop")}
        closed = {l.get("id") for k in ("won", "lost", "dropped") for l in after.get(k) or [] if isinstance(l, dict)}
        aids = {l.get("id") for l in open_leads(after)}
        for lid in bids - aids - closed:
            unit(False, "pipeline: lead %s vanished" % lid)
        for l in open_leads(after):
            lid = l.get("id")
            if lid not in bids and lid not in added:
                continue    # filed later by the chat intake, not this run's to show
            names = [norm(x) for x in (l.get("name"), l.get("company_short")) if (x or "").strip()]
            shown = bool(text) and any(n in text for n in names)
            nf = l.get("next_followup")
            nfd = (nf.get("date") if isinstance(nf, dict) else nf) or ""
            by = (nf.get("set_by") if isinstance(nf, dict) else "") or ""
            lt = l.get("last_touch")
            touch = (lt.get("date") if isinstance(lt, dict) else "") or ""
            if not re.match(r"\d{4}-\d{2}-\d{2}$", nfd[:10]):
                fu = False
            elif nfd[:10] >= rday:
                fu = True
            else:
                fu = by == "trenton" and touch[:10] < nfd[:10] and lid in need_ids
            unit(shown and fu, "pipeline: lead %s %s" % (lid, "not on the report" if not shown else "follow-up not kept"))
        sug = [s for s in after.get("suggestions") or [] if isinstance(s, dict) and s.get("status", "new") in ("new", "pending")
               and (s.get("first_seen") or "") <= rday]
        m = re.search(r"\+(\d+) more waiting", text)
        spare = int(m.group(1)) if m else 0
        for s in sug:
            lab = norm(s.get("label") or s.get("name") or s.get("company"))
            if lab and lab in text:
                unit(True, "")
            elif spare > 0:
                spare -= 1
                unit(True, "")
            else:
                unit(False, "pipeline: suggestion %s not on the report" % (s.get("label") or s.get("name")))
        try:
            items = load(rdir + "/instructions.json")
        except (OSError, ValueError):
            raise RuntimeError("cannot read pipeline instructions.json for " + stamp)
        srcs = [str(e.get("source", "")) for e in after.get("instructions_log") or [] if isinstance(e, dict)]
        for i in items:
            ok = any(i["file"] in s for s in srcs) or os.path.exists(os.path.join(PIPE, "instructions/done", "%s-%s" % (stamp, i["file"])))
            unit(ok, "pipeline: instruction %s not applied" % i["file"])

    # Supabase and Stripe, read-only, keys only inside the child
    won_ids = []
    for l in after.get("won") or []:
        m = re.match(r"stripe:(ch_\w+|py_\w+)", str(l.get("won_via") or ""))
        if m:
            won_ids.append((l.get("id"), m.group(1)))
    child = r'''
import json, os, sys, urllib.parse, urllib.request
a = json.loads(sys.argv[1])
SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
k = os.environ["SUPABASE_SERVICE_ROLE_KEY"]; sk = os.environ["STRIPE_API_KEY"]
def get(url, h):
    with urllib.request.urlopen(urllib.request.Request(url, headers=dict(h, **{"User-Agent": "results-count/1.0"})), timeout=60) as r:
        return json.loads(r.read())
sh = {"apikey": k, "Authorization": "Bearer " + k}
out = {}
out["leads"] = get(SB + "leads?" + urllib.parse.urlencode({"select": "id,source,path,email,name,phone,phone_digits,business,note,created_at,enquired_at,dismissed_at", "limit": "5000"}), sh)
out["start_leads"] = get(SB + "start_leads?" + urllib.parse.urlencode({"select": "id,email,created_at,enquired_at,bought_at,unsubscribed_at", "limit": "5000"}), sh)
out["chats"] = get(SB + "live_chat_sessions?" + urllib.parse.urlencode({"select": "id,created_at,lead_email,lead_phone,flagged", "or": "(lead_email.not.is.null,lead_phone.not.is.null)", "limit": "5000"}), sh)
th = {"Authorization": "Bearer " + sk}
ch, after = [], None
while True:
    q = {"created[gt]": a["c0"], "created[lte]": a["c1"], "limit": 100, "expand[]": "data.customer"}
    if after: q["starting_after"] = after
    d = get("https://api.stripe.com/v1/charges?" + urllib.parse.urlencode(q), th)
    for c in d["data"]:
        cu = c.get("customer") if isinstance(c.get("customer"), dict) else {}
        bd = c.get("billing_details") or {}
        ch.append({"id": c["id"], "status": c["status"], "paid": c["paid"], "refunded": c["refunded"],
                   "name": bd.get("name") or cu.get("name"), "email": bd.get("email") or c.get("receipt_email") or cu.get("email"),
                   "phones": [bd.get("phone"), cu.get("phone")]})
    if not d.get("has_more"): break
    after = d["data"][-1]["id"]
out["charges"] = ch
won = {}
for cid in a["won"]:
    try:
        c = get("https://api.stripe.com/v1/charges/" + cid, th)
        won[cid] = bool(c.get("paid")) and c.get("status") == "succeeded" and not c.get("refunded")
    except urllib.error.HTTPError as e:
        if e.code != 404: raise
        won[cid] = False
out["won"] = won
print(json.dumps(out))
'''
    args = json.dumps({"c0": int(w0.timestamp()), "c1": int(w1.timestamp()), "won": [c for _, c in won_ids]})
    p = run([H + "/bin/with-credential.py", "supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY",
             "stripe-restricted-readonly-taylorurl=STRIPE_API_KEY", "--", "python3", "-c", child, args], 240)
    try:
        ext = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("the Supabase/Stripe read printed no result")

    def ts(s):
        if not s:
            return None
        s = re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))
        s = re.sub(r"\.(\d{1,5})(?=[+-])", lambda m: "." + m.group(1).ljust(6, "0"), s)
        return datetime.datetime.fromisoformat(s)

    inwin = lambda s: (lambda x: x is not None and w0 < x <= w1)(ts(s))
    # every contact the record holds, after the run and now (the chat intake files cards within minutes)
    emails, phones = set(), set()
    for doc in (after, cur_leads):
        for k in ("leads", "won", "lost", "dropped"):
            for l in doc.get(k) or []:
                if not isinstance(l, dict):
                    continue
                emails.update(e.lower() for e in l.get("emails") or [] if e)
                phones.update(digits(x.get("number") if isinstance(x, dict) else x) for x in l.get("phones") or [])
        for s in doc.get("suggestions") or []:
            if isinstance(s, dict):
                c = str(s.get("contact") or "") + " " + str(s.get("why") or "")
                emails.update(e.lower() for e in re.findall(r"[\w.+-]+@[\w-]+\.[\w.-]+", c))
                phones.update(digits(x) for x in re.findall(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}", c))
    phones.discard("")
    held = lambda e, ph: (bool(e) and e.lower() in emails) or (bool(digits(ph)) and digits(ph) in phones)
    PITCH = re.compile(r"\b(i|we) (work with|help|offer|specialize|can help|build)\b|\bseo\b|backlink|guest post|"
                       r"partner|outsourc|lead gen|what if you could|funnel|white.?label|rank(ing)? (you|your)|"
                       r"our (team|services|agency)|unsubscribe", re.I)
    for r in ext["leads"]:
        if r.get("dismissed_at") or not (inwin(r.get("created_at")) or inwin(r.get("enquired_at"))):
            continue
        if not (r.get("enquired_at") or r.get("source") in ("contact", "ad", "configurator")):
            continue
        ph = r.get("phone_digits") or r.get("phone")
        ok = held(r.get("email"), ph) or (not digits(ph) and not r.get("business") and bool(PITCH.search(r.get("note") or "")))
        unit(ok, "pipeline: enquiry from %s not in leads.json" % (r.get("name") or r.get("email") or r["id"][:8]))
    for r in ext["start_leads"]:
        if (r.get("enquired_at") or r.get("bought_at")) and (inwin(r.get("enquired_at")) or inwin(r.get("bought_at"))):
            unit(held(r.get("email"), ""), "pipeline: start form from %s not in leads.json" % (r.get("email") or r["id"][:8]))
    for r in ext["chats"]:
        if not r.get("flagged") and inwin(r.get("created_at")):
            unit(held(r.get("lead_email"), r.get("lead_phone")), "pipeline: chat contact %s not in leads.json" % (r.get("lead_email") or r.get("lead_phone")))

    won_charges = {}
    for l in after.get("won") or []:
        if isinstance(l, dict):
            won_charges.setdefault(l.get("id"), "")
            won_charges[l.get("id")] += " " + str(l.get("won_via") or "")
    for c in ext["charges"]:
        if not (c.get("paid") and c.get("status") == "succeeded" and not c.get("refunded")):
            continue
        cphones = {digits(x) for x in c.get("phones") or []} - {""}
        for l in open_leads(before):
            if l.get("existing_client"):
                continue
            lem = {e.lower() for e in l.get("emails") or [] if e}
            lph = {digits(x.get("number") if isinstance(x, dict) else x) for x in l.get("phones") or []} - {""}
            if ((c.get("email") or "").lower() in lem) or (cphones & lph) or \
               (norm(c.get("name")) and norm(c.get("name")) == norm(l.get("name"))):
                unit(c["id"] in won_charges.get(l.get("id"), ""), "pipeline: Stripe charge %s from %s not a win" % (c["id"][-8:], l.get("id")))
    for lid, cid in won_ids:
        unit(ext["won"].get(cid, False), "pipeline: win %s has no paid Stripe charge %s" % (lid, cid[-8:]))

    if len(misses) > 10:
        misses = misses[:9] + ["+%d more" % (len(misses) - 9)]
    return met, due, misses


# The counts, by the routine name the run ledger keeps.
COUNTS = {
    "business-reports": business_reports,
    "daily-maintenance": daily_maintenance,
    "error-monitor": error_monitor,
    "onetickbot-update": onetickbot_update,
    "repo-upkeep": repo_upkeep,
    "systems-drawings-check": systems_drawings_check,
}


def results(now=None):
    now = now or datetime.datetime.now().astimezone()
    found = {}
    for name, count in sorted(COUNTS.items()):
        try:
            met, due, misses = count(now)
            if not (isinstance(met, int) and isinstance(due, int) and 0 <= met <= due):
                raise RuntimeError("the count gave met %r of due %r" % (met, due))
            found[name] = {"met": met, "due": due, "misses": [str(m)[:120] for m in misses][:10]}
        except Exception as error:  # noqa: BLE001  one count that fails leaves the others standing
            found[name] = {"unknown": " ".join(str(error).split())[:200] or type(error).__name__}
    return found


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("results", "covered"):
        sys.exit(__doc__)
    if sys.argv[1] == "covered":
        print("\n".join(sorted(COUNTS)))
    else:
        print(json.dumps(results()))
