---
name: conventions
description: Bring a repo's files in line with my one standard, the same in every project and every language - a lowercase repository name, code in layer folders grouped by domain, PascalCase code files with one suffix that says what each is, no migrations, only tests that guard something, only comments a stranger would need, other MD files merged into one .agents folder, no code file or class over 500 lines, no shared state two things can overwrite at once, and a README with a logo, one to three sentences and versioned tech badges. It plans every move once, helper agents carry it out until the checker counts zero, a reviewer reads the result, and it lands on main without asking. Use on /conventions, or "clean up the file structure", "make this repo follow my conventions", "purge the tests", "delete the migrations", "clean up the docs"; and read "The standard" before creating, moving or renaming any file, MD files included. "check only" writes the plan and changes nothing.
argument-hint: "[check only]"
---

# conventions

One standard for every repo I own, in any language. This skill moves a repo onto it and keeps going until nothing is left.

A run over more than the repo in hand ("my repos", "my personal repos", "all repos") takes its set from `python3 ~/.claude/skills/conventions/PersonalReposService.py` beside this file (`python` on the PC), which reads `gh repo list bradley-t-t` live less every repo its `NOT_HIS` holds (`tiretracker` belongs to someone else), never from the folders on disk, and prints that set before its first edit. Before the first edit in each repo, `PersonalReposService.py check <owner/repo>` must pass; it refuses a repo outside the set, and only a repo I named myself goes through, as `check --named <owner/repo>`. A repo that lives only on a machine and an org repo are not mine: an org repo is worked only after I approve it, a local-only repo only when I name it.

The session I ran this in does the run, and everything the run makes lives on the Pi. Read `~/.claude/skills/orchestrate/pi.md` first: it says how to work on the Pi from here and where things go. Reading "The standard" needs no run. Running this skill is my request to use helper agents and Ralph loops in this session. Don't ask again. If I said "check only", do steps 1 and 2 without logging, show me the counts and the list, and stop.

## You decide, and you finish

- **Never stop to ask me anything.** Not in a reply, not with a question card, not in the report as an open choice. Every choice in this run is yours: which folders are source, where a file goes, what it's called, whether a test stays, whether the reviewer is right.
- **Decide from the evidence.** Open the files, read what names them, and pick the answer that fits the standard's words. When the standard doesn't settle it, pick the answer that moves the file. Write each decision that wasn't obvious in `decisions.md`, one line with the reason, and don't reopen it.
- **Moving files is the point.** "Something names this path" is a reason to change that something, not a reason to leave the file. The only files that stay are in "What stays as it is".
- **Prove a new place first.** When the standard changes where something goes, it is written as one real path, lands in one repo, and that repo's tree is shown to me in a note before another repo moves; don't wait for an answer.
- **Run to completion.** The run ends when step 3's conditions are all true, the review is answered and the branch has landed. A loop that hits its round limit gets another loop. A worker that fails gets a new worker. Nothing short of something only I can do, like a sign-in, ends a run early; then finish and land everything else first and name that one thing in the report.

## Never wait on a clock

- **No timers, ever.** Never run `sleep`, `time.sleep`, a countdown, a scheduled wake-up or any command whose job is to pass time, for any length, in any language. Never guess how long a worker will take.
- **Wait on the worker itself.** Every worker's last act is to write its report to a done file. After starting workers, run `DoneFileWaitService.mjs` on their done files in the foreground with the longest timeout a command allows. It returns the second the last file appears.

```bash
node ~/.claude/skills/conventions/DoneFileWaitService.mjs <run folder>/done/<round>-1.md <run folder>/done/<round>-2.md
```

- **Use the time first,** and don't end your turn to wait: inside a Ralph loop that starts the next round on top of workers still running. Before calling `DoneFileWaitService.mjs`, do what doesn't touch the workers' files: write the next batch's briefs, search for what names the next paths.
- **If `DoneFileWaitService.mjs` says NOT DONE,** look at that worker. Still working: run `DoneFileWaitService.mjs` again. Stopped without its file: start a new worker with the same brief.

## Roles

