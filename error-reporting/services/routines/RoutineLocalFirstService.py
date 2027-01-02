#!/usr/bin/env python3
"""Stands in for `claude` in every Pi routine, so each routine turn runs first on the PC's local model.

routine-run.py puts this file's folder first on the PATH of every job it runs, so the `command -v claude`
each run script does finds this. A `claude -p` call with its prompt on stdin is taken over; any other call
runs the real Claude Code unchanged.

The local try runs the same command, prompt, tools and hooks against the model on the PC that
/locust uses, with the prompt's ending asking it to stop with `LOCAL-NEEDS-HELP: <why>` when it cannot do
the run. Claude runs the turn instead, as it did before, when:
  - the local model does not answer (the PC is off or asleep): `unavailable`
  - the owner is using the PC, where the local model then stays off: `in_use`
  - the local try ends with a LOCAL-NEEDS-HELP line, exits non-zero, runs past its time, or, for a prompt
    that asks for a ROUTINE-STATUS line, prints none or ends on anything but `ok` or `nothing`:
    `handed_over`, with the local try's last words handed to Claude so it picks up where the try stopped.
    `attention` and `decision` are in that set on purpose: they are the verdicts that wake the owner or ask
    for a choice, and a small model can invent the reason for one, so a local try may finish a run only by
    finding nothing to report.
Only one run's try is on the model at a time: the next waits its turn, up to LOCAL_FIRST_SECONDS, and goes to Claude
when its turn has not come by then (`handed_over`, waited).
The local model never decides it is done: this script reads its exit, its time and its status line.

Each turn adds one line to ~/routine-usage/local-first.jsonl, which usage-count.py counts each day. A
handed-over try's whole output is kept in ~/routine-logs/local-first/, and the job's own log gets one line
naming it. LOCAL_FIRST=off in a job's environment runs Claude straight away."""
import fcntl
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
import uuid

HOME = os.path.expanduser("~")
LEDGER = HOME + "/routine-usage/local-first.jsonl"
# The ledger keeps this many turns, about a month of every routine.
LEDGER_LINES = 6000
TRIES = HOME + "/routine-logs/local-first"
LOCUST = HOME + "/.claude/skills/locust/LocustService.py"
# A local try gets this long, and so does the wait for its turn. routine-run.py sets it, and each run script adds
# room for both to its own limit. Tries that share the model share its speed, so side by side they all run out.
LOCAL_SECONDS = int(os.environ.get("LOCAL_FIRST_SECONDS", "3600"))
TURN_LOCK = HOME + "/routine-usage/local-first.turn"
# How long Claude may take once it has the run. A run script sets it when it adds the room for a local try to its own
# limit; one that has not would run out of time in line, so its turn goes straight to Claude.
CLAUDE_SECONDS = int(os.environ.get("ROUTINE_CLAUDE_SECONDS") or 0)
LOCAL_FLOOR = 120
# Loading the model on a PC that is on takes about two and a half minutes; one that is off fails its SSH in seconds.
READY_SECONDS = 300
HANDED_CHARS = 4000
OWNER_ON_PC = "the owner is using the PC"
NEED = re.compile(r"^\s*LOCAL-NEEDS-HELP:\s*(.*)$", re.M)
STATUS = re.compile(r"^ROUTINE-STATUS:\s*(\S+)", re.M)
# The only verdicts a local try may close a run on. Every other one - `attention`, `decision`, and
# anything a small model invents - asks a person to act or to choose, and those are the two endings
# this machine cannot take back, so Claude reaches them rather than the local model. Tested as an
# allowlist, not as a list of bad words: a word nobody foresaw has to hand over, not pass.
LOCAL_MAY_CLOSE = ("ok", "nothing")
# A small model often sets the line it was told to print in bold or code; the marks are taken off so the
# job's own scripts read it as the plain line they expect.
DRESSED = re.compile(r"^[ \t>*_`]*((?:ROUTINE-STATUS|LOCAL-NEEDS-HELP):.*?)[*_` \t]*$", re.M)
# The run script's deadlines in a prompt's first line, which count the room left for Claude after the local try.
DEADLINES = re.compile(r"(KILLED AT |RETURNS BY )\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d)?Z")
STAMP = re.compile(r"\[(?:SCHEDULED TASK|ROUTINE REPAIR) ([\w-]+)\]|<scheduled-task name=\"([\w-]+)\"")

