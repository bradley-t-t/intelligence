#!/usr/bin/env python3
"""Storage Upkeep: counts what breaks the storage standard in every database each night, adds missing
foreign key indexes, retires dead tables and indexes, and keeps one ticket per database until it counts 0.
Run on Sunday under with-credential.py: storage_upkeep.py [--dry-run]. Prints one ROUTINE-STATUS line."""
import datetime
import fnmatch
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.expanduser("~/bin")]
import owner_config  # noqa: E402

DRY = "--dry-run" in sys.argv
CONFIG = next((p for p in (os.path.join(BASE, "storage.json"),
                           os.path.join(BASE, os.pardir, os.pardir, "constants", "storage", "storage.json"))
               if os.path.isfile(p)), None)
HOME = os.environ.get("STORAGE_UPKEEP_HOME", os.path.expanduser("~/storage-upkeep"))
STATE, CLONES, SAVED = (os.path.join(HOME, n) for n in ("state.json", "repos", "saved"))
API = "https://api.supabase.com"
TODAY = datetime.date.today()
DEAD_DAYS, RETIRED_DAYS = 90, 30
SLOW_MS, SLOW_CALLS = 100, 50
BIG_ROWS, BIG_BYTES, UNCAPPED_BYTES = 1000, 1 << 20, 100 << 20
INDEX_MAX_ROWS = 200000  # a larger table is indexed by hand, because the build holds up writes
NIGHTLY_CHANGES = 5  # tables and indexes retired in one database in one night
QUOTED = 60
# What the door reads. One of these on a table the count had never seen means the door let it through.
DOOR_RULES = {"name", "primary_key", "created_at", "timestamptz", "jsonb", "money", "rls", "fk_index"}
SCHEMA_FILES = (":!*.sql", ":!*.md", ":!*.json", ":!*.types.ts", ":!*lock*", ":!*.min.js", ":!*.svg")
SNAKE = re.compile(r"^[a-z][a-z0-9_]*$")
MONEY = re.compile(r"(^|_)(price|amount|cost|total|fee|deposit|balance|subtotal|tax)(_|$)(?!.*(gb|mb|bytes|count|ms|seconds|minutes|hours|days)$)")
FROM = re.compile(r"\.from\(\s*(['\"`])(\w+)\1\s*\)((?:(?!\.from\()[\s\S]){0,300}?)\.select\(\s*(?:\)|(['\"`])\*\s*(?:,|\4))")
WRITES = re.compile(r"\.(insert|update|upsert|delete)\(")

TABLES = """
select c.relname as name, c.relrowsecurity as rls, pg_total_relation_size(c.oid) as bytes,
  greatest(s.n_live_tup, c.reltuples, 0)::bigint as rows, coalesce(s.n_tup_ins + s.n_tup_upd + s.n_tup_del, 0) as writes,
  coalesce(s.n_tup_upd, 0) as edits,
  exists(select 1 from pg_constraint k where k.conrelid = c.oid and k.contype = 'p') as pk,
  exists(select 1 from pg_constraint k where k.confrelid = c.oid and k.conrelid <> c.oid) as referenced,
  exists(select 1 from pg_depend d join pg_rewrite r on r.oid = d.objid where d.refobjid = c.oid) as viewed,
  exists(select 1 from pg_proc p join pg_namespace pn on pn.oid = p.pronamespace
         where pn.nspname not in ('pg_catalog', 'information_schema') and p.prosrc ~ ('\\m' || c.relname || '\\M')) as called,
  (select json_agg(json_build_object('name', a.attname, 'type', format_type(a.atttypid, a.atttypmod),
     'not_null', a.attnotnull, 'default', pg_get_expr(ad.adbin, ad.adrelid)) order by a.attnum)
   from pg_attribute a left join pg_attrdef ad on ad.adrelid = a.attrelid and ad.adnum = a.attnum
   where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped) as columns
from pg_class c join pg_namespace n on n.oid = c.relnamespace left join pg_stat_user_tables s on s.relid = c.oid
where n.nspname = 'public' and c.relkind in ('r', 'p') and not c.relispartition
  and not exists (select 1 from pg_depend d where d.objid = c.oid and d.deptype = 'e') order by 1"""