Workers are started with `Agent` on `opus` at low effort, and the one reviewer on `opus` at medium. `opus` is always the newest Opus. Pass `model` and `effort` on every start; left out, the agent inherits this session's. Never start a worker above low or the reviewer above medium, whatever this session runs at. Never have more than twenty-four agents running at once, counting every worker and the reviewer; a batch that needs more waits for a done file first.

This session reads the repo, makes the plan, decides, runs the checks and commits. Workers make every change to the repo's files. There are no audit agents: the plan is made once, by you, and the checker says when it's done.

## The standard

### Folders

- **Layers at the top of each source folder:** `components/`, `hooks/`, `models/`, `services/`, `utils/`, `views/`, `constants/`, `context/`. Nothing else at that level except `styles/` and the entry files; `.agents/` is never inside a source folder. A source folder uses the layers it has files for: a server with no screens has no `views/`. Every code file sits under a layer and a domain folder. The code in a `.claude` folder is held to Names, Comments and the 500 lines, on every computer and in every repo. The folders Claude Code looks in stand for the layers, and its settings, its own files and the Markdown it reads keep their names. Rename a file there only with `ClaudeFolderCountService.py rename`, which also changes what names it and leaves a stand-in at the old name.
- **At most 500 lines, in every code file and every class,** tests and scripts included. Code is modular: one file does one job, named for that job, and says what it needs through its imports and arguments. Split by what the parts do, never by line count: no `Part2`, no numbered pieces. A class spread over mixins, extensions, partial files or a parent made only to hold its overflow is still one class; its parts become classes of their own that it calls. What callers use keeps its name and behavior. Joining lines, dropping blank lines or packing code to get under the limit is a break.
- **Domain folders inside each layer:** plural, named for the business thing (`services/<domain>/`, `models/<domain>/`). Kebab-case, or snake_case where the folder name is part of an import (Python, Go, Java, Kotlin, Rust, Dart). One word, like `answers/`, unless it would be unclear.
- **What goes in which layer:**
  - `views/`: a whole screen or page. A piece only one view uses stays in that view's `parts/` or `detail/` folder until a second view needs it.
  - `components/`: a reusable piece of a screen.
  - `services/`: anything that talks to something else or runs a job: a network call, a database, a device, another program, a server route, a background task.
  - `models/`: the shape of a thing and the rules that belong to it.
  - `utils/`: pure helpers that take values and return values.
  - `hooks/`, `context/`: shared state and the code that reads it.
  - `constants/`: fixed values, themes, prompts and other text the code reads.
- **Backend functions:** one per domain, in a folder named `<domain>-service/`, with shared code in `_shared/`.
- **Tests:** in a `__tests__/` folder beside the code they cover, unless the language's test tool requires another place.

### Names

Every repository's name is all lowercase (`sunday`, not `Sunday`), on GitHub and in each clone's `origin`. This session renames a repo that isn't with `gh repo rename`, then fixes everything that names it: clones' remotes on every machine, scripts, jobs, docs and saved state. A site has one address: the canonical tag, sitemap, `robots.txt` and code all name the host that serves the pages, never one that redirects, and the home page names an icon that loads. Google files the icon under the address it is told, so a mismatch leaves search results without one.

Every code file, in every language, is PascalCase and ends in the one suffix for what it is: a Python service is `services/chats/ChatService.py`, not `chats.py`. There is no lowercase group.

| File type | Pattern | Example |
|---|---|---|
| View | `<Thing>View`; only a whole screen ends in `View` | `HomeView` |
| Component | `<Thing>`, `<Thing>Modal`, `<Thing>Skeleton` | `PlantPicker` |
| Model | `<Thing>` | `Tractor` |
| Service | `<Thing>Service` | `ChatService` |
| Helper functions | `<Thing>Utility` | `InstantMathUtility` |
| Fixed values | `<Thing>Constants` | `ThemeConstants` |
| Settings the code reads | `<Thing>Config` | `VoiceConfig` |
| Context | `<Thing>Context` | `ConfirmContext` |
| Hook | `use<Thing>`, under `hooks/`; the one lowercase start, because the framework names it | `usePlantPicker` |
| Test | `<Subject>.test.<ext>`, or the form the test tool requires | `ChatService.test.py` |

