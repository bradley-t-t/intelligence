#!/usr/bin/env python3
"""Pull everything new for the client work routine into runs/<stamp>/digest.json. Run by
client-work-run.sh under with-credential.py, so SUPABASE_SERVICE_ROLE_KEY exists only in this process."""
import argparse, datetime, json, os, re, shutil, subprocess, sys, time, traceback, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cwlib as C
import build_clients as B

FIRST = 1793899827.6      # 2026-11-05 11:30 CT, the baseline: nothing older is ever read
SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
TABLES = {"client_sites": "updated_at"}
ORGS = ["TaylorURL", "bradley-t-t"]
COMMIT_JQ = ('.[] | {sha: .sha, date: .commit.author.date, author: .commit.author.name, '
             'subject: (.commit.message | split("\n")[0]), url: .html_url}')
UA = "sunday-client-work/1.0"
MACBOOK = "trenton-mac"
SOURCES = ["mac", "mac_texts", "macbook", "github", "pi_claude", "supabase"]   # mac_texts: its own cursor, so the first run with texts reads back to the baseline
SITE_PAGES = 25        # internal pages read per live site

def utc(ts): return datetime.datetime.utcfromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%SZ")

def why(e):
    """One line naming the failure and where it was raised, as the pipeline does."""
    tb = traceback.extract_tb(e.__traceback__)
    ours = [f for f in tb if os.path.dirname(os.path.abspath(f.filename)) == C.CW]
    f = (ours or tb)[-1] if tb else None
    at = " (%s:%d)" % (os.path.basename(f.filename), f.lineno) if f else ""
    return "%s: %s%s" % (type(e).__name__, str(e)[:420], at)

def get(url, headers):
    req = urllib.request.Request(url, headers=dict(headers, **{"User-Agent": UA}))
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())

def tag(text, keys):
    t = (text or "").lower(); hits = []
    for cid, k in keys.items():
        if any(re.search(r"(?<![a-z0-9])" + re.escape(w.lower()) + r"(?![a-z0-9])", t) for w in k["words"]):
            hits.append(cid)
    return hits

def check_clients(doc, now):
    """Holds the client list against the sites the studio runs and the people paying for a plan, before any text is
    matched to it. A new client goes on the list; one that cannot be placed is named on every run until it is."""
    rows, payments = supabase(doc, {}, {})["client_sites"], B.plan_payments()
    found = B.newcomers(doc, rows, payments)
    out = {"sites": len(rows), "plan_payments": len(payments), "new": len(found), "added": [], "unplaced": []}
    if found and not C.mac_up():
        return out | {"waits": "the Mac is off, so its Contacts are read on the next run"}
    if found:
        m = B.mac()
        if (m.get("errors") or {}).get("contacts"): raise RuntimeError("Contacts on the Mac: " + m["errors"]["contacts"])
        out["added"], out["unplaced"] = B.place(doc, found, m.get("contacts") or [], m.get("links") or [], now)
        if out["added"]: C.save(C.CLIENTS, doc)
    return out

def mac(doc, keys, since):
    # Clients' texts from chat.db, Claude Code sessions and `git log` in the checkouts under ~/Development/TaylorURL.
    req = {"mode": "digest", "keys": keys, "per_client_cap": 4000,
           "since_messages": since["mac_texts"], "since_sessions": since["mac"], "since_repos": since["mac"]}
    prog = C.mac_program(open(os.path.join(C.CW, "mac_work.py")).read(), req)
    r = C.ssh("/usr/bin/python3 -", inp=prog, timeout=1200)
    return json.loads(r.stdout)

def macbook(keys, since):
    """The Claude sessions held on the MacBook, or None while it is off. They are extra evidence of work done, so
    a MacBook that is closed, or breaks off, is never a failure; its own cursor stays until a read lands."""
    req = {"mode": "sessions", "keys": keys, "since_sessions": since["macbook"]}
    prog = C.mac_program(open(os.path.join(C.CW, "mac_work.py")).read(), req)
    try:
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", MACBOOK, "/usr/bin/python3 -"],
                           input=prog, capture_output=True, text=True, timeout=900)
        got = json.loads(r.stdout) if r.returncode == 0 else {}
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return None
    return None if got.get("errors") else got.get("claude_transcripts")

