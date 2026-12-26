"""Lands RuneLite's release on OneTickBot's main once every check passes, and builds the jar from main."""
import os
import re
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

from OneTickBotRemoteService import HOME, REPO, ROOT, git, log, run

DIST = ROOT / "dist"
PROMPT = ROOT / "onetickbot-update.prompt.md"

UPSTREAM = "https://github.com/runelite/runelite.git"
PI_JAVA = "/usr/lib/jvm/java-17-openjdk-arm64"
# The jar name carries the fork's own app version, which changes, so the jar is found by glob.
# Old jars stay in build/libs, so the newest match is the one just built.
JAR_DIR_IN_REPO = "runelite-client/build/libs"
JAR_GLOB = "onetickbot-*.jar"

MODEL = os.environ.get("ROUTINE_MODEL", "claude-opus-5-5")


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


def gradle(*tasks, timeout=3600, display=False):
    env = dict(os.environ, JAVA_HOME=PI_JAVA)
    screen = ["xvfb-run", "-a"] if display else []
    return run([*screen, "./gradlew", "--no-daemon", "-q", *tasks], cwd=REPO, check=False,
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
    """The whole check a change to main has to pass, unit tests included: nothing else runs it.
    Some tests open a window, so it runs on a virtual display; a busy Pi takes 40 minutes over it."""
    p = gradle(":client:compileJava", ":client:checkstyleMain", ":client:pmdMain", ":client:runUnitTests",
               timeout=5400, display=True)
    return p.returncode == 0, ((p.stdout or "") + (p.stderr or ""))[-6000:]


def land(old, new, revision, state):
    """Takes RuneLite's old->new changes onto main in the origin, a bare repository on this machine.
    Nothing is pushed until the whole check passes, so a stopped pass starts again from main."""
    title = f"Update to RuneLite {new} for OSRS revision {revision}" if revision else f"Update to RuneLite {new}"
    git("fetch", "-q", "origin")
    git("reset", "-q", "--hard")
    git("clean", "-qfd")
    git("checkout", "-q", "-B", f"update/runelite-{new}", "origin/main")
    left = apply_upstream(old, new)
    if left:
        log(f"conflicts left for a turn: {', '.join(left)}")
        claude_turn("resolve", "Upstream RuneLite " + old + " -> " + new + " was applied with "
                    "git apply --3way. These files still hold conflicts: " + ", ".join(left))
        if has_markers() or unmerged():
            raise RuntimeError(f"conflicts the turn did not resolve: {', '.join(has_markers() or unmerged())}")
        git("add", "-A")
    for attempt in range(3):
        ok, out = local_gate()
        if ok:
            break
        if attempt == 2:
            raise RuntimeError(f"the RuneLite {new} update does not pass its checks:\n{out[-1500:]}")
        claude_turn("build", f"The client no longer passes its checks after the RuneLite {new} update. "
                    f"Gradle printed:\n\n{out}")
    git("add", "-A")
    git("commit", "-q", "-m", title, "-m", f"Why: RuneLite released version {new}, and OneTickBot is kept on the same one.")
    # Not forced: if main moved during the checks the push is refused and the next pass starts from it.
    git("push", "-q", "origin", "HEAD:refs/heads/main")
    git("fetch", "-q", "origin")
    sha = git("rev-parse", "origin/main").stdout.strip()
    state.setdefault("landed", {})[new] = {"sha": sha, "at": time.time()}
    log(f"landed RuneLite {new} on main as {sha[:8]}")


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
