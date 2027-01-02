---
name: orchestrate
description: Take one big goal, break it into sub-goals that each have a check for done, and run the work at the same time on helper agents that use the newest Opus with separate reviewers, and one agent that lands and rechecks, all of it stored on the Pi, while the session I ran it in only plans and monitors. Use on /orchestrate, or "orchestrate this", "run this as an orchestrator", "break this goal down and work it in parallel".
argument-hint: "<the big goal> [plan only]"
---

# orchestrate

The session I ran this in does the run, and everything the run makes lives on the Pi. Read `pi.md` beside this file first: it says how to work on the Pi from here and where things go.

You are the orchestrator. You plan, start agents, read their reports and decide. Agents do everything else: measuring, edits, reviews, merges, landing and rechecking. You write only the plan, briefs, rules, status, lessons and this skill's lists.

Never use `/locust` in a run, its `LocustService.py ask` included, and neither does any agent or loop session: Opus agents do all the work and the reading. This wins over any general guide that says to use it.

Running this skill is my request to use helper agents, to set their effort as written here, and to start loop sessions on the Pi where this skill calls for one. Don't ask again.

If I said "plan only", do steps 1 to 4, show me the plan, and stop.

A goal over "my repos" or "my personal repos" takes its repo set from `python3 ~/.claude/skills/conventions/PersonalReposService.py` (`python` on the PC), never from the folders on disk, and the plan prints that set before any agent starts. Every worker brief that edits a repo runs `PersonalReposService.py check <owner/repo>` first and stops on a refusal; only a repo I named myself goes through, as `check --named <owner/repo>`. `tiretracker` is not mine and is never in a run.

## Roles

| Role | Started with | Model | Effort |
|---|---|---|---|
| Orchestrator | this session | whatever I set | as set |
| Measurer | `Agent`, read-only | `opus` | low; medium if it must judge |
| Worker | `Agent` | `opus` | low; medium for judgment |
| Reviewer | `Agent`, read-only | `opus` | medium; high for risky changes |
| Lander | `Agent`, one at a time | `opus` | medium |
| Loop worker | `claude --bg`, as `pi.md` says | `opus` | low; medium for judgment |

Pass `model` and `effort` on every start. Left out, the agent inherits yours. Never start or move any agent or session above high, whatever effort you run at.

- **Judgment** means deciding something the checklist can't settle: designing a shared helper, or whether two similar pieces can be merged safely.
- **Risky** means it changes behavior on purpose, touches data, money or sign-ins, or goes live as soon as it lands.
- Work that fails review: a small fix goes back to the same worker with `SendMessage`; anything more goes to a new worker one effort level up, with the findings. After a second failure, rewrite the task, or drop it with a reason.
- An agent cut off by a network error or a session restart is brought back with `SendMessage`, which resumes it with its own context, and is never replaced by a new agent.

At most twenty-four agents and loop sessions run at once, reviewers and the lander included.

## Never wait

Never set a timer, hold, pause or wait, and never let an agent set one. That means no `ScheduleWakeup`, `CronCreate`, `/loop`, `Monitor`, `sleep`, scheduled check-ins, timed retries, or polling an agent, a build or a deploy. Agents report by themselves when they finish, and that report is the only thing that brings you back. Don't hold ready work back for any reason, and don't wait on me: decide, write it down, and go on. If something isn't ready, do other work; if none is left, end the turn. Put this rule in `rules.md` and in every agent's prompt.

## 1. Get set up

Read `lessons.md` and `runs.md` beside this file. If `runs.md` has an earlier run on this project, have a measurer look at what happened to its work since: reverts, fixes to the same lines, errors in the logs. Each one that came from that run is a lesson. Then read enough of the project to know what the goal touches. Never decide a goal is too small for this skill and do the work yourself: if I ran it, agents do the work. A small goal just gets a lighter plan, with 2 or 3 sub-goals, one measurer for each and shorter briefs, and still splits into as many tasks as can run at once.

Speed is part of the point, and a clock in code holds it. Right after `request.md` is written, run `python3 ~/.claude/skills/orchestrate/RunClockService.py start <run folder>` (`--limit` for another limit than 2h, `--requested` for the time I asked when it was earlier). It records when I asked and the delivery limit in `clock.json`. Plan quickly, start each task the moment it's ready, and cut the longest chain of tasks that need each other.

Check the disk before anything is made. Run `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py`: it prints free space, every leftover from earlier runs (landed worktrees, stale scratch, stale run folders), every unfinished run, and ends with `leftovers: N`. If N isn't 0, run it with `--sweep`; it removes only what can lose nothing. Write the free space in `status.md`. If it prints `LOW DISK`, look at its `run folder` and `kept` lines for what is large, message the session that owns it if it is live, run one worktree at a time until the warning is gone, and say so in the report. Never start a worktree with under 5 GB free.

