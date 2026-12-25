# Dead code

For measurers, workers and reviewers. The aim is code where everything left has a reason to be there. Counts from `DeadCodeService.py` are only a stand-in for that: it finds leads, misses code that only dead code calls, and can't see use outside the repo.

## 1. Find

List the **entry points** first: what starts by itself or from outside. Main files, routes, command lines, hooks, scheduled jobs, services, deploy lists, installers, package exports, public APIs. Whatever can't be reached from one is a lead. Run `python3 ~/.claude/skills/orchestrate/DeadCodeService.py <repo> --list`, then look for:
- **Uncalled:** functions, classes, files, routes, styles, assets and packages nothing uses, and things used only by each other or only by tests.
- **Retired:** anything serving a product, service, machine, client or feature that's gone. Beyond `retired.md`, look for archived repos, hosts that don't answer, and features with no way in.
- **Can't happen:** branches a setting or caller never triggers, flags that are always the same, fallbacks for versions no longer run, code after a return.
- **Left behind:** commented-out code, unused settings, parameters and imports, finished migrations, docs for what's gone.

## 2. Prove

Check each lead all five ways. Write the evidence beside it.
1. **Names:** every use in the repo, whole words, every spelling (snake, camel, capital, dashed).
2. **Hidden uses:** names built from strings, lookups by name, imports by path, decorators, templates, HTML, JSON, framework rules, serialized data.
3. **Outside:** other repos, deploy lists, cron, services, LaunchAgents, copied scripts, database jobs, other machines, users of a published package.
4. **History:** `git log -S<name>` for why it came, and what removed its last caller. Added recently with no caller may be unfinished work, not dead.
5. **Running:** logs, where there are any. No log lines isn't proof by itself; yearly jobs, error paths and recovery code are quiet.

Then one verdict:
- **Dead:** all five came back empty, and you can say what made it dead. Delete.
- **Live, old name:** it runs but is named for something retired. Rename, never delete.
- **History:** a changelog, a licence, a quote, test data that needs the name. Keep.
- **Unsure:** keep, and write what evidence would settle it. Never delete on "probably".

Never delete on low use alone. Error handling, backups, security checks and recovery are live even if they haven't run. Removing stored data, a database table or a public API isn't code cleanup: list it for me.

A different agent from the finder confirms every Dead and History verdict, trying to prove it's alive.

## 3. Remove

- **Whole thing, top down:** the way in first, then what only it called, then its settings, packages, assets, styles, jobs, tests and docs. Half a removal is worse than none.
- **One thing per commit,** so it can be brought back alone. Nothing else in that commit.
- **Really delete.** No commenting out, `_unused` names, empty stubs or "removed" notes. Git remembers.
- **Run the scan again after each thing,** since one removal leaves others without a caller. Stop when a pass finds nothing new.
- **Copies on machines** are a separate step after the code lands and runs: list the file, job or service, confirm nothing live reads it, then remove it.

**Renaming live code with an old name** is its own piece, after removals. Map every place the name lives, in every repo and machine, and stored files and settings. Make readers accept both names, land that everywhere, move the writers and stored files, then remove the old name. One repo at a time, working at every step. If one of those places is out of bounds, list the rename for me instead.

## 4. Check

A reviewer who neither found nor removed it confirms:
- each deletion's evidence, by searching again;
- the build or syntax check passes, every entry point still resolves, and deploy lists name only files that exist;
- nothing the diff removed was the last user of something still there;
- the scan's count before and after, and a verdict for every lead left.

After it lands, the lander reads the logs once for missing names, files, modules, routes or settings. If one traces to a deletion, revert that commit and write the missed kind of use into `lessons.md`.
