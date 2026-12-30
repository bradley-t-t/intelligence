#!/usr/bin/env python3
"""Ship Watch's release of edge functions: a merge does not deploy supabase/functions, so this does. A function goes
out when what main holds for it is not what was last proved live, and is proved by reading it back and starting it.
One that does not start is put back. One it will not deploy gets a `tooling` issue, closed once it is live.

    ship_functions.py now <owner/repo>             release that repo now; exit 0 only when every function is proved live
    ship_functions.py report [<owner/repo>]        what a release would do, changing nothing
    ship_functions.py accept <owner/repo> <name>   the live copy was read by hand, so main may replace it

~/ship/functions/off switches it off. Each line is `all`, an owner/repo or an owner/repo/name, then the reason."""
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [BASE, os.path.expanduser("~/bin")]
import owner_config  # noqa: E402
source = __import__("ShipFunctionSourceService" if os.path.exists(os.path.join(BASE, "ShipFunctionSourceService.py"))
                    else "ship_function_source")

HOME = os.path.expanduser("~/ship/functions")
STATE, OFF, LOG = (os.path.join(HOME, name) for name in ("state.json", "off", "log.jsonl"))
STORES = os.path.expanduser("~/storage-upkeep/storage.json")
# Seconds into a run after which no other deploy starts, so a run ends inside Ship Watch's five minutes.
BUDGET = 120
TRIES = 3
KEEP = 3
AGAIN = 3600
# Seconds a project may stay unreadable before a tick raises it. Supabase answers 502 for a few seconds now and then.
GRACE = 1800
TITLE = "ship: function %s of %s is not live as main holds it"


class Held(RuntimeError):
    """Main must not replace what is live until somebody has looked."""


def held(path, empty):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return empty


def keep(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w") as handle:
        json.dump(value, handle, indent=1, sort_keys=True)
    os.replace(path + ".new", path)


def switched_off():
    """What is switched off, as {`all`, owner/repo or owner/repo/name: the reason}."""
    try:
        with open(OFF) as handle:
            lines = [line.split(None, 1) for line in handle if line.strip()]
    except FileNotFoundError:
        return {}
    return {line[0]: (line[1].strip() if len(line) > 1 else "no reason given") for line in lines}


def why_off(off, repo, slug):
    return next((off[key] for key in ("all", repo, "%s/%s" % (repo, slug)) if key in off), None)


def projects():
    """{owner/repo: its Supabase project}, from Storage Upkeep's list, which is held to the projects that exist."""
    with open(STORES) as handle:
        return {one["repo"]: ref for ref, one in json.load(handle)["stores"].items()
                if one["how"] == "supabase" and one.get("repo")}


def command(*args, cwd=None):
    done = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=120)
    if done.returncode:
        raise RuntimeError("%s: %s" % (" ".join(args[:3]), (done.stderr or done.stdout).strip()[-250:]))
    return done.stdout.strip()


def checkout(repo):
    """Main's supabase folder, on disk. Returns (the folder, main's commit, the supabase folder's own id)."""
    root = os.path.join(HOME, "repos", repo.split("/")[1])
    if not os.path.isdir(os.path.join(root, ".git")):
        os.makedirs(os.path.dirname(root), exist_ok=True)
        command("gh", "repo", "clone", repo, root, "--", "-q", "--depth", "1", "--filter=blob:none", "--sparse")
        command("git", "sparse-checkout", "set", "supabase", cwd=root)
    command("git", "fetch", "-q", "--depth", "1", "origin", "main", cwd=root)
    command("git", "reset", "-q", "--hard", "FETCH_HEAD", cwd=root)
    tree = subprocess.run(["git", "rev-parse", "HEAD:supabase"], cwd=root, capture_output=True, text=True)
    return root, command("git", "rev-parse", "HEAD", cwd=root), tree.stdout.strip() if not tree.returncode else ""


def mark(files):
    return hashlib.sha256(json.dumps(sorted(files.items())).encode()).hexdigest()


def saved(repo, slug, version):
    return os.path.join(HOME, "previous", repo.split("/")[1], slug, "v%d.json" % version)


