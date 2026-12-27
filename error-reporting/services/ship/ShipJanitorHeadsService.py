"""Knows which branches origin holds, and the head each one had when origin deleted it."""
import os
import subprocess

from ShipJanitorGitService import git

# In each checkout's git folder: the last head this janitor saw origin hold for every branch name, so a branch
# deleted on origin, even by a fetch that pruned it before this run, is known by the head it was deleted at.
ORIGIN_HEADS = "janitor-origin-heads"
# Per checkout, what `git ls-remote` answered for origin's branches, for the checkouts that have to ask.
LISTED = {}


def narrow(cwd):
    """True when this checkout's fetch refspec covers only some of origin's branches, so its remote-tracking refs
    cannot say which branches origin holds. A single-branch clone, which most tool-made checkouts are, is one."""
    spec = git(cwd, "config", "--get-all", "remote.origin.fetch", check=False).splitlines()
    return not any(row.strip().endswith("refs/remotes/origin/*") and "refs/heads/*" in row for row in spec)


def listed_heads(cwd):
    """Every branch origin holds, asked of origin itself, or None when it cannot be asked. Kept for the run, since
    only a push of this run's own can change the answer, and push() drops it when it does."""
    if cwd not in LISTED:
        try:
            rows = git(cwd, "ls-remote", "--heads", "origin").splitlines()
        except RuntimeError:
            # Not answered after every try: the caller falls back to the remote-tracking refs, which on a
            # narrow clone cannot show a delete, so a branch is pushed back rather than quietly swept.
            rows = None
        LISTED[cwd] = None if rows is None else {
            ref[len("refs/heads/"):]: sha for sha, _, ref in
            (row.partition("\t") for row in rows) if ref.startswith("refs/heads/")}
    return LISTED[cwd]


def origin_heads(cwd):
    """Every branch origin holds as this checkout last fetched it, name to head."""
    rows = git(cwd, "for-each-ref", "refs/remotes/origin", "--format=%(refname:lstrip=3)\t%(objectname)")
    heads = dict(row.split("\t", 1) for row in rows.splitlines() if "\t" in row and not row.startswith("HEAD\t"))
    # A single-branch clone's remote-tracking refs cannot show a delete, so origin is asked outright there. Without this
    # deleted_at never sees the delete, and the branch is pushed back on every run.
    if narrow(cwd):
        listed = listed_heads(cwd)
        if listed is not None:
            return listed
    return heads


def heads_file(cwd):
    return os.path.join(git(cwd, "rev-parse", "--absolute-git-dir"), ORIGIN_HEADS)


def known_heads(cwd):
    """The heads kept from earlier runs, with what origin holds now laid over them."""
    path = heads_file(cwd)
    known = {}
    if os.path.isfile(path):
        for row in open(path).read().splitlines():
            if "\t" in row:
                name, sha = row.split("\t", 1)
                known[name] = sha
    known.update(origin_heads(cwd))
    return known


def keep_heads(cwd, known, branches):
    """Saves the heads origin or this checkout still has, by name or by head, so a rescue push never comes back."""
    live = origin_heads(cwd)
    known.update(live)
    rows = sorted((n, s) for n, s in known.items() if n in live or n in branches or s in branches.values())
    with open(heads_file(cwd), "w") as handle:
        handle.write("".join("%s\t%s\n" % row for row in rows))


def holds_nothing_beyond(cwd, sha, gone, main):
    """True when every commit sha has that main lacks is in gone, as the same commit or the same change under
    another hash. A rebase onto a newer main rewrites each commit's hash and keeps its patch, so ancestry alone
    would read the copy as new work and push a deleted branch back. False when gone is not on this disk."""
    if not subprocess.run(["git", "-C", cwd, "merge-base", "--is-ancestor", sha, gone],
                          capture_output=True).returncode:
        return True
    cherry = subprocess.run(["git", "-C", cwd, "cherry", gone, sha, main], capture_output=True, text=True)
    rows = cherry.stdout.splitlines()
    return cherry.returncode == 0 and bool(rows) and not any(row.startswith("+") for row in rows)


def fetched_only(cwd, name):
    """True when every move this branch ever made was a fetch storing origin's commit into it, as
    `git fetch origin pull/37/head:pr37` does. Such a branch is a read-only copy of something origin already
    holds, so pushing it would only put a new branch on origin. A branch with no reflog is never called one."""
    rows = git(cwd, "reflog", "show", "--format=%gs", "refs/heads/" + name, "--", check=False).splitlines()
    return bool(rows) and all(row.startswith("fetch") for row in rows)


def deleted_at(cwd, name, sha, known, live, main="origin/main"):
    """The head origin had when it deleted this branch or the rescue name a push of it would land under, when this
    checkout holds nothing beyond it, else None. origin keeps `main`, so only the rescue name can say it went up."""
    for ref in (name, "rescue/" + sha[:7]):
        if (gone := known.get(ref)) and ref not in live and holds_nothing_beyond(cwd, sha, gone, main):
            return gone
    return None
