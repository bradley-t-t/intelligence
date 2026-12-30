"""Counts one Postgres database against the storage standard, and changes the indexes and dead tables it may."""
import datetime
import json
import os
import re
import urllib.parse

from StorageUpkeepCodeService import named_in_code
from StorageUpkeepConfig import API, DEAD_DAYS, DRY, RETIRED_DAYS, SAVED, SNAKE, TODAY
from StorageUpkeepReadService import Unreadable, call, ident, number, reader, supabase_token

SLOW_MS, SLOW_CALLS = 100, 50
FEW_MS, FEW_CALLS = 200, 10  # a page few people open is still slow for each of them
BIG_ROWS, BIG_BYTES, UNCAPPED_BYTES = 1000, 1 << 20, 100 << 20
INDEX_MAX_ROWS = 200000  # a larger table is indexed by hand, because the build holds up writes
NIGHTLY_CHANGES = 5  # tables and indexes retired in one database in one night
MONEY = re.compile(r"(^|_)(price|amount|cost|total|fee|deposit|balance|subtotal|tax)(_|$)(?!.*(gb|mb|bytes|count|ms|seconds|minutes|hours|days)$)")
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
  and s.query ~* '^\\s*(with|select|insert|update|delete)' and s.query !~ 'wal->>|pg_timezone_names'
group by 1"""
BUCKETS = """
select b.name, b.created_at::date::text as made, (select count(*) from storage.objects o where o.bucket_id = b.id) as files
from storage.buckets b"""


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
    # Once a count has kept every query, one it lacks is new and started from zero.
    kept_all = any(calls < SLOW_CALLS for calls, _ in (before or {}).values())
    means = {}
    for r in rows:
        old = (before or {}).get(r["id"]) or ([0, 0] if kept_all else None)
        if not old or now[r["id"]][0] < old[0]:
            continue
        calls, ms = now[r["id"]][0] - old[0], now[r["id"]][1] - old[1]
        if calls >= SLOW_CALLS or (calls >= FEW_CALLS and ms / calls > FEW_MS):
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