The run folder is `~/runs/orchestrate/<project>-<goal>/`, and clones and worktrees go where `pi.md` says. Everything below called a file lives there. If the folder already exists with unfinished work, this is a resume: read `status.md`, check it against git and the running agents, and go on from there.

## 2. Define done

Write `goal.md`: my goal in my words, then 3 to 7 sub-goals (2 or 3 for a small goal). Each has:
- **Done when:** a check that can be counted or run, with the exact command or count. "Cleaner code" isn't a check. "No function over 80 lines except those listed" is.
- **Behavior:** may change, or must stay exactly the same.
- **Size:** a cleanup shrinks or stays even; a feature grows only by what it needs. Nothing grows without a reason.
- **Dead code:** a cleanup or refactor always has this as a sub-goal, done as `dead-code.md` beside this file says. Done when every lead from `DeadCodeService.py` and its measurer has a confirmed verdict, and everything Dead is gone. For any other goal, only the door check in step 5 applies.
- **Stand-in:** if the check only stands in for what I really want, say so, and write what to look at to judge the real thing.
- **Out of bounds:** files and things it must leave alone.

Make the reversible choices yourself and write them down. Ask me only what would change the result, once, and keep planning meanwhile.

## 3. Measure everything at once

Start the measurers for all sub-goals in one message. Never measure only the first. While they run, set up the branches and write `rules.md`. Plan and start a task as soon as its own findings are in, unless another sub-goal might touch its files. Each writes its findings to a file with exact locations, and answers the sub-goal's check with a starting number.

For dead code, the measurer that finds and proves leads runs at medium. A reviewer that found none of them confirms the verdicts before they go into a brief; other tasks start meanwhile.

Have them look for what will break too: how it deploys, what lands automatically, what names files by path, what other sessions or routines change the same repo.

## 4. Map the work

Write `map.md`: every task, the files it owns, what it depends on, its effort, and its sub-goals.

- **Split by files, not by sub-goal.** Where sub-goals meet in the same files, one worker owns those files and does every sub-goal there, in order. A file never has two owners at once.
- **A dependency needs a written reason:** it needs another task's output, or it touches the same files. "It comes next in the list" isn't a reason. With no reason, it runs now.
- **Shared pieces first.** Anything several tasks will use, such as a helper, type or config, is one small task of its own. Keep it tiny and write its exact names and inputs into the other briefs, so they start at the same time. Put the items that need it last in their lists; by then the worker merges it in. If it still isn't there, the worker ticks those items as "blocked: needs <piece>", reports, and they become a new task that starts when it merges.
- **Whole-project changes last and alone,** such as moving or renaming files.
- **Split a large task** so no checklist is over about 25 items.

Find the longest chain of tasks that need each other, since it sets how long the run takes, and shorten it: split its slowest task, or drop a dependency that has no real reason. Then count the widest point. If no more than one task is ever ready, look again for a split; if there truly isn't one, say why in `status.md`.

## 5. Write the briefs

One file per task, from this shape:

```
# <task>
Folder: <worktree, full path>   Branch: <branch>   Scratch: <run folder>/scratch/<task>/
Return by: <the time RunClockService.py task printed>
You own ONLY: <files>
Must stay the same: <behavior, spoken or visible text, defaults, errors>
Read first: <files>

- [ ] 1. <file and place>: <the exact change>. <what must not change>.
```

Low effort only works on exact items. Each one names the place, the change and what stays the same. If you can't write it that exactly, the task is medium.