def save_live(ref, repo, slug, live, files):
    """Keeps the live source as the way back, the newest few of each function. Refuses when it cannot be read."""
    path = saved(repo, slug, live["version"])
    if files is not None:
        keep(path, {"project": ref, "verify_jwt": live["verify_jwt"], "files": files})
    elif not os.path.isfile(path):
        raise Held("its live copy is too old for Supabase to give its source back, so there would be no way back")
    folder = os.path.dirname(path)
    for old in sorted(os.listdir(folder), key=lambda n: int(n[1:].split(".")[0]))[:-KEEP]:
        os.remove(os.path.join(folder, old))
    return held(path, None)


def note(repo, slug, commit, was, now, outcome):
    line = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "repo": repo, "function": slug, "commit": commit,
            "from": was, "to": now, "outcome": outcome}
    print(json.dumps(line))
    lines = []
    if os.path.isfile(LOG):
        with open(LOG) as handle:
            lines = handle.readlines()[-499:]
    with open(LOG + ".new", "w") as handle:
        handle.writelines(lines + [json.dumps(line) + "\n"])
    os.replace(LOG + ".new", LOG)


def proved(ref, slug, files, verify_jwt, token, before=0):
    """Reads the live function back. Returns (its version, what is wrong or "", whether it was started)."""
    live = source.live_functions(ref, token).get(slug)
    if not live or live["version"] <= before:
        return before, "Supabase does not list the new version", False
    if live["verify_jwt"] != verify_jwt:
        return live["version"], "its verify_jwt came out %s, not %s" % (live["verify_jwt"], verify_jwt), False
    if not source.same(source.live_files(ref, slug, token), files, slug):
        return live["version"], "its live source is not what was sent", False
    why = source.starts(ref, slug, files)
    return live["version"], "it did not start: %s" % why if why else "", why == ""


def judge(repo, slug, want, live, files, record):
    """Whether main may replace what is live: "live" when it already is what main holds, else "deploy". Raises Held."""
    if want["jwt"] is None:
        raise Held("supabase/config.toml has no verify_jwt for it")
    if not live:
        return "deploy"
    if source.same(files, want["files"], slug) and live["verify_jwt"] == want["jwt"]:
        return "live"
    if live["version"] != record.get("version"):
        raise Held("version %d is live, which this step neither deployed nor was told to accept, so it may hold work "
                   "main lacks" % live["version"])
    # A setting changed by hand on Supabase looks the same as one changed on main, so main's own record settles it.
    if live["verify_jwt"] != want["jwt"] and record.get("jwt") in (None, want["jwt"]):
        raise Held("verify_jwt is %s live and %s on main, and main's line did not change"
                   % (live["verify_jwt"], want["jwt"]))
    return "deploy"


def put_out(ref, repo, slug, want, live, files, record, commit, token):
    """Deploys one function and proves it, or puts the copy before it back. Returns what is wrong, or ""."""
    before = live["version"] if live else 0
    back = save_live(ref, repo, slug, live, files) if live else None
    source.deploy(ref, slug, want["files"], want["map"], want["jwt"], token)
    version, wrong, started = proved(ref, slug, want["files"], want["jwt"], token, before)
    record["version"] = version
    if not wrong:
        record.update(code=want["code"], jwt=want["jwt"])
        note(repo, slug, commit, before, version, "live" if started else "live, not started: no harmless request to send")
        return ""
    if version > before and back:
        import_map = next((p for p in back["files"] if p.endswith(("deno.json", "deno.jsonc", "import_map.json"))), None)
        source.deploy(ref, slug, back["files"], import_map, back["verify_jwt"], token)
        record["version"], still, _ = proved(ref, slug, back["files"], back["verify_jwt"], token, version)
        wrong += "; the copy before it was put back" + (", and that failed too: %s" % still if still else " and starts")
    note(repo, slug, commit, before, record["version"], wrong)
    return wrong


def ticket(repo, slug, why, commit):
    """One open issue a function while it is not live as main holds it, closed once it is."""
    queue, title = owner_config.get("github.tickets"), TITLE % (slug, repo)
    found = json.loads(command("tickets", "issue", "list", "--repo", queue, "--state", "open", "-L", "50", "--search",
                               '"ship: function %s" in:title' % slug, "--json", "number,title") or "[]")
    mine = [one["number"] for one in found if one["title"] == title]
    if not why:
        for number in mine:
            command("tickets", "issue", "close", str(number), "--repo", queue, "--comment",
                    "It is live as main holds it, read back and started.")
    elif not mine:
        command("tickets", "issue", "create", "--repo", queue, "--label", "tooling", "--title", title, "--body",
                "%s\n\n- Main: %s\n- Its last live copies: `~/ship/functions/previous/%s/%s/` on Sunday\n- What was "
                "tried: `~/ship/functions/log.jsonl` there\n\nFix the cause on main and land it, and the next tick "
                "deploys it. Where the live copy holds work main lacks, bring that work onto main first. Where it "
                "holds none, `python3 ~/bin/ship_functions.py accept %s %s` lets main replace it. This issue closes "
                "itself once the function is live as main holds it.\n"
                % (why[0].upper() + why[1:] + ".", commit, repo.split("/")[1], slug, repo, slug))


