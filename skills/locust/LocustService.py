#!/usr/bin/env python3
"""Run a swarm of small tasks on the local model the PC serves, several at a time.

    LocustService.py run <tasks.json>             check the tasks, then work every open one
    LocustService.py watch <run>                  print each event as it happens, until the swarm ends
    LocustService.py take <run> <id>...           mark passed work reviewed, and put it into the repo if there is one
    LocustService.py again <run> <id> "<why>"     send a passed or failed task back; run <run> works it
    LocustService.py status [<run>]               the tasks of one run, or every run on this machine
    LocustService.py guard                        the hook SKILL.md carries: keeps the session that runs the swarm from doing its work
    LocustService.py quotes <file> <least>        a check for notes: every line starting "> " is in what the commands printed
    LocustService.py ask [--for <routine>] [--within <seconds>] "<question>" [<file>...]   read long text (the files,
                                           or what is piped in) and print short notes with checked quotes; a part that
                                           cannot be read in the seconds given (570 if not said) is handed back unread
    LocustService.py ask --again <run> "<what was missing>" [<part>...]   the same question once more, with that added,
                                           on the parts named or on all of them

tasks.json:
    {"name": "one-word-name", "goal": "...", "repo": "/path/to/a/git/worktree", "width": 1,
     "tasks": [{"id": "a", "brief": "...", "owns": ["src/a.js"], "check": "node --check src/a.js"}]}
With no repo, a task lists "inputs" (files copied into its empty folder) and "owns" names what it
writes there; finished files are in <run>/results/<id>/.
A task may list "commands" its worker can run: ["git log --oneline -20", "gh issue view * --repo me/app"].
"for" names the routine whose turn started the run, so its use can be counted.
A * stands for one plain word the worker picks, never an option. What a command printed is kept in
<run>/output/<id>/, and the check finds that folder in LOCUST_OUTPUT.

Each worker is Claude Code headless against the local model, in its own copy of the files. It can
read and edit in that copy, run the commands its task lists and nothing else: no shell, no web, no
connectors. This script runs the check, never the worker. Runs are kept in ~/Locust, where Disk Upkeep caps them.
Standard library only; runs on the Mac, the Pi and the PC."""
import concurrent.futures
import json
import os
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

# Another program may load this file from its own folder, where the files beside this one are not found.
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# RoutineLocalFirstService takes Model and CONTEXT from this file.

from LocustCommandService import run_command
from LocustGuardService import cmd_guard
from LocustHistoryService import HISTORY, after, remember
from LocustModelService import CONTEXT, USED, Model
from LocustPlanService import problems
from LocustQuoteService import NOTHING, cmd_quotes
from LocustReadService import PARTS_MAX, parts_of, read_part, within
from LocustRunService import ROOT, Run, alive, die, find, git
from LocustTaskService import WIDTH, WIDTH_MAX, do_task
from LocustWorkerService import running

ASK_BUSY_MAX = 1          # a read started beside two or more other conversations queues behind them for longer than


def cmd_serve(name, i):
    """The `run` tool, as an MCP server a worker talks to over stdin and stdout."""
    run = find(name)
    for line in sys.stdin:
        try:
            ask = json.loads(line)
        except ValueError:
            continue
        if "id" not in ask:
            continue
        method, reply = ask.get("method"), {}
        if method == "initialize":
            reply = {"protocolVersion": ask["params"]["protocolVersion"], "capabilities": {"tools": {}},
                     "serverInfo": {"name": "locust", "version": "1"}}
        elif method == "tools/list":
            reply = {"tools": [{"name": "run", "description": "Run one command from the task's list.",
                                "_meta": {"anthropic/alwaysLoad": True}, "inputSchema": {
                "type": "object", "properties": {"command": {"type": "string", "description": "The command, in full"}},
                "required": ["command"]}}]}
        elif method == "tools/call":
            said = run_command(run, run.tasks[i], str(ask["params"].get("arguments", {}).get("command", "")))
            reply = {"content": [{"type": "text", "text": said}]}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": ask["id"], "result": reply}) + "\n")
        sys.stdout.flush()