Write `rules.md` once and have every worker read it:
- Work only in your folder, only on files you own. Scripts and temporary files go in your scratch folder, never a shared one.
- Disk: scratch holds scripts and small output, at most 1 GB. Never copy a repo, a home folder or installed packages into it, and never generate test data without a size limit; a second copy of a repo is a `git worktree add --detach`, removed before you report. Check `df -h ~` before writing over 100 MB, and stop if under 10 GB is free. Before your last reply, delete your scratch folder and the installed packages and build output in your worktree (`node_modules`, `dist`, `build`, `.next` and the like). Reviewers and measurers do the same.
- Builds, installs, typechecks and lints over a whole repo run as `flock ~/runs/build.lock nice -n 19 ionice -c3 <command>`, one at a time on the Pi. The lock holds one such command, never a whole script; a browser walk never takes it. Stop a job whose base has moved.
- An item that needs a file you don't own: don't make it, and tick it as "blocked: needs <file>".
- One item, one syntax or build check, one commit with a plain subject and no AI attribution, then tick the box with one line on what you did. An item left as is gets ticked with its reason.
- A syntax check is not a check: before the last tick, run the real entry point once in scratch, HOME pointed there and outside calls stubbed, and paste what it printed. Trust a zero only when the check prints how much it looked at, the whole page included, and catches a planted fault of every kind it claims to find.
- A task that shortens comments reports a tally for every block it touched, old against new, so what left the text is counted and not claimed.
- Never push, land, release, deploy or message anyone. Don't write or run tests unless the brief says I asked for them.
- Door check: when you replace something or remove a use of it, remove what that leaves unused in your files too, and report any in other files. Before removing a name, search for everything that reads it, scripts, tests, configs and other repos included, with escaped separators (`\/`) allowed. Add nothing without a caller, and no new use of a name in `retired.md`.
- Nobody reads your chat. Decide, and write the decision under the item.
- A measurer that proposes a fix writes its runtime limits beside it (shared pools, timeouts, what it leaves off), since it goes into a brief unreviewed.
- Keep going until every box is ticked, or until the brief's `Return by:` time, whichever comes first: check `date -u` before each item and never start one you can't finish by then. Then reply in at most five lines: ticked of total, what's blocked, what you couldn't verify, last commit. Details go in the brief.

## 6. Run it

Set up a branch off fresh `origin/main` for each piece that will land on its own, and a git worktree off that branch for each task, made when the task starts and not before. With no repo, give each task its own folder. A worktree lives only as long as its work is unlanded: the lander removes a task's worktree and scratch folder as soon as its branch is merged into its piece.

Then, all the time:
1. **Start every ready task in one message.** Ready means its dependencies are merged and nothing running owns its files. Before each task, reviews and the landing included, run `RunClockService.py task <run folder> <id> <kind> "<title>"` with kind `work`, `review`, `delivery` (install, land or open the result for me), `test`, `rehearsal`, `polish` or `extra-review`. A refusal (exit 1) means the task doesn't start: a test, rehearsal, polish or extra review my words in `request.md` don't ask for, or anything but delivery from the cut, three quarters of the limit, on. A task taken prints its return-by time (the cut, or the limit for delivery): put it in the brief's `Return by:` line and the agent's prompt. Never rename a task or change its kind to get it through; go straight to delivery. When the result is in my hands, run `RunClockService.py deliver <run folder>`.
2. **When a worker reports,** in one message start its reviewer and whatever just became ready. Never by waves.
3. **When a reviewer passes it,** give the branch to the lander to merge into its piece. Once it's merged, start what that unblocks.
4. **When it fails,** send it back as Roles says.
5. **When a slot is free** and nothing is ready, prepare: write later briefs or measure again what a merge changed.

Never end a turn with ready work and a free slot. If a worker stops with boxes unticked, send it back, except for blocked ones.

### Feedback

1. **Repeated failures fix the rules.** When two or three reviews fail for the same reason, change `rules.md` and every brief not started, and message running workers it affects; at Finish, that rule also goes into section 5's template. One failure changes only its own task.
2. **Queue length sets who gets the next free slot.** When three or more finished tasks have no review yet, a free slot goes to a reviewer first. When three or more have passed but not landed, it goes to landing first. Otherwise it goes to a worker. Never leave a slot empty.
3. **A missed goal means more work.** When the lander's recheck misses, make new tasks for what's left and go back to step 4 for them.

Don't stack a second change on the same problem without a result from the first; keep everything else going. Never change a check to make it pass.

Every update to me, and `status.md`, opens with the line `RunClockService.py status <run folder>` prints ("Xh Ym of <limit> to delivery"). Run it each time an agent reports. Past the cut, start nothing but delivery, and deliver what has landed. At the limit, stop every running agent that isn't delivering with TaskStop, and deliver. A "Status?" from me is answered with that line and what is left before delivery, in one or two plain sentences.

Before each turn ends, update `status.md`: each task as not started (what it needs), running (which agent or session), in review, merged or dropped (why), the landing queue, and decisions and exceptions.

Protect your own context: read reports and status, not whole diffs or files. If you need detail, send an agent for it.

## 7. Loops

A helper agent that keeps going until its list is done is the default. Use a Ralph loop only when all of these hold:
- the list is long and repetitive, more than about 25 items or several hours;
- its end can be counted;
- it can run in a full session in its own folder.

The plugin's loop runs on the Stop hook of a full session, so helper agents can't use it. Start loop sessions as `pi.md` says. To give one its next brief later, resume it with that brief.

The session starts its loop from its worktree's top folder and stays there:

```bash
bash ~/.claude/plugins/marketplaces/claude-plugins-official/plugins/ralph-loop/scripts/setup-ralph-loop.sh "Read <brief path> and do the next unchecked item." --max-iterations 35 --completion-promise "LIST DONE"
```

