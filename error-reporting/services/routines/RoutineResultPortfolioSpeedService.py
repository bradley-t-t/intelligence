"""How much of Portfolio Speed Scores' goal was due and met: the PageSpeed readings and what they owe."""


def portfolio_speed_scores(now):
    """Due, for the 24 hours before `now`: (1) one fresh PageSpeed reading for every (site, strategy)
    pair in the union of the PORTFOLIO_PROJECTS rows (taylorurl-com main as it stood when the run
    started) and the roster's `sites`, less the roster's `ignored` and any site paused over an unpaid
    invoice, by the harness's own PAUSED record from the run or by `x-site-paused` now; (2) for every portfolio row, the mobile figure, the desktop figure and the
    measured date shown on the live www.taylorurl.com/portfolio page, unless it is paused; (3) for every portfolio row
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
            if len(f) > 1 and f[1] in ('portfolio-speed-scores', 'daily-maintenance'):
                t = ts(f[0])
                if t and start <= t < end:
                    run_start = t
    if run_start is None:
        for name in os.listdir(LOGS):
            m = re.match(r'(?:portfolio-speed-scores|daily-maintenance)-(\d{8}T\d{6}Z)\.log$', name)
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
    # A site paused when the run reached it can be back by now, so the run's own record of it counts.
    off = set()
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
                if t and start <= t < end and r.get('status') == 'PAUSED':
                    off.add(host(r.get('url') or r.get('key')))
                elif t and start <= t < end:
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

    reading = {}  # (key, strategy) -> ('OK', median) | ('NOT', None)
    for key in sorted(union):
        for strat in ('mobile', 'desktop'):
            r = recs.get((key, strat))
            if r is None:
                if key in off or paused(union[key]['url']):
                    off.add(key)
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

    page = run(['curl', '-sfL', '-m', '30', 'https://www.taylorurl.com/portfolio?rc=%d' % int(end.timestamp())])
    CARD = re.compile(r'href="/portfolio/([a-z0-9-]+)"[^>]*>(?:(?!</a>).)*?PageSpeed <!-- -->(\d+)<!-- --> mobile'
                      r' · <!-- -->(\d+)<!-- --> desktop</span><span class="block">Median of <!-- -->\d+<!-- -->'
                      r' runs, <!-- -->([A-Za-z]+ \d+, \d{4})', re.S)
    # The page may list the sites as cards or as table rows, so both are read.
    TABLE_ROW = re.compile(r'href="/portfolio/([a-z0-9-]+)"[^>]*>[^<]*</a><span>([A-Za-z]+ \d+, \d{4})'
                           r'(?:(?!</tr>).)*?</th><td>(\d+)</td><td>(\d+)</td>', re.S)
    shown = {m.group(1): (int(m.group(2)), int(m.group(3)),
                          dt.datetime.strptime(m.group(4), '%B %d, %Y').date()) for m in CARD.finditer(page)}
    shown.update({m.group(1): (int(m.group(3)), int(m.group(4)),
                               dt.datetime.strptime(m.group(2), '%B %d, %Y').date()) for m in TABLE_ROW.finditer(page)})
    if not shown:
        raise RuntimeError('no PageSpeed figures parsed from the live portfolio page')
    for key, row in sorted(rows.items()):
        if key in ignored or (key in off and not any((key, s) in reading for s in ('mobile', 'desktop'))):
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
        misses.insert(0, 'no portfolio-speed-scores run in window')
    return met, due, misses[:10]