KEYS = """
select t.relname as table, k.conname as key, c.reltuples::bigint as rows,
  (select json_agg(a.attname order by u.ord) from unnest(k.conkey) with ordinality u(num, ord)
   join pg_attribute a on a.attrelid = k.conrelid and a.attnum = u.num) as columns
from pg_constraint k join pg_class t on t.oid = k.conrelid join pg_namespace n on n.oid = t.relnamespace
join pg_class c on c.oid = k.conrelid
where n.nspname = 'public' and k.contype = 'f' and not exists (select 1 from pg_index i where i.indrelid = k.conrelid
  and i.indisvalid and i.indpred is null
  and (select array_agg(x) from unnest((i.indkey::int2[])[0:cardinality(k.conkey) - 1]) x) @> k.conkey)"""
INDEXES = """
select s.relname as table, s.indexrelname as name, s.idx_scan as scans, pg_get_indexdef(s.indexrelid) as def
from pg_stat_user_indexes s join pg_index i on i.indexrelid = s.indexrelid
where s.schemaname = 'public' and not i.indisunique and not i.indisprimary
  and not exists (select 1 from pg_constraint k where k.conindid = i.indexrelid)
  and not exists (select 1 from pg_constraint k where k.conrelid = i.indrelid and k.contype = 'f'
                  and k.conkey[1] = (i.indkey::int2[])[0])"""
QUERIES = """
select s.queryid::text as id, sum(s.calls)::bigint as calls, sum(s.total_exec_time) as ms, left(min(s.query), 1500) as query
from extensions.pg_stat_statements s join pg_roles r on r.oid = s.userid
where r.rolname in ('anon', 'authenticated', 'service_role', 'authenticator')
  and s.query ~* '^\\s*(with|select|insert|update|delete)' and s.query !~ 'wal->>'
group by 1 having sum(s.calls) >= 50"""
BUCKETS = """
select b.name, b.created_at::date::text as made, (select count(*) from storage.objects o where o.bucket_id = b.id) as files
from storage.buckets b"""


class Unreadable(RuntimeError):
    """A store, or part of one, that could not be read or changed."""


def ident(name):
    return '"%s"' % name.replace('"', '""')


def call(url, headers=None, body=None, timeout=60, again=True):
    """One HTTPS call. A read is asked again after a gateway fault; a change never is."""
    host = urllib.parse.urlsplit(url).netloc
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=dict(
        {"User-Agent": "sunday-storage-upkeep/1.0", "Content-Type": "application/json"}, **(headers or {})))
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                return json.loads(answer.read().decode() or "null")
        except urllib.error.HTTPError as error:
            fault = Unreadable("%s answered %d %s" % (host, error.code, error.read().decode("utf-8", "replace")[:200]))
            if not again or error.code not in (429, 500, 502, 503, 504):
                raise fault
        except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError) as error:
            fault = Unreadable("%s: %s" % (host, getattr(error, "reason", error)))
            if not again:
                raise fault
        if attempt < 3:
            time.sleep(4 * attempt)
    raise fault


def run(cmd, timeout=300, **more):
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **more)
    if done.returncode:
        raise Unreadable("%s: %s" % (" ".join(cmd[:3]), (done.stderr or done.stdout).strip()[-250:]))
    return done.stdout


def supabase_token():
    token = os.environ.get("SUPABASE_ACCESS_TOKEN")
    if not token:
        raise Unreadable("SUPABASE_ACCESS_TOKEN is not set; run under with-credential.py")
    return {"Authorization": "Bearer " + token}


def reader(ref, store):
    """A function that runs one statement on the store and returns its rows."""
    if store["how"] == "supabase":
        url = "%s/v1/projects/%s/database/query" % (API, ref)
        return lambda text, change=False: call(url, supabase_token(), {"query": text}, again=not change) or []
    env = dict(line.split("=", 1) for line in os.environ.get(store["env"], "").splitlines() if "=" in line)
    address = env.get(store["key"], "").strip().strip("\"'")
    host = re.search(r"@([^/:?]+)", address)
    if not host:
        raise Unreadable("%s holds no %s" % (store["env"], store["key"]))
    return lambda text, change=False: call("https://%s/sql" % host.group(1), {"Neon-Connection-String": address},
                                           {"query": text, "params": []}, again=not change)["rows"]


def number(value):
    return float(value or 0)