def gh(args, timeout=240):
    r = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("gh %s: %s" % (" ".join(args[:3]), (r.stderr or r.stdout)[-300:]))
    return json.loads(r.stdout) if r.stdout.strip() else []

def gh_lines(args, timeout=300):
    """gh --paginate --jq, which streams one JSON object a line across pages."""
    r = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError("gh %s: %s" % (" ".join(args[:3]), (r.stderr or r.stdout)[-300:]))
    out = []
    for ln in r.stdout.splitlines():
        ln = ln.strip()
        if not ln: continue
        try: out.append(json.loads(ln))
        except Exception: continue
    return out

def github(doc, keys, since):
    """Commits and pull requests in the repos that belong to a client."""
    if subprocess.run(["gh", "auth", "status"], capture_output=True, text=True).returncode != 0:
        raise RuntimeError("gh is not signed in on this machine (gh auth status)")
    want = {}
    for c in doc.get("clients", []):
        for r in (c.get("repos") or []):
            want.setdefault(r if "/" in r else None, []).append(c["id"])
    want.pop(None, None)
    allrepos = []
    for org in ORGS:
        allrepos += [(org, x["name"]) for x in gh(["repo", "list", org, "--limit", "200", "--json", "name"])]
    for org, name in allrepos:                     # a repo whose name matches a client, even if clients.json missed it
        slug = "%s/%s" % (org, name)
        hits = tag(name.replace("-", " "), keys)
        if hits: want.setdefault(slug, []).extend(hits)
    known = {"%s/%s" % (o, n) for o, n in allrepos}
    out, missing = [], []
    stamp = utc(FIRST)     # everything since the baseline every run: items made after it are re-matched against all of it
    for slug, cids in sorted(want.items()):
        if slug not in known:
            missing.append(slug); continue
        cids = sorted(set(cids))
        try:
            rows = gh_lines(["api", "--paginate", "--jq", COMMIT_JQ,
                             "repos/%s/commits?since=%s&per_page=100" % (slug, urllib.parse.quote(stamp))])
        except Exception as e:
            missing.append("%s (%s)" % (slug, str(e)[:120])); continue
        cm = [{"sha": (c.get("sha") or "")[:9], "date": (c.get("date") or "")[:10],
               "author": c.get("author") or "", "subject": (c.get("subject") or "")[:200],
               "url": c.get("url")} for c in rows][:600]
        try:
            prs = gh(["pr", "list", "--repo", slug, "--state", "all", "--limit", "60", "--json",
                      "number,title,state,mergedAt,updatedAt,url"])
        except Exception:
            prs = []
        prs = [p for p in prs if (p.get("mergedAt") or p.get("updatedAt") or "") >= stamp]
        if cm or prs:
            out.append({"repo": slug, "clients": cids, "commits": cm,
                        "pulls": [{"number": p["number"], "title": p["title"][:160], "state": p["state"],
                                   "merged": (p.get("mergedAt") or "")[:10], "url": p["url"]} for p in prs]})
    return {"repos": out, "unreadable": missing}

def vercel(doc, keys, since):
    """Deployments, if and only if this machine already holds a way in."""
    token = os.environ.get("VERCEL_TOKEN") or os.environ.get("VERCEL_API_TOKEN")
    auth = os.path.expanduser("~/.local/share/com.vercel.cli/auth.json")
    cli = shutil.which("vercel") or shutil.which("vc")
    if not token and os.path.exists(auth):
        try: token = json.load(open(auth)).get("token")
        except Exception: token = None
    # With neither, it is reported under errors and nothing is guessed in its place.
    if not token and not cli:
        raise RuntimeError("no Vercel token and no Vercel CLI on this machine, so deployments were not read "
                           "(the repos' commits still cover what shipped); add one if deploy dates should count as evidence")
    projects = {}
    for c in doc.get("clients", []):
        for p in (c.get("vercel_projects") or []): projects.setdefault(p, []).append(c["id"])
    out = []
    if token:
        h = {"Authorization": "Bearer " + token}
        for proj, cids in sorted(projects.items()):
            q = urllib.parse.urlencode({"app": proj, "limit": 50, "since": int(since["vercel"] * 1000)})
            d = get("https://api.vercel.com/v6/deployments?" + q, h)
            for dep in d.get("deployments", []):
                out.append({"project": proj, "clients": sorted(set(cids)), "url": dep.get("url"),
                            "state": dep.get("state") or dep.get("readyState"),
                            "at": datetime.datetime.fromtimestamp((dep.get("created") or 0) / 1000).strftime("%Y-%m-%d %H:%M"),
                            "commit": ((dep.get("meta") or {}).get("githubCommitMessage") or "")[:160]})
    else:
        for proj, cids in sorted(projects.items()):
            r = subprocess.run([cli, "ls", proj, "--json"], capture_output=True, text=True, timeout=180)
            if r.returncode != 0: continue
            for dep in (json.loads(r.stdout or "[]") or []):
                out.append({"project": proj, "clients": sorted(set(cids)), "url": dep.get("url"),
                            "state": dep.get("state"), "at": str(dep.get("created"))[:16], "commit": ""})
    return out

