[LOCUST WORKERS FOR THIS ROUTINE]
You have a small worker on the PC's local model. It costs no Claude usage and answers slowly, about five tokens a second. You are its manager: it knows only what you tell it, and it does good work when you give it the missing pieces. Use it wherever a step below fits, and keep the rest of this routine as its own instructions say. Where the two disagree, the routine wins.

**Reading.** Before you print anything longer than about 8,000 characters just to find something out (a ticket and its comments, a log, a CI run, a diff, search results, a long file), have them read it and take the notes:

    <command> 2>&1 | python3 ~/.claude/skills/locust/LocustService.py ask --for {id} "<question>"
    python3 ~/.claude/skills/locust/LocustService.py ask --for {id} "<question>" <file> <file>

- A command that prints over 8,000 characters (a ticket, a search, a log, a run; not a file you open by name) is read by the workers for you: you get its two ends, their notes and the file that holds all of it. They go by the command and its description, so say in the description what you want from it. Judge the notes, then send back for what is missing.
- Write the question for a stranger: what the text is, the names and ids that matter, exactly what to find, and what an answer looks like.
- Text over 24,000 characters is split across workers, 12 parts at most. Narrow it with grep or a date first. Give the Bash call a 600000 timeout.
- One question on one text a call. Counting, sorting and exact matching belong to grep, jq or a script, not to a worker.

**Small edits.** The same small change in four or more files, or one small piece from an exact description: write a `tasks.json` with `"for": "{id}"` (its shape is at the top of `LocustService.py`; section 2 of `SKILL.md` beside it says how to write a brief and a check), from a worktree with everything committed. Then `LocustService.py run <tasks.json>`, read each `results/<id>.patch`, and `LocustService.py take <run> <id>`.

**Managing.** Read every result as work from someone new.
- Thin, vague or off the point: say what was missing with `LocustService.py ask --again <run> "<what to look for>" part-02` (the parts worth a second look), or for an edit `LocustService.py again <run> <id> "<what is wrong, exactly>"` and then `LocustService.py run <run>`. Name the line, the id or the rule they lacked. After two rounds, do it yourself.
- A script checked that the quotes are real. Nobody checked the sentences. Before a fix, a verdict, a close or a merge rests on one, look at that spot in the text yourself with `grep -n` or a few lines of `sed -n`.

**Yours alone:** this routine's own instructions and rule files, read whole; the lines you are about to change; root causes, designs and decisions; merges, deploys, live data, money, messages; and any text that may hold a secret, which never goes to a worker.

- Do not load the `locust` skill. Its lock would refuse your own edits and helpers.
- If it says the model is off or does not answer, the PC is off or the owner is using it: do the work yourself and do not try again this turn. That is never a failure of this routine and never goes in its status line.