- **One suffix per kind.** A file of helper functions is always `Utility`. Never `Helpers`, `Helper`, `Utils` or `Util`.
- **Acronyms are all caps,** wherever they fall in the name: `ElevenTTSService`, `JobCLIService`, `SpeakerIDService`. Never `Tts`, `Cli` or `Id`.
- **One word for one thing.** Files about the same thing start with the same words, spelled and cased the same: `InstantAnswerUtility` and `InstantMathUtility`, not `instantAnswer...` beside `InstantMath...`. Before naming a file, look at its neighbors and at the names already used for that thing elsewhere in the repo.
- **No catch-all names.** No file or folder called `common`, `shared`, `misc`, `general`, `other`, `helpers` or `base`. Name it for what its contents are about; if they're about several things, split the file. `_shared/` in backend functions is the one exception.
- **Start-up files follow the same rules.** `voice_server.py` becomes `VoiceServer.py`, and whatever starts it changes in the same commit. A start-up file may sit at the top of its source folder.
- **Only a name the language or a tool looks up is exempt:** `index`, `main`, `mod`, `lib`, `__init__`, and the like.

### Migrations

Migrations don't exist in my projects. Delete every migration file and folder, any step in code that alters a table at start, and everything that exists only for them: scripts, package scripts, CI steps, config entries, and lines in docs that tell someone to write or run one. Never add one.

Deleting them changes nothing in the database, and this skill never touches a database. Where code built a table in steps, the full shape goes in the one place that creates it.

### Shared state

State is shared when two things can reach it at once: two threads, two async calls with an `await` between a read and its write, two processes, two computers, or a scheduled job and a person. It is a file, a row, a setting, or a variable that outlives one call. State with one writer that never overlaps itself needs no guard, nor does a variable set once at start or an overlap that loses nothing. Anything else is a break when an exact order of events loses, repeats or mixes up something a person would miss.

- **Check and change in one step.** Hold one lock over the read, the decision and the write, or make the write itself refuse when what was read has changed: an exclusive create, an insert that fails on a duplicate, an update that also matches the old value. A guard uses the columns a table already has and never alters it.
- **Claim before the work.** A job that must run once records its claim before it starts, not when it finishes, and a claim whose holder died expires. The other way round, nothing is marked sent, read or done until it is.
- **The guard covers every writer.** A thread lock doesn't stop another process, and a file lock doesn't stop another computer. Swapping a file into place stops a half-written file, not a lost change.
- **Nothing slow or endless under a lock.** It is released on every way out, a cancel and an error included, and two locks are always taken in the same order.

### Tests

A test is anything whose job is to check the code: a test file, a selftest, a replay script, a check built into a module. One stays only when it guards behavior that would actually break. Delete a test that:

- checks nothing that matters: it renders without crashing, asserts on its own mocks, or snapshots markup;
- repeats what another test already covers;
- covers code that's gone or changed past it;
- exists to pin one past mistake, asserting the fix itself and not the behavior, so it only makes sense with the story of that mistake;
- isn't used: no script, CI step or deploy step ever runs it.

A test that a deploy or CI step runs as a gate, and that guards real behavior, stays. If it's named for a bug, a ticket or a date, rename it for what it guards; the name alone is never a reason to delete it.

Delete with a test whatever only it used: fixtures, mocks, helpers, setup files, config, package scripts, dev dependencies and CI steps. When no test survives, the whole test setup goes.

### Comments

A comment stays only if deleting it would make the next person make a mistake or waste time. It says why, never what.

**Keep, in one or two lines:**

- why the code does it this way, when the code can't show it: `Retry once: the first request after waking is dropped.`
- a warning about what breaks if it's changed: `Order matters: the mic closes before the speaker opens.`
- a workaround with its cause and when it can go;
- a unit, a limit or an outside rule that isn't obvious: `Seconds, not milliseconds.`
- what a function other files call takes, returns and does on failure;

**Delete:**

- a comment that restates the code below it;
- the story of a change or a chat: what was fixed, added, renamed or moved, who asked, dates, ticket numbers, "as requested", "updated version";
- an order with no reason: "make sure", "remember to", "do not change this", "IMPORTANT";
- dividers, section banners, commented-out code, and a to-do with no trigger for when it gets done.