def settled(repo, slug, record, commit):
    record.pop("fail", None)
    if record.get("ticket"):
        ticket(repo, slug, "", commit)
        record.pop("ticket")


def one_function(ref, repo, slug, root, live, mine, commit, off, token, late, report):
    """Settles one function. Returns (a word for how it stands, why)."""
    record = mine.setdefault(slug, {})
    try:
        files, import_map = source.main_files(root, slug)
        want = {"files": files, "map": import_map, "jwt": (source.settings(root).get(slug) or {}).get("verify_jwt")}
        want["code"] = mark(files)
        if not report and live and [record.get(key) for key in ("code", "jwt", "version")] == [
                want["code"], want["jwt"], live["version"]] and live["verify_jwt"] == want["jwt"]:
            return "live", ""
        now = source.live_files(ref, slug, token) if live else None
        what = judge(repo, slug, want, live, now, record)
        if report:
            return what, ""
        if what == "live":
            why = source.starts(ref, slug, files)
            if why:
                raise Held("main's copy is live but does not start: %s" % why)
            record.update(code=want["code"], jwt=want["jwt"], version=live["version"])
            settled(repo, slug, record, commit)
            return "live", ""
        why = why_off(off, repo, slug)
        if why:
            return "off", why
        asked = [want["code"], want["jwt"]]
        fail = record.get("fail") or {}
        if fail.get("asked") != asked:
            fail = {"asked": asked, "count": 0}
        if fail["count"] >= TRIES:
            return "failed", fail["why"]
        if late():
            return "waiting", "the next tick takes it"
        try:
            wrong = put_out(ref, repo, slug, want, live, now, record, commit, token)
        except (source.Refused, source.Lost) as error:
            wrong = str(error)
            note(repo, slug, commit, live["version"] if live else 0, None, wrong)
        if not wrong:
            settled(repo, slug, record, commit)
            return "deployed", ""
        # Code that does not start is not tried on visitors again; any other failure may pass.
        record["fail"] = {"asked": asked, "count": TRIES if "did not start" in wrong else fail["count"] + 1, "why": wrong}
        if record["fail"]["count"] >= TRIES:
            ticket(repo, slug, "deploying it failed: " + wrong, commit)
            record["ticket"] = True
        return "failed" if record["fail"]["count"] >= TRIES else "again", wrong
    except (Held, source.Refused) as error:
        if not report and not why_off(off, repo, slug):
            ticket(repo, slug, "it was not deployed: %s" % error, commit)
            record["ticket"] = True
        return "held", str(error)


def release(repo, ref, token, state, started, report=False):
    """Settles every function main holds for one repo. Returns [(name, how it stands, why)]."""
    root, commit, tree = checkout(repo)
    slugs, off, mine = source.names(root), switched_off(), state.setdefault(repo, {}).setdefault("functions", {})
    live = source.live_functions(ref, token) if slugs else {}
    out = []
    for slug in slugs:
        how, why = one_function(ref, repo, slug, root, live.get(slug), mine, commit, off, token,
                                lambda: time.time() - started > BUDGET, report)
        out.append((slug, how, why))
        if not report:
            keep(STATE, state)
    if not report:
        for gone in set(mine) - set(slugs):
            mine.pop(gone)
        waits = [how for _, how, _ in out if how not in ("live", "deployed")]
        state[repo].pop("lost", None)
        state[repo].update(tree=tree, commit=commit, at=time.time(), off=sorted(off), done=not waits,
                           soon=bool({"again", "waiting"} & set(waits)),
                           stuck=["%s of %s" % (slug, repo) for slug, how, _ in out if how in ("held", "failed", "off")])
        keep(STATE, state)
    return out


