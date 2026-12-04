#!/usr/bin/env python3
"""Keeps OneTickBot playable on the current OSRS revision: lands RuneLite's release, then builds
and copies the jar to the Mac and the PC. Never starts or stops a game; ends with ROUTINE-STATUS."""
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "onetickbot-update"
REPO = ROOT / "repo"
DIST = ROOT / "dist"
STATE = ROOT / "state.json"
TICK = HOME / "routine-logs" / "onetickbot-update.tick.json"
PROMPT = ROOT / "onetickbot-update.prompt.md"

SLUG = "bradley-t-t/onetickbot"
UPSTREAM = "https://github.com/runelite/runelite.git"
JAV_CONFIG = "https://oldschool.runescape.com/jav_config.ws"
METADATA = "https://repo.runelite.net/net/runelite/injected-client/maven-metadata.xml"
PI_JAVA = "/usr/lib/jvm/java-17-openjdk-arm64"
# The jar name carries the fork's own app version, which changes, so the jar is found by glob.
# Old jars stay in build/libs, so the newest match is the one just built.
JAR_DIR_IN_REPO = "runelite-client/build/libs"
JAR_GLOB = "onetickbot-*.jar"

MAC = "trenton-mac"
MAC_REPO = "/Users/trentontaylor/Development/GitHub/Games/onetickbot"
MAC_DIST = "/Users/trentontaylor/.runelite/onetickbot-dist"
WIN = "trentons-desktop"
WIN_DIR = "AppData/Local/OneTickBot"

MODEL = os.environ.get("ROUTINE_MODEL", "claude-opus-5")
# A failing Mac build is usually unfinished work that fixes itself; report it only after this long.
MAC_PATIENCE = 6 * 3600
RETRY = 15 * 60
# How often the run reads the jar each machine really has, and how many losses of one jar in
# LOST_WINDOW make a ticket: one lost jar is copied again quietly, a jar that keeps going is news.
LOOK_EVERY = 3600
LOST_WINDOW, LOST_TOLD = 7 * 86400, 2

# A lossy Tailscale link can take over 15 s for the ssh handshake, hence ConnectTimeout=25.
# ServerAlive ends a dead connection in seconds instead of leaving it to the Python cap.
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=25",
            "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"]
# What ssh and scp say when the machine, or the path to it, is the problem
# rather than the command. Matched lowercase against stderr.
AWAY_SIGNS = (
    "connection timed out", "connection refused", "connection reset",
    "banner exchange", "kex_exchange_identification", "no route to host",
    "host is down", "network is unreachable", "operation timed out",
    "timeout, server not responding", "closed by remote host",
    "connection closed", "lost connection", "broken pipe",
    "name or service not known", "could not resolve hostname",
)
# Hitting a cap this short means the machine is away; a longer cap running out means the work
# itself stalled, which needs attention.
AWAY_CAP = 300

# Signs, in git's stderr (lowercased), that the internet failed rather than the far end.
NET_SIGNS = (
    "could not resolve host", "couldn't resolve host", "name or service not known",
    "temporary failure in name resolution", "failed to connect to",
    "connection timed out", "operation timed out", "connection refused",
    "connection reset by peer", "network is unreachable", "no route to host",
    "handshake operation timed out", "gnutls_handshake", "ssl connect error",
    "the read operation timed out", "remote end hung up unexpectedly",
    "early eof", "rpc failed", "transfer closed",
)
# Both URLs are read every tick, so a dropped handshake is retried; three tries fit inside
# the three-minute tick.
NET_TRIES = 3
NET_WAIT = 5
# Being offline this long is reported: long enough to ride out a router reboot, short enough
# not to miss a game update for a day.
NET_PATIENCE = 3 * 3600


class HostAway(Exception):
    """The machine could not be reached or stopped answering. Not news: the step keeps its backoff
    and the next tick redoes it."""


class NetAway(Exception):
    """The internet could not be reached or dropped mid-request. Not news unless it lasts
    NET_PATIENCE, since the next tick is three minutes away."""


def away(text):
    low = (text or "").lower()
    return any(sign in low for sign in AWAY_SIGNS)


def net_away(text):
    low = (text or "").lower()
    return any(sign in low for sign in NET_SIGNS)


def log(msg):
    print(time.strftime("%H:%M:%S ") + msg, flush=True)


def run(cmd, cwd=None, check=True, timeout=None, env=None, input=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=env, input=input, shell=isinstance(cmd, str))
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd if isinstance(cmd, str) else ' '.join(map(str, cmd))} exited "
                           f"{p.returncode}: {(p.stderr or p.stdout)[-1500:]}")
    return p