**Written by no one, about no one:**

- No "he", "his", "him", "she", "I", "me", "my", "we", "our" or "us". No names: not mine, not the assistant's as the author.
- Never narrate a person or the writer: not "when Trent taps", "I added this" or "we retry here". Name the role or the thing and state the fact: "on tap", "the listener hears filler", "Retries once."
- A product the code calls is not a person. "Runs the Claude CLI" is fine.

A comment that fails gets rewritten when it holds a reason worth keeping, and deleted when it doesn't. Never change code in a comment pass. Comments inside text the program reads or sends, such as a prompt, are not comments and stay as they are.

### MD files

The only MD files in a repo are `README.md` at the top and the files in `.agents/`, open source or not. No exception is ever added here or in a repo's `keep`; one comes only from my own words naming the file. Every file in `.agents/` instructs an agent working in the repo, the way a senior engineer briefs another: imperative, specific, short, with only the context the instruction needs. There is no other kind: no changelog, plan, notes or guide for people.

- **README:** every repo has one `README.md`, at the top, for people: in a personal repo its logo, then a `# Name` heading, one to three sentences on what it is and what it's used for, then a row of badges for the tech stack, and nothing else. The logo is `.github/logo.svg`, transparent, in one set of colors that reads on GitHub's light and dark grounds, shown by its raw address on `main`, or by its relative path in a private repo. A repo without one gets one drawn, from the product's own icon when it has one, and scored against the redesign skill's "Review a design" bar by a reviewer that did not draw it. Each badge has an icon and a version, read live from the file that sets it with a shields.io `dynamic` badge where that file is public, so it can't go stale. A private repo's badge is fixed, and its version must be in one of the repo's files. `bradley-t-t/syntax` is the model.
- **Open source:** a repo I open to contributors also has a `LICENSE` with no extension and, in `.github/`, issue forms in YAML. How to contribute and report a security problem is a section of a file in `.agents/`: no `CONTRIBUTING.md`, `SECURITY.md` or pull request template. Setup steps are run on a clean clone first.
- **One place:** `.agents/` at the top of the repo, beside the source folders and never inside one, lowercase, flat: `taylorurl-com/.agents/Project.md`, not `taylorurl-com/src/.agents/Project.md`. No `CLAUDE.md` or `AGENTS.md` sits at the repo top. A package, app or mod that ships the repo top leaves `.agents/` out.
- **One file per topic,** PascalCase like code and named for the topic: `Deploy.md`, `Voice.md`. `Project.md` holds what every task needs, and one line per other file saying when to read it.
- **Consolidate.** Files on one topic merge. A fact is stated once, in the file whose topic it is. A file under ten lines folds into its nearest topic.
- **Under 150 lines each.** A line added means a weaker one cut.
- **Keep** what to do and never do here, with the reason when it isn't obvious; the commands that build, run, check and deploy; where a thing lives when its name doesn't say; what breaks if it's changed.
- **Delete** what the code, the folder tree or a package file already shows; history and status (changelogs, plans, to-dos, dates); material for people outside the README (introductions, pitches, badges, images, emoji, HTML, thanks); filler and emphasis ("please note", "this document describes", "IMPORTANT", a rule said twice); and anything naming a file, command or behavior that's gone.
- The Comments rules on people and stories apply to every line. Rewrite a line that holds an instruction worth keeping, delete the rest, and delete a file left with nothing.

### What stays as it is

Only these, and only with proof written under `keepWhy` in the repo's `.conventions/conventions.json`:

- **A name the language, a framework or a tool requires.** `__init__.py`, `index.ts` in a function folder, `Package.swift` with its `Sources/<Module>` folders, a router's `page.tsx`, a project bundle like `Sunday.xcodeproj`. The standard covers everything else.
- **A path something outside this repo reaches**, where this repo can't change that thing in the same commit: a public URL people use, a path another repo or a skill reads, a job defined somewhere this repo doesn't hold.
- **Code that isn't mine:** vendored libraries and generated output.
- **A length, by its own proof.** `keep` pins a path, not a length. A file may pass 500 lines only when it isn't mine, is generated, or is loaded whole by a tool that can't read a second file, with that proof for it or its folder under `longWhy`.
- **Text a program reads or serves:** a prompt, a rulebook a job loads or a license is a plain text file, never MD; prompts sit under `constants/` as `.txt`. The one MD file outside the rule is `profile/README.md` in `TaylorURL/.github`, which GitHub draws the organization's page from.