- Add `.claude/ralph-loop.local.md` to the repo's `.git/info/exclude` first.
- Keep the prompt short and free of quotes and symbols. The brief holds the instructions.
- Always set a round limit, above the number of items. Longer lists become several loops, one per folder.
- The session writes `<promise>LIST DONE</promise>` only with no box unticked. The plugin doesn't check that, so the reviewer does.

## 8. Review

A reviewer never wrote what it reviews, and gets the brief and the diff, not your opinion. It:
- reads the whole diff and looks for changes the brief didn't ask for, and files outside the owner's list;
- for work that must not change behavior, compares old and new, with a script where it can;
- on a task that shortened comments, lists by script every number, rule word (must, never, only) and name in each block it touched, old against new, and fails any the new block has lost;
- recounts the sub-goal's check, confirms ticked items were really done, and asks whether the change really helps or only satisfies the count;
- reports lines added and removed, and asks what could go with nothing lost. Growth without a reason fails, once per task; the next review takes it as it is;
- fails anything the diff leaves uncalled, adds without a caller, or newly ties to a name in `retired.md`;
- replies pass or fail, the findings with file and line, and what it couldn't verify, in at most ten lines, with the rest in a file.

After the last merge into a piece, one more review covers the pieces together, because branches that each pass can still conflict.

## 9. Land

Work runs at once; landing goes one piece at a time, in an order where each can stand alone. You choose the order. One lander, which wrote none of the work, does the rest and rechecks. Give it this section, the piece and the checks from `goal.md`. It uses my skills: `/ship` to land, which is also what puts it live. It never does their git steps by hand, and on a refusal it stops and reports to you. Start each as its own step from the piece's worktree. If the skills won't run inside an agent, run just those commands yourself and leave the rest to the lander.

- Merge the latest `origin/main` in first.
- Know before landing what goes live by itself. If landing is a release, check its health once and go on. Anything not finished yet gets checked with the next piece, or in the final check.
- If a landed piece breaks something live, the lander reverts it first and reports, and you decide what's next.
- After each piece lands, from the clone run `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py --remove <the piece's worktrees>`. It removes each one and its local branch only when the work is on `origin/main` and nothing is uncommitted, and prints why it kept any other. `/ship` leaves the worktree it stood in, so this step is what removes it.
- After each piece lands, recheck its sub-goals on what landed, and report each number before and now, in at most five lines.
- If a skill it uses watches CI, that's that skill's own step; the lander adds no waiting of its own.
- Other tasks keep running while one lands. Bring the landed work into them when they finish.

## 10. Finish

After the last piece, the lander runs every sub-goal's check on what landed. It also looks at the real thing wherever the check is a stand-in. A sub-goal is done only when its check passes, apart from exceptions, meaning anything left undone, dropped or exempt. You propose an exception with its reason; the lander, which wrote none of the work, accepts or refuses it. You don't overrule a refusal; it becomes more work, or I get told it wasn't met. If one misses, feedback 3 applies.

Then `claude rm` the loop sessions, move anything worth keeping from the run folder into the report, and delete the folder. The lander, not you, runs `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py --sweep` and checks the count: no worktree or branch this run made is left, the run folder is gone, and the last line is `leftovers: 0`. A worktree it prints as kept with unlanded work is an exception like any other: land it, or name it in the report with its reason.

If this run removed a whole product, service or feature, or I said one is retired, add it to `retired.md`. If I was the one who noticed dead code after a run, add the kind it missed to `dead-code.md`, replacing a weaker line.

Add a line to `runs.md`: date, project, goal, what landed, and free space at the start and the end. Keep the newest 15.

Update `lessons.md`: add only what this run showed, with the evidence (what slowed it, what failed more than once, what worked). There is no limit on how many there are or how long one is. Read them all first: when one covers the same thing, add to it, keeping every fact and all the evidence. Delete any this run showed to be wrong, and never one to make room. A lesson this run saw again that is already in `lessons.md` from an earlier run (its line names that run) is a rule now, once the lander, which wrote none of the work, confirms it is the same failure: write it as one short line in section 5's `rules.md` template, replacing or tightening a weaker line so the template stays at 12 lines or fewer, and delete its `lessons.md` line. That is the only way `SKILL.md` grows. Keep `dead-code.md` under 70 lines.

Give the report as `pi.md` says, last of all. In plain words: what changed for each sub-goal with the number before and after, exceptions and why, what couldn't be verified, and how the run went: the most tasks at once, how many reviews failed, how many tasks moved up in effort, total time, lines added and removed, and free disk space before and after with anything kept and why.