ENDING = """

[LOCAL MODEL TRY]
You are the first try at this run, on a local model. A script reads how you end, and Claude takes the run
over if you stop, so stopping costs little and a wrong result costs a lot.
- If you cannot do this run correctly (a step is beyond what you can do reliably, you are unsure what an
  instruction means, the text is too long to hold, or a step keeps failing), stop. Print as the very last
  line of your final message: LOCAL-NEEDS-HELP: <one sentence saying what you could not do>
- Before you stop that way, leave nothing half done, or name what is half done in that sentence.
- You have until %s UTC; read the time with `date -u`. Stop with LOCAL-NEEDS-HELP before then if the
  work will not be done in time. Every helper agent you start returns by then too, and you never wait past it
  for one: a later time in an earlier line is the whole run's, which Claude finishes after you.
- You may only finish a run that found nothing for a person to do. The moment the run is heading for a
  verdict that asks the owner to act or to choose, stop with LOCAL-NEEDS-HELP and say what you found:
  Claude reaches that verdict, and a report you write toward it is thrown away.
- Never report anything you have not read yourself this run. A name, a number, a ticket or a file you
  cannot point at in output you actually saw is a reason to stop with LOCAL-NEEDS-HELP, not to write it.
- When you finish, end exactly as the instructions above ask, with no LOCAL-NEEDS-HELP line."""

HANDOVER = """

[A LOCAL MODEL TRIED THIS RUN FIRST]
It stopped because it %s. It may have changed files or started work: read what it says below and check
the state (such as `git status`) before you redo anything, then finish the run exactly as the instructions
above ask. Its last words:

%s"""

CLOCK = """

[YOUR TIME]
You have until %s UTC, whatever an earlier line says."""

child = None


def real_claude():
    me = os.path.realpath(__file__)
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        path = os.path.join(folder, "claude")
        if os.path.isfile(path) and os.access(path, os.X_OK) and os.path.realpath(path) != me:
            return path
    local = HOME + "/.local/bin/claude"
    return local if os.path.exists(local) else "/usr/bin/claude"


def stop_child(number, frame):
    """A `timeout` around the job ends this script; the turn it started goes with it."""
    if child and child.poll() is None:
        try:
            os.killpg(child.pid, signal.SIGTERM)
        except OSError:
            pass
    sys.exit(128 + number)