def git(*args, check=True, timeout=600):
    """Runs git in the checkout here. A network failure raises NetAway, not an update failure."""
    try:
        return run(["git", "-C", str(REPO), *args], check=check, timeout=timeout)
    except RuntimeError as e:
        if net_away(str(e)):
            raise NetAway(str(e).strip().splitlines()[-1][:300]) from None
        raise


def ssh(host, command, timeout=60, check=True):
    """Runs `command` on `host`. Exit 255 is ssh's own failure, never the command's: a transport
    failure raises HostAway, anything else 255 raises whatever `check` says."""
    cmd = ["ssh", *SSH_OPTS, host, command]
    try:
        p = run(cmd, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        if timeout and timeout <= AWAY_CAP:
            raise HostAway(f"{host} did not answer within {timeout}s") from None
        raise
    if p.returncode == 255:
        line = (p.stderr or "").strip().splitlines()
        line = line[-1] if line else "ssh exited 255 without saying why"
        if away(p.stderr):
            raise HostAway(f"{host} did not answer: {line}")
        raise RuntimeError(f"ssh to {host} failed: {line}")
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))} exited "
                           f"{p.returncode}: {(p.stderr or p.stdout)[-1500:]}")
    return p


def scp(src, dst, timeout=900):
    """Copies to or from a machine. scp exits 1 for a lost connection and a missing file alike,
    so its message decides between HostAway and an error."""
    cmd = ["scp", "-q", *SSH_OPTS, str(src), str(dst)]
    try:
        p = run(cmd, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        if timeout and timeout <= AWAY_CAP:
            raise HostAway(f"{dst} did not answer within {timeout}s") from None
        raise
    if p.returncode != 0:
        err = (p.stderr or p.stdout or "").strip()
        last = err.splitlines()[-1] if err else f"scp exited {p.returncode}"
        if away(err):
            raise HostAway(f"the copy stopped: {last}")
        raise RuntimeError(f"{' '.join(map(str, cmd))} exited {p.returncode}: {err[-1500:]}")
    return p


def fetch(url, timeout=30):
    """Reads a URL, retrying transport failures, 429 and 5xx; a run of them raises NetAway.
    Any other answer is returned or raised as is."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    said = "nothing"
    for attempt in range(1, NET_TRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            # Caught before OSError, or a 404 would be retried as an outage. A 4xx stands;
            # 429 and 5xx (Cloudflare's 52x too) are retried like a dropped connection.
            if e.code != 429 and e.code < 500:
                raise
            said = f"HTTP {e.code}"
        except (OSError, http.client.HTTPException) as e:
            said = f"{type(e).__name__}: {e}"
        if attempt == NET_TRIES:
            break
        log(f"{url} did not answer ({said}); trying again")
        time.sleep(NET_WAIT * attempt)
    raise NetAway(f"{url} did not answer in {NET_TRIES} tries: {said}")


def vt(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0"))


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True))
    tmp.replace(STATE)


def osrs_revision():
    m = re.search(r"^param=25=(\d+)", fetch(JAV_CONFIG), re.M)
    return int(m.group(1)) if m else None


def runelite_release():
    m = re.search(r"<release>([^<]+)</release>", fetch(METADATA))
    return m.group(1).strip() if m else None


def version_on(ref):
    text = git("show", f"{ref}:gradle.properties").stdout
    m = re.search(r"^project\.build\.version=(\S+)", text, re.M)
    return m.group(1) if m else None


def jar_version(path):
    with zipfile.ZipFile(path) as z:
        props = z.read("net/runelite/client/runelite.properties").decode()
    m = re.search(r"^runelite\.version=(\S+)", props, re.M)
    return m.group(1) if m else None


def jar_in_repo(repo=None):
    """The OneTickBot release jar a checkout here last built."""
    libs = Path(repo or REPO) / JAR_DIR_IN_REPO
    jars = sorted(libs.glob(JAR_GLOB), key=lambda f: f.stat().st_mtime)
    if not jars:
        raise RuntimeError(f"{libs} holds no {JAR_GLOB}: the build made no jar")
    return jars[-1]


def mac_jar_shell():
    """Shell that prints the Mac checkout's newest OneTickBot jar, or nothing. The glob is
    unquoted on purpose: the Mac's shell expands it."""
    return f"ls -t {shlex.quote(MAC_REPO + '/' + JAR_DIR_IN_REPO)}/{JAR_GLOB} 2>/dev/null | head -1"


def mac_jar(require=False):
    """That jar's path as the Mac spells it, or None when it has built none."""
    path = ssh(MAC, mac_jar_shell(), check=False).stdout.strip()
    if not path and require:
        raise RuntimeError(f"the Mac checkout holds no {JAR_GLOB} to copy")
    return path or None


def gradle(*tasks, timeout=3600):
    env = dict(os.environ, JAVA_HOME=PI_JAVA)
    return run(["./gradlew", "--no-daemon", "-q", *tasks], cwd=REPO, check=False,
               timeout=timeout, env=env)


def claude_turn(job, detail):
    """One capped Claude turn in the Pi checkout. It edits files; this script
    commits, pushes and judges the result."""
    prompt = PROMPT.read_text().replace("{{JOB}}", job).replace("{{DETAIL}}", detail)
    log(f"claude turn: {job}")
    p = run(["timeout", "2400", shutil.which("claude") or str(HOME / ".local" / "bin" / "claude"), "-p", "--model", MODEL,
             "--dangerously-skip-permissions"], cwd=REPO, check=False,
            input=f"[SCHEDULED TASK onetickbot-update]\n\n{prompt}", timeout=2500)
    tail = (p.stdout or "")[-800:].strip()
    log(f"claude turn ended {p.returncode}: {tail}")
    return p.returncode == 0


def unmerged():
    return [l for l in git("diff", "--name-only", "--diff-filter=U").stdout.split("\n") if l]


def has_markers():
    p = git("grep", "-lE", "^(<<<<<<<|>>>>>>>) ", "--", ".", check=False)
    return [l for l in p.stdout.split("\n") if l]


def set_versions(new):
    path = REPO / "gradle.properties"
    text = path.read_text()
    text = re.sub(r"^project\.build\.version=.*$", f"project.build.version={new}", text, flags=re.M)
    text = re.sub(r"^runelite\.injected-client\.version=.*$",
                  f"runelite.injected-client.version={new}", text, flags=re.M)
    path.write_text(text)


def apply_upstream(old, new):
    """Put RuneLite's old->new changes onto the checked-out branch. Returns the
    paths still conflicted after the mechanical resolutions."""
    git("fetch", "-q", "--depth", "1", UPSTREAM,
        f"refs/tags/runelite-parent-{old}:refs/upstream/{old}",
        f"refs/tags/runelite-parent-{new}:refs/upstream/{new}", timeout=1800)
    status = git("diff", "--name-status", "--no-renames", f"refs/upstream/{old}",
                 f"refs/upstream/{new}").stdout.split("\n")
    skip = []
    for line in filter(None, status):
        kind, path = line.split("\t", 1)
        here = (REPO / path)
        if kind == "A":
            # A new file in a directory the fork removed belongs to a plugin it
            # stripped, and would only drag that plugin back half-built.
            if not here.parent.is_dir():
                skip.append(path)
        elif not here.exists():
            skip.append(path)
    if skip:
        log(f"skipping {len(skip)} upstream paths the fork removed")
    patch = ROOT / "upstream.patch"
    excludes = [f":(exclude){p}" for p in skip]
    patch.write_text(git("diff", "--binary", "--no-renames", f"refs/upstream/{old}",
                         f"refs/upstream/{new}", "--", ".", *excludes).stdout)
    p = run(["git", "-C", str(REPO), "apply", "--3way", "--whitespace=nowarn", str(patch)], check=False)
    staged = git("diff", "--cached", "--quiet", check=False).returncode != 0
    if p.returncode != 0 and not (unmerged() or staged):
        raise RuntimeError(f"upstream patch would not apply: {p.stderr[-1500:]}")

    left = []
    for path in unmerged():
        if path == "gradle.properties":
            git("checkout", "--ours", "--", path)
            git("add", "--", path)
            continue
        # A file the fork never changed takes upstream's new copy whole. Line endings are ignored,
        # since a CRLF checkout of an untouched file conflicts on every line.
        ours = git("show", f"HEAD:{path}", check=False).stdout.replace("\r\n", "\n")
        base = git("show", f"refs/upstream/{old}:{path}", check=False).stdout.replace("\r\n", "\n")
        if ours == base:
            (REPO / path).write_bytes(subprocess.run(["git", "-C", str(REPO), "show", f"refs/upstream/{new}:{path}"],
                                                     capture_output=True, check=True).stdout)
            git("add", "--", path)
        else:
            left.append(path)
    set_versions(new)
    git("add", "gradle.properties")
    return left


def local_gate():
    p = gradle(":client:compileJava", ":client:checkstyleMain", ":client:pmdMain")
    return p.returncode == 0, ((p.stdout or "") + (p.stderr or ""))[-6000:]


def pr_checks(number, timeout=5400):
    """Waits for the PR's checks: True green, False red. Reads the API, since this gh is too old
    to print checks as JSON."""
    deadline = time.time() + timeout
    time.sleep(30)
    while time.time() < deadline:
        head = run(["gh", "pr", "view", str(number), "--repo", SLUG, "--json", "headRefOid",
                    "--jq", ".headRefOid"], check=False).stdout.strip()
        p = run(["gh", "api", f"repos/{SLUG}/commits/{head}/check-runs", "--jq",
                 "[.check_runs[] | {status, conclusion}]"], check=False)
        try:
            checks = json.loads(p.stdout or "[]")
        except ValueError:
            checks = []
        if checks and all(c["status"] == "completed" for c in checks):
            return all(c["conclusion"] in ("success", "skipped", "neutral") for c in checks)
        time.sleep(45)
    raise RuntimeError(f"checks on #{number} did not settle within {timeout // 60} minutes")


def failed_log(number):
    head = run(["gh", "pr", "view", str(number), "--repo", SLUG, "--json", "headRefOid", "--jq", ".headRefOid"]).stdout.strip()
    ids = run(["gh", "api", f"repos/{SLUG}/actions/runs?head_sha={head}", "--jq",
               '[.workflow_runs[] | select(.conclusion == "failure") | .id] | .[]'], check=False).stdout.split()
    for run_id in ids:
        return run(["gh", "run", "view", run_id, "--repo", SLUG, "--log-failed"], check=False).stdout[-8000:]
    return "(no failed run log found)"


def land(old, new, revision, state):
    branch = f"update/runelite-{new}"
    title = f"Update to RuneLite {new} for OSRS revision {revision}" if revision else f"Update to RuneLite {new}"
    open_pr = run(["gh", "pr", "list", "--repo", SLUG, "--head", branch, "--state", "open",
                   "--json", "number", "--jq", ".[0].number"], check=False).stdout.strip()
    git("fetch", "-q", "origin")
    git("reset", "-q", "--hard")
    git("clean", "-qfd")
    if open_pr:
        log(f"resuming #{open_pr}")
        git("checkout", "-q", "-B", branch, f"origin/{branch}")
        number = int(open_pr)
    else:
        git("checkout", "-q", "-B", branch, "origin/main")
        left = apply_upstream(old, new)
        if left:
            log(f"conflicts left for a turn: {', '.join(left)}")
            claude_turn("resolve", "Upstream RuneLite " + old + " -> " + new + " was applied with "
                        "git apply --3way. These files still hold conflicts: " + ", ".join(left))
            if has_markers() or unmerged():
                raise RuntimeError(f"conflicts the turn did not resolve: {', '.join(has_markers() or unmerged())}")
            git("add", "-A")
        ok, out = local_gate()
        if not ok:
            claude_turn("build", f"The client no longer builds after the RuneLite {new} update. "
                        f"Gradle printed:\n\n{out}")
            git("add", "-A")
            ok, out = local_gate()
            if not ok:
                raise RuntimeError(f"the RuneLite {new} update does not build:\n{out[-1500:]}")
        git("add", "-A")
        git("commit", "-q", "-m", title)
        git("push", "-q", "--force-with-lease", "-u", "origin", branch)
        body = (f"OSRS moved to revision {revision} and RuneLite published {new} for it. This takes "
                f"RuneLite's changes from {old} to {new} - the new injected client, the API and the "
                f"stock plugins - so the client can log in on the new revision.")
        url = run(["gh", "pr", "create", "--repo", SLUG, "--base", "main", "--head", branch,
                   "--title", title, "--body", body]).stdout.strip()
        number = int(url.rstrip("/").rsplit("/", 1)[-1])
        log(f"opened #{number}")

    for attempt in range(3):
        if pr_checks(number):
            break
        if attempt == 2:
            raise RuntimeError(f"CI stayed red on #{number}")
        claude_turn("ci", f"CI failed on pull request #{number} for the RuneLite {new} update. "
                    f"The failed log ends:\n\n{failed_log(number)}")
        git("add", "-A")
        if git("diff", "--cached", "--quiet", check=False).returncode == 0:
            raise RuntimeError(f"CI red on #{number} and the turn changed nothing")
        ok, out = local_gate()
        if not ok:
            raise RuntimeError(f"the CI fix for #{number} does not build:\n{out[-1500:]}")
        git("commit", "-q", "-m", f"Fix the RuneLite {new} update for CI")
        git("push", "-q", "origin", branch)

    for _ in range(3):
        p = run(["gh", "pr", "merge", str(number), "--repo", SLUG, "--squash", "--delete-branch"], check=False)
        if p.returncode == 0:
            break
        # main moved while the checks ran: take it in and prove it again.
        git("fetch", "-q", "origin", "main")
        git("rebase", "-q", "origin/main")
        git("push", "-q", "--force-with-lease", "origin", branch)
        if not pr_checks(number):
            raise RuntimeError(f"CI red on #{number} after taking in main")
    else:
        raise RuntimeError(f"#{number} would not merge")
    sha = run(["gh", "pr", "view", str(number), "--repo", SLUG, "--json", "mergeCommit",
               "--jq", ".mergeCommit.oid"]).stdout.strip()
    state.setdefault("landed", {})[new] = {"pr": number, "sha": sha, "at": time.time()}
    log(f"landed #{number} on main as {sha[:8]}")
    git("fetch", "-q", "origin")


def pi_build(state):
    sha = git("rev-parse", "origin/main").stdout.strip()
    if state.get("pi", {}).get("sha") == sha and Path(state["pi"]["jar"]).exists():
        return
    git("reset", "-q", "--hard")
    git("clean", "-qfd")
    git("checkout", "-q", "--detach", sha)
    p = gradle(":client:assemble")
    if p.returncode != 0:
        raise RuntimeError(f"main {sha[:8]} does not assemble here: {(p.stdout + p.stderr)[-1500:]}")
    DIST.mkdir(exist_ok=True)
    built = jar_in_repo()
    version = jar_version(built)
    jar = DIST / f"onetickbot-{version}-{sha[:8]}.jar"
    jar.write_bytes(built.read_bytes())
    for old in DIST.glob("onetickbot-*.jar"):
        if old != jar and not old.name.startswith("mac-"):
            old.unlink()
    state["pi"] = {"sha": sha, "version": version, "jar": str(jar),
                   "hash": run(["sha256sum", str(jar)]).stdout.split()[0]}
    log(f"built {jar.name}")


def mac_jar_version():
    path = mac_jar()
    if not path:
        return None
    q = shlex.quote(path)
    p = ssh(MAC, f"unzip -p {q} net/runelite/client/runelite.properties 2>/dev/null | sed -n 's/^runelite.version=//p'", check=False)
    return p.stdout.strip() or None


def update_commits(after, upto):
    """The commits on main that moved the RuneLite version past `after`, up to
    `upto`, oldest first. A Mac that slept through two updates takes both."""
    out = []
    for sha in git("log", "--reverse", "--format=%H", "-G", r"^project\.build\.version=",
                   "origin/main", "--", "gradle.properties").stdout.split():
        v = version_on(sha)
        if vt(after) < vt(v) <= vt(upto):
            out.append((v, sha))
    return out


def mac_drift(repo):
    """(behind, ahead) of the Mac's branch against origin/main, or None. Any "behind" means a
    patch failed for that reason, not because of work in progress."""
    p = ssh(MAC, f"git -C {repo} rev-list --left-right --count origin/main...HEAD", check=False)
    try:
        behind, ahead = (int(x) for x in p.stdout.split())
    except ValueError:
        return None
    return behind, ahead


def mac_untouched(repo, files):
    """Of `files`, the ones the Mac's working tree has NOT changed since its own
    HEAD - so the ones no work in progress can account for."""
    out = []
    for f in files:
        q = shlex.quote(f)
        if ssh(MAC, f"git -C {repo} diff --quiet HEAD -- {q}", check=False).returncode == 0:
            out.append(f)
    return out


def mac(target, state):
    m = state.setdefault("mac", {})
    pi = state.get("pi", {})
    repo = shlex.quote(MAC_REPO)

    # The fallback first: it only needs a copy.
    if pi.get("hash") and m.get("dist_hash") != pi["hash"]:
        ssh(MAC, f"mkdir -p {shlex.quote(MAC_DIST)}")
        scp(pi["jar"], f"{MAC}:{MAC_DIST}/OneTickBot.jar.part", timeout=900)
        ssh(MAC, f"mv -f {shlex.quote(MAC_DIST)}/OneTickBot.jar.part {shlex.quote(MAC_DIST)}/OneTickBot.jar")
        m["dist_hash"] = pi["hash"]
        log("Mac fallback jar updated")
    if m.get("version") == target:
        return

    tree = ssh(MAC, f"sed -n 's/^project.build.version=//p' {repo}/gradle.properties").stdout.strip()
    if vt(tree) < vt(target):
        ssh(MAC, f"git -C {repo} fetch -q origin", timeout=300)
        for version, sha in update_commits(tree, target):
            patch = f"/tmp/onetickbot-update-{version}.patch"
            ssh(MAC, f"git -C {repo} diff --binary {sha}^ {sha} > {patch}")
            # gradle.properties carries the Mac's own lines beside the versions,
            # so the versions are set directly rather than patched.
            check = ssh(MAC, f"git -C {repo} apply --check --exclude=gradle.properties {patch}", check=False)
            if check.returncode != 0:
                files = sorted(set(re.findall(r"patch failed: ([^:]+):", check.stderr)))
                # Whole lines from the end, so the message never starts mid-word.
                log(f"the {version} update would not apply to the Mac working tree: "
                    + " | ".join(check.stderr.strip().splitlines()[-4:]))
                # Why it failed decides the fix. Unfinished edits clear when that work lands;
                # an untouched file means the Mac's branch is behind main, and waiting won't help.
                untouched = mac_untouched(repo, files)
                drift = mac_drift(repo)
                behind, ahead = drift if drift else (0, 0)
                if m.get("conflict") != version:
                    m["conflict"] = version
                    if untouched or behind:
                        if behind:
                            why = (f"its branch is {behind} commits behind main ({ahead} ahead of it), so "
                                   f"the update is a diff against a tree the Mac has never had")
                        elif drift:
                            why = (f"its own {ahead} unpushed commits have moved files the update changes, so "
                                   f"the diff no longer matches what is there")
                        else:
                            why = ("its branch is out of step with main, so the diff no longer matches "
                                   "what is there")
                        state["attention"] = (
                            f"The RuneLite {version} update cannot be patched into the Mac checkout: {why}. "
                            f"Waiting will not clear it and every later release fails the same way, because "
                            f"nothing here reconciles the branch. The Mac plays the Pi build until its work "
                            f"is merged with main and the client rebuilt there. Files that clash with no "
                            f"unsaved work behind them: {', '.join(untouched) or 'none - see the log'}.")
                    else:
                        state["attention"] = (f"The RuneLite {version} update overlaps unsaved work in the Mac "
                                              f"checkout ({', '.join(files) or 'see the log'}), so the Mac plays the "
                                              f"Pi build until that work takes in main.")
                backoff(state, "mac", 3600)
                return
            ssh(MAC, f"git -C {repo} apply --exclude=gradle.properties {patch} && rm -f {patch}")
            ssh(MAC, f"sed -i '' -e 's/^project.build.version=.*/project.build.version={version}/' "
                     f"-e 's/^runelite.injected-client.version=.*/runelite.injected-client.version={version}/' "
                     f"{repo}/gradle.properties")
            log(f"applied the {version} update to the Mac working tree")

    if vt(mac_jar_version()) < vt(target):
        build = ssh(MAC, f"cd {repo} && JAVA_HOME=$(/usr/libexec/java_home -v 17) ./gradlew -q :client:assemble",
                    timeout=3600, check=False)
        if build.returncode != 0:
            m.setdefault("failing_since", time.time())
            if time.time() - m["failing_since"] > MAC_PATIENCE and m.get("told") != target:
                m["told"] = target
                state["attention"] = (f"The Mac checkout has not built on RuneLite {target} for six hours, "
                                      f"so the Mac plays the Pi build meanwhile.")
            log(f"Mac build failed: {(build.stdout + build.stderr)[-600:]}")
            backoff(state, "mac", RETRY)
            return
    m.pop("failing_since", None)
    m["version"] = mac_jar_version()
    log(f"Mac jar is on {m['version']}")


def windows(target, state):
    w = state.setdefault("windows", {})
    mac_ready = state.get("mac", {}).get("version") == target
    if w.get("version") == target and (w.get("source") == "mac" or not mac_ready):
        return
    if mac_ready:
        jar = DIST / f"mac-{target}.jar"
        scp(f"{MAC}:{shlex.quote(mac_jar(require=True))}", jar, timeout=900)
        source = "mac"
    else:
        jar, source = Path(state["pi"]["jar"]), "pi"
    if jar_version(jar) != target:
        raise RuntimeError(f"{jar.name} is not on {target}")
    want = run(["sha256sum", str(jar)]).stdout.split()[0]
    scp(jar, f"{WIN}:{WIN_DIR}/OneTickBot.jar.part", timeout=1800)
    script = (f"$d=Join-Path $env:LOCALAPPDATA 'OneTickBot'; Move-Item -Force (Join-Path $d 'OneTickBot.jar.part') "
              f"(Join-Path $d 'OneTickBot.jar'); (Get-FileHash (Join-Path $d 'OneTickBot.jar') -Algorithm SHA256).Hash")
    enc = __import__("base64").b64encode(script.encode("utf-16-le")).decode()
    got = ssh(WIN, f"powershell -NoProfile -EncodedCommand {enc}", timeout=300).stdout
    if want.upper() not in got.upper():
        raise RuntimeError("the Windows copy does not match the jar sent")
    w.update(version=target, source=source, hash=want)
    log(f"Windows has the {source} jar on {target}")


def win_jar_hash():
    """The hash of the jar the PC really has, or None when it has none."""
    script = ("$f=Join-Path $env:LOCALAPPDATA 'OneTickBot\\OneTickBot.jar'; "
              "if (Test-Path $f) { (Get-FileHash $f -Algorithm SHA256).Hash } else { 'MISSING' }")
    enc = __import__("base64").b64encode(script.encode("utf-16-le")).decode()
    out = ssh(WIN, f"powershell -NoProfile -EncodedCommand {enc}", timeout=120).stdout.split()
    if not out:
        raise RuntimeError("the PC printed nothing when asked for its jar's hash")
    return None if out[-1] == "MISSING" else out[-1].lower()


def look(state):
    """Reads the jar each machine really has against the record of what was sent to it. A jar lost
    or changed there clears that record, so the copy is owed again and this same pass sends it. A
    jar lost LOST_TOLD times in LOST_WINDOW is raised, because something keeps removing it."""
    m, w = state.setdefault("mac", {}), state.setdefault("windows", {})
    found, away_from = [], False
    if m.get("dist_hash") or m.get("version"):
        if reachable(MAC):
            out = ssh(MAC, f"shasum -a 256 {shlex.quote(MAC_DIST)}/OneTickBot.jar 2>/dev/null",
                      check=False).stdout.split()
            have = out[0].lower() if out else None
            if m.get("dist_hash") and have != m["dist_hash"]:
                found.append(("mac-fallback", "the Mac's fallback jar is " + ("gone" if not have else "not the one sent")))
                m.pop("dist_hash")
                state.get("next", {}).pop("mac", None)
            own = mac_jar_version()
            if m.get("version") and vt(own) < vt(m["version"]):
                found.append(("mac-build", f"the Mac's own build is on {own or 'nothing'}, not {m['version']}"))
                m["version"] = own
                state.get("next", {}).pop("mac", None)
        else:
            away_from = True
    if w.get("hash"):
        if reachable(WIN):
            have = win_jar_hash()
            if have != w["hash"].lower():
                found.append(("pc", "the PC's jar is " + ("gone" if not have else "not the one sent")))
                w.pop("hash")
                w.pop("version", None)
                state.get("next", {}).pop("windows", None)
        else:
            away_from = True
    now = time.time()
    lost = state.setdefault("lost", {})
    for key, said in found:
        lost[key] = [t for t in lost.get(key, []) if now - t < LOST_WINDOW][-4:] + [now]
        log(f"look: {said}; the copy is owed again")
    told = state.setdefault("lost_told", {})
    again = [key for key, times in lost.items()
             if len([t for t in times if now - t < LOST_WINDOW]) >= LOST_TOLD and now - told.get(key, 0) > LOST_WINDOW]
    if again:
        # Told once a window per jar, the way a Mac conflict is told once per release: a tick between
        # passes reads as clean, so a line repeated every pass would open and mail a fresh ticket each hour.
        told.update({key: now for key in again})
        state["attention"] = (f"The OneTickBot jar keeps going missing or being replaced on {', '.join(sorted(again))}: "
                              f"each time it was copied again, but something there keeps removing it, so that "
                              f"machine can be left with no playable client until the next hourly look.")
    state["looked"] = {"at": now, "found": [said for _, said in found]}
    backoff(state, "look", RETRY if away_from else LOOK_EVERY)
    if not found:
        log("look: every machine has the jar it was sent" + (" (one was away)" if away_from else ""))


def reachable(host):
    try:
        return ssh(host, "echo ok", timeout=40, check=False).returncode == 0
    except HostAway:
        return False


def backoff(state, step, seconds):
    state.setdefault("next", {})[step] = time.time() + seconds


def due(state, step):
    return time.time() >= state.get("next", {}).get(step, 0)


def needs(state, target):
    """Each step still owed and due now. A step that failed waits out its
    backoff, so a stuck update costs one run an hour, not one per tick."""
    main = state.get("main")
    mac, win, pi = state.get("mac", {}), state.get("windows", {}), state.get("pi", {})
    owed = {
        # First, so a jar found lost is copied again in the same pass.
        "look": bool(mac.get("dist_hash") or mac.get("version") or win.get("hash")),
        "land": vt(target) > vt(main),
        "pi": pi.get("sha") != state.get("main_sha"),
        "mac": mac.get("version") != main or mac.get("dist_hash") != pi.get("hash"),
        "windows": win.get("version") != main or (win.get("source") != "mac" and mac.get("version") == main),
    }
    return [step for step, owe in owed.items() if owe and due(state, step)]


def observe(state):
    revision = osrs_revision()
    if revision and revision != state.get("osrs_revision"):
        if state.get("osrs_revision"):
            log(f"OSRS moved from revision {state['osrs_revision']} to {revision}")
        state["osrs_revision"], state["osrs_changed_at"] = revision, time.time()
    # Left by the old develop-then-release flow; nothing reads them now.
    for key in ("develop", "develop_sha", "release_held"):
        state.pop(key, None)
    state.get("next", {}).pop("release", None)
    git("fetch", "-q", "origin", "main")
    state["main"] = version_on("origin/main")
    state["main_sha"] = git("rev-parse", "origin/main").stdout.strip()
    release = runelite_release()
    tagged = run(["git", "ls-remote", "--tags", UPSTREAM, f"refs/tags/runelite-parent-{release}"],
                 check=False).stdout.strip()
    # Maven can carry a release a few minutes before its tag reaches GitHub, and
    # without the tag there is nothing to diff: wait for it.
    if release and tagged and vt(release) > vt(state.get("target")):
        state["target"] = release
    return max([state.get("target"), state["main"]], key=vt)


STEPS = {"look": RETRY, "land": 2 * 3600, "pi": 3600, "mac": RETRY, "windows": RETRY}


def main():
    tick_only = "--tick" in sys.argv
    state = load_state()
    try:
        target = observe(state)
    except NetAway as e:
        # Both reads are network, and nothing can be judged owed without them, so an outage waits
        # for the next tick. Only NET_PATIENCE of it is reported.
        blind = state.setdefault("net_blind_since", time.time())
        save_state(state)
        waited = int(time.time() - blind)
        log(f"the internet did not answer ({e}); blind for {waited // 60}m, "
            "the next tick looks again")
        if tick_only:
            # Past NET_PATIENCE the tick says a pass is owed, so the pass below runs and reports
            # the outage. Exiting 3 here kept that report from ever running.
            sys.exit(0 if waited > NET_PATIENCE else 3)
        if waited > NET_PATIENCE:
            # No count of hours in the line: routine-deliver reads a reason that
            # moves between runs as a fresh complaint and emails it again.
            print("ROUTINE-STATUS: attention the OneTickBot update cannot reach the "
                  "internet from the Pi, so it cannot tell whether RuneLite has a new "
                  f"client for the OSRS revision being served: {e}")
        else:
            print("ROUTINE-STATUS: ok")
        sys.exit(0)
    state.pop("net_blind_since", None)
    owed = needs(state, target)
    TICK.parent.mkdir(exist_ok=True)
    TICK.write_text(json.dumps({"at": time.time(), "osrs": state.get("osrs_revision"), "runelite": target,
                                "main": state.get("main"), "owed": owed}))
    save_state(state)
    if tick_only:
        sys.exit(0 if owed else 3)

    state.pop("attention", None)
    step = None
    done = set()
    try:
        # Owed is asked again after every step: landing an update is what makes
        # the builds and both machines owed in the same run.
        while True:
            todo = [s for s in needs(state, target) if s not in done]
            if not todo:
                break
            step = todo[0]
            done.add(step)
            try:
                if step == "look":
                    look(state)
                elif step == "land":
                    land(state["main"], target, state.get("osrs_revision"), state)
                    state["main"] = version_on("origin/main")
                    state["main_sha"] = git("rev-parse", "origin/main").stdout.strip()
                elif step == "pi":
                    pi_build(state)
                else:
                    host = MAC if step == "mac" else WIN
                    if not reachable(host):
                        log(f"{step} is asleep or away; trying again shortly")
                        backoff(state, step, RETRY)
                        continue
                    (mac if step == "mac" else windows)(state["main"], state)
            except (HostAway, NetAway) as e:
                # A machine can sleep between the check and the step's ssh. Going away mid-step
                # is not news: the step keeps its progress and is owed again next tick.
                gone = ("is asleep or away" if isinstance(e, HostAway)
                        else "could not get out to the internet")
                log(f"{step} {gone} ({e}); trying again shortly")
                backoff(state, step, RETRY)
                save_state(state)
                continue
            save_state(state)
    except Exception as e:  # noqa: BLE001 - everything a run can hit ends in one status line
        backoff(state, step, STEPS.get(step, 3600))
        save_state(state)
        log(f"{step} failed: {e}")
        print(f"ROUTINE-STATUS: attention OneTickBot update ({step}, RuneLite {target}) stopped: "
              f"{str(e).splitlines()[0][:300]}")
        sys.exit(1)
    save_state(state)
    if state.get("attention"):
        print(f"ROUTINE-STATUS: attention {state['attention']}")
    else:
        print("ROUTINE-STATUS: ok")


if __name__ == "__main__":
    main()