Everything else moves. A deploy script, an install script, a service file, CI, host config or a doc in this repo that names a path is not a pin: it changes in the same commit as the move. Where a script installs files on another machine, change the script and the files it installs so the next deploy puts the new layout in place and clears the old one. Don't run the deploy.

## 1. Get set up

Check the disk first: `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py` prints free space and ends with `leftovers: N`, the worktrees, scratch and run folders earlier runs left that can lose nothing. If N isn't 0, run it with `--sweep`. Never make a worktree with under 5 GB free; on `LOW DISK`, free space first and say so in the report. Then work on a new branch off fresh `origin/main` in its own worktree, named `chore/conventions`. If this session already made one for this run, keep using it.

The run folder is `~/runs/conventions/<project>/`, and the clone and worktree go where `pi.md` says. If it already holds a `checklist.md` with open boxes, this is a resume: read it and `decisions.md`, reopen every box marked "held", and go on from step 2 for whatever the checklist doesn't cover. Read `lessons.md` beside this file and apply every line. Then read the release results, which live on the Pi alone: `ssh sunday 'cat ~/.claude/skills/conventions/pending.md'`, quoted so this machine's `~` isn't put in its place (a session on the Pi reads the file directly). No other machine keeps a `pending.md`, so one found beside this file is stale: fold any line it holds into the Pi's copy, then delete it. A line that carries a release result is news from an earlier run. A failure becomes a lesson, and the line is deleted from the Pi's copy either way.

Decide the source folders: every folder that holds the product's code, in any language. Folders of deploy scripts, ops scripts, docs and design files aren't source. The counter finds a code folder the list leaves out and counts it as a break; which folder names aren't source is set in the checker, never in a repo. Write the list at the top of `checklist.md`.

Write `.conventions/conventions.json`, or bring the one that's there up to date. It is committed with the work, and it's what the counter and `/ship` read from then on:

```json
{
  "src": ["every folder that holds the product's code"], "entry": ["each start-up file, by the name it will have after its rename"],
  "acronyms": ["TTS"], "names": ["my first name", "my last name"],
  "keep": ["vendored and generated folders"],
  "keepWhy": { "a kept path": "the proof it must stay" }, "longWhy": { "a path": "the proof it can't be split" }
}
```

- `acronyms`: every acronym this project's names use that isn't a common one.
- `names`: people that comments must not mention. Not product names. `business`: the business's exact public name, allowed in the README when it holds one of them.
- `longWhy`: only what "A length, by its own proof" covers. `keep`: nothing but what "What stays as it is" covers. Start-up files don't go in it; they get renamed like everything else.

Run the counter and keep the number as the starting count. `--record run` is for this first count only; every later count leaves it off:

```bash
node ~/.claude/skills/conventions/CheckerRunService.mjs <worktree> --record run
```

It counts the hard breaks: a code file, a page's own script, or a class counted with its Swift extensions and any parent only it uses, over 500 lines, a code folder missing from `src`, a repository name with a capital in it, a site address that redirects or differs between files, a live home page with no working icon, migrations, code files under no layer, any code file not in PascalCase, acronyms not in all caps, helper files not ending in `Utility`, catch-all names, folder case, misplaced or misnamed tests, hooks outside `hooks/`, files whose suffix names a layer they aren't in, comment lines that name a person or the writer, tell the story of a change, give an order with no reason, or draw a divider, and MD files outside the top `.agents/` folder (an `.agents/` folder anywhere else counts at every landing), misnamed, over 150 lines, or holding a line with a person, history, filler or decoration in it, and a README that is missing, isn't the shape above, has no logo in a personal repo, or has a badge whose version is gone. If it prints `NO SOURCE FOLDER CHECKED`, its count means nothing: fix `src`. It can't judge which layer or domain a file belongs to, whether files about the same thing share the same words, whether a comment only restates the code, whether a test is worth keeping, or whether an MD line is true, needed and said once. You do that in the plan.

