"""One worker on one try: Claude Code headless against the local model."""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from LocustCommandService import NOT_LISTED
from LocustModelService import CONTEXT, TRY_S, WINDOWS
from LocustRunService import die

STEPS_MAX, SAME_STEP_MAX, REFUSED_MAX = 25, 4, 4
TOOLS = ["Read", "Edit", "Write", "Glob", "Grep"]
SYSTEM = """You are a worker that finishes one small task in the current folder, alone. Nobody answers questions.
- Your tools read, search, write and edit files in this folder. There is no shell and no web.%s
- Read a file before you edit it. Use paths relative to this folder.
- Change only the files the task says you own. Change only what it asks for, and keep the style of the file.
- A path a tool refuses is off limits. Leave that part undone, say so at the end, and go on. Never look for another way in.
- Make the change with the tools. Describing it does nothing.
- A script checks the files when you stop, so stop only once they are right.
- End with one or two plain sentences: what you changed, and anything you could not do."""
WITH_COMMANDS = """
- The tool `run` runs one command from the task's list, written out in full. No pipes, no chaining, no added options.
- It shows the start of what the command printed and names a file that holds all of it. Read or search that file for the rest.
- Run the commands before you write anything. Report only what one really printed. If one fails, say so; never guess what it would have said."""


def claude():
    local = Path.home() / ".local" / "bin" / ("claude.exe" if WINDOWS else "claude")
    return str(local) if local.exists() else shutil.which("claude") or die("Claude Code is not installed here")


running = {}              # task id -> its process


def work_once(run, task, work, model, prompt):
    """One worker, start to finish. Returns (what went wrong or "", its last words, its steps)."""
    origin = "http://127.0.0.1:%d/inference" % model.port
    keep = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "TMPDIR", "TEMP", "TMP", "USERPROFILE", "SYSTEMROOT",
            "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA", "COMSPEC", "PATHEXT", "PROGRAMFILES")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({
        "CLAUDE_CONFIG_DIR": str(run.dir / "agent"), "ANTHROPIC_BASE_URL": origin, "ANTHROPIC_AUTH_TOKEN": "local",
        "ANTHROPIC_API_KEY": "", "ANTHROPIC_MODEL": model.id, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model.id,
        "ANTHROPIC_DEFAULT_SONNET_MODEL": model.id, "ANTHROPIC_DEFAULT_OPUS_MODEL": model.id,
        "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(CONTEXT), "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8192",
        # No thinking: left to think, workers spent whole tries on it. The server
        # thinks unless told not to, and refuses an effort setting beside that.
        "CLAUDE_CODE_EXTRA_BODY": json.dumps({"thinking": {"type": "disabled"}}), "CLAUDE_CODE_EFFORT_LEVEL": "unset",
        "MAX_THINKING_TOKENS": "0",
        "ENABLE_TOOL_SEARCH": "false", "MCP_CONNECTION_NONBLOCKING": "false",    # `run` is there from the first step
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_OFFICIAL_MARKETPLACE_AUTOINSTALL": "1",
        "DISABLE_AUTOUPDATER": "1"})
    args = [claude(), "-p", "--output-format", "stream-json", "--verbose", "--no-session-persistence",
            "--restricted", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands", "--model", model.id,
            "--system-prompt", SYSTEM % (WITH_COMMANDS if task.get("commands") else ""),
            "--permission-mode", "acceptEdits", "--tools", ",".join(TOOLS)]
    if task.get("commands"):
        seen = run.dir / "seen" / task["id"]
        seen.mkdir(parents=True, exist_ok=True)
        server = {"command": sys.executable, "args": [str(Path(__file__).resolve().with_name("LocustService.py")), "serve", run.dir.name, task["id"]]}
        args += ["--add-dir", str(seen), "--mcp-config", json.dumps({"mcpServers": {"locust": server}}),
                 "--allowedTools", "mcp__locust__run"]
    proc = subprocess.Popen(args, cwd=work, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")
    running[task["id"]] = proc
    trouble, last, steps, same, refused, step_before, errors = "", "", 0, 0, 0, None, []
    spent, total = {}, None      # tokens read and written: the worker's own total, or its steps added up when it was ended
    late = threading.Event()
    timer = threading.Timer(TRY_S, lambda: (late.set(), proc.kill()))
    timer.start()
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()[-600:]), daemon=True)
    reader.start()
    began, trail = time.time(), run.dir / "steps" / (task["id"] + ".log")
    trail.parent.mkdir(exist_ok=True)

    def note_step(what):
        with open(trail, "a", encoding="utf-8") as f:
            f.write("%4d s  %s\n" % (time.time() - began, " ".join(what.split())[:300]))
    note_step("a try begins")
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
        for line in proc.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("type") == "assistant":
                u = e["message"].get("usage") or {}
                spent[e["message"].get("id")] = (sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), u.get("output_tokens") or 0)
                for c in e["message"].get("content", []):
                    note_step("%s %s" % (c.get("type"), c.get("text") or c.get("thinking") or json.dumps(c.get("input", ""))))
                    if c.get("type") != "tool_use":
                        continue
                    step = c["name"] + json.dumps(c["input"], sort_keys=True)
                    same = same + 1 if step == step_before else 1
                    step_before, steps = step, steps + 1
                    if same >= SAME_STEP_MAX:
                        trouble = "it repeated the same step %d times" % same
                    elif steps >= STEPS_MAX:
                        trouble = "it took %d steps without finishing" % steps
                    if trouble:
                        proc.kill()
            elif e.get("type") == "user":
                said = json.dumps(e["message"].get("content"))
                note_step("result " + said)
                refused += "requested permissions" in said or "--restricted confines" in said or NOT_LISTED in said
                if refused >= REFUSED_MAX and not trouble:
                    trouble = "it kept trying paths or commands it is refused"
                    proc.kill()
            elif e.get("type") == "result":
                last = str(e.get("result") or "")
                u = e.get("usage") or {}
                total = (sum(u.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")), u.get("output_tokens") or 0)
                if e.get("is_error"):
                    trouble = trouble or "the worker failed: " + last[-300:]
        code = proc.wait()
        reader.join(5)
    except OSError as e:
        code, trouble = proc.wait(), trouble or str(e)
    finally:
        timer.cancel()
        running.pop(task["id"], None)
        read, wrote = total or (sum(a for a, _ in spent.values()), sum(b for _, b in spent.values()))
        was = run.state[task["id"]]
        run.save(task["id"], tokens_in=was.get("tokens_in", 0) + read, tokens_out=was.get("tokens_out", 0) + wrote)
    if late.is_set():
        trouble = "it ran past %d minutes" % (TRY_S // 60)
    elif code and not trouble:
        trouble = "the worker stopped with exit %d: %s" % (code, "".join(errors).strip()[-300:])
    return trouble, last, steps