def clone(repo):
    """A shallow copy of the repo's default branch. LFS files stay pointers."""
    where = os.path.join(CLONES, repo.replace("/", "__"))
    env = dict(os.environ, GIT_LFS_SKIP_SMUDGE="1", GIT_TERMINAL_PROMPT="0")
    if not os.path.isdir(os.path.join(where, ".git")):
        shutil.rmtree(where, ignore_errors=True)
        run(["git", "clone", "-q", "--depth", "1", "https://github.com/" + repo, where], 900, env=env)
    else:
        run(["git", "fetch", "-q", "--depth", "1", "origin", "HEAD"], 600, cwd=where, env=env)
        run(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=where, env=env)
    return where


def code(conf):
    """({repo: folder}, what could not be read). An unread repo stops every retirement that night,
    because the name of a table could be in it."""
    os.makedirs(CLONES, exist_ok=True)
    names = []
    for owner in conf["owners"]:
        names += [r["nameWithOwner"] for r in json.loads(run(
            ["gh", "repo", "list", owner, "--limit", "500", "--no-archived", "--json", "nameWithOwner,isEmpty"]))
            if not r["isEmpty"]]
    folders, unread = {}, []

    def one(repo):
        try:
            return repo, clone(repo), None
        except (Unreadable, subprocess.TimeoutExpired, OSError) as error:
            return repo, None, str(error)
    with ThreadPoolExecutor(6) as pool:
        for repo, where, fault in pool.map(one, names):
            if fault:
                unread.append("%s: %s" % (repo, fault))
            else:
                folders[repo] = where
    kept = {n.replace("/", "__") for n in names}
    for folder in os.listdir(CLONES):
        if folder not in kept:
            shutil.rmtree(os.path.join(CLONES, folder), ignore_errors=True)
    return folders, unread


def named_in_code(name, folders):
    """The first repo whose code names it. Schema dumps, docs and data files name everything, so they don't count."""
    for repo, where in folders.items():
        done = subprocess.run(["git", "grep", "-qwF", "-e", name, "--", "."] + list(SCHEMA_FILES), cwd=where,
                              capture_output=True, timeout=120)
        if done.returncode == 0:
            return repo
        if done.returncode != 1:
            raise Unreadable("git grep failed in %s" % repo)
    return None


def whole_rows(folders, stores):
    """{ref: [(table, repo, file)]}: queries for every column, in the repo each store lists."""
    found = {}
    for ref, store in stores.items():
        where = folders.get(store.get("repo"))
        if not where:
            if store.get("repo"):
                raise Unreadable("%s was not copied, so its queries were not read" % store["repo"])
            continue
        listed = subprocess.run(["git", "grep", "-lF", ".from(", "--", "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs"],
                                cwd=where, capture_output=True, text=True, timeout=120).stdout.split("\n")
        for path in filter(None, listed):
            with open(os.path.join(where, path), encoding="utf-8", errors="replace") as handle:
                text = handle.read()
                for match in FROM.finditer(text):
                    # A count with `head: true` brings back no rows.
                    if not WRITES.search(match.group(3)) and not re.match(r"[^)]*head:\s*true", text[match.end():]):
                        found.setdefault(ref, []).append((match.group(2), store["repo"], path))
    return found


def shape(tables, supabase):
    """Faults of shape: (rule, object, words)."""
    for t in tables:
        name, columns = t["name"], t["columns"] or []
        for bad in [n for n in [name] + [c["name"] for c in columns] if not SNAKE.match(n)]:
            yield "name", name if bad == name else "%s.%s" % (name, bad), "is not snake_case"
        if not t["pk"]:
            yield "primary_key", name, "has no primary key"
        times = [c for c in columns if c["type"].startswith("timestamp")]
        if not any(re.search(r"now\(\)|CURRENT_TIMESTAMP|clock_timestamp|timezone\(", c["default"] or "") and
                   c["name"] != "updated_at" for c in times):
            yield "created_at", name, "has no time column that defaults to now()"
        if number(t["edits"]) and not any(re.search(r"updated|modified|changed|last_|refreshed|synced|checked", c["name"])
                                          for c in times):
            yield "updated_at", name, "has rows that are edited and no updated_at"
        for c in columns:
            where = "%s.%s" % (name, c["name"])
            if c["type"].startswith("timestamp") and "with time zone" not in c["type"]:
                yield "timestamptz", where, "is a timestamp with no time zone"
            if c["type"] == "json":
                yield "jsonb", where, "is json"
            if c["type"] in ("real", "double precision") and MONEY.search(c["name"]):
                yield "money", where, "holds money as %s" % c["type"]
        if supabase and not t["rls"]:
            yield "rls", name, "has row level security off"


