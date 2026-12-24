# Ship

Land the branch in this worktree on `main` and prove it is live.

Every repo has one long-lived branch, `main`. What is on `main` is the release, and where the repo serves a site, a merge deploys it. There is no `develop`, no version bump and no release pull request. Anyone landing work follows this file: a session on any machine, and every routine on the Pi.

No AI attribution anywhere: no `Co-Authored-By` naming a model or a vendor, no "Generated with" line, in a commit, a pull request or a comment. Write as the human author. The check refuses it.

## Before anything

Read `lessons.md` beside this file and apply every line.

Stop and say which, when any of these is true. Never route around one.

- The branch is `main`.
- The tree holds changes you cannot account for. Read `git status` and `git diff` first.
- The worktree belongs to another session.
- `git diff --check` finds conflict markers.
- The profile's `github.elsewhere` names a build repository for this repo and `main` does not already hold the build repository's `main`. Read the build repository here, before anything lands, never at step 9's push: `gh api repos/<build>/commits/main --jq .sha`, then `gh api repos/<this repo>/compare/<that sha>...main --jq .status`, which must print `identical` or `ahead`. Anything else, a `404` included, means the build repository carries commits `main` lacks: collect them onto `main` in a pull request of their own first, then land this branch behind it. A merge made ahead of them cannot be pushed across in step 9 at all, so it sits on `main` while the site goes on serving the older build, and the only way out is the collecting pull request this check asks for before the merge instead of after it.

When `git cherry origin/main HEAD` shows no `+` and the tree is clean, the work is already on `main`. Say so, skip to step 7 with the newest commit on `origin/main`, and report whether it is live.

## The run

**1. Read what is changing.** `git status --porcelain` and `git diff`, staged and not. The subject line comes from this, not from the conversation. Then run `node ~/.claude/skills/conventions/check.mjs <root> --changed origin/main --record gate` and fix what it prints until it reads `violations: 0`. Nothing lands above 0: step 5's `check` runs the same count and refuses the pull request, so this run only finds it sooner, and a machine without the checker still meets it there. A public repo with no `conventions/conventions.json` is refused too: run `/conventions` on it first. A private one passes uncounted.

**2. Commit.** One commit, everything staged. The subject is one line, imperative, sentence case, in the project's own terms: `Put the hero's entrance back and let the tag settle first`. No prefix, no emoji, no trailer.

**3. Push under a name nobody else holds.** `git fetch origin`. If `origin/<branch>` exists and is not an ancestor of `HEAD`, rename this branch with the short SHA on the end, and say so. Never force over what is there.

**4. Open the pull request into `main`.** The title is the subject. The body says what changed and why, in prose. Never read the number off the create's tail: `gh pr create` and `gh pr view` can print `gh event listen` hints with the pull request URL missing or buried above a short tail, so read it back with `gh pr view <branch> --json number,url,state` and pick the JSON out of the output rather than parsing all of stdout. A run that parsed the tail instead nearly opened a second pull request for the same branch.

**5. Wait for `check`.** It refuses attribution, refuses a break of the file conventions (`ship:conventions`), refuses a merge that puts a file back the way it was before a recent commit on main (`ship:undone`), runs format, lint, typecheck, tests and the build, and loads the built site in Chrome. A `ship:undone` failure means the branch carries an old tree: build it again on `origin/main` with a rebase or `git merge --squash`, never `git reset --soft` onto a main that moved, or, when the undo is meant, name the commit it undoes in a commit message and push. A `ship:conventions` failure lists each break and its fix: fix the files, and never add a path to `keep` to pass. Step 8's `revert-<sha>` branch is let through while it only puts files back as `main` had them, so keep that name.

`gh pr checks <n> --watch` is a view of it and never the proof. It says "no checks reported" for the first minute of a pull request, exits 0 on other checks such as Vercel's while `check` is not listed yet, and piped into `tail` reports `tail`'s status rather than the run's. `--required` is emptier still: this account's plan serves branch protection to nobody, so no check is marked required on any of these repos, and `gh pr checks <n> --watch --required` prints `no required checks reported on the '<branch>' branch` and returns within a second having watched nothing at all, whatever `check` is doing - its status says nothing about the run, so neither a bare call that looks finished nor the exit code behind it is evidence. Nothing is required means nothing stops the merge either, so every wait here is the run's own. Prove `check` by its own run, and read the conclusion back:

```bash
gh run list --commit $(git rev-parse HEAD) --event pull_request \
  --workflow ci.yml --json databaseId --jq '.[0].databaseId'   # <id>; every repo carries ci.yml
gh run watch <id> --exit-status
gh run view <id> --json conclusion --jq .conclusion            # must print success
```

`ci.yml` is on every repo but it is not the whole gate on all of them: a pull request here carries CI, Python, Routines and Systems, four runs on one head, and a run that watches the `ci.yml` id alone merges while another is still going or already red. So list the head's runs again without `--workflow`, `--json databaseId,name`, and watch every id it returns before step 6.

Nothing listed a minute after the push is usually a head that cannot merge rather than a lag: read `gh pr view <n> --json mergeable,mergeStateStatus` and rebase a `CONFLICTING` head on `origin/main`. Close and reopen only when a minute still lists no run; reopening a listed run cancels it. A failure is work to do: read `gh run view <id> --log-failed`, fix the cause in the branch, push again. Never merge past a red check and never edit the workflow to make it pass. A check you add that builds the rows it feeds a module encodes the same assumption as the code, so the two agreeing proves nothing: build the fixture out of what the real reader returns, or run the module against the live data, before calling it proved.

**6. Squash merge.** `gh pr merge <n> --squash --delete-branch`. If it is refused as behind, `gh pr update-branch <n>`, then wait for `check` again, because the tree that passed is not the tree that would land.

Read the merge message before it lands. On a pull request the attribution rule reads the branch's commits and the opener; on the push it reads the merge commit's whole message, body included, so a body nothing checked on the pull request can still refuse there. What it refuses is a sign-off and not a subject: a `Co-Authored-By` or session trailer, a "generated with" or "written by" phrase, the link or address a tool signs with (`https://claude.ai/...`, `<...@anthropic.com>`), and a robot mark. Naming a vendor or its site in prose lands - it was refused until 2026-12-10, when the two bare site names in `attribution.sh` were anchored on those shapes, and `main` carries one permanently red run from before that.

