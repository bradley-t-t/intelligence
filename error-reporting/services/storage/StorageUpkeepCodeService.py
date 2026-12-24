"""The code that queries the databases: a copy of each repository, and what its queries name."""
import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from StorageUpkeepConfig import CLONES
from StorageUpkeepReadService import Unreadable, run

SCHEMA_FILES = (":!*.sql", ":!*.md", ":!*.prompt.txt", ":!*.json", ":!*.types.ts", ":!*lock*", ":!*.min.js", ":!*.svg")
FROM = re.compile(r"\.from\(\s*(['\"`])(\w+)\1\s*\)((?:(?!\.from\()[\s\S]){0,300}?)\.select\(\s*(?:\)|(['\"`])\*\s*(?:,|\4))")
WRITES = re.compile(r"\.(insert|update|upsert|delete)\(")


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