def slow(rows, before):
    """Queries that averaged too long since the last count. The first count has nothing to compare."""
    now = {r["id"]: [number(r["calls"]), number(r["ms"])] for r in rows}
    means = {}
    for r in rows:
        old = (before or {}).get(r["id"])
        if not old or now[r["id"]][0] < old[0]:
            continue
        calls, ms = now[r["id"]][0] - old[0], now[r["id"]][1] - old[1]
        if calls >= SLOW_CALLS:
            means[r["id"]] = (ms / calls, calls, r["query"])
    return now, means


def days_since(day):
    return (TODAY - datetime.date.fromisoformat(day)).days


def still(memory, key, value):
    """How many days a counter has not moved, starting from the first night it was read."""
    seen = memory.get(key)
    if not seen or seen[0] != value:
        memory[key] = seen = [value, TODAY.isoformat()]
    return days_since(seen[1])


def save(store, name, what):
    folder = os.path.join(SAVED, re.sub(r"\W+", "-", store["name"]).strip("-").lower())
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "%s-%s.json" % (name, TODAY.isoformat())), "w") as handle:
        json.dump(what, handle, indent=1)


def asked_for(ref, name):
    """Whether anything asked for a retired table in the last day, from the project's own logs."""
    end = datetime.datetime.now(datetime.timezone.utc).replace(second=0, microsecond=0)
    stamp = "%Y-%m-%dT%H:%M:%SZ"
    # Both logs name a table that is gone: the API by its path, the database by its error.
    text = ("select count(*) as n from logs where (source = 'edge_logs' and event_message like '%%/rest/v1/%s%%') "
            "or (source = 'postgres_logs' and event_message like '%%%s%%does not exist%%')" % (name, name))
    answer = call("%s/v1/projects/%s/analytics/endpoints/logs?%s" % (API, ref, urllib.parse.urlencode({
        "sql": text, "iso_timestamp_start": (end - datetime.timedelta(hours=23, minutes=59)).strftime(stamp),
        "iso_timestamp_end": end.strftime(stamp)})), supabase_token())
    if answer.get("error") or not isinstance(answer.get("result"), list) or not answer["result"]:
        raise Unreadable("the logs did not answer: %s" % json.dumps(answer.get("error"))[:200])
    return number(answer["result"][0]["n"]) > 0


def retired(ref, store, ask, memory, notes):
    """Restores a retired table anything asked for, and drops one that nothing did for 30 days."""
    for name, day in sorted(memory.get("retired", {}).items()):
        table = "retired." + ident(name)
        holds = ask("select exists(select 1 from %s) as rows" % table)[0]["rows"]
        if holds or asked_for(ref, name):
            notes.append("%s: put %s back, because something %s it" % (store["name"], name, "wrote to" if holds else "asked for"))
            if not DRY:
                ask("set lock_timeout = '3s'; alter table %s set schema public" % table, True)
                memory.setdefault("kept", {})[name] = TODAY.isoformat()
                del memory["retired"][name]
        elif days_since(day) >= RETIRED_DAYS:
            notes.append("%s: dropped %s, retired %s" % (store["name"], name, day))
            if not DRY:
                ask("set lock_timeout = '3s'; drop table %s" % table, True)
                del memory["retired"][name]


def pace(table, means):
    """The average time of the queries that name a table, or None where none ran."""
    near = [(ms, calls) for ms, calls, text in means.values() if re.search(r"\b%s\b" % re.escape(table), text)]
    calls = sum(c for _, c in near)
    return sum(m * c for m, c in near) / calls if calls else None


def judge_indexes(store, ask, memory, means, notes):
    """Takes back an index this job added when its table's queries got slower in the week after."""
    for name, was in list(memory.get("added", {}).items()):
        if days_since(was["day"]) > 7:
            del memory["added"][name]
            continue
        mean = pace(was["table"], means)
        if was.get("ms") is None or mean is None:
            continue
        if mean > was["ms"] * 1.5 and mean > was["ms"] + 20:
            notes.append("%s: took back %s, because %s went from %.0f to %.0f ms" % (
                store["name"], name, was["table"], was["ms"], mean))
            if not DRY:
                ask("set lock_timeout = '3s'; drop index if exists public." + ident(name), True)
                memory.setdefault("no_index", {})[name] = "%s: slower with it" % TODAY.isoformat()
                del memory["added"][name]


