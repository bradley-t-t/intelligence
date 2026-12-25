# Setup

What this setup adds to the skill beside this file. Never edit SKILL.md here: it is Systemizer's.

Do not use the `systemizer` command or look for a `systems/` folder. Fetch all three files fresh on every run, then do exactly what they say. `method.md` is the general method, at the Systemizer commit this setup is pinned to. `SYSTEMS.md` is what this setup adds; on a rule, the method wins. `lessons.md` holds the lessons.

```bash
D="$HOME/.claude/skills/systems"; mkdir -p "$D"; I=repos/bradley-t-t/intelligence/contents/error-reporting/services/systems
raw() { gh api "$1" -H "Accept: application/vnd.github.raw" 2>/dev/null || curl -fsSL -H "Accept: application/vnd.github.raw" "https://api.github.com/$1"; }
save() { raw "$2" > "$D/$1.new" && mv "$D/$1.new" "$D/$1"; cat "$D/$1"; }
save method.md "repos/bradley-t-t/systemizer/contents/systemizer/constants/methods/method.txt?ref=$(raw "$I/engine.txt")"
save SYSTEMS.md "$I/SYSTEMS.txt"
save lessons.md "$I/lessons.txt"
```

If GitHub cannot be reached, the copies beside this file from the last run stand; say they may be stale.

With nothing to go on, list the systems and their goals from the register.

Never edit `method.md`, `SYSTEMS.md` or `lessons.md` here: they are overwritten on the next run. A change to the procedure is made in the repo it comes from and landed with `/ship`: in Systemizer when any setup could use it, with none of my names, machines or systems in it, and in `intelligence` when it is only mine.