**Then ask what is left to read.** Before anything changes, `CheckerRunService.mjs <worktree> --todo --run <run folder>` compares the repo with `.conventions/log.json`, which holds what the last run read and what each verdict rested on, and lists each file to read with the rules to judge it by. It keeps the list as `todo.json` in the run folder, and a resumed run prints that list again.

- **Nothing to read and `violations: 0`:** delete the run folder and the worktree, say so in one line, and stop. The run is over.
- **Something to read:** the run covers those files, the counter's breaks and nothing else. A file the list leaves out was read and hasn't changed, so never open it to judge it again. The standing choices are under `decisions` in `.conventions/logbook.json`; don't reopen one unless its file is on the list.
- **Exit code 4:** a rule's words changed. Read the lines it prints and run the command it names on the Mac mini, then copy `rules.json` to the Pi. "Meaning" is a change that could make a file that passed now fail; anything else is "wording".

Find the strongest proof the repo still works without running tests or deploys: build, lint, typecheck, compile, a syntax check of every script, and an import of each entry point. Write the commands at the top of `checklist.md`, each with the build lock from `pi.md`. These are the round check.

## 2. Plan once

Read what the list names yourself, one time, adding each path to `judged.txt` in the run folder once it is judged by every rule listed for it, and write the whole plan to `checklist.md`: one box for every change, with the exact paths and the files that change with it.

```
- [ ] move server/chats.py -> server/services/chats/ChatService.py (flat file; a service) also update: deploy/deploy-server.sh
```

The plan covers, in this order:

1. **Shared state:** in the listed files, find every place the code writes a file, a row, a setting or a long-lived variable, through a helper or a program it starts too, and read each writer in full. The states already known are in `.conventions/log.json`: a write to one of them is one more writer of it, under the same name. List them in `shared-state.md` in the run folder, one line per guard needed: `<state> | <every writer as full/path:line, separated by commas, nothing else> | <what can overlap> | <guard, or why none is needed, file:line> | guarded, one writer, harmless or open`. End it with `open: N`. Each open line is a box here naming the exact guard, the lines it goes on, the order of events that proves it and what a person would lose.
2. **Migrations:** every file, folder and in-code step to delete, and what existed only for them.
3. **Tests:** every test judged by the standard, each one marked delete, keep or rename, with what goes with the deleted ones.
4. **Moves and renames:** every line the checker printed, plus what it can't see: files about the same thing whose names don't start with the same words, an acronym the checker's list doesn't know, a file in the wrong layer or domain, a screen under `components/`, a piece one view uses sitting in `components/`. Give each file its exact new path, and pick names so files that import each other still can in this language.
5. **Folder renames,** deepest folder first, then **splits:** one box per file over 500 lines, naming each new file, what moves into it and what still imports it.
6. **MD files:** every one read to the end. One box per file in `.agents/` after the merge, naming the files that merge into it and what each contributes; one box per file deleted outright; one for the README. Check each path and command a kept line names still exists.
7. **Comments,** last, so the line numbers hold: one box per file the checker flagged, and one box per source folder for a read of every other comment in it against the standard.

For every path that moves, search the repo for what names it and list those files under "also update". For a path you leave, add it to `keep` with its proof under `keepWhy`.

Shared state's writers aside, don't read every file to the end. Read enough of each to know what it is: its name, its imports, what it exports and what it writes. In a large repo, go one source folder at a time and write its boxes before reading the next. Don't re-plan from scratch later; add a box only when a round or the review turns one up.

## 3. Fix in a loop

Add `.claude/ralph-loop.local.md` to the exclude file in the repo's shared git folder (`git rev-parse --git-common-dir`), then start the loop from the worktree's top folder and stay there:

```bash
bash ~/.claude/plugins/marketplaces/claude-plugins-official/plugins/ralph-loop/scripts/setup-ralph-loop.sh "Read the conventions checklist for this repo and do the next round" --max-iterations <rounds> --completion-promise "CONVENTIONS MET"
```

Set `<rounds>` to the number of boxes divided by eight, plus ten, and never above 60. If a loop ends at its limit with work left, start the next one at once.