def count_postgres(ref, store, conf, memory, folders, stars, may_retire, notes):
    supabase, fixing = store["how"] == "supabase", store["mode"] == "fix"
    ask = reader(ref, store)
    if fixing and memory.get("retired"):
        retired(ref, store, ask, memory, notes)
    tables, keys, indexes = ask(TABLES), ask(KEYS), ask(INDEXES)
    faults = list(shape(tables, supabase))
    by_name = {t["name"]: t for t in tables}
    means, lifetime = {}, {}
    if supabase:
        queries = ask(QUERIES)
        memory["queries"], means = slow(queries, memory.get("queries"))
        # The first count has no night to compare, so an index it adds is judged against each query's whole history.
        lifetime = {q["id"]: (number(q["ms"]) / number(q["calls"]), number(q["calls"]), q["query"]) for q in queries}
        for ms, calls, text in sorted(means.values(), key=lambda m: -m[0] * m[1]):
            if ms > SLOW_MS:
                words = " ".join(text.split())
                name = re.search(r'"public"\."(\w+)"|from (?:public\.)?(\w+)', words, re.I)
                faults.append(("slow_query", (name and (name.group(1) or name.group(2))) or "a function",
                               "averages %.0f ms over %d runs: `%s`" % (ms, calls, words[:160].replace("`", "'"))))
    judge_indexes(store, ask, memory, means, notes)

    for k in keys:
        name = "%s_%s_idx" % (k["table"], "_".join(k["columns"]))
        name = name if len(name) <= 63 else name[:59] + "_idx"
        if name in memory.get("no_index", {}):
            continue
        where = "%s(%s)" % (k["table"], ", ".join(k["columns"]))
        if not fixing or number(by_name.get(k["table"], {}).get("rows")) > INDEX_MAX_ROWS:
            faults.append(("fk_index", where, "is a foreign key with no index"))
            continue
        notes.append("%s: %s %s" % (store["name"], "would index" if DRY else "indexed", where))
        if DRY:
            continue
        try:
            ask("set lock_timeout = '3s'; create index if not exists %s on public.%s (%s)" % (
                ident(name), ident(k["table"]), ", ".join(map(ident, k["columns"]))), True)
        except Unreadable as error:
            faults.append(("fk_index", where, "could not be indexed: %s" % error))
            continue
        memory.setdefault("added", {})[name] = {"table": k["table"], "day": TODAY.isoformat(),
                                                "ms": pace(k["table"], means or lifetime)}

    changed = 0
    counters = memory.setdefault("counters", {})
    if still(counters, "database", sum(number(t["writes"]) for t in tables)) >= DEAD_DAYS:
        faults.append(("idle_database", store["name"], "has had no write in %d days" % DEAD_DAYS))
    for t in tables:
        name, quiet = t["name"], still(counters, "table " + t["name"], number(t["writes"]))
        if number(t["bytes"]) > UNCAPPED_BYTES and "%s/%s" % (store["name"], name) not in conf["retention"]:
            faults.append(("uncapped", name, "is %d MB with no retention listed" % (number(t["bytes"]) / (1 << 20))))
        if quiet < DEAD_DAYS or t["referenced"] or t["viewed"] or t["called"] or name in memory.get("kept", {}):
            continue
        if not may_retire or named_in_code(name, folders):
            continue
        if ask("select exists(select 1 from public.%s) as rows" % ident(name))[0]["rows"]:
            faults.append(("dead_table", name, "holds rows, has had no write in %d days and no code names it. "
                                               "A person decides" % DEAD_DAYS))
        elif not fixing:
            faults.append(("dead_table", name, "is empty and nothing uses it"))
        elif changed < NIGHTLY_CHANGES:
            changed += 1
            notes.append("%s: %s %s" % (store["name"], "would retire" if DRY else "retired", name))
            if not DRY:
                save(store, name, t)
                ask("set lock_timeout = '3s'; create schema if not exists retired; "
                    "revoke all on schema retired from public; "
                    "alter table public.%s set schema retired" % ident(name), True)
                memory.setdefault("retired", {})[name] = TODAY.isoformat()
    for i in indexes:
        if still(counters, "index " + i["name"], number(i["scans"])) < DEAD_DAYS:
            continue
        if not fixing or changed >= NIGHTLY_CHANGES:
            faults.append(("dead_index", i["name"], "has not been used in %d days" % DEAD_DAYS))
            continue
        changed += 1
        notes.append("%s: %s unused index %s" % (store["name"], "would drop" if DRY else "dropped", i["name"]))
        if not DRY:
            save(store, i["name"], i)
            ask("set lock_timeout = '3s'; drop index if exists public." + ident(i["name"]), True)
    live = {"database"} | {"table " + t["name"] for t in tables} | {"index " + i["name"] for i in indexes}
    memory["counters"] = {k: v for k, v in counters.items() if k in live}

    for table, places in sorted(group(stars.get(ref, [])).items()):
        t = by_name.get(table)
        if t and (number(t["rows"]) >= BIG_ROWS or number(t["bytes"]) >= BIG_BYTES):
            faults.append(("whole_rows", table, "is read whole in %s" % ", ".join(sorted(places))))
    if supabase:
        for b in ask(BUCKETS):
            if not number(b["files"]) and days_since(b["made"]) >= DEAD_DAYS and folders and \
                    not named_in_code(b["name"], folders):
                faults.append(("empty_bucket", b["name"], "holds no files and no code names it"))
    return faults, sorted(by_name)


