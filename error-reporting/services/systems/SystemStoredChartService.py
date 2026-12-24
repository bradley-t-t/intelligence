"""Keeps the stored charts in drawings/ and the private folder: writes them, reads one back, and tells when one is out of date."""
import concurrent.futures
import pathlib
import subprocess
import sys

import SystemRegistryService as register
from SystemChartService import draw
from SystemEntryService import drawings_of, load, overview_drawing, public_charts, stored
from SystemLayoutService import LAID, WAYS, lay_out

HERE = pathlib.Path(__file__).resolve().parent
DRAWINGS = HERE / "drawings"
# Charts that name a private system: they are kept out of the repository, at the path they would have in it.
PRIVATE_DRAWINGS = register.PRIVATE / DRAWINGS.relative_to(register.REPO)
REPO = HERE.parents[2]


def lay_out_all():
    """Lays out every stored chart on all the machine's cores before they are asked for one at a time."""
    # The page has the switches of each system's chart and of the one before it, so those two need every mix.
    drawings = [(drawing, age < 2) for system in load() for age, (_, drawing) in enumerate(drawings_of(system))] + [(overview_drawing(), True)]
    # Without the private systems a chart loses its links to them, which can change its layout.
    drawings += [(drawing, False) for drawing in public_charts().values() if (drawing, True) not in drawings and (drawing, False) not in drawings]
    with concurrent.futures.ProcessPoolExecutor() as pool:
        for laid, ways in pool.map(lay_out, drawings, chunksize=2):
            LAID.update(laid)
            WAYS.update(ways)


def place(name, drawing, public):
    """Where a chart is kept: in the repository when its own register gives exactly this chart, else in the private folder."""
    return (DRAWINGS if public.get(name) == drawing else PRIVATE_DRAWINGS) / name


def out_of_date(target, drawing):
    return not target.exists() or target.read_text() != draw(drawing) + "\n"


# The path of this directory inside the repository, for naming a blob to `git show`.
SYSTEMS_PATH = "error-reporting/services/systems"
# A network fetch needs longer than a local git command, and `chat` waits on it only once per call.
FETCH_SECONDS = 10


def git_out(*args, timeout=4):
    """The stdout of a git command in this checkout, or None when it fails. Nothing here writes to the checkout."""
    try:
        done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    return done.stdout if done.returncode == 0 else None


def from_main(path):
    """The drawing `main` holds at drawings/<path>, when this checkout is behind main and its own file differs. Any
    failure (offline, no remote, a detached worktree) returns None, which leaves the checkout's own behaviour."""
    blob = f"{SYSTEMS_PATH}/drawings/{path}"
    mine = (DRAWINGS / path).read_text().strip() if (DRAWINGS / path).exists() else None
    # A checkout behind main passes every local check while printing an old chart. Main is trusted: the landing check
    # fails a pull request whose drawings are not what systems.json gives.
    for ref in ("origin/main", "FETCH_HEAD"):
        if ref == "FETCH_HEAD" and git_out("fetch", "--quiet", "origin", "main", timeout=FETCH_SECONDS) is None:
            return None
        head = (git_out("rev-parse", "HEAD") or "").strip()
        theirs = (git_out("rev-parse", "--verify", f"{ref}^{{commit}}") or "").strip()
        if not head or not theirs or head == theirs:
            continue
        # An ancestor of the ref is behind it; anything else is a branch of its own and keeps its own files.
        if git_out("merge-base", "--is-ancestor", head, theirs) is None:
            continue
        drawn = git_out("show", f"{ref}:{blob}")
        if drawn and drawn.strip() != mine:
            return drawn.strip()
    return None


def chart(name):
    """One stored chart exactly as its file holds it, once the file is what systems.json gives. Only this goes in the chat, as a PNG."""
    found = dict(stored())
    path = next((p for p in (f"{name}.svg", f"prior/{name}.svg") if p in found), None)
    if path is None:
        sys.exit(f"No stored chart is named {name}. A name is a slug in systems.json, overview, or a file name in drawings/prior.")
    target = place(path, found[path], public_charts())
    # A checkout behind main holds an old chart and no local check can see it, so print what main holds instead.
    current = from_main(path) if target.is_relative_to(DRAWINGS) else None
    if current is not None:
        return current
    if out_of_date(target, found[path]):
        sys.exit(f"drawings/{path} is not the chart systems.json gives. Run build first.")
    return target.read_text().strip()


def build():
    public = public_charts()
    wanted = {DRAWINGS / name: drawing for name, drawing in public.items()}
    wanted.update((place(name, drawing, public), drawing) for name, drawing in stored())
    for target, drawing in wanted.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(draw(drawing) + "\n")
    for stale in {*DRAWINGS.rglob("*.svg"), *PRIVATE_DRAWINGS.rglob("*.svg")} - set(wanted):
        stale.unlink()
    print(f"drawings: {len(wanted)}")
