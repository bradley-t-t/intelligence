# Where a run lives

The session I ran the skill in does the run. It is the manager, its helpers are its own `Agent` helpers, and I pick its model and effort myself. No session on the Pi manages a run, and none is started to hand a run to.

Everything the run makes lives on the Pi, in `~/runs`: its notes, briefs, status, scratch, clones, worktrees, builds and backups. Nothing of a run is written on the Mac or the PC, the session's scratchpad included.

## Working on the Pi from here

This section goes word for word at the top of every helper's brief.

- **Commands** run on the Pi: `ssh sunday 'bash -s' <<'EOF'` with the script inside, and the heredoc quoted so nothing expands on this machine. A session that is itself on the Pi runs them directly.
- **Read** a file with `ssh sunday cat <path>` or `sed -n`. Read, Edit, Write, Glob and Grep see only this machine, so they are never used on a run's files; search with `grep` or `rg` on the Pi.
- **Change** a file with a script on the Pi that replaces exact text and fails unless it matched once:

```bash
ssh sunday 'python3 - <path>' <<'EOF'
import sys
p = sys.argv[1]; s = open(p).read()
old = """<exact old text>"""
new = """<new text>"""
assert s.count(old) == 1, s.count(old)
open(p, 'w').write(s.replace(old, new))
EOF
```

- **A new file:** `ssh sunday 'cat > <path>' <<'EOF'`, the heredoc quoted.
- **A command that runs long** (a clone, an install, a build) is started with `run_in_background` and read when it ends. No sleep and no polling.
- **Delete** only with a full literal path in a command of its own, never a variable or a path after `cd`.
- **If `ssh sunday` fails,** check the tailnet as CLAUDE.md says and try `ssh sunday-pi`; the run does not move to this machine.

## The manager

- **Keep this machine awake** for the whole run: call `request_keep_awake` at the start (load it with ToolSearch). If the Mac sleeps or the session closes, the run stops where it is. Its folder on the Pi is what the next session resumes from, so `status.md` is written there before every turn ends.
- **Talk to me in the chat.** What the skill says to show me or ask me is said here, and the run goes on meanwhile.
- **The report** is given in the chat, and a copy is written to `~/runs/reports/<skill>-<name>.md` on the Pi last of all, after the run folder is gone. The Pi's stalled-run check reads that file to know the run finished.
- **The skill's own files.** `SKILL.md`, `lessons.md`, `retired.md` and `dead-code.md` are edited in this machine's copy, `~/.claude/skills/`, with Edit; the hourly sync copies them out. `runs.md`, `stats.json` and `pending.md` are the Pi's own: read and write those on the Pi. The skill's scripts (`DiskSpaceService.py`, `DeadCodeService.py`, `RunClockService.py`, `CheckerRunService.mjs`, `DoneFileWaitService.mjs`) run on the Pi.
- **Other agents:** check `ListAgents` and `list_sessions` here, and on the Pi `claude agents --json`, the running `claude` processes, the routines, and each repo's open branches and pull requests.

## Where things go on the Pi

- **Run folder:** `~/runs/<skill>/<name>/`, the name one word: `<project>-<goal>` for orchestrate, the repo's name for conventions. Write my request, in my words, to `request.md` there first. A folder that already holds unfinished work is a resume.
- **Clones:** `~/runs/repos/<repo>`, cloned on first use and fetched after. Never work in `~/work`, `~/repair-work` or any other checkout on the Pi: the routines move those.
- **Worktrees:** `~/runs/trees/<run>-<task>`, made with `git worktree add` from that clone. `<run>` is the run folder's name for orchestrate, spelled the same, and the repo's name for conventions, whose task is `conventions`. The morning stalled-run check matches a worktree to its run by that name, puts all of a run's on one ticket, and lets one `keep.md` in the run folder hold them all.
- **Builds:** the Pi has 4 cores and 8 GB and answers as Sunday while you work. Every install, build, typecheck, lint or other command over a whole repo runs as `flock ~/runs/build.lock nice -n 19 ionice -c3 <command>`, so one runs at a time on the whole Pi. Put this line in every brief.
- **Browser checks:** Playwright's Chromium in `~/.cache/ms-playwright`.
- **Apple builds:** only Xcode and Swift run on the Mac. Push the branch, make a worktree under `/private/tmp/runs-<name>`, run the one command, and remove the worktree in that same step.
- **Skills that act on a worktree** (`/ship`, and `/systems` for its steps after an edit) run where the worktree is. One helper at a time starts each as one command and reads what it prints: `ssh sunday 'cd <worktree> && claude -p "<the skill and its argument>" --model claude-opus-5-5 --effort medium --permission-mode bypassPermissions'`, with `run_in_background`. That command does one step and ends; it manages nothing.
- **Loop sessions:** `ssh sunday 'cd ~/runs && nice -n 10 claude --bg --model <model> --effort <effort> --permission-mode bypassPermissions "<prompt>"'`. Each writes a done file last, and `ssh sunday node ~/.claude/skills/conventions/DoneFileWaitService.mjs <done file>` with `run_in_background` brings you back when it appears.