def supabase(doc, keys, since):
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    h = {"apikey": key, "Authorization": "Bearer " + key}
    out = {}
    for t, col in TABLES.items():
        q = urllib.parse.urlencode({"select": "*", "order": col + ".asc", "limit": "500"})   # full table: it is small, and the domains feed the live-site check
        rows = get(SB + t + "?" + q, h)
        for r in rows:
            r["_clients"] = tag(json.dumps(r, default=str), keys)
        out[t] = rows
    return out

def pi_claude(doc, keys, since):
    # The pipeline's own collect.py has the transcript reader, keyed by {"words": [...]}.
    saved = list(sys.path)
    try:
        PC = C.pipeline_module("collect")
    finally:
        sys.path[:] = saved
    k = {cid: (w if isinstance(w, dict) else {"words": list(w)}) for cid, w in keys.items()}
    out = PC.transcripts(k, os.path.join(C.HOME, ".claude/projects"), since["pi_claude"],
                         ["-home-sunday-pipeline", "-home-sunday-client-work"])
    for s in out:
        for m in s.get("mentions", []): m["clients"] = m.pop("leads", [])
    return out

def _page(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 " + UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read(3_000_000).decode("utf-8", "ignore")

def _text(h):
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", h)
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]+>", " ", h)).strip()

