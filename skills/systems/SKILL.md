---
name: systems
description: Understand, evaluate, create, change or delete a system (anything built to run more than once - a routine, a skill, a hook, a pipeline, a scheduled task) by one documented process, and keep one true chart and one plain goal for each. Use on /systems, or "build a system for", "make this a routine", "evaluate this system", "does this have feedback loops", "what systems do I have", "show me the X system", "how does X work", "retire X", "update the systems index", "are any systems redundant", "merge" or "simplify my systems", "ask me before you change X", and after any edit to a routine, skill, hook or scheduled task.
argument-hint: "[understand|evaluate|create|change|delete|streamline] [system name, or all]"
---

# systems

If there is a `SETUP.md` beside this file, read it first and do what it says. It holds what this setup adds, and it wins where it differs from this file or the method.

The procedure is not in this file. Print it fresh on every run and do what it says:

```bash
systemizer method
```

If the command is missing and `SETUP.md` names no other way to get the method, install it with `uv tool install git+https://github.com/bradley-t-t/systemizer`.

Then read `lessons.txt` in the systems folder and apply every line. The systems folder is `systems/` in the repository that holds the setup. When there is none, `systemizer init` starts one with the systems Systemizer comes with, whose entries show the shape of a new one.

Before any change to a system, however small, look for an approval gate on it: `ask_first` in its entry, a row with a lock on its chart. With one, ask the owner first, as the method's Approval gates section says. With none, do not ask. When the owner says to ask before changing something, or to stop asking, put the gate on or take it off as that section says.

The argument names the mode and the system. With none, work it out from what was asked: a question is Understand or Evaluate and changes no system; a request to build, change or remove is Create, Change or Delete, and one to merge, simplify or find overlap is Streamline: run `systemizer streamline` and do what it prints, or `systemizer hints` when the owner only wants to see. With nothing to go on, list the systems and their goals with `systemizer list`.

Never edit this file here: `systemizer install` writes it from https://github.com/bradley-t-t/systemizer and replaces it. What only this setup needs goes in `SETUP.md`, which is never touched.
