"""The commands a worker may run, and the running of one."""

import re
import shlex
import shutil
import subprocess

COMMAND_S, SHOWN_MAX, KEPT_MAX = 60, 6000, 2_000_000   # a longer output is read from its file, in parts
NOT_LISTED = "That is not one of your commands."
PLAIN_WORD = r"(?!-)(?!.*\.\.)[A-Za-z0-9._/:@=,+#-]+"      # nothing a shell on the far side of ssh would act on
RUNS_ANYTHING = {"sh", "bash", "zsh", "cmd", "powershell", "pwsh", "python", "python3", "node", "perl", "ruby", "osascript",
                 "env", "xargs", "eval", "exec", "nohup", "npx", "claude"}
CHANGES_THINGS = {"sudo", "rm", "rmdir", "mv", "dd", "del", "kill", "pkill", "reboot", "shutdown", "push", "merge", "commit",
                  "reset", "delete", "close", "reopen", "create", "edit", "comment", "publish", "deploy", "crontab",
                  "systemctl", "launchctl", "post", "put", "patch"}
API_SENDS = {"-f", "-F", "--field", "--raw-field", "--input"}      # any of these turns `gh api` from a read into a write


def words(command):
    try:
        return shlex.split(command)
    except ValueError:
        return []


def program(word):
    return re.sub(r"\.(exe|cmd|bat)$", "", re.split(r"[/\\]", word)[-1].lower())


def command_problems(command):
    """Why a listed command is too open to hand to a worker."""
    parts = words(command) if isinstance(command, str) else []
    if not parts:
        return ["%r is not a command" % (command,)]
    flat = [w for p in parts for w in re.findall(r"[^\s;|&()`$]+", p)]     # sees inside a quoted command for ssh too
    bad = ["`%s` changes things (%s), which stays with the session" % (command, w)
           for w in flat if program(w) in CHANGES_THINGS]
    if "api" in parts and any(p.split("=")[0] in API_SENDS for p in parts):
        bad.append("`%s` sends data, which stays with the session" % command)
    if any("*" in p for p in parts):
        far = []
        if program(parts[0]) == "ssh":
            far = [p for p in parts[1:] if not p.startswith("-")][1:]
        if "*" in parts[0] or (far and "*" in far[0]) or any(program(w) in RUNS_ANYTHING for w in flat):
            bad.append("`%s` lets the worker pick what runs: write that part out" % command)
        if any("*" in p and p.startswith("-") for p in parts):
            bad.append("`%s` lets the worker finish an option: write it out" % command)
    return bad


def allowed(command, listed):
    """The words to run, when the command matches a listed one word for word, or None."""
    asked = words(command)
    for pattern in listed:
        want = words(pattern)
        if len(want) == len(asked) and all(
                re.fullmatch(".*".join(map(re.escape, w.split("*"))), a) and re.fullmatch(PLAIN_WORD, a) if "*" in w else w == a
                for w, a in zip(want, asked)):
            return asked
    return None


def run_command(run, task, command):
    """What the worker is shown. The whole output is kept twice: one for it to read, one it cannot reach."""
    argv = allowed(command, task["commands"])
    if not argv:
        return NOT_LISTED + " Yours are:\n" + "\n".join(task["commands"])
    try:
        p = subprocess.run([shutil.which(argv[0]) or argv[0], *argv[1:]], stdin=subprocess.DEVNULL, timeout=COMMAND_S,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code, text = p.returncode, p.stdout[:KEPT_MAX].decode(errors="replace")
    except subprocess.TimeoutExpired:
        return "It ran past %d seconds and was stopped." % COMMAND_S
    except OSError as e:
        return "It could not start: %s" % e
    kept, seen = run.dir / "output" / task["id"], run.dir / "seen" / task["id"]
    kept.mkdir(parents=True, exist_ok=True)
    seen.mkdir(parents=True, exist_ok=True)
    name = "%02d-%s.txt" % (len(list(kept.iterdir())) + 1, re.sub(r"[^a-z0-9]+", "-", command.lower()).strip("-")[:50])
    (kept / name).write_text("$ %s\nexit %d\n%s" % (command, code, text), encoding="utf-8")
    (seen / name).write_text(text, encoding="utf-8")
    more = "" if len(text) <= SHOWN_MAX else "\n[cut here: the file has %d characters in %d lines]" % (
        len(text), text.count("\n") + 1)
    return "exit %d. All of it is in %s\n%s%s" % (code, seen / name, text[:SHOWN_MAX], more)