def cmd_run(target):
    source = Path(target).expanduser()
    if source.is_file():
        plan = json.loads(source.read_text(encoding="utf-8"))
        bad = problems(plan)
        if bad:
            die("the tasks were refused:\n- " + "\n- ".join(bad))
        if plan.get("repo"):
            plan["repo"] = git(plan["repo"], "rev-parse", "--show-toplevel").decode().strip()
            plan["base"] = git(plan["repo"], "rev-parse", "HEAD").decode().strip()
        plan["session"] = os.environ.get("CLAUDE_CODE_SESSION_ID")
        folder = ROOT / ("%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), plan["name"]))
        folder.mkdir(parents=True)
        (folder / "tasks.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
        run = Run(folder)
    else:
        run = find(target)
    pid = run.dir / "pid"
    if pid.exists() and alive(int(pid.read_text())):
        die("that run is already going")
    pid.write_text(str(os.getpid()))
    began, stop = time.time(), threading.Event()
    model = Model(stop)
    pool = concurrent.futures.ThreadPoolExecutor(min(WIDTH_MAX, int(run.plan.get("width") or WIDTH)))

    def halt(*_):
        stop.set()
        model.close()
        for p in list(running.values()):
            p.kill()
    signal.signal(signal.SIGTERM, halt)
    signal.signal(signal.SIGINT, halt)
    try:
        todo = [t for i, t in run.tasks.items() if run.state[i]["status"] == "open"]
        run.say("RUN %s: %d tasks, %d at a time. Results go to %s" % (
            run.dir.name, len(todo), pool._max_workers, run.dir / "results"))
        if not model.ready():
            if run.ask:
                remember(run, time.time() - began, model.in_use)
            run.say("STOPPED %s: %s. Every task is still open." % (
                run.dir.name, USED if model.in_use else "the model on the PC does not answer and could not be started"))
            sys.exit(1)
        if run.ask and model.busy() > ASK_BUSY_MAX:
            remember(run, time.time() - began)
            run.say("STOPPED %s: the model is busy with other conversations and could not finish this in time. "
                    "Every part is still open; read the text yourself." % run.dir.name)
            sys.exit(1)
        for f in [pool.submit(read_part if run.ask else do_task, run, t, model, stop) for t in todo]:
            f.result()
        run.save()
        remember(run, time.time() - began, model.in_use)
        run.say("%s %s: %d passed, %d failed, %d refused, %d open, %d s." % (
            "STOPPED" if stop.is_set() else "ENDED", run.dir.name, run.count("passed", "taken"), run.count("failed"),
            run.count("refused"), run.count("open"), time.time() - began))
    finally:
        pool.shutdown()
        model.close()
        shutil.rmtree(run.dir / "agent", ignore_errors=True)
        shutil.rmtree(run.dir / "work", ignore_errors=True)
        shutil.rmtree(run.dir / "seen", ignore_errors=True)
        pid.unlink(missing_ok=True)


def cmd_ask(*given):
    """One question about long text, one worker a part. The session reads the notes instead of the text."""
    given, routine, only = list(given), None, []
    while given[:1] in (["--for"], ["--within"]):
        if given[0] == "--for":
            routine = given[1]
        else:
            within(given[1])
        given = given[2:]
    if given[:1] == ["--again"]:
        name, why, only = given[1], given[2], [p.replace(".txt", "") for p in given[3:]]
        run = find(name)
        if not run.ask or set(only) - set(run.state):
            die("%s is not an ask with those parts" % name)
        for i, s in [(i, s) for i, s in run.state.items() if not only or i in only]:
            run.save(i, status="open", note=("%s\n%s" % (s.get("note", ""), why)).strip(), why="",
                     sent_back=s.get("sent_back", 0) + 1)
    else:
        question, files = (given or [""])[0].strip(), [Path(f).expanduser() for f in given[1:]]
        if not question or question.startswith("--"):
            die("ask needs a question")
        sources = ([(f.name, f.read_text(encoding="utf-8", errors="replace")) for f in files] if files
                   else [("the text", sys.stdin.buffer.read().decode(errors="replace"))])
        parts = [(label, text) for label, text in parts_of(sources) if text.strip()]
        if not parts:
            die("there is no text to read: the files or the pipe are empty")
        if len(parts) > PARTS_MAX:
            die("that is %d parts and %d is the most: cut it down with grep, tail or a date first" % (len(parts), PARTS_MAX))
        name = "%s-ask-%d" % (time.strftime("%Y%m%d-%H%M%S"), os.getpid())
        text_dir, tasks = ROOT / name / "text", []
        text_dir.mkdir(parents=True)
        for n, (label, text) in enumerate(parts, 1):
            part = "part-%02d" % n
            (text_dir / (part + ".txt")).write_text(text, encoding="utf-8")
            tasks.append({"id": part, "label": label, "what": label if len(parts) == 1 else
                          "%s, one of %d parts, so it may begin or end midway" % (label, len(parts))})
        plan = {"name": "ask", "ask": True, "goal": question, "for": routine, "chars": sum(len(t) for _, t in parts),
                "session": os.environ.get("CLAUDE_CODE_SESSION_ID"), "tasks": tasks}
        (ROOT / name / "tasks.json").write_text(json.dumps(plan, indent=1), encoding="utf-8")
    try:
        cmd_run(name)
    except SystemExit:
        sys.exit("locust: the model on the PC is off while the owner uses the PC, does not answer, or is busy with other conversations. Read the text yourself: %s" % (ROOT / name / "text"))
    run = find(name)
    for i, t in run.tasks.items():
        if only and i not in only:
            continue
        where = "[%s.txt, %s]" % (i, t["label"])
        if run.state[i]["status"] != "passed":
            print("%s NOT READ, so read it yourself: %s\n" % (where, " ".join(run.state[i].get("why", "").split())[:160]))
            continue
        notes = (run.dir / "results" / (i + ".md")).read_text(encoding="utf-8").strip()
        print("%s holds no answer\n" % where if notes.strip("*`. ") == NOTHING else "%s\n%s\n" % (where, notes))
    print("The quotes are checked, the sentences are not. The text is in %s\nMissing something: LocustService.py ask --again %s "
          '"<what to look for>" [part-01 ...]' % (run.dir / "text", name))


def cmd_watch(name):
    run = find(name)
    log, pid = run.dir / "events.log", run.dir / "pid"
    with open(log, encoding="utf-8") as f:
        while True:
            going = pid.exists() and alive(int(pid.read_text() or 0))
            for line in f:
                print(line.rstrip(), flush=True)
            if not going:
                if run.count("open") and Run(run.dir).count("open"):
                    print("The runner is gone and tasks are open. `run %s` works them." % name, flush=True)
                return
            time.sleep(1)


def cmd_take(name, *ids):
    run = find(name)
    for i in ids or die("name the tasks to take"):
        if run.state.get(i, {}).get("status") != "passed":
            die("%s has not passed, or was already taken" % i)
        if run.repo:
            git(run.repo, "apply", "--3way", data=(run.dir / "results" / (i + ".patch")).read_bytes())
        made = [git(run.repo, "hash-object", "--", p).decode().strip() for p in run.state[i]["files"]
                if (Path(run.repo) / p).is_file()] if run.repo else []
        run.save(i, status="taken", made=made)
        print("TAKEN %s: %s" % (i, ", ".join(run.state[i]["files"])))


def cmd_again(name, i, why):
    run = find(name)
    if i not in run.tasks or run.state[i]["status"] == "taken":
        die("%s is not a task that can go back" % i)
    run.save(i, status="open", note=why, why="", sent_back=run.state[i].get("sent_back", 0) + 1)
    print("OPEN %s. `run %s` works it again." % (i, name))


def cmd_status(name=None):
    if name:
        run = find(name)
        for i, s in run.state.items():
            print("%-8s %s, %d tries%s" % (s["status"], i, s["tries"], ": " + s["why"][:200] if s.get("why") else ""))
        return
    for folder in sorted(p.parent for p in ROOT.glob("*/tasks.json")):
        run = Run(folder)
        if run.ask:
            continue
        going = (folder / "pid").exists() and alive(int((folder / "pid").read_text()))
        print("%s: %d open, %d waiting for review, %d taken, %d failed%s" % (
            folder.name, run.count("open"), run.count("passed"), run.count("taken"), run.count("failed"),
            ", running" if going else ""))
    for line in HISTORY.read_text(encoding="utf-8").splitlines()[-5:] if HISTORY.exists() else []:
        print(line)
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        for said in after(entry):
            print(said)


if __name__ == "__main__":
    commands = {"run": cmd_run, "watch": cmd_watch, "take": cmd_take, "again": cmd_again, "status": cmd_status,
                "serve": cmd_serve, "quotes": cmd_quotes, "guard": cmd_guard, "ask": cmd_ask}
    if len(sys.argv) < 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    try:
        commands[sys.argv[1]](*sys.argv[2:])
    except TypeError as e:
        die("%s\n\n%s" % (e, __doc__))
    except RuntimeError as e:
        die(str(e))