def unsettled(gh_json):
    """The repos whose functions have to be looked at: main's supabase folder changed since every function was proved
    live, or one is not live yet. Costs one GitHub read, and no Supabase sign-in when nothing changed."""
    repos, state, off = sorted(projects()), held(STATE, {}), sorted(switched_off())
    asks = " ".join('r%d: repository(owner: "%s", name: "%s") { object(expression: "main:supabase") { oid } }'
                    % (i, *repo.split("/")) for i, repo in enumerate(repos))
    found, out = gh_json("api", "graphql", "-f", "query={ %s }" % asks)["data"], []
    for i, repo in enumerate(repos):
        tree, was = ((found["r%d" % i] or {}).get("object") or {}).get("oid", ""), state.get(repo) or {}
        if tree and (was.get("tree") != tree or was.get("soon") or (not was.get("done") and (
                was.get("off") != off or time.time() - was.get("at", 0) > AGAIN))):
            out.append(repo)
    return out


def tick(run, gh_json, dry, spent, did, failed):
    """Ship Watch's one call: releases what waits and adds to the tick's words. Skipped when the rate limit is spent."""
    if spent:
        return did, failed
    try:
        waiting = unsettled(gh_json)
        if waiting and dry:
            print("would release the functions of %s" % ", ".join(waiting))
        elif waiting:
            done = run(sys.executable, os.path.abspath(__file__), "tick", *waiting, check=False)
            print(done.stdout.strip())
            if done.returncode:
                print("functions: %s" % (done.stderr or done.stdout).strip()[-300:], file=sys.stderr)
                failed += 1
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as error:
        print("functions: %s" % error, file=sys.stderr)
        failed += 1
    stuck = [name for one in held(STATE, {}).values() for name in one.get("stuck") or []]
    if stuck:
        did += "; not live as main holds it: %s" % (
            "function " + ", ".join(sorted(stuck)) if len(stuck) < 4 else "%d functions" % len(stuck))
    return did, failed


def main(asked):
    if not asked or asked[0] not in ("tick", "now", "report", "accept"):
        print(__doc__)
        return 2
    token = os.environ.get("SUPABASE_ACCESS_TOKEN")
    if not token:
        # The sign-in is asked for only here, so a tick with nothing to release never opens the vault.
        if os.environ.get("SHIP_FUNCTIONS_ASKED"):
            raise SystemExit("the vault gave no supabase-access-token")
        os.environ["SHIP_FUNCTIONS_ASKED"] = "1"
        keeper = os.path.expanduser("~/bin/with-credential.py")
        os.execv(sys.executable, [sys.executable, keeper, "supabase-access-token=SUPABASE_ACCESS_TOKEN", "--",
                                  sys.executable, os.path.abspath(__file__), *asked])
    # Only a tick has to end in time for the next one.
    refs, started = projects(), time.time() if asked[0] == "tick" else float("inf")
    os.makedirs(HOME, exist_ok=True)
    with open(os.path.join(HOME, "lock"), "w") as lock:
        # A release asked for by hand and a tick never deploy at the same time, and a tick never waits for one.
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if asked[0] == "tick" else 0))
        except BlockingIOError:
            print("functions: another release of them is running, so this tick leaves them to it")
            return 0
        state = held(STATE, {})
        if asked[0] == "accept":
            repo, slug = asked[1:3]
            live = source.live_functions(refs[repo], token)[slug]
            state.setdefault(repo, {"soon": True}).setdefault("functions", {}).setdefault(slug, {})["version"] = live["version"]
            state[repo]["soon"] = True
            keep(STATE, state)
            print("main may replace version %d of %s" % (live["version"], slug))
            return 0
        worst = 0
        for repo in asked[1:] or sorted(refs):
            try:
                out = release(repo, refs[repo], token, state, started, asked[0] == "report")
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
                print("%s: %s" % (repo, error), file=sys.stderr)
                since = state.setdefault(repo, {}).setdefault("lost", time.time())
                if asked[0] != "report":
                    keep(STATE, state)
                if asked[0] != "tick" or time.time() - since > GRACE:
                    worst = 1
                continue
            for slug, how, why in out:
                if asked[0] != "tick" or how != "live":
                    print("%s %s: %s%s" % (repo, slug, how, " (%s)" % why if why else ""))
            if asked[0] == "now" and any(how not in ("live", "deployed") for _, how, _ in out):
                worst = 1
        return worst


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