def group(found):
    out = {}
    for table, repo, path in found:
        out.setdefault(table, set()).add("%s:%s" % (repo.split("/")[-1], path))
    return out


def count_sqlite(ref, store):
    path = os.path.expanduser(ref.split(":", 1)[1])
    if not os.path.isfile(path):
        return [("unlisted", store["name"], "is listed and its file is gone")], []
    faults = []
    try:
        base = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path), uri=True, timeout=20)
        names = [r[0] for r in base.execute("select name from sqlite_master where type = 'table' and name not like "
                                            "'sqlite_%' and sql not like '%VIRTUAL%'")]
        shadows = tuple(r[0] + "_" for r in base.execute("select name from sqlite_master where sql like '%VIRTUAL TABLE%'"))
        names = [n for n in names if not (shadows and n.startswith(shadows))]
        for name in names:
            columns = base.execute("pragma table_info(%s)" % ident(name)).fetchall()
            for bad in [n for n in [name] + [c[1] for c in columns] if not SNAKE.match(n)]:
                faults.append(("name", name if bad == name else "%s.%s" % (name, bad), "is not snake_case"))
            if not any(c[5] for c in columns):
                faults.append(("primary_key", name, "has no primary key"))
            leads = [[c[2] for c in base.execute("pragma index_info(%s)" % ident(i[1]))][:1]
                     for i in base.execute("pragma index_list(%s)" % ident(name)).fetchall()]
            leads += [[c[1]] for c in columns if c[5] == 1]
            for k in base.execute("pragma foreign_key_list(%s)" % ident(name)).fetchall():
                if [k[3]] not in leads:
                    faults.append(("fk_index", "%s(%s)" % (name, k[3]), "is a foreign key with no index"))
        base.close()
    except sqlite3.Error as error:
        raise Unreadable("sqlite: %s" % error)
    return faults, names


APP_FILES = re.compile(r"/(Library|Pictures|node_modules|Archives|AppData|\.[^/]+|cdata|repair-work|storage-upkeep)(/|$)"
                       r"|first_party_sets|\.photoslibrary", re.I)
FIND = {
    "pi": "find ~ -xdev -maxdepth 6 \\( -name node_modules -o -name '.?*' -o -name Archives \\) -prune -o -type f "
          "\\( -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.db' \\) -size +8k -print",
    "mac": "mdfind -onlyin ~ 'kMDItemFSName == \"*.sqlite\" || kMDItemFSName == \"*.sqlite3\" || kMDItemFSName == \"*.db\"'",
    # Only where code lives: a sweep of the whole profile takes the PC a minute and finds games.
    "pc": "dir /s /b /a-d Development\\*.sqlite Development\\*.sqlite3 Development\\*.db IdeaProjects\\*.sqlite "
          "IdeaProjects\\*.sqlite3 IdeaProjects\\*.db 2>nul",
}
MACHINES = (("pi", None, "pi"), ("mini", "trenton-mini", "mac"), ("macbook", "trenton-mac", "mac"), ("pc", "trentons-desktop", "pc"))


