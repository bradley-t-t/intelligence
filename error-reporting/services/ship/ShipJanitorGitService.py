"""Runs git for the janitor, and says whose a checkout is and whether its work is already on main."""
import re
import subprocess
import time

from ShipJanitorReportService import OWNERS

# What a remote git call says when the far side answered and the answer is no. Another minute cannot mend
# any of them, so they are never asked again. The set is finite; the wordings of a broken transport are not.
NET_FATAL_SIGNS = ("authentication failed", "could not read username", "could not read password",
                   "invalid username or password", "terminal prompts disabled", "access denied",
                   "support for password authentication was removed", "repository not found",
                   "permission denied", "returned error: 401", "returned error: 403", "returned error: 404")
# git prefixes every transport failure of an https remote with this line, whatever libcurl called the thing
# that broke: a dropped handshake, an SSL timeout, a 503, a reset mid-transfer.
NET_TRANSPORT_SIGNS = ("unable to access", "could not read from remote repository",
                       "the remote end hung up unexpectedly", "rpc failed")
# A run reaches hundreds of checkouts, so a blip costs seconds on the one checkout it hit, not the run.
NET_TRIES = 3
NET_WAIT = 5


def net_away(text):
    """True when a remote git call failed in the transport rather than at the far side's door. Read
    transport-first, as OneTickBotRemoteService.net_away is, so a wording libcurl has not used yet is
    still the internet having a bad minute rather than a broken checkout."""
    low = (text or "").lower()
    if any(sign in low for sign in NET_FATAL_SIGNS):
        return False
    return any(sign in low for sign in NET_TRANSPORT_SIGNS)


def git(cwd, *args, **kwargs):
    """Runs git in `cwd`, asking again when the internet spoiled a call that had to leave the machine. Only
    remote calls fail that way and all of them bear repeating: a fetch asks again, and a push that landed
    before its answer was lost comes back up to date. A local call never says "unable to access"."""
    check = kwargs.pop("check", True)
    env = kwargs.pop("env", None)
    assert not kwargs, kwargs
    for attempt in range(1, NET_TRIES + 1):
        done = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True, text=True, timeout=600, env=env)
        if not done.returncode:
            return done.stdout.strip()
        said = (done.stderr or done.stdout).strip()[-300:]
        if not check:
            return done.stdout.strip()
        if attempt == NET_TRIES or not net_away(said):
            raise RuntimeError("git %s in %s: %s" % (" ".join(args[:2]), cwd, said))
        time.sleep(NET_WAIT * attempt)


def ours(cwd):
    """True when this checkout's origin belongs to one of the owners the run was given."""
    url = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True).stdout
    owner = re.search(r"github\.com[:/]([^/]+)/", url)
    return bool(owner) and owner.group(1).lower() in OWNERS


def landed(cwd, ref, main):
    """True when every change on ref is already on main, squashed or not."""
    if "+" not in [l[:1] for l in git(cwd, "cherry", main, ref).splitlines()]:
        return True
    base = git(cwd, "merge-base", main, ref, check=False)
    if not base:
        return False
    # The whole branch as one commit, the way a squash merge lands it. Nothing points at it.
    squashed = git(cwd, "-c", "user.name=janitor", "-c", "user.email=janitor@localhost",
                   "commit-tree", ref + "^{tree}", "-p", base, "-m", "squash")
    return git(cwd, "cherry", main, squashed).startswith("-")


def squashed_onto(cwd, sha, main):
    """True when main carries a commit made no earlier than this one and holding the same subject, give or take
    the `(#12)` a squash merge adds. GitHub's squash keeps the subject and rewrites the patch against main's head
    at merge time, so once main has moved under the branch neither `git cherry` nor the blobs can tell that the
    work landed. This only ever stops a report, never a branch delete: a wrong yes here costs a quiet night,
    and in `landed` it would cost the branch."""
    subject, _, when = git(cwd, "log", "-1", "--format=%s%x09%ct", sha, check=False).rpartition("\t")
    base = git(cwd, "merge-base", main, sha, check=False)
    if not subject or not base:
        return False
    # The date is what keeps an older namesake out: a routine that repeats its subjects week to week can only
    # be answered for by a commit that landed after the one in hand.
    same = re.compile(re.escape(subject) + r"( \(#\d+\))?\t(\d+)$")
    found = git(cwd, "log", "--format=%s%x09%ct", "-F", "--grep", subject, "%s..%s" % (base, main), check=False)
    return any(hit and int(hit.group(2)) >= int(when) for hit in map(same.match, found.splitlines()))


def last_on_main(cwd, base, name, main):
    """The short sha of the last commit main landed over one file since a dropped tip's base, or None when main
    has not written it. `squashed_onto` answers only for work that landed under its own subject, so two agents
    who each wrote the same thing their own way leave a tip reading as work nobody holds when it is really a
    design main answered another way. Per file and never across them: a registry every change touches would
    otherwise answer for the one file the reader has to open."""
    return base and git(cwd, "log", "-1", "--format=%h", "%s..%s" % (base, main), "--", name, check=False) or None


def unpushed(cwd, ref, main):
    return bool(git(cwd, "rev-list", "-n1", ref, "--not", "--remotes=origin")) and not landed(cwd, ref, main)