**7. Prove it is live.** The merge starts a run on the merge commit that waits for the host's production deployment of that commit and loads the address a visitor uses.

```bash
gh pr view <n> --json mergeCommit --jq .mergeCommit.oid          # <sha>
gh run list --commit <sha> --event push --json databaseId        # <id>
gh run watch <id> --exit-status
```

Green means it is live. A repo that deploys nowhere passes at once, and `main` moving is its whole release. A repo that *does* serve a site but records no deployment on GitHub passes at once too, which proves nothing: there Ship Watch loads the repo's website field directly after the green run - unless `sites.ignore_hosts` in `jobs.json` says that host is not ours, or another repo already records deployments for it and files one `tooling` ticket when it does not answer, so check that ticket before calling such a release proved. Where `github.elsewhere` names a build repository, Ship Watch loads nothing for that repo, because the address a visitor uses answers from the build repository's own deploy and would load green off the build before this one: such a release is proved only once step 9 has gone through and the live reading names the merge commit - for `TaylorURL/tiretracker` that reading is `curl -s https://www.tiretracker.app/api/version`.

For `bradley-t-t/sunday` that green is not the release either, and `routine-install.sh` is not the path: a file under `ops/` reaches the Pi through the voice autodeploy, so never hand-copy one - prove it by the live file's sha256 against `git show origin/main:ops/<file>` and the autodeploy's next clean status line. A change under `server/` is proved only once `~/routine-logs/voice-autodeploy.log` shows `deployed <sha>` and then `judged replay passed for <sha>`, with `voice-replay.failed` absent; the run above goes green about 75 seconds before that replay runs, so wait for it with this one command, which ends on the passing line, on the failure marker or at ten minutes, and never with `tail -F`, which never ends (off the Pi, run it through `ssh sunday`): `for i in $(seq 1 120); do [ -e ~/routine-logs/voice-replay.failed ] && { echo 'the judged replay failed'; exit 1; }; grep -qE "judged replay passed( on its retry)? for <sha>" ~/routine-logs/voice-autodeploy.log && { echo live; exit 0; }; sleep 5; done; echo 'not proved after ten minutes'; exit 1`

For `bradley-t-t/intelligence` the run prints "This repo deploys nowhere", and that green is not the release. Its merge installs the files `error-reporting/constants/routines/installed.tsv` maps onto Sunday, so the install is the live check: on Sunday, off the merged `main`, run `ROUTINE_INSTALL_FETCH_EVERY=0 routine-install.sh install` and then `routine-install.sh check`, and report the installer checkout's commit beside the merge commit. The forced fetch is what makes it a reading: inside a 300-second window the installer skips its own fetch and exits 0 having installed nothing.

**8. If that run is red,** read which kind it was: `gh run view <id> --log-failed | grep '::error title=ship:'`.

- `ship:smoke`: the live site is broken. Undo it now. Cut `revert-<first 7 of sha>` from `origin/main`, `git revert --no-edit <sha>`, and take it through steps 3 to 7. If that branch already exists on origin, the Pi got there first: watch its pull request instead. Report what broke.
- `ship:deploy`: the host failed to build it, so the previous build is still live. There is nothing to undo. Fix it on a new branch.

**9. Where the profile's `github.elsewhere` names a build repository for this repo,** push the release to it: `git push upstream origin/main:main`, a fast-forward only. Never force it. A refusal here means the check before anything was skipped and the merge has already landed ahead of the build: stop, say which commits arrived on the other side, and collect them onto `main` in their own pull request, which puts this release out with them. Then read the live address for the merge commit: the push across is what deploys, and the green run on the merge commit was never that proof. Ship Watch compares each such pair every five minutes and opens one `tooling` ticket when main has not reached the build repository an hour after its newest merge, then closes it once it has.

**10. Clean up.** Fast-forward the primary checkout's `main`. Remove this worktree unless the run is standing in it; then name it and leave it for the janitor.

**11. Report.** One plain sentence: what is live, at which address, at which commit. Or where it stopped and what is not live because of it. "Merged" is never written as a success for a repo with a site.

## Hidden work

"Ship it hidden" means the change goes live switched off. The switch is a line in `flags.json` at the repo top, `"<name>": false`, which the code reads before showing the feature. Create the file on first use. "Turn on <name>" is a one-line change to that file, shipped the same way. When a feature has been on for a release, delete its flag and the branch of code behind it.

## Undoing a release by hand

"Roll back" means step 8's revert for the commit named, or the newest on `main`.

## What this run learned

Something the next run should know goes to the nightly review, not into this file: `ssh sunday "~/bin/tickets issue create --label ship --title '<one line>' --body '<the evidence>'"` (drop the `ssh` on the Pi). The review turns it into a lesson or a rule, or closes it.