def database_files():
    """Every database file on every machine that no app owns: ({machine:path}, machines that did not answer)."""
    found, away = set(), []

    def one(machine):
        name, host, kind = machine
        cmd = ["bash", "-c", FIND[kind]] if not host else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, FIND[kind]]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return name, None
        return name, done.stdout.splitlines() if done.returncode in (0, 1) else None
    with ThreadPoolExecutor(4) as pool:
        for name, lines in pool.map(one, MACHINES):
            if lines is None:
                away.append(name)
                continue
            for line in filter(None, (text.strip().replace("\\", "/") for text in lines)):
                path = re.sub(r"^(/home/[^/]+|/Users/[^/]+|[A-Z]:/Users/[^/]+)", "~", line)
                if not APP_FILES.search(path):
                    found.add("%s:%s" % (name, path))
    return found, away


def exempted(conf, store, fault):
    key = "%s/%s/%s" % (store["name"], fault[0], fault[1])
    return any(fnmatch.fnmatchcase(key, pattern) for pattern in conf["exempt"])


def body_for(store, faults):
    tally = {}
    for rule, _, _ in faults:
        tally[rule] = tally.get(rule, 0) + 1
    lines = ["- **%s** `%s` %s" % f for f in faults[:QUOTED]]
    if len(faults) > QUOTED:
        lines.append("- and %d more, in `~/storage-upkeep/state.json` on Sunday" % (len(faults) - QUOTED))
    return ("The nightly storage count found %d faults in the %s database: %s.\n\n%s\n\n"
            "Each rule, and how to fix a fault without breaking the app that uses the table, is in "
            "`error-reporting/constants/storage/standard.md`. Work the speed faults first, then shape, one table at a "
            "time with the code that uses it. A fault that should stand gets a line under `exempt` in "
            "`error-reporting/constants/storage/storage.json` with its reason. Where a line says a person decides, "
            "leave it.\n\nThe count reads the database again every night, rewrites this list, and closes the ticket at 0. "
            "Work what one turn can finish and prove, and leave the rest listed.\n"
            % (len(faults), store["name"], ", ".join("%d %s" % (n, r) for r, n in sorted(tally.items())), "\n".join(lines)))


def tickets(conf, wanted, counted):
    """One open ticket per key in `wanted`; closes the ticket of a key that was counted and has nothing left."""
    repo = owner_config.get("github.tickets")
    if not repo:
        raise Unreadable("github.tickets is not set in the profile")
    listed = json.loads(run(["tickets", "issue", "list", "-R", repo, "--state", "open", "-L", "1000", "--json", "number,title,body"]))
    standing = {m.group(1): i for i in listed for m in [re.search(r"\(storage:([^)]+)\)", i["title"])] if m}
    said = []
    for key in sorted(set(wanted) | (counted & set(standing))):
        issue = standing.get(key)
        if key not in wanted:
            said.append("closed #%d" % issue["number"])
            if not DRY:
                run(["tickets", "issue", "close", str(issue["number"]), "-R", repo, "--comment", "The count on %s found 0 faults." % TODAY])
            continue
        title, body = wanted[key]
        title = "%s (storage:%s)" % (title, key)
        if not issue:
            said.append("filed %s" % title)
            if not DRY:
                run(["tickets", "issue", "create", "-R", repo, "--label", conf["label"], "--title", title, "--body", body])
        elif issue["title"] != title or (issue["body"] or "").strip() != body.strip():
            said.append("rewrote #%d" % issue["number"])
            if not DRY:
                run(["tickets", "issue", "edit", str(issue["number"]), "-R", repo, "--title", title, "--body", body])
    return said