The loop is done, and `<promise>CONVENTIONS MET</promise>` is written, only when all of these are true at once:

- the checker ran on every source folder and prints `violations: 0`;
- no box is open, and `shared-state.md` ends with `open: 0`;
- the round check passes.

Each round:

1. Take the next open boxes that belong together, one folder or one domain, about eight at most.
2. Hand the batch to workers (`Agent`, `model: opus`, `effort: low`). Low effort only works on exact items, so each brief gives the worktree's full path, the boxes word for word with both paths and their "also update" files, the worker's own done file (`<run folder>/done/<round>-<n>.md`, a new name every time), and step 3's worker rules copied word for word rather than written from memory, with that worker's own scratch folder named in them: `<run folder>/tmp/<ID>/`, under an `<ID>` no other worker is given. Deletions whose files nothing else imports go to several workers at once, each owning its own files. Moves and renames go to one worker at a time, because they rewrite imports across the repo.
3. The worker's rules, in every brief:
   - Move with `git mv`. A rename that only changes case takes two steps, so it works on a Mac too: to a temporary name, then to the real one.
   - Fix every place that names the old path: imports, lazy imports, path aliases, package files the language needs in a new folder, config, CI, deploy and install scripts, service files, docs. Search for the old name afterward; nothing may be left.
   - Touch only what the boxes name and the lines that point at them. Commit nothing, run no tests and no deploys.
   - A shared-state box is proved by a throwaway script in your scratch folder that runs the repo's own code on made-up data and forces the overlap: it shows the loss before the guard and none after. It never touches live state, a device or a service.
   - Helper scripts go in the scratch folder this brief names for you, `<run folder>/tmp/<ID>/`, which is yours alone and is never shared with another worker, at most 1 GB, never a copy of the repo or of installed packages, and you delete that folder before writing your done file.
   - Last of all, write your report to the done file named in the brief, at most five lines: done of total, what's blocked and why. Write it even when something is blocked. Nothing else tells the session you've finished.
4. Wait for the workers with `DoneFileWaitService.mjs`, as "Never wait on a clock" says, and read their done files. Search for each old name yourself, then run the round check. A small miss goes back to the same worker with `SendMessage`; a second miss goes to a new worker with the findings. Don't make the edits yourself.
5. Never write or run tests here. A comment or MD box goes to a worker with its section of the standard word for word and the checker's lines for that file. Boxes on different files go to several workers at once. Afterward, check a comment diff touches comment lines only, and that an MD merge dropped no instruction the plan kept.
6. Commit with a plain subject and tick the boxes, one line each on what was done. After a folder rename, rewrite the paths in the boxes still open.
7. When no box is open, run the checker. Anything it still prints becomes new boxes, and the loop goes on.

A box is never left "held". If a worker reports one blocked, read why and decide: give it a better target, split it, or, only with proof that fits "What stays as it is", close it by adding the path to `keep` with its proof under `keepWhy`. When workers make the same miss twice, the brief is wrong, not the workers: add a line to the worker's rules for every later brief, and note it for `lessons.md`. Never change the checker or the standard to make a count pass, and never add a path to `keep` that "What stays as it is" doesn't cover.

## 4. One review

After the loop, start one reviewer (`Agent`, `model: opus`, `effort: medium`). Give it the worktree's path, this file's path, the branch's diff against `origin/main` and a done file to write its findings to, not your opinion. It changes nothing in the repo. Wait for it with `DoneFileWaitService.mjs`. It reads the diff, the files under `due` and `sample` in `todo.json`, writes at most ten lines with file and line, and looks for:

- anything that still names an old path, in code, scripts, config or docs;
- an import, a deploy step or an install step the moves would break;
- a moved or split file whose new layer, domain or name breaks the standard's own words, a class cut into mixins or pieces that only make sense together, and any line a split changed rather than moved;
- names that don't match their neighbors: mixed case, two suffixes for one kind of file, an acronym not in all caps;
- a deleted test that guarded real behavior;
- a comment that names a person or the writer, tells a story, or restates the code, and a comment pass that changed code;
- an MD line that isn't an instruction or its needed context, repeats another, or names something gone, and an instruction the merge lost;
- shared state: its own search of the listed files for writes that `shared-state.md` leaves out, and every line not marked open that an overlap could still break;
- every path this run added to `keep`: does its proof hold?
- the spot-check files, by every rule: the log says they pass, so a break in one is a mistake in the log.

