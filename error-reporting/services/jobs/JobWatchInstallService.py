"""Job Watch's source for files on the Pi that did not install from main."""
import datetime
import os
import re
import subprocess
import time

from JobWatchConfig import NOW
from JobWatchReadService import Unreadable
from JobWatchTextUtility import clean_error, span, tally
from JobWatchTicketService import finding

# A line routine-install.sh's log writes when a file did not reach the Pi: a copy or a mode change that
# failed, or a listed source main no longer has.
INSTALL_FAILED = re.compile(r"could not install|could not set|is in the list but not in the repository|"
                            r"could not reach the repository|could not clone")


def installs(conf, notes):
    """A file installed.tsv puts on Sunday that is still not what main holds after the installer ran: by now
    every file should match the checkout the installer copies from, so one that does not is a failed install."""
    script = os.path.expanduser(conf["script"])
    try:
        # routine-run.py runs the installer at the start of every routine, this one included; an install that
        # fails only writes a line to its log and lets the routine go on with its old copy.
        done = subprocess.run([script, "check", "--no-fetch"], capture_output=True, text=True, timeout=180)
    except OSError as error:
        raise Unreadable("routine-install.sh: %s" % error)
    summary = re.search(r"^(\d+) file\(s\) differ from the repository$", done.stdout, re.M)
    if not summary or done.returncode not in (0, 1):
        raise Unreadable("routine-install.sh check gave no count (exit %d): %s"
                         % (done.returncode, clean_error(done.stderr or done.stdout or "no output")))
    # Covers every line of installed.tsv, the whole list routine-install.sh copies from, so nothing installed goes unchecked.
    differ = int(summary.group(1))
    out = [line.split(None, 1)[1] for line in done.stdout.splitlines() if line.startswith(("differs ", "mode "))]
    base = os.path.expanduser(conf["base"])
    try:
        fetched = float(open(os.path.join(base, "last-fetch")).read().strip())
    except (OSError, ValueError):
        fetched = None
    log = os.path.expanduser(conf["log"])
    failed = []
    since = (NOW - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(log, "rb") as handle:
            handle.seek(max(0, os.path.getsize(log) - 131072))
            failed = [line for line in handle.read().decode("utf-8", "replace").splitlines()[1:]
                      if INSTALL_FAILED.search(line) and line[:20] >= since][-8:]
    except OSError:
        pass
    links = ["`%s show` on the Pi lists every pair and whether it is in step" % conf["script"],
             "`%s` on the Pi, the installer's log" % conf["log"],
             "error-reporting/constants/routines/installed.tsv and error-reporting/services/routines/routine-install.sh"]
    results = []
    if differ:
        facts = ["%s still %s from main after the installer ran at the start of this run, so the routine "
                 "reading %s runs its old copy." % (tally(differ, "file", "files"), "differs" if differ == 1
                                                    else "differ", "it" if differ == 1 else "them")]
        facts += ["`%s`" % one for one in out[:20]]
        if differ > len(out):
            facts.append("%d listed in installed.tsv but missing from main." % (differ - len(out)))
        facts += ["Installer log: `%s`" % clean_error(line, 300) for line in failed]
        results.append(finding("pi-install", "%s on the Pi did not install from main" % tally(differ, "file", "files"),
                               "puts every file installed.tsv lists on the Pi as main holds it, before each "
                               "routine starts", facts, links))
    # A checkout not refreshed for `stale_hours` is found too, since then every file can match a main that
    # has moved on.
    if fetched is not None and time.time() - fetched > conf["stale_hours"] * 3600:
        results.append(finding("pi-install-fetch", "The Pi's installer has not fetched main for %s"
                               % span(time.time() - fetched),
                               "fetches main at most every few minutes so each routine runs what main holds",
                               ["`%s/last-fetch` was written %s ago, so every installed file is compared with a "
                                "main that old." % (conf["base"], span(time.time() - fetched))]
                               + ["Installer log: `%s`" % clean_error(line, 300) for line in failed], links))
    notes.append("installs: %d files out of step with main, last fetch %s ago"
                 % (differ, span(time.time() - fetched) if fetched else "never"))
    return results
