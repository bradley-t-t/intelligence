---
name: locust
description: Split a pile of small, separate, checkable tasks across a swarm of worker agents that run on Sunday's local model (Muse Glimmer on the PC, no Claude usage), one at a time, while the session I ran it in writes the tasks, watches each one finish, reviews every change and sends back what is wrong. Use on /locust, or "send the locusts", "swarm this", "use the local model for this", "have the local agents do it".
argument-hint: "<the work> [plan only]"
hooks:
  PreToolUse:
    - matcher: "Edit|Write|NotebookEdit|Agent|Task|Workflow"
      hooks:
        - type: command
          command: 'python3 "$HOME/.claude/skills/locust/LocustService.py" guard'
  PostToolUse:
    - matcher: "Bash"
      hooks:
        - type: command
          command: 'python3 "$HOME/.claude/skills/locust/LocustService.py" guard'
---

# locust

You are the monitor. The workers are Muse Glimmer 30B on the PC: slow (about five tokens a second), good at one exact small thing, poor at judgment, and often wrong on a first try. So the swarm works only when each task is tiny, says exactly what to do, and has a check a script can run. You write the tasks, the runner works and checks them, and you read every result before it counts.

**You guide; you never do the work.** Every line of what I asked for is written by a worker, setup files and one-word fixes included. Yours are the plan, the design, the briefs, the checks, the review, and the commands that run things (install, build, commit, ship). The design goes to the workers as words in a brief: names, rules, values, examples, an exact replacement. Never paste in a finished file for a worker to copy out. The skill's own hook (`LocustService.py guard`) refuses your edits and helper agents, and after each shell command names any file in the repo that no worker wrote; put that file back and make it a task. It lifts when I write again with nothing open or waiting for review, or when I tell you to do it yourself.

Running this skill is my request to use the local model and to go on to the end without asking. If I said "plan only", write the tasks, show me the list, and stop.

Read `lessons.md` beside this file first, then `python3 ~/.claude/skills/locust/LocustService.py status` for unfinished runs and how the last five went. Under each of those runs it prints an `AFTER` line with every later commit on main that touched the files it changed. Read the commits under any run on this repo: a revert or a fix to what the swarm wrote is a lesson for `lessons.md`, and the tasks you write now avoid it.

## 1. Choose what goes to the swarm

Good: the same small edit across many files, one small function from an exact description, a doc line or a label per file, pulling fields out of text files, sorting or summarizing files given to it, running a command that only reads (`gh`, `git`, a log over `ssh`) and turning its long output into short notes with exact quotes.

Cut the work until every piece fits. Judgment and design are settled by you first and written into the briefs; a file too big for one task is made in steps, one task after another. One task is enough for a run.

A worker cannot do these: more than about three files read at once, the web, a command that changes anything or prints a secret, a secret, a hidden file (any path with a part starting with a dot), or money, sign-ins or live data. A hidden file a tool needs, such as `.gitignore`, is made with a shell command. When the rest of what I asked for is on this list, do the part the workers can do and tell me plainly which part they could not.

In a repo, work from a worktree on a branch of its own with everything committed. Workers start from its last commit. Something new gets `git init` and one empty commit first, so its setup files are tasks too. Pieces that read each other go in order: take and commit the first run before you start the next.

For one question about long text, skip the task list: `<command> | python3 ~/.claude/skills/locust/LocustService.py ask "<question>"`, or name files after the question. It prints short notes whose quotes are checked. `ask --again <run> "<what was missing>" part-02` sends a part back.

Routines use the same runner without loading this skill, whose lock would refuse their own edits. The hook `~/.claude/hooks/RoutineLocustService.py` gives each routine's turn, and each helper it starts, the guide in `ROUTINES.md` beside this file. A lesson about managing a worker that holds for routines goes there too.

## 2. Write the tasks

Write `tasks.json` in your scratchpad, in the shape at the top of `LocustService.py`. For each task:

- **brief:** the file, the exact change, what must stay the same, and an example of the result when one helps. Write it for a reader who knows nothing about the project, and name the method when there is a right one ("use one regular expression", "key is a function: call it"). Paste in any name, rule or snippet it needs.
- **owns:** the only files it may change. No two tasks own the same file. Anything else it changes is put back.
- **check:** a command that fails now and passes only when the task is done. The runner runs it, never the worker, and shows what it printed to the next try. So it prints what it expected and what it got: "wrong" teaches nothing. Keep check scripts outside the repo, by full path. Workers get no `node_modules`; use `$LOCUST_REPO/node_modules/.bin/<tool>` (`%LOCUST_REPO%` on the PC).
- **commands:** the commands its worker may run, when it needs any. Each is written out in full, options included, and a `*` stands for one plain word the worker picks, such as a ticket number: `gh issue view * --repo me/app --comments`. There are no pipes and no chaining, so ask for the whole output and have the brief say to search the file it lands in. Only commands that read: the runner refuses the ones it knows change something, and the rest are yours to leave out. Name in the brief the exact command to start with; a worker that writes without running one fails. They run on the machine the swarm was started on, from the worker's folder, for at most 60 seconds each.
- **notes from a command:** have the worker copy its evidence on lines that start with `> `, and use `python3 ~/.claude/skills/locust/LocustService.py quotes notes.md 3` as the check. It passes when the file has that many different quotes and a command really printed each one. It proves the quotes, not the conclusion drawn from them: judge that in step 4.
- **inputs:** with no repo, the files to copy into the worker's empty folder. Never one that holds a secret.

When the check only stands in for what I want (a summary exists, a comment was added), say so in your own notes and judge the real thing in step 4.

The runner refuses the list if a task has no check, two own one file, or the repo has uncommitted changes, and refuses any task whose check passes before work starts.

The PC runs one worker at a time, and my chats with Sunday share it. Leave `width` out.

## 3. Start it and watch

1. Start it with Bash and `run_in_background`: `python3 ~/.claude/skills/locust/LocustService.py run <tasks.json>`. Its end brings you back.
2. The first line it prints names the run. Start the Monitor tool on `python3 ~/.claude/skills/locust/LocustService.py watch <run>` with the longest timeout. Each task that passes, fails or is refused arrives as one line. If the monitor expires first, start it again.
3. Review each one as it passes; don't wait for the end. Start no other waits.

It starts the model on the PC when it is off. The model stays off while I am using the PC and for 15 minutes after I last touched it. When the runner says so, leave the tasks open, tell me in one line, and never start the model another way. If it says the model does not answer, try the other ways to the PC, then tell me it is off. To stop a swarm: `kill -TERM` the number in `~/Locust/<run>/pid`. What is open stays open.

## 4. Review

A passed check is not the verdict; you are. For each passed task read `results/<id>.patch` (or the files in `results/<id>/`) against its brief: the change is what was asked, nothing else moved, nothing was invented, and the check was not met by a trick. What its commands printed is in `output/<id>/` in the run's folder: read the part its notes rest on. What it did, step by step, is in `steps/<id>.log`: read that when a task fails or runs long.

- **Right:** `LocustService.py take <run> <id>...` puts it in the worktree. Commit as you go. With no repo it only marks the task reviewed; copy the files where they belong.
- **Wrong:** `LocustService.py again <run> <id> "<what is wrong, exactly>"`.
- **Failed or refused:** read why with `LocustService.py status <run>`. When the brief or the check was at fault, fix it in the run's `tasks.json` and send it back with `again`.

When the swarm has ended, `LocustService.py run <run>` works everything sent back. A task sent back twice has the wrong brief or is too big: split it into smaller tasks with the method spelled out. A piece that still fails after that stays undone, and you tell me which and why. With eight or more results to read, sample none of them: read them all.

## 5. Finish

Done when `LocustService.py status <run>` shows nothing open, passed or failed that you have not taken or replaced with another task, and the project's own check passes on the whole. Repo work then lands with `/ship`, as always.

Add to `lessons.md` only what this run showed, with the evidence: a kind of task the model cannot do, a wording that fixed one. There is no limit on how many there are or how long one is. Read them all first: when one covers the same thing, add to it, keeping every fact and all the evidence. Delete one that is no longer true, never one to make room. A lesson seen in a second run becomes a line in this file and leaves that one.

Report in a few plain sentences: how many tasks the swarm did, how many you sent back, any piece the workers could not do, how long it took, and what changed. Remove the scratchpad's `tasks.json`. Disk Upkeep clears old runs.
