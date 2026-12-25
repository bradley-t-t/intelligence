"""The half of Local Repositories that runs on a Mac or the PC, sent there over ssh by LocalRepoService.py.

list prints every repository in the home folder. pack writes one as a tar on stdout. remove deletes one, only
while it is still exactly what was packed."""
import base64
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile

HOME = os.path.expanduser("~")
TRASH = os.path.join(HOME, ".Trash")
CHATS = os.path.join(HOME, *(("AppData", "Roaming") if os.name == "nt" else ("Library", "Application Support")),
                     "Claude", "scratch-workspaces")
# Anything here is made again by a build or an install, so it is never carried.
REMADE = {"node_modules", "dist", "build", "out", "target", ".next", ".turbo", ".gradle", ".venv", "venv",
          "__pycache__", ".build", "DerivedData", ".cache", ".DS_Store"}
# A game loads its mods from here, so the files stay and only the repository leaves.
PLAYED = "/Zomboid/mods/"
MOST_BYTES = 200 * 1024 * 1024


def git(path, *args):
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", path] + list(args), capture_output=True, text=True, env=env,
                          encoding="utf-8", errors="surrogateescape")


def lines(path, *args):
    return [line for line in git(path, *args).stdout.splitlines() if line]


def elsewhere(path):
    """A link, or a Windows folder that only points at another one, some of them at the folder they are in."""
    return os.path.islink(path) or getattr(os.lstat(path), "st_reparse_tag", 0) == 0xA0000003


def folders():
    """Hidden folders at the top of the home folder belong to tools, and Library to apps, so neither is walked
    except for the Trash and the folders the Claude app gives its chats. AppData is Library on the PC."""
    tops = [os.path.join(HOME, name) for name in sorted(os.listdir(HOME))
            if not name.startswith(".") and name not in ("Library", "Applications", "AppData")
            and not elsewhere(os.path.join(HOME, name))]
    for top in tops + [CHATS, TRASH]:
        for path, inside, files in os.walk(top):
            if ".git" in inside:
                yield path, os.path.join(path, ".git")
            elif "HEAD" in files and "objects" in inside and "refs" in inside:
                yield path, path
                inside[:] = []
            inside[:] = [name for name in inside if name != ".git" and name not in REMADE
                         and not elsewhere(os.path.join(path, name))]


def urls(path, hops=4):
    """A clone of a folder on the same Mac answers with that folder's own remotes."""
    found = [line.split(None, 1)[1] for line in lines(path, "config", "--get-regexp", r"^remote\..*\.url$")]
    out = []
    for url in found:
        local = os.path.isdir(url) and hops
        out += (urls(url, hops - 1) or [url]) if local else [url]
    return out


def refs(path):
    """Every commit a name points at, older stashes included."""
    named = [line.split()[0] for line in lines(path, "for-each-ref", "--format=%(objectname)")]
    return sorted(set(named + lines(path, "rev-parse", "-q", "--verify", "HEAD")
                      + lines(path, "log", "-g", "--format=%H", "refs/stash", "--")))


def loose(path, gitdir):
    """Files git does not hold as they are now: edited, new or ignored. A repository inside this one is its own."""
    if gitdir == path:
        return []
    args = ("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching", "--no-renames")
    found = []
    for entry in git(path, *args).stdout.split("\0"):
        full = os.path.join(path, entry[3:])
        if not entry or set(entry[3:].strip("/").split("/")) & REMADE:
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            for top, inside, files in os.walk(full):
                inside[:] = [name for name in inside if name not in REMADE and name != ".git"]
                found += [os.path.join(top, name) for name in files if name not in REMADE]
        elif os.path.lexists(full):
            found.append(full)
    return sorted(set(found))


def describe(path, gitdir):
    held, files = refs(path), loose(path, gitdir)
    stats = [os.lstat(name) for name in files]
    print_of = hashlib.sha256(json.dumps([held, lines(path, "status", "--porcelain")]
                                         + [[n, s.st_size, int(s.st_mtime)] for n, s in zip(files, stats)])
                              .encode("utf-8", "surrogateescape")).hexdigest()
    marks = [os.path.join(gitdir, name) for name in ("HEAD", "index", "logs/HEAD")]
    times = [os.lstat(name).st_mtime for name in marks if os.path.exists(name)] + [s.st_mtime for s in stats]
    linked = [line for line in lines(path, "worktree", "list", "--porcelain") if line.startswith("worktree ")]
    return {"path": path.replace(os.sep, "/"), "urls": urls(path), "refs": held, "print": print_of, "touched": max(times or [0]),
            "made": getattr(os.stat(gitdir), "st_birthtime", 0),
            "loose": len(files), "bytes": sum(s.st_size for s in stats), "linked": max(0, len(linked) - 1),
            "trash": path.startswith(TRASH + os.sep)}


def find(path):
    gitdir = os.path.join(path, ".git")
    return describe(path, gitdir if os.path.isdir(gitdir) else path)


def pack(path):
    gitdir = os.path.join(path, ".git")
    gitdir = gitdir if os.path.isdir(gitdir) else path
    files = loose(path, gitdir)
    if sum(os.lstat(name).st_size for name in files) > MOST_BYTES:
        sys.exit("more than 200 MB of files that git does not hold")
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|") as tar:
        tar.add(gitdir, "git")
        for name in files:
            tar.add(name, os.path.join("files", os.path.relpath(name, path)), recursive=False)
        state = git(path, "status", "--porcelain").stdout.encode("utf-8", "surrogateescape") if gitdir != path else b""
        info = tarfile.TarInfo("status.txt")
        info.size = len(state)
        tar.addfile(info, io.BytesIO(state))


def unlock(act, path, _):
    """Git marks its objects read-only, which stops Windows from deleting them."""
    os.chmod(path, stat.S_IWRITE)
    act(path)


def remove(path, expected):
    """expected is the print of what was saved, or `gone` for a repository the owner retired."""
    if not os.path.realpath(path).startswith(os.path.realpath(HOME) + os.sep):
        sys.exit("outside the home folder")
    if expected != "gone" and find(path)["print"] != expected:
        sys.exit("changed since it was saved")
    inner = [top for top, inside, _ in os.walk(path) if ".git" in inside and top != path
             and not set(os.path.relpath(top, path).split(os.sep)) & REMADE]
    if inner:
        sys.exit("holds another repository: " + inner[0])
    if PLAYED in path.replace(os.sep, "/"):
        path = os.path.join(path, ".git")
    elif os.name != "nt":
        using = subprocess.run(["/usr/sbin/lsof", "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True).stdout
        if any((line[1:] + "/").startswith(path + "/") for line in using.splitlines() if line[:1] == "n"):
            sys.exit("a program is working in it")
    # Windows refuses to rename a folder a program has open, so nothing is ever half deleted there.
    leaving = path.rstrip("/\\") + ".leaving"
    try:
        os.rename(path, leaving)
    except OSError as error:
        sys.exit("a program is working in it: %s" % error)
    shutil.rmtree(leaving, onerror=unlock)
    print("removed")


if __name__ == "__main__":
    # Packed into one plain word, because the PC's shell and the Macs' quote a path differently.
    verb, *given = json.loads(base64.b64decode(sys.argv[1]))
    if verb == "list":
        print(json.dumps([describe(*pair) for pair in folders()]))
    elif verb == "pack":
        pack(*given)
    elif verb == "remove":
        remove(*given)
