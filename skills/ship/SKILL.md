---
name: ship
description: Land the branch in the current worktree on main and prove it is live - one commit, one squash pull request behind the shared check, the merge is the release, and a red live check is undone. The only release skill. Use on /ship, or "ship this", "land this", "push it live", "release this", "go live", "deploy", "commit this", "is this live", "roll back", "ship it hidden", "turn on" and a flag's name.
argument-hint: "[a subject line for the squash commit]"
---

# ship

The procedure is not in this file. It is one file every machine and every Pi routine follows, kept in `bradley-t-t/intelligence`, so a fix to it reaches all of them at once. Read both files fresh on every run, then do exactly what they say:

```bash
mkdir -p "$HOME/.claude/skills/ship"
U=https://raw.githubusercontent.com/bradley-t-t/intelligence/main/error-reporting/services/ship
for f in SHIP.md lessons.md; do { gh api "repos/bradley-t-t/intelligence/contents/error-reporting/services/ship/${f%.md}.txt" -H "Accept: application/vnd.github.raw" || curl -fsSL "$U/${f%.md}.txt"; } > "$HOME/.claude/skills/ship/$f.new" && mv "$HOME/.claude/skills/ship/$f.new" "$HOME/.claude/skills/ship/$f"; cat "$HOME/.claude/skills/ship/$f"; done
```

If GitHub cannot be reached, the copies beside this file from the last run stand; say they may be stale.

An argument is the subject line for step 2. With none, write it from the diff.

Never edit `SHIP.md` or `lessons.md` here: they are overwritten on the next run. What a run learned goes where `SHIP.md` says, as a `ship` issue, and the nightly review decides what changes.