def main():
    try:
        with open(CONFIG) as handle:
            conf = json.load(handle)
        state = {}
        if os.path.isfile(STATE):
            with open(STATE) as handle:
                state = json.load(handle)
    except (OSError, TypeError, ValueError) as error:
        print("ROUTINE-STATUS: attention Storage Upkeep could not read its list or its record: %s" % error)
        return 0
    os.makedirs(HOME, exist_ok=True)
    memories, stores, notes, unread, wanted, counted = state.setdefault("stores", {}), dict(conf["stores"]), [], [], {}, set()
    unlisted = []
    try:
        live = {p.get("ref") or p["id"]: p for p in call(API + "/v1/projects", supabase_token())}
        for ref, project in live.items():
            if ref not in stores:
                stores[ref] = {"name": project["name"], "how": "supabase", "mode": "report"}
                unlisted.append(("unlisted", project["name"], "is a live Supabase project that storage.json does not list"))
        for ref in [r for r, s in stores.items() if s["how"] == "supabase" and r not in live]:
            unlisted.append(("unlisted", stores.pop(ref)["name"], "is listed and this sign-in cannot see it"))
    except Unreadable as error:
        unread.append("the project list: %s" % error)
    files, away = database_files()
    unlisted += [("unlisted", path, "is a database file that storage.json does not list")
                 for path in sorted(files - set(stores))]
    # A closed MacBook is normal; the always-on machines not answering is not.
    unread += ["%s did not answer" % name for name in away if name != "macbook"]

    folders, stars, may_retire = {}, {}, False
    try:
        folders, missed = code(conf)
        unread += missed
        may_retire = bool(folders) and not missed
        stars = whole_rows(folders, stores)
    except (Unreadable, subprocess.TimeoutExpired, OSError, ValueError) as error:
        unread.append("the code: %s" % error)

    leaks, totals = [], {}
    for ref, store in stores.items():
        memory = memories.setdefault(ref, {})
        try:
            if store["how"] == "sqlite":
                faults, names = count_sqlite(ref, store)
            else:
                faults, names = count_postgres(ref, store, conf, memory, folders, stars, may_retire, notes)
        except (Unreadable, KeyError, TypeError, ValueError, subprocess.TimeoutExpired) as error:
            unread.append("%s: %s" % (store["name"], str(error) or type(error).__name__))
            continue
        faults = [f for f in faults if not exempted(conf, store, f)]
        if "tables" in memory and store["mode"] == "fix":
            new = set(names) - set(memory["tables"])
            leaks += [(rule, "%s.%s" % (store["name"], what), words) for rule, what, words in faults
                      if rule in DOOR_RULES and re.split(r"[.(]", what)[0] in new]
        memory["tables"], memory["faults"], totals[store["name"]] = names, faults, len(faults)
        if store["mode"] == "fix":
            counted.add(ref)
            if faults:
                wanted[ref] = ("%s breaks the storage standard" % store["name"], body_for(store, faults))
    if not any(u.startswith("the project list") for u in unread) and not [a for a in away if a != "macbook"]:
        counted.add("list")
    if unlisted:
        wanted["list"] = ("The storage list does not match what is live", "\n".join("- `%s` %s" % f[1:] for f in unlisted) +
                          "\n\nAdd or remove its line in `error-reporting/constants/storage/storage.json`, or remove the file "
                          "if it is a leftover copy. The nightly count closes this once both sides match.\n")
    if leaks:
        wanted["door"] = ("New tables got past the storage door", "\n".join("- **%s** `%s` %s" % f for f in leaks) +
                          "\n\nThese tables are new since the last count and break a rule the door reads. Find how each was "
                          "made and close that way in `~/.claude/hooks/storage-door.py` on the Mac mini, which the Claude sync copies to the other machines.\n")
    try:
        # A door ticket stays until the door is fixed, so a quiet night does not close it.
        said = tickets(conf, wanted, counted)
    except (Unreadable, subprocess.TimeoutExpired, ValueError) as error:
        said = []
        unread.append("the tickets: %s" % error)
    state["counts"] = dict(list(state.get("counts", {}).items())[-89:], **{TODAY.isoformat(): totals})
    if not DRY:
        with open(STATE + ".new", "w") as handle:
            json.dump(state, handle, indent=1)
        os.replace(STATE + ".new", STATE)

    print("storage upkeep%s: %s" % (" (dry run)" if DRY else "", ", ".join("%s %d" % kv for kv in totals.items())))
    for line in notes + said + [" ".join(f[1:]) for f in unlisted]:
        print("  " + line)
    for line in unread:
        print("  could not read " + line)
    if unread:
        print("ROUTINE-STATUS: attention Storage Upkeep could not read %d things: %s" % (len(unread), "; ".join(unread)[:500]))
    else:
        print("ROUTINE-STATUS: ok %d databases counted, %d faults" % (len(totals), sum(totals.values())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