def note(row):
    row["at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
        lock = os.open(LEDGER + ".lock", os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with open(LEDGER) as handle:
                    kept = handle.readlines()[-(LEDGER_LINES - 1):]
            except OSError:
                kept = []
            with open(LEDGER + ".tmp", "w") as handle:
                handle.writelines(kept + [json.dumps(row, sort_keys=True) + "\n"])
            os.replace(LEDGER + ".tmp", LEDGER)
        finally:
            os.close(lock)
    except OSError:
        pass


def local_model():
    """(locust's model, the module) once the model answers, or (None, reason)."""
    try:
        spec = importlib.util.spec_from_file_location("locust", LOCUST)
        locust = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(locust)
    except Exception as error:
        return None, "could not load %s: %s" % (LOCUST, error)
    stop = threading.Event()
    model = locust.Model(stop)
    answer = []
    waiter = threading.Thread(target=lambda: answer.append(model.ready()), daemon=True)
    waiter.start()
    waiter.join(READY_SECONDS)
    if not answer or not answer[0]:
        stop.set()
        model.close()
        return None, OWNER_ON_PC if getattr(model, "in_use", False) else "the local model did not answer"
    return (model, locust), ""


def with_model(args, model_id):
    out, skip = [], False
    for arg in args:
        if skip:
            out.append(model_id)
            skip = False
        elif arg == "--model":
            out.append(arg)
            skip = True
        elif arg.startswith("--model="):
            out.append("--model=" + model_id)
        else:
            out.append(arg)
    if "--model" not in args and not any(a.startswith("--model=") for a in args):
        out += ["--model", model_id]
    return out


def own_clock(prompt, seconds):
    """The prompt with the run's deadlines put at the local try's own end. Left at the run's, which add the hours
    kept for Claude, a try gave its helpers until then, waited on them, and ran out of its own time."""
    end = time.time() + seconds
    back = end - min(600, seconds // 6)
    stamp = lambda at: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    head, rest = prompt[:600], prompt[600:]
    head = DEADLINES.sub(lambda m: m.group(1) + stamp(end if m.group(1).startswith("KILLED") else back), head)
    return head + rest


def run(command, prompt, env, seconds=None, capture=False):
    """(exit code, output, ran out of time)."""
    global child
    child = subprocess.Popen(command, stdin=subprocess.PIPE, env=env, start_new_session=True, text=True,
                             stdout=subprocess.PIPE if capture else None, errors="replace")
    try:
        out, _ = child.communicate(prompt, timeout=seconds)
        return child.returncode, out or "", False
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGTERM)
            time.sleep(5)
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        out, _ = child.communicate()
        return 124, out or "", True


def turn():
    """The held lock once no other run's try is on the model, or None when the wait ran out."""
    def out(number, frame):
        raise TimeoutError
    os.makedirs(os.path.dirname(TURN_LOCK), exist_ok=True)
    held = os.open(TURN_LOCK, os.O_WRONLY | os.O_CREAT, 0o644)
    signal.signal(signal.SIGALRM, out)
    signal.alarm(max(1, LOCAL_SECONDS))
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        return held
    except TimeoutError:
        os.close(held)
        return None
    finally:
        signal.alarm(0)


def claude(real, args, prompt):
    """Claude's turn, held to its own limit and not to the room the run script left for the local try."""
    env = dict(os.environ)
    end = time.time() + CLAUDE_SECONDS
    if env.get("ROUTINE_DEADLINE_EPOCH", "").isdigit():
        end = min(end, int(env["ROUTINE_DEADLINE_EPOCH"]))
    env["ROUTINE_DEADLINE_EPOCH"] = str(int(end))
    until = time.strftime("%Y-%m-%d %H:%M", time.gmtime(end))
    return run([real] + args, prompt + CLOCK % until, env, max(1, end - time.time()))[0]


def main():
    args = sys.argv[1:]
    real = real_claude()
    printing = "-p" in args or "--print" in args
    if os.environ.get("LOCAL_FIRST_INSIDE") or os.environ.get("LOCAL_FIRST") == "off" or not printing \
            or not CLAUDE_SECONDS or sys.stdin.isatty():
        os.execv(real, [real] + args)
    prompt = sys.stdin.read()
    # A repair ends on REPAIR-STATUS, and a ticket and the owner act on whatever it says, so no repair is one a
    # local try may close.
    if not prompt.strip() or "REPAIR-STATUS" in prompt:
        return claude(real, args, prompt)
    signal.signal(signal.SIGTERM, stop_child)
    signal.signal(signal.SIGINT, stop_child)
    stamp = STAMP.search(prompt[:600])
    routine = (stamp.group(1) or stamp.group(2)) if stamp else os.environ.get("ROUTINE_ID", "unknown")
    queued = time.time()
    held = turn()
    began = time.time()
    waited = round(began - queued)
    if held is None:
        note({"routine": routine, "outcome": "handed_over", "why": "waited too long for its turn", "waited": waited,
              "seconds": 0})
        return claude(real, args, prompt)
    found, why = local_model()
    if not found:
        os.close(held)
        note({"routine": routine, "outcome": "in_use" if why == OWNER_ON_PC else "unavailable", "why": why, "waited": waited})
        return claude(real, args, prompt)
    model, locust = found
    deadline = os.environ.get("ROUTINE_DEADLINE_EPOCH")
    seconds = LOCAL_SECONDS
    if deadline and deadline.isdigit():
        seconds = max(LOCAL_FLOOR, min(LOCAL_SECONDS, int(int(deadline) - time.time() - CLAUDE_SECONDS)))
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")}
    env.update({
        "ANTHROPIC_BASE_URL": "http://127.0.0.1:%d/inference" % model.port,
        "ANTHROPIC_AUTH_TOKEN": "local", "ANTHROPIC_MODEL": model.id, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model.id,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model.id, "ANTHROPIC_DEFAULT_OPUS_MODEL": model.id,
        "CLAUDE_CODE_SUBAGENT_MODEL": model.id, "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(locust.CONTEXT),
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8192", "MAX_THINKING_TOKENS": "0", "CLAUDE_CODE_EFFORT_LEVEL": "unset",
        # The model's server thinks unless told not to, and refuses an effort setting beside that.
        "CLAUDE_CODE_EXTRA_BODY": json.dumps({"thinking": {"type": "disabled"}}),
        # The owner's rules files and memory are written for Claude in a live session; a routine's prompt
        # carries what the run needs, and the rules pushed a small model off its instructions.
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_AUTOUPDATER": "1", "LOCAL_FIRST_INSIDE": "1"})
    env["ROUTINE_DEADLINE_EPOCH"] = str(int(time.time() + seconds))
    until = time.strftime("%H:%M", time.gmtime(time.time() + seconds - 60))
    try:
        code, out, late = run([real] + with_model(args, model.id), own_clock(prompt, seconds) + ENDING % until, env,
                              seconds, True)
    finally:
        model.close()
        os.close(held)
    out = DRESSED.sub(r"\1", out)
    need = NEED.findall(out)
    statuses = STATUS.findall(out) if "ROUTINE-STATUS" in prompt else None
    if late:
        why = "ran past its %d seconds" % seconds
    elif need:
        why = "asked for help: %s" % need[-1].strip(" *_`")[:300]
    elif code != 0:
        why = "exited %d" % code
    elif statuses is not None and not statuses:
        why = "printed no ROUTINE-STATUS line"
    elif statuses and statuses[-1].strip(" *_`:.").lower() not in LOCAL_MAY_CLOSE:
        why = "ended on a %s status, which is a person's to act on" % statuses[-1].strip(" *_`:.").lower()[:40]
    else:
        sys.stdout.write(out)
        sys.stdout.flush()
        note({"routine": routine, "outcome": "local", "model": model.id, "waited": waited,
              "seconds": round(time.time() - began)})
        return 0
    kept = ""
    try:
        os.makedirs(TRIES, exist_ok=True)
        kept = os.path.join(TRIES, "%s-%s.log" % (routine, time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())))
        with open(kept, "w") as handle:
            handle.write(out)
    except OSError:
        kept = ""
    sys.stderr.write("local-first: the local model %s, so Claude ran this turn%s\n"
                     % (why, "; the local try's output is in " + kept if kept else ""))
    sys.stderr.flush()
    note({"routine": routine, "outcome": "handed_over", "why": why, "model": model.id, "waited": waited,
          "seconds": round(time.time() - began)})
    handed = out.strip()[-HANDED_CHARS:] or "(it printed nothing)"
    handed = STATUS.sub(lambda m: "(local) " + m.group(0), handed)
    free_session(args)
    return claude(real, args, prompt + HANDOVER % (why, handed))


def free_session(args):
    """A caller that names the session with --session-id resumes it later by that id, so Claude's turn has to
    run under it. The local try already made a session by that id, and Claude Code refuses an id in use, so
    the try's transcript is moved to an id of its own and kept where it was."""
    session = ""
    for i, arg in enumerate(args):
        if arg == "--session-id" and i + 1 < len(args):
            session = args[i + 1]
        elif arg.startswith("--session-id="):
            session = arg.split("=", 1)[1]
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", session):
        return
    projects = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or HOME + "/.claude", "projects")
    moved_to = str(uuid.uuid4())
    try:
        folders = os.listdir(projects)
    except OSError:
        return
    for folder in folders:
        for name in (session + ".jsonl", session):
            path = os.path.join(projects, folder, name)
            if os.path.exists(path):
                try:
                    os.replace(path, os.path.join(projects, folder, name.replace(session, moved_to)))
                except OSError as error:
                    sys.stderr.write("local-first: the local try's session could not be moved aside: %s\n" % error)


if __name__ == "__main__":
    sys.exit(main())
