#!/usr/bin/env python3
"""Measures a slice of sites on PageSpeed Insights, appending one record per (site, strategy) to the
day's scratch file as it resolves; sites come from taylorurl-com PORTFOLIO_PROJECTS and the roster."""
import json, os, re, sys, time, threading, subprocess, urllib.parse, urllib.request, urllib.error

ENDPOINT = 'https://www.googleapis.com/pagespeedonline/v5/runPagespeed'
KEY = os.environ.get('GOOGLE_PAGESPEED_API_KEY', '')
SCRATCH = os.path.expanduser(time.strftime('~/work/psi-scratch-%Y-%m-%d.jsonl', time.gmtime()))
BENCH_FLOOR = 300
UNBOUNDED = 1 << 62
SLICE_RESERVE = int(os.environ.get('SLICE_RESERVE_SECONDS') or '480')

def slice_deadline():
    """(epoch it must stop by, source): SLICE_DEADLINE_EPOCH, a caller's budget for one slice, else a
    routine's ROUTINE_DEADLINE_EPOCH less SLICE_RESERVE seconds; neither: unbounded, never 1970."""
    raw = (os.environ.get('SLICE_DEADLINE_EPOCH') or '').strip()
    if raw:
        try:
            return int(float(raw)), 'SLICE_DEADLINE_EPOCH'
        except ValueError:
            return None, 'SLICE_DEADLINE_EPOCH is not a number (%r)' % raw[:40]
    raw = (os.environ.get('ROUTINE_DEADLINE_EPOCH') or '').strip()
    if raw:
        try:
            # The slice must leave the turn that called it time to conclude: the margin a caller
            # computing the slice itself would subtract.
            return int(float(raw)) - SLICE_RESERVE, 'ROUTINE_DEADLINE_EPOCH less %ds reserve' % SLICE_RESERVE
        except ValueError:
            return None, 'ROUTINE_DEADLINE_EPOCH is not a number (%r)' % raw[:40]
    return UNBOUNDED, 'no deadline set - unbounded'

DEADLINE, DEADLINE_SOURCE = slice_deadline()