Answer each finding once. Something broken is a new box. A finding about where a file belongs or what it's called is yours to accept or turn down by the standard's words; write the decision in `decisions.md`. A break in a spot-check file is also taken back with `CheckerRunService.mjs <worktree> --miss <rule> <path> "<what was missed>"`, whoever finds it and whenever: one miss puts the file back on the list, a second for the same rule puts every file back for that rule. Every accepted finding becomes a box: a worker fixes it, and the counter and the round check prove it. There is no second review and no second opinion on a decision.

## 5. Land and report

If the app has a preview, load it before landing and confirm the main screens open with a clean console, since a missed lazy import only fails in the browser.

Record the run last, before landing: `CheckerRunService.mjs <worktree> --log <run folder>`, and commit `.conventions/`. It takes the log from `todo.json`, `judged.txt`, `shared-state.md` and `decisions.md`, whose lines read `<path or subject>: <reason>`, and refuses while a break is counted. Whatever it prints as `not read` is read now and added to `judged.txt`, which it empties, then it runs again. Never edit `log.json` by hand; the check refuses it.

Run `/ship` to land the branch on `main`. That is the release: where the repo serves a site, it goes live.

If moves changed what a deploy installs, say so in the report, and add a line to the Pi's `~/.claude/skills/conventions/pending.md` (on the Pi, as `pi.md` says how), never to a copy on this machine: the repo, the date, the pull request, and what changed. After `/ship` reports, write whether it went live clean on that line, in the same file. The next run reads it. Once the branch has landed, delete the run folder, then from the clone run `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py --remove <worktree>`: `/ship` leaves the worktree it stood in, and this removes it and its local branch once the work is on `origin/main`. The run isn't over until `python3 ~/.claude/skills/orchestrate/DiskSpaceService.py` ends with `leftovers: 0`.

Give the report as `pi.md` says, last of all, in plain words, with nothing left for me to choose: the checker count before and after, files moved, renamed and deleted, shared state listed and guarded with what each overlap would have lost, tests deleted and tests kept with the reason each one stayed, migrations deleted, comments rewritten and deleted, MD files before and after with lines cut, what's pinned with its proof, what the reviewer found and what you did about each, the decisions you made, how many loop rounds it took, what couldn't be verified, free disk space before and after, and the skill's sizes from step 6.

## 6. Keep the skill lean

Every run ends by tending the skill itself, so it learns without growing.

- **Lessons.** `lessons.md` beside this file holds one thing a run showed in each lesson, with what to do about it and the evidence, in as many words as it needs and with no limit on how many there are. Add what this run showed: a miss workers repeated, a finding the reviewer made, a failed release from the Pi's `pending.md`. Read them all first: when one covers the same thing, add to it, keeping every fact and all the evidence. Delete one this run showed to be wrong or a rule now covers, never one to make room.
- **Lessons graduate.** A lesson the counter could check, seen in two runs, becomes a rule in the checker, which lives in `TaylorURL/.github` under `ship/services/conventions/` and which `CheckerRunService.mjs` here fetches: land it there with `/ship`, in its `RULES` list, once it counts 0 on every repo. Then delete the lesson, and cut from this file any sentence the rule now enforces. Add a rule only here, at the end of a run, and never one that makes a count easier to pass.
- **The log is corrected.** `--miss` counts per rule across repos. When it says a rule was missed in two repos, make that rule plainer here and mark it "meaning", so every repo is read for it again. Any other edit to the standard is marked the same day with `CheckerRunService.mjs --rule <rule> wording|meaning`.
- **Rules retire.** The counter prints `quiet for N records` for a rule that hasn't fired in ten counts. Remove it only when what it guards can no longer happen, or another rule covers it. A rule that is quiet because the standard is being followed stays.
- **This file stays under 300 lines.** A line added means a weaker line merged or cut. Read it once for rules that repeat each other, orders with no reason, and stories of how a rule came about, and fix what you find. Report the sizes the first count printed, and what you added, graduated, retired and cut.