def live_sites(doc, keys, since, sites_rows, run):
    """What each client's public site shows today, page by page, for the live-site check."""
    dom = {}
    for c in doc.get("clients", []):
        for d in (c.get("domains") or []): dom.setdefault(d.lower(), c["id"])
    for r in sites_rows or []:
        d = (r.get("domain") or "").lower()
        if d and d not in dom:
            hits = r.get("_clients") or tag(d.replace(".", " ").replace("-", " ") + " " + (r.get("note") or ""), keys)
            if hits: dom[d] = hits[0]
    sdir = os.path.join(run, "sites"); os.makedirs(sdir, exist_ok=True)
    out = {}
    for d, cid in sorted(dom.items()):
        base = "https://" + d; pages, links, errs = {}, set(), []
        todo, seen = ["/"], set()
        while todo and len(pages) < SITE_PAGES:
            p = todo.pop(0)
            if p in seen: continue
            seen.add(p)
            try:
                h = _page(base + p)
            except Exception as e:
                errs.append("%s: %s" % (p, str(e)[:100])); continue
            pages[p] = _text(h)[:20000]
            for x in re.findall(r'(?:href|src)="([^"#]+)"', h):
                if x.startswith(("http", "mailto:", "tel:")): links.add(x)
                elif x.startswith("/") and not re.search(r"\.(css|js|woff2?|png|jpe?g|webp|avif|svg|ico|json|xml|txt|webmanifest)$", x) and not x.startswith(("/_", "/assets")):
                    todo.append(x.split("?")[0])
        f = os.path.join(sdir, cid + ".json")
        C.save(f, {"domain": d, "client": cid, "fetched": C.now(), "pages": pages, "links": sorted(links), "errors": errs})
        out[cid] = {"domain": d, "file": f, "pages": sorted(pages), "errors": errs[:5],
                    "thin": [p for p, t in pages.items() if len(t) < 600]}
    return out

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--run", required=True); a = ap.parse_args()
    os.makedirs(a.run, exist_ok=True)
    stamp = os.path.basename(a.run.rstrip("/"))
    doc = C.load(C.CLIENTS, {}) or {}
    state = C.load(C.STATE, {}) or {}
    cur = state.get("cursors", {}); now = time.time()
    # Each source has its own cursor in state.json; nothing before the 2026-11-05 baseline is read.
    since = {s: max(FIRST, cur.get(s, FIRST) - 600) for s in SOURCES}
    listed, list_error = None, None
    try:
        listed = check_clients(doc, now)
        if listed["unplaced"]:
            list_error = "not on clients.json, so no texts are read, and no one contact card fits: " + ", ".join(listed["unplaced"])
    except Exception as e:
        list_error = why(e)[:600]
        doc = C.load(C.CLIENTS, {}) or {}
    keys = C.all_keys(doc)
    # A client listed since the last good read of the texts is read from its own start, not from that read.
    for c in doc.get("clients", []):
        if c.get("listed_at", 0) > cur.get("mac_texts", FIRST): keys[c["id"]]["texts_since"] = max(FIRST, c["texts_since"])
    # Two halves: what clients asked for (instructions/pending, clients' texts) and evidence it was done.
    D = {"run": stamp, "now": C.now(), "first_run": not cur,
         "since": {k: datetime.datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M") for k, v in since.items()},
         "clients": [{"id": c["id"], "label": C.client_label(c), "name": c.get("name"),
                      "phones": c.get("phones"), "confidence": c.get("confidence")} for c in doc.get("clients", [])],
         "client_list": listed, "errors": {"client_list": list_error} if list_error else {}, "ok": []}
    # A failed source keeps its old cursor: the wrapper commits cursors.json only after the run works.
    new_cur = {}

    # A Mac that is off is skipped, not failed; one that answers but fails its read is a failure.
    # Either way its cursor stays, so the next run reads from the last good read.
    D["skipped"] = {}
    if not C.mac_up():
        D["skipped"]["mac"] = "the Mac is off; its texts, Claude sessions and checkouts are read next time it is on"
    else:
        try:
            D["mac"] = mac(doc, keys, since)
            errs = D["mac"].pop("errors", {}) or {}
            if errs:
                D["errors"]["mac"] = "; ".join("%s: %s" % (k, str(v)[:160]) for k, v in errs.items())
            else:
                new_cur["mac"] = new_cur["mac_texts"] = now
            D["ok"].append("mac")
        except Exception as e:
            D["errors"]["mac"] = why(e)[:300]
    laptop = macbook(keys, since)
    if laptop is None:
        D["skipped"]["macbook"] = "the MacBook is off; its Claude sessions are read next time it is on"
    else:
        D.setdefault("mac", {}).setdefault("claude_transcripts", []).extend(laptop)
        new_cur["macbook"] = now

    for name, fn in (("github", github), ("supabase", supabase), ("pi_claude", pi_claude)):
        try:
            D[name] = fn(doc, keys, since); new_cur[name] = now; D["ok"].append(name)
        except Exception as e:
            D["errors"][name] = why(e)[:600]

    try:                                   # what each site shows today: the check that catches work commits don't name
        D["live_sites"] = live_sites(doc, keys, since, (D.get("supabase") or {}).get("client_sites"), a.run)
        D["ok"].append("live_sites")
    except Exception as e:
        D["errors"]["live_sites"] = why(e)[:600]

    # the texts go in one file per client, so a long first run can be read
    # client by client instead of all at once
    msgs = (D.get("mac") or {}).pop("messages", None)
    if msgs is not None:
        mdir = os.path.join(a.run, "messages")
        os.makedirs(mdir, exist_ok=True)
        per = {}
        for m in msgs:
            for cid in m["clients"]: per.setdefault(cid, []).append(m)
        index = {}
        for cid, rows in per.items():
            f = os.path.join(mdir, cid + ".json")
            C.save(f, rows)
            index[cid] = {"file": f, "texts": len(rows), "from_client": sum(1 for r in rows if not r["from_me"]),
                          "first": rows[0]["at"], "last": rows[-1]["at"]}
        D["mac"]["message_files"] = index
        D["mac"]["messages_total"] = len(msgs)
    C.save(os.path.join(a.run, "digest.json"), D)
    C.save(os.path.join(a.run, "cursors.json"), new_cur)
    msgs = len(msgs or [])
    print(json.dumps({"ok": D["ok"], "errors": D["errors"], "skipped": D["skipped"], "client_list": listed, "messages": msgs,
                      "bytes": os.path.getsize(os.path.join(a.run, "digest.json"))}))

if __name__ == "__main__":
    main()
