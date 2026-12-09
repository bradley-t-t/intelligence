#!/usr/bin/env python3
"""Removes lines from reported-prs.md whose PR has merged, closed or opened mid-run, or whose repo
has been deleted; keeps a dependabot ask on its replacement number. Never rewrites the status line;
exits 1 if gh failed."""
import argparse, calendar, json, os, re, subprocess, sys, tempfile, time

BULLET = re.compile(r"^-\s+([A-Za-z0-9._-]+/[A-Za-z0-9._-]+)\s+#(\d+)\b")
STATUS_LINE = re.compile(r"^ROUTINE-STATUS:", re.M)
NOTE = re.compile(r"\s*Dependabot replaced #\d+ with #\d+ on [\d-]+\.")
HOME = os.environ.get("REPO_UPKEEP_HOME", "/home/sunday/repo-upkeep")
# Seconds after a close that a new dependabot PR counts as its replacement. Dependabot swaps
# them within seconds, so one that turns up days later is a new ask.
REPLACED_WINDOW = 3600

sys.path.insert(0, HOME)
from snapshot import dependabot_family, missing


def gh_pr(repo, num):
    out = subprocess.run(
        ["gh", "pr", "view", str(num), "--repo", repo,
         "--json", "state,createdAt,closedAt,mergedAt,headRefName,title,url"],
        capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError("gh pr view %s #%s: %s"
                           % (repo, num, out.stderr.strip()[:200]))
    return json.loads(out.stdout)


def open_prs(repo, _cache={}):
    """Every open pull request on the repo, by number and branch."""
    if repo not in _cache:
        out = subprocess.run(
            ["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "100",
             "--json", "number,headRefName,createdAt"],
            capture_output=True, text=True, timeout=120)
        if out.returncode != 0:
            raise RuntimeError("gh pr list %s: %s" % (repo, out.stderr.strip()[:200]))
        _cache[repo] = json.loads(out.stdout)
    return _cache[repo]


def epoch(when):
    if not when:
        return 0
    return calendar.timegm(time.strptime(when, "%Y-%m-%dT%H:%M:%SZ"))


def replacement(repo, pr):
    """The dependabot PR that closed this one and took its place, matched by branch family:
    dependabot never updates a bump in place."""
    fam = dependabot_family(pr.get("headRefName") or "")
    if not fam:
        return None
    closed = epoch(pr.get("closedAt"))
    if not closed:
        return None
    for other in open_prs(repo):
        if dependabot_family(other["headRefName"]) != fam:
            continue
        if abs(epoch(other["createdAt"]) - closed) <= REPLACED_WINDOW:
            return other
    return None


def supersede(block, num, pr, repl):
    """The same line, pointed at the pull request that now carries the ask."""
    line = NOTE.sub("", block[0]).rstrip()
    line = re.sub(r"#%s\b" % num, "#%d" % repl["number"], line, count=1)
    head = pr.get("headRefName")
    if head and head in line:
        line = line.replace(head, repl["headRefName"])
    return [line + " Dependabot replaced #%s with #%d on %s." % (
        num, repl["number"], (repl.get("createdAt") or "")[:10])] + block[1:]


def blocks(text):
    """reported-prs.md as blocks of lines. A bullet owns the indented lines after it, so a
    wrapped entry is dropped whole."""
    out, cur = [], []
    for line in text.split("\n"):
        if BULLET.match(line):
            if cur:
                out.append(cur)
            cur = [line]
        elif cur and line[:1] in (" ", "\t") and line.strip():
            cur.append(line)
        else:
            if cur:
                out.append(cur)
                cur = []
            out.append([line])
    if cur:
        out.append(cur)
    return out


def iso(when):
    return (when or "").replace("T", " ").replace("Z", "Z")


def write_beside(path, text):
    """Install by rename, so a reader on the old inode is left alone."""
    d = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix="." + os.path.basename(path) + ".")
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def correct_log(log, notes):
    """Put the correction in front of the status line, as its own paragraph."""
    try:
        text = open(log, errors="ignore").read()
    except OSError:
        return False
    para = ("Correction, checked straight after the run: "
            + " ".join(notes) + "\n")
    m = STATUS_LINE.search(text)
    if m:
        head = text[:m.start()].rstrip("\n")
        text = head + "\n\n" + para + "\n" + text[m.start():]
    else:
        text = text.rstrip("\n") + "\n\n" + para
    write_beside(log, text)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=os.path.join(HOME, "reported-prs.md"))
    ap.add_argument("--before", help="copy of the file taken before the turn")
    ap.add_argument("--log", help="the run log to correct, if this run added a line")
    ap.add_argument("--since", type=float, default=0,
                    help="epoch the run started; a PR opened after it is in flight")
    args = ap.parse_args()

    if not os.path.exists(args.file):
        return
    text = open(args.file, errors="ignore").read()
    was = ""
    if args.before and os.path.exists(args.before):
        was = open(args.before, errors="ignore").read()

    kept, dropped, moved, notes = [], [], [], []
    for block in blocks(text):
        m = BULLET.match(block[0])
        if not m:
            kept.append(block)
            continue
        repo, num = m.group(1), m.group(2)
        try:
            pr = gh_pr(repo, num)
        except RuntimeError as err:
            # A deleted repo answers nothing about its pull requests, and a line nobody can act on
            # would fail this helper every hour for as long as it stayed in the file.
            if not missing(err):
                raise
            dropped.append("%s #%s (gone: %s)" % (repo, num, err))
            if block[0].strip() not in was:
                notes.append("%s #%s no longer exists, so it needs nothing from you." % (repo, num))
            continue
        state, why, note = pr.get("state"), None, None
        if state == "MERGED":
            why = "merged at %s" % iso(pr.get("mergedAt"))
            note = "%s #%s had already merged at %s, so it needs nothing from you." % (
                repo, num, iso(pr.get("mergedAt")))
        elif state == "CLOSED":
            repl = replacement(repo, pr)
            if repl:
                kept.append(supersede(block, num, pr, repl))
                moved.append("%s #%s -> #%s (dependabot replacement)"
                             % (repo, num, repl["number"]))
                if block[0].strip() not in was:
                    notes.append("%s #%s has been replaced by #%s, the same update under a "
                                 "new number, and it is still yours to say yes or no to."
                                 % (repo, num, repl["number"]))
                continue
            why = "closed"
            note = "%s #%s was already closed, so it needs nothing from you." % (repo, num)
        elif args.since and pr.get("createdAt"):
            opened = calendar.timegm(time.strptime(pr["createdAt"], "%Y-%m-%dT%H:%M:%SZ"))
            if opened >= args.since:
                why = "opened at %s, after this run started, so it is in flight" % iso(pr["createdAt"])
                note = ("%s #%s was opened at %s, after this run began, so it belongs to "
                        "whoever is still working on it." % (repo, num, iso(pr["createdAt"])))
        if not why:
            kept.append(block)
            continue
        dropped.append("%s #%s (%s)" % (repo, num, why))
        if block[0].strip() not in was:
            notes.append(note)

    if not dropped and not moved:
        return
    body = "\n".join("\n".join(b) for b in kept)
    body = re.sub(r"\n{3,}", "\n\n", body).rstrip("\n") + "\n"
    write_beside(args.file, body)

    did = "reported-prs.md: " + "; ".join(
        (["dropped " + "; ".join(dropped)] if dropped else [])
        + (["renumbered " + "; ".join(moved)] if moved else []))
    if notes and args.log and correct_log(args.log, notes):
        did += "; corrected %s" % os.path.basename(args.log)
    print(did)


if __name__ == "__main__":
    try:
        main()
    except Exception as err:
        print("verify-reported failed: %s" % err)
        sys.exit(1)