def host(u):
    """Normalise a site URL to the key the scratch file, the portfolio rows and the roster share."""
    s = re.sub(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', '', (u or '').strip())
    s = re.split(r'[/?#]', s, 1)[0].rsplit('@', 1)[-1]
    s = re.sub(r':\d+$', '', s).lower().rstrip('.')
    return s[4:] if s.startswith('www.') else s

class SiteListError(Exception):
    """Neither authoritative list could be read well enough to measure the right set of sites."""

PORTFOLIO_CONSTANTS = os.environ.get('PORTFOLIO_CONSTANTS') or os.path.expanduser(
    '~/work/taylorurl-com/src/constants/portfolio/PortfolioConstants.js')
ROSTER_JSON = os.environ.get('ROSTER_JSON') or os.path.expanduser('~/.config/owner/taylorurl.json')

PORTFOLIO_ROW = re.compile(
    r"name:\s*'([^']+)',\s*slug:\s*'([^']+)',\s*kind:\s*'[^']*',\s*url:\s*'([^']+)'")

def load_portfolio():
    """PORTFOLIO_PROJECTS rows in taylorurl-com: the name and slug a result is stored under. A run
    that cannot read them must refuse rather than measure a set whose scores it cannot store."""
    try:
        s = open(PORTFOLIO_CONSTANTS, encoding='utf-8').read()
    except OSError as e:
        raise SiteListError(
            'the portfolio list could not be read at %s (%s) - point PORTFOLIO_CONSTANTS at a '
            'checkout of taylorurl-com' % (PORTFOLIO_CONSTANTS, e.strerror or e))
    i = s.find('PORTFOLIO_PROJECTS')
    if i < 0:
        raise SiteListError('%s holds no PORTFOLIO_PROJECTS list' % PORTFOLIO_CONSTANTS)
    sites = {}
    for name, slug, url in PORTFOLIO_ROW.findall(s[i:]):
        key = host(url)
        if key:
            sites[key] = dict(name=name, url=url, slug=slug, portfolio=True)
    if not sites:
        raise SiteListError(
            'PORTFOLIO_PROJECTS in %s matched no rows, so the entry fields have moved and '
            'PORTFOLIO_ROW needs updating - refusing rather than measuring a short list'
            % PORTFOLIO_CONSTANTS)
    return sites

def load_roster():
    """Every site under `sites` in the roster, and its `ignored` exclusions. A roster-only site is
    measured and ticketed but never stored, as the prompt wants: slug=None, portfolio=False."""
    try:
        raw = open(ROSTER_JSON, encoding='utf-8').read()
    except OSError as e:
        raise SiteListError('the roster could not be read at %s (%s) - point ROSTER_JSON at it'
                            % (ROSTER_JSON, e.strerror or e))
    try:
        doc = json.loads(raw)
    except ValueError as e:
        raise SiteListError('the roster at %s is not valid JSON (%s)' % (ROSTER_JSON, e))
    if not isinstance(doc, dict):
        raise SiteListError('the roster at %s is not a JSON object' % ROSTER_JSON)
    entries = doc.get('sites')
    if not isinstance(entries, dict) or not entries:
        raise SiteListError('the roster at %s holds no `sites` object' % ROSTER_JSON)
    sites = {}
    for k, v in entries.items():
        origin = (v.get('origin') if isinstance(v, dict) else None) or ('https://%s' % k)
        key = host(origin)
        if key:
            sites[key] = dict(name=str(k), url=origin, slug=None, portfolio=False)
    if not sites:
        raise SiteListError('every entry under `sites` in %s names no host' % ROSTER_JSON)
    ignored = doc.get('ignored')
    if ignored is None:
        ignored = []
    if not isinstance(ignored, list):
        raise SiteListError('`ignored` in %s is not a list' % ROSTER_JSON)
    return sites, {host(str(n)) for n in ignored if host(str(n))}

def load_sites():
    """The measured set, from PORTFOLIO_PROJECTS in taylorurl-com and the roster's `sites`, never a
    copy kept here. Either list failing is a refusal, not a narrower run: a short set is the bug."""
    sites = load_portfolio()
    roster, ignored = load_roster()
    for key, meta in roster.items():
        sites.setdefault(key, meta)
    # The roster's `ignored` is the one place a site is excluded; it applies to portfolio rows too.
    for key in ignored:
        sites.pop(key, None)
    if not sites:
        raise SiteListError('every site in the union is named in `ignored` in %s' % ROSTER_JSON)
    return sites, ignored

SITES, IGNORED, SITES_ERROR = {}, set(), None
try:
    SITES, IGNORED = load_sites()
except SiteListError as e:
    SITES_ERROR = str(e)
except Exception as e:
    SITES_ERROR = 'the site list could not be built from %s and %s: %r' % (
        PORTFOLIO_CONSTANTS, ROSTER_JSON, e)
if SITES_ERROR:
    print('psi-slice: %s' % SITES_ERROR, file=sys.stderr, flush=True)

class RateLimiter:
    """Paces every request in the slice to stay under the project's per-minute PageSpeed quota,
    however many sites run in parallel."""
    def __init__(self, limit, window):
        self.limit, self.window, self.hits = limit, window, []
        self.lock = threading.Lock()
    def take(self):
        while True:
            with self.lock:
                now = time.time()
                self.hits = [h for h in self.hits if now - h < self.window]
                if len(self.hits) < self.limit:
                    self.hits.append(now)
                    return
                wait = self.window - (now - self.hits[0]) + 0.5
            time.sleep(min(wait, 15))

LIMITER = RateLimiter(int(os.environ.get('PSI_QPM', '18')), 60.0)

write_lock = threading.Lock()
log_lock = threading.Lock()
FATAL = threading.Event()
PAUSED = []
fatal_reason = {}

def log(*a):
    with log_lock:
        print('[%s]' % time.strftime('%H:%M:%S'), *a, flush=True)

def left():
    """Seconds left. An unreadable deadline is zero, which `main` turns into a usage error before any
    pair; the unbounded sentinel is so far ahead that every budget check passes, no special case."""
    if DEADLINE is None:
        return 0
    return DEADLINE - int(time.time())

def done_pairs():
    pairs = set()
    if os.path.exists(SCRATCH):
        for line in open(SCRATCH):
            line = line.strip()
            if not line: continue
            try: r = json.loads(line)
            except Exception: continue
            pairs.add((r.get('key'), r.get('strategy')))
    return pairs

def append(record):
    with write_lock:
        with open(SCRATCH, 'a') as f:
            f.write(json.dumps(record) + '\n')
            f.flush(); os.fsync(f.fileno())

def bust(url, n):
    sep = '&' if urllib.parse.urlparse(url).query else '?'
    return '%s%spsi=%d-%d' % (url, sep, int(time.time()), n)

def is_paused(url):
    """Whether the site is paused over an unpaid invoice (503 with `x-site-paused`). A paused site
    is skipped today: Lighthouse cannot score it, and it is off on purpose."""
    try:
        out = subprocess.run(['curl', '-sL', '-m', '25', '-o', '/dev/null', '-D', '-', url],
                             check=False, capture_output=True, text=True).stdout or ''
    except Exception:
        return False
    return any(line.lower().startswith('x-site-paused') for line in out.splitlines())


def warm(url, label):
    for i in range(3):
        try:
            subprocess.run(['curl', '-sL', '-m', '25', '-o', '/dev/null', url],
                           check=False, capture_output=True)
        except Exception:
            pass
        if i < 2: time.sleep(1)
    log('warmed', label)

def top_opportunity(lh):
    best = (None, 0.0)
    for aid, audit in (lh.get('audits') or {}).items():
        det = audit.get('details') or {}
        if det.get('type') != 'opportunity': continue
        ms = det.get('overallSavingsMs') or audit.get('numericValue') or 0
        try: ms = float(ms)
        except Exception: ms = 0.0
        if ms > best[1]:
            best = (audit.get('title') or aid, ms)
    if best[0] is None: return None
    return {'title': best[0], 'savings_ms': round(best[1])}

def one_run(url, strategy, n, label):
    """Returns ('ok', score, bench, opp) | ('retry', reason) | ('drop', reason) | ('fatal', reason)"""
    q = urllib.parse.urlencode({'url': bust(url, n), 'strategy': strategy,
                                'category': 'performance', 'key': KEY})
    req = urllib.request.Request(ENDPOINT + '?' + q, headers={'User-Agent': 'taylorurl-maintenance'})
    LIMITER.take()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as e:
        code = e.code
        try: detail = e.read(600).decode('utf8', 'replace')
        except Exception: detail = ''
        if code == 429:
            return ('ratelimit', 'HTTP 429 %s' % detail[:160])
        if code == 403:
            return ('fatal', 'HTTP 403 %s' % detail[:200])
        if code in (400, 500, 502, 503, 504):
            return ('retry', 'HTTP %d %s' % (code, detail[:160]))
        return ('drop', 'HTTP %d' % code)
    except Exception as e:
        return ('retry', 'transport: %s' % e)
    lh = body.get('lighthouseResult') or {}
    if lh.get('runtimeError'):
        return ('retry', 'runtimeError %s' % (lh['runtimeError'].get('code')))
    try:
        score = round(lh['categories']['performance']['score'] * 100)
    except Exception:
        return ('retry', 'no performance score')
    bench = (lh.get('environment') or {}).get('benchmarkIndex')
    try: bench = float(bench)
    except Exception: bench = None
    return ('ok', score, bench, top_opportunity(lh))

def pass_runs(url, strategy, count, label, start_n):
    """Paced serial runs against one URL. Returns (usable, dropped_low_bench, failed, details)."""
    usable, dropped, failed, details = [], 0, 0, []
    for i in range(count):
        if FATAL.is_set(): break
        n = start_n + i
        res = one_run(url, strategy, n, label)
        if res[0] == 'ratelimit':
            log(label, 'run %d hit the per-minute quota; waiting out the window' % (i + 1))
            time.sleep(70)
            res = one_run(url, strategy, n + 900, label)
            if res[0] == 'ratelimit':
                res = ('fatal', res[1] + ' (repeated after a full window)')
        if res[0] == 'retry':
            log(label, 'run %d soft-failed (%s); retrying once' % (i + 1, res[1]))
            time.sleep(2)
            res = one_run(url, strategy, n + 500, label)
        if res[0] == 'fatal':
            fatal_reason.setdefault('why', '%s on %s' % (res[1], label))
            FATAL.set()
            log(label, 'FATAL', res[1])
            break
        if res[0] in ('retry', 'drop'):
            failed += 1
            details.append({'n': i + 1, 'result': 'dropped', 'why': res[1]})
            log(label, 'run %d dropped: %s' % (i + 1, res[1]))
        else:
            _, score, bench, opp = res
            if bench is not None and bench < BENCH_FLOOR:
                dropped += 1
                details.append({'n': i + 1, 'score': score, 'benchmarkIndex': bench, 'result': 'starved'})
                log(label, 'run %d score %d benchmarkIndex %.0f -> DROPPED (starved)' % (i + 1, score, bench))
            else:
                usable.append({'score': score, 'benchmarkIndex': bench, 'opportunity': opp})
                details.append({'n': i + 1, 'score': score, 'benchmarkIndex': bench, 'result': 'kept'})
                log(label, 'run %d score %d benchmarkIndex %s' % (i + 1, score, '%.0f' % bench if bench else '?'))
        if i < count - 1: time.sleep(4)
    return usable, dropped, failed, details

def median_of(runs):
    s = sorted(r['score'] for r in runs)
    m = len(s)
    return s[m // 2] if m % 2 else (s[m // 2 - 1] + s[m // 2]) // 2

def median_run(runs):
    med = median_of(runs)
    return min(runs, key=lambda r: abs(r['score'] - med))

def measure(key, strategy, already):
    meta = SITES[key]
    label = '%s/%s' % (key, strategy)
    if (key, strategy) in already:
        log(label, 'already in scratch - skipped'); return
    if FATAL.is_set(): return
    if left() < 110:
        log(label, 'NOT REACHED - slice budget %ds' % left()); return
    base = {'key': key, 'name': meta['name'], 'url': meta['url'], 'slug': meta['slug'],
            'portfolio': meta['portfolio'], 'strategy': strategy}
    warm(meta['url'], label)
    usable, dropped, failed, details = pass_runs(meta['url'], strategy, 3, label + ' screen', 1)
    if FATAL.is_set():
        base.update(status='REFUSED', median=None, runs_of_record=[], confirmed=False,
                    screening_runs=[r['score'] for r in usable], dropped_low_bench=dropped,
                    note=fatal_reason.get('why', 'API refusal'),
                    measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details)
        append(base); log(label, 'REFUSED'); return
    if len(usable) < 2:
        base.update(status='UNMEASURED', median=None, runs_of_record=[r['score'] for r in usable],
                    confirmed=False, screening_runs=[r['score'] for r in usable],
                    dropped_low_bench=dropped, failed_runs=failed,
                    note='fewer than two usable screening runs',
                    measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details)
        append(base); log(label, 'UNMEASURED (screen)'); return
    scores = [r['score'] for r in usable]
    smed = median_of(usable)
    spread = max(scores) - min(scores)
    need = smed < 98 or spread >= 8
    reason = ('median %d under 98' % smed) if smed < 98 else ('spread %d' % spread) if spread >= 8 else ''
    log(label, 'screen %s median %d spread %d -> %s' % (scores, smed, spread, ('confirm: ' + reason) if need else 'accepted'))
    record = dict(base)
    record.update(screening_runs=scores, screening_median=smed, dropped_low_bench=dropped, failed_runs=failed)
    if not need:
        mr = median_run(usable)
        record.update(status='OK', median=smed, runs_of_record=scores, confirmed=False,
                      opportunity=mr['opportunity'], bench=[r['benchmarkIndex'] for r in usable],
                      measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details)
        append(record); log(label, 'OK median %d (screening)' % smed); return
    if left() < 170:
        record.update(status='UNMEASURED', median=None, runs_of_record=scores, confirmed=False,
                      note='confirming pass needed (%s) but slice budget was %ds' % (reason, left()),
                      measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details)
        log(label, 'NOT REACHED - confirming pass needs budget, %ds left; nothing written' % left())
        return
    warm(meta['url'], label + ' reconfirm')
    cu, cdrop, cfail, cdetails = pass_runs(meta['url'], strategy, 5, label + ' confirm', 100)
    dropped += cdrop
    if FATAL.is_set():
        record.update(status='REFUSED', median=None, runs_of_record=[r['score'] for r in cu], confirmed=True,
                      dropped_low_bench=dropped, note=fatal_reason.get('why', 'API refusal'),
                      measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details + cdetails)
        append(record); log(label, 'REFUSED in confirming pass'); return
    if len(cu) < 2:
        record.update(status='UNMEASURED', median=None, runs_of_record=[r['score'] for r in cu], confirmed=True,
                      dropped_low_bench=dropped, failed_runs=failed + cfail,
                      note='fewer than two usable runs in the confirming pass',
                      measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details + cdetails)
        append(record); log(label, 'UNMEASURED (confirm)'); return
    cscores = [r['score'] for r in cu]
    cmed = median_of(cu)
    mr = median_run(cu)
    record.update(status='OK', median=cmed, runs_of_record=cscores, confirmed=True,
                  confirm_reason=reason, opportunity=mr['opportunity'],
                  bench=[r['benchmarkIndex'] for r in cu], dropped_low_bench=dropped,
                  failed_runs=failed + cfail,
                  measured_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), detail=details + cdetails)
    append(record)
    log(label, 'OK median %d (confirmed, runs %s; screening median was %d)' % (cmed, cscores, smed))

def site_worker(key, already):
    if is_paused(SITES[key]['url']):
        PAUSED.append(key)
        # The site can be back before the day's count reads this file, so the pause is written down as it was seen.
        append({'key': key, 'url': SITES[key]['url'], 'strategy': None, 'status': 'PAUSED',
                'measured_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())})
        log(key, 'PAUSED (x-site-paused) - left alone: no runs, no reading, no ticket')
        return
    for strategy in ('mobile', 'desktop'):
        measure(key, strategy, already)

def main():
    args = sys.argv[1:]
    # Exits 2 on a usage error (no usable time budget, or no record written and no pair reached), 3
    # when the site list cannot be built (nothing measured), 4 on a PageSpeed API refusal.
    if args and args[0] in ('--list', '-l'):  # prints the measured set and exits
        if SITES_ERROR:
            print('the site list is unavailable:', SITES_ERROR)
            return 3
        print('%d sites, from %s and %s' % (len(SITES), PORTFOLIO_CONSTANTS, ROSTER_JSON))
        for key in sorted(SITES):
            meta = SITES[key]
            print('  %-32s %-10s %s' % (key, 'portfolio' if meta['portfolio'] else 'roster',
                                        meta['url']))
        print('%d of those are portfolio rows and are stored; the rest are measured and ticketed '
              'only.' % sum(1 for m in SITES.values() if m['portfolio']))
        print('excluded by `ignored` in the roster:',
              ', '.join(sorted(IGNORED)) if IGNORED else 'nothing')
        return 0
    keys = args
    if not keys: print('name sites'); return 2
    if SITES_ERROR:
        print('refusing to measure anything:', SITES_ERROR)
        return 3
    for k in keys:
        if k not in SITES: print('unknown site', k); return 2
    if not KEY: print('no API key in environment'); return 2
    # A caller reading only the status code must not mistake a slice with no budget for work done.
    if DEADLINE is None or left() < 110:
        print('psi-slice: refusing to measure anything - the slice budget is %s (%s). A slice needs '
              'at least 110s. Set SLICE_DEADLINE_EPOCH to the epoch this slice must stop by, or let '
              'it derive one from ROUTINE_DEADLINE_EPOCH.'
              % ('unreadable' if DEADLINE is None else '%ds' % left(), DEADLINE_SOURCE),
              file=sys.stderr, flush=True)
        return 2
    already = done_pairs()
    log('scratch', SCRATCH, '| already have', len(already), 'records |',
        'unbounded' if DEADLINE >= UNBOUNDED else '%ds' % left(), 'slice budget',
        '(%s)' % DEADLINE_SOURCE)
    threads = [threading.Thread(target=site_worker, args=(k, already)) for k in keys]
    for t in threads: t.start()
    for t in threads: t.join()
    have = done_pairs()
    missing = [(k, s) for k in keys for s in ('mobile', 'desktop')
               if (k, s) not in have and k not in PAUSED]
    if PAUSED:
        log('PAUSED, left alone:', ', '.join(PAUSED))
    log('slice finished.', 'wrote', len(have) - len(already), 'new records.',
        ('NOT REACHED: ' + ', '.join('%s/%s' % m for m in missing)) if missing else 'all pairs covered.')
    if FATAL.is_set():
        log('API REFUSAL:', fatal_reason.get('why'))
        return 4
    if missing and len(have) == len(already):
        log('slice wrote no records and reached no pair - reporting that as a usage error so a '
            'caller reading only the status code cannot read it as a slice that did its work')
        return 2
    return 0

sys.exit(main())
