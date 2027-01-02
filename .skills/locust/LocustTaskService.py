"""One task from its own copy of the files to a checked result."""

import contextlib
import fnmatch
import hashlib
import os
import random
import shutil
import subprocess
import time
from pathlib import Path

from LocustModelService import CHECK_S, USED, WINDOWS
from LocustRunService import ROOT, git
from LocustWorkerService import work_once

WIDTH, WIDTH_MAX = 1, 1   # the server's other two places are for a routine and the owner's chats
TRIES = 3                 # a check that fails is shown to the next try


def digest(folder):
    return {p.relative_to(folder).as_posix(): hashlib.sha1(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file() and ".git" not in p.relative_to(folder).parts}


def remove_copy(run, work):
    if run.repo:
        git(run.repo, "worktree", "remove", "--force", str(work), ok=(0, 128))
    shutil.rmtree(work, ignore_errors=True)
    if run.repo:
        git(run.repo, "worktree", "prune")


def make_copy(run, task):
    """The task's own copy of the files, as they were when the run started."""
    work = run.dir / "work" / task["id"]
    with run.lock:              # git takes one worktree command at a time
        remove_copy(run, work)
        work.parent.mkdir(parents=True, exist_ok=True)
        if run.repo:
            git(run.repo, "worktree", "add", "--detach", str(work), run.plan["base"])
        else:
            work.mkdir()
            for p in task.get("inputs") or []:
                shutil.copy2(Path(p).expanduser(), work)
    return work


def check(run, task, work):
    """(passed, what it printed). LOCUST_REPO is the real checkout, for its installed packages; LOCUST_OUTPUT
    holds what the worker's commands really printed."""
    env = {**os.environ, "LOCUST_REPO": str(run.repo or ""), "LOCUST_OUTPUT": str(run.dir / "output" / task["id"])}
    shell = {} if WINDOWS else {"executable": "/bin/bash"}
    try:
        p = subprocess.run(task["check"], shell=True, cwd=work, env=env, stdin=subprocess.DEVNULL, timeout=CHECK_S,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **shell)
    except subprocess.TimeoutExpired:
        return False, "the check ran past %d seconds" % CHECK_S
    return p.returncode == 0, p.stdout.decode(errors="replace").strip()[-2500:] or "exit %d" % p.returncode


def put_back_strays(run, task, work, before):
    """Undo every change outside the files the task owns. Returns (changed files, strays)."""
    after = digest(work)
    changed = sorted(p for p in {*before, *after} if before.get(p) != after.get(p))
    strays = [p for p in changed if not any(fnmatch.fnmatch(p, o) for o in task["owns"])]
    inputs = {Path(p).name: Path(p).expanduser() for p in task.get("inputs") or []}
    for p in strays:
        if p not in before:
            (work / p).unlink()
        elif run.repo:
            git(work, "checkout", "HEAD", "--", p)
        else:
            shutil.copy2(inputs[p], work / p)
    return [p for p in changed if p not in strays], strays


def finish(run, task, work, files, last):
    """Keep the passed work: a patch for a repo, the files themselves without one."""
    out = run.dir / "results"
    out.mkdir(exist_ok=True)
    i = task["id"]
    (out / (i + ".md")).write_text(last + "\n", encoding="utf-8")
    if run.repo:
        git(work, "add", "-A", "-f", "--", *files)
        (out / (i + ".patch")).write_bytes(git(work, "diff", "--cached", "--binary", "HEAD"))
        return
    shutil.rmtree(out / i, ignore_errors=True)
    for p in files:
        if (work / p).exists():
            (out / i / p).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(work / p, out / i / p)


@contextlib.contextmanager
def a_place(until=None, holds=None):
    """One of the card's WIDTH places. Every run on one machine shares them, so two routines at once queue here
    and not inside a try that is being timed. Given a time to start by, it waits only until then and yields
    False when no place came free, so a read with a deadline gives its text back instead of being cut midway.
    A holder that says how long it holds the place at most writes when it will be free into the place's file, and
    a reader whose start-by time comes before every place is due free yields False at once instead of waiting
    out its caller's time for nothing."""
    if until is not None and time.time() > until:
        # a free place is no use past the start-by time: a read handed over then was cut off by its caller's time
        # with the model midway through it (2026-12-27, ticket 10287)
        yield False
        return
    if WINDOWS:
        yield True
        return
    import fcntl
    with contextlib.ExitStack() as held:
        files = [held.enter_context(open(ROOT / ("place-%d.lock" % n), "a+")) for n in range(WIDTH)]
        got = None
        for f in files:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = f
                break
            except BlockingIOError:
                continue
        else:
            if until is not None:
                due = [free_at(f) for f in files]
                if all(due) and min(due) > until:
                    yield False
                    return
                got = free_place_by(files, until)
                if not got:
                    yield False
                    return
            else:
                got = random.choice(files)
                fcntl.flock(got, fcntl.LOCK_EX)
        mark(got, time.time() + holds if holds else None)
        try:
            yield True
        finally:
            mark(got, None)


def free_at(f):
    """When the holder of a place said it would be done with it, or None when it did not say."""
    try:
        f.seek(0)
        return float(f.read().strip() or 0) or None
    except (OSError, ValueError):
        return None


def mark(f, when):
    try:
        f.seek(0)
        f.truncate()
        f.write("%.0f" % when if when else "")
        f.flush()
    except OSError:
        pass


def free_place_by(files, until):
    """The place that came free before the time given, or None; the place stays held while its file is open."""
    import fcntl
    while time.time() < until:
        time.sleep(1)
        for f in files:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return f
            except BlockingIOError:
                continue
    return None


def do_task(run, task, model, stop):
    i, began = task["id"], time.time()
    note, why = run.state[i].get("note", ""), ""
    if model.in_use:
        return
    work = make_copy(run, task)
    before = digest(work)
    try:
        passed, said = check(run, task, work)
        if passed:
            run.save(i, status="refused", why="its check passes before any work, so it proves nothing")
            run.say("REFUSED %s: its check already passes before any work. Write a check that fails until it is done." % i)
            return
        for n in range(1, TRIES + 1):
            if stop.is_set():
                return
            if not model.answers() and not model.ready():
                if model.in_use:
                    run.save(i, status="open", why=USED)
                    return
                why = "the model on the PC does not answer"
                break
            prompt = "The current folder is %s\n\n%s\n\nYou own only: %s" % (work, task["brief"].strip(), ", ".join(task["owns"]))
            if task.get("commands"):
                prompt += ("\n\nYour commands, for the tool `run` (a * is one word you fill in):\n" + "\n".join(task["commands"]))
            if note:
                prompt += "\n\nA reviewer sent an earlier version of this back. Their words:\n" + note
            if why:
                prompt += ("\n\nAn earlier try left the files as they are now, and it is not done. What was wrong:\n%s"
                           "\nRead the files again and fix that." % why)
            with a_place():
                if stop.is_set():
                    return
                trouble, last, steps = work_once(run, task, work, model, prompt)
                if "issue with the selected model" in trouble and not stop.is_set() and model.ready():
                    trouble, last, steps = work_once(run, task, work, model, prompt)      # the PC was reloading the model
            if stop.is_set():
                return
            files, strays = put_back_strays(run, task, work, before)
            passed, said = check(run, task, work) if files else (False, "No file you own was changed.")
            if task.get("commands") and not (run.dir / "output" / i).exists():
                passed, said = False, "You ran none of your commands, so what you wrote is made up. Run them first, with the tool `run`."
            run.save(i, tries=run.state[i]["tries"] + 1)
            if strays:
                said += "\nThese files are not yours, and your changes to them were undone: " + ", ".join(strays[:10])
            if passed:
                odd = [trouble] if trouble else []
                odd += ["undid its changes to %s, not its files" % ", ".join(strays[:10])] if strays else []
                finish(run, task, work, files, "\n".join([last] + odd))
                run.save(i, status="passed", files=files, seconds=round(time.time() - began), why="")
                run.say("PASSED %s on try %d, %d steps, %d s, %s%s. %d of %d through." % (
                    i, n, steps, time.time() - began, ", ".join(files[:4]), "".join("; " + o for o in odd),
                    run.count("passed", "taken"), len(run.tasks)))
                return
            why = (trouble + "\n" if trouble else "") + "The check `%s` failed:\n%s" % (task["check"], said)
        run.save(i, status="failed", why=why[-1500:], seconds=round(time.time() - began))
        run.say("FAILED %s: %s" % (i, " ".join(why.split())[:300]))
    except Exception as e:      # one task's trouble never ends the swarm
        run.save(i, status="failed", why=repr(e)[:500])
        run.say("FAILED %s: %r" % (i, e))
    finally:
        with run.lock:
            remove_copy(run, work)
