#!/usr/bin/env python3
"""A local MCP server for the Claude app on the Mac: the Systems Index page sends it what is typed into a system's
Work on This System box, and it returns the same request rewritten by the local model on the PC, reached through
locust's tunnel. It also starts the new Claude Code session for that request on the Mac: the page's sandboxed frame
cannot follow a claude:// link itself, and the link only opens a draft, so the server opens it and then sends the
draft once the focused composer holds exactly that prompt. A session about an alert starts on the Mac mini instead
(AlertSessionService.py). For the page's Weekly Limit it reads the plan's weekly
usage limit again on the Pi. It speaks MCP over stdio, one JSON message a line."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import AlertSessionService as alerts  # noqa: E402
import SystemRegistryService as register  # noqa: E402

REPO = HERE.parents[2]
LOCUST = Path.home() / ".claude/skills/locust/locust.py"
MAX_IN = 4000
PENDING = "PROMPT_REWRITE_PENDING"

spec = importlib.util.spec_from_file_location("locust", LOCUST)
locust = importlib.util.module_from_spec(spec)
spec.loader.exec_module(locust)
model = locust.Model(threading.Event())

REWRITE = {
    "name": "rewrite_prompt",
    "description": "Rewrite a request for a Claude Code session that will work on one system in the Systems Index, "
                   "so it is clear and complete. Returns {prompt}.",
    "inputSchema": {"type": "object", "required": ["system", "text"], "properties": {
        "system": {"type": "string", "description": "The system's slug in systems.json."},
        "text": {"type": "string", "description": "The request as typed."}}},
}

START = {
    "name": "start_session",
    "description": "Open a new Claude Code session in the Claude app on this Mac, in the intelligence repository, "
                   "whose first prompt runs /systems on one system with the given request, and send it. With alert, start it on the Mac mini about that alert instead. "
                   "Returns {opened, started}, and for an alert also {url, name}.",
    "inputSchema": {"type": "object", "required": ["system", "prompt"], "properties": {
        "system": {"type": "string", "description": "The system's slug in systems.json."},
        "prompt": {"type": "string", "description": "The request for the session."},
        "alert": {"type": "object", "required": ["kind"], "properties": {
            "number": {"type": "string", "description": "The alert's ticket number."},
            "routine": {"type": "string", "description": "The id of a broken routine, in place of a ticket number."},
            "kind": {"type": "string", "enum": ["ask", "fix"]},
            "problem": {"type": "string", "description": "The alert's title."}}}}},
}

USAGE = {
    "name": "refresh_usage",
    "description": "Read the plan's weekly usage limit again on the Pi and return the fields the Systems Index keeps "
                   "in usage/latest: {day, total, routines_total, share, counted_at, metered_at, limit_week}, with "
                   "error set when the limit could not be read.",
    "inputSchema": {"type": "object", "properties": {}},
}

# The Pi's Routine Usage rereads the limit in one short turn and prints the page's fields.
METER = ["ssh", "-o", "ConnectTimeout=20", "sunday", "python3", "~/bin/usage-count.py", "meter"]

ASK = """Trent typed the request below for a Claude Code session that will work on one of his systems.

System: {name}
Its goal: {goal}
Its stock: {stock}

His request:
{text}

Rewrite his request so the session knows exactly what to do: what to change, check or explain, and what done looks like.
- Keep everything he asked for and add nothing he did not ask for or clearly imply.
- Never invent file names, numbers or causes.
- Write it as him, in plain sentences, at most 90 words, with no headings, lists, labels, quotes or markdown.
Reply with only the rewritten request."""


def system(slug):
    for s in register.registry()["systems"]:
        if s.get("slug") == slug:
            return s
    return {}


def clean(said):
    said = re.sub(r"<(think|thinking)>.*?</\1>", "", said, flags=re.S).rpartition("</think>")[2]
    said = re.sub(r"^\s*(\*\*)?\s*(rewritten request|rewrite|request)\s*:?\s*(\*\*)?\s*:?\s*", "", said, flags=re.I)
    return re.sub(r"\s+", " ", said.replace("**", "")).strip().strip('"').strip()


def rewrite(args):
    text = str(args.get("text") or "").strip()[:MAX_IN]
    if not text:
        return {"prompt": ""}
    s = system(str(args.get("system") or ""))
    if not model.ready():
        raise RuntimeError("The local model is not answering.")
    ask = ASK.format(name=s.get("name", args.get("system", "")), goal=s.get("goal", ""), stock=s.get("stock", ""), text=text)
    said, _, _ = locust.ask_model(model, [{"role": "user", "content": ask}])
    return {"prompt": clean(said)}


def start(args):
    slug = str(args.get("system") or "")
    body = str(args.get("prompt") or "").strip()[:MAX_IN]
    s = system(slug)
    if args.get("alert"):
        # Read again each time, so a change to it needs no restart of the Claude app.
        importlib.reload(alerts)
        about = {**args["alert"], "text": body, "name": s.get("name", "")}
        return {"opened": True, "started": True, **alerts.send(about)}
    if not s or not body:
        raise ValueError("A known system and a prompt are needed.")
    url = "claude://code/new?" + urlencode({"q": f"/systems {slug} ({s.get('name', slug)}): {body}", "folder": str(REPO)})
    subprocess.run(["open", url], check=True, timeout=20)
    return {"opened": True, "started": send(f"/systems {slug} ({s.get('name', slug)}): {body}")}


# Waits for the Claude app's focused composer to hold exactly the drafted prompt, presses Return, and reports whether
# the composer then let go of it. Nothing is pressed unless the app is in front and that field holds that text.
SEND = r"""
function run(argv) {
  const want = argv[0].replace(/\s+/g, ' ').trim(), se = Application('System Events'), app = se.processes.byName('Claude');
  try { app.attributes.byName('AXManualAccessibility').value = true; } catch (e) {}
  const box = () => {
    for (let i = 0; i < app.windows.length; i++) for (const e of app.windows[i].entireContents()) {
      try { if (e.role() === 'AXTextArea' && e.focused() && String(e.value()).replace(/\s+/g, ' ').trim() === want) return e; } catch (x) {}
    }
    return null;
  };
  for (let t = 0; t < 30; t++) {
    const e = app.frontmost() ? box() : null;
    if (e) {
      se.keyCode(36);
      for (let u = 0; u < 20; u++) { delay(0.25); try { if (String(e.value()).replace(/\s+/g, ' ').trim() !== want) return 'sent'; } catch (x) { return 'sent'; } }
      return 'stuck';
    }
    delay(0.4);
  }
  return 'no draft';
}
"""


def send(prompt):
    try:
        out = subprocess.run(["osascript", "-l", "JavaScript", "-e", SEND, prompt], capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired:
        return False
    return out.stdout.strip() == "sent"


def usage(args):
    out = subprocess.run(METER, capture_output=True, text=True, timeout=240)
    try:
        return json.loads(out.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise ValueError("The Pi did not answer: " + (out.stderr.strip()[-300:] or "no output"))


TOOLS = {REWRITE["name"]: (REWRITE, rewrite), START["name"]: (START, start), USAGE["name"]: (USAGE, usage)}


def answer(msg):
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": (msg.get("params") or {}).get("protocolVersion", "2025-06-18"),
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "prompt-rewrite", "version": "1.0.0"}}
    elif method == "tools/list":
        result = {"tools": [t for t, _ in TOOLS.values()]}
    elif method == "tools/call":
        p = msg.get("params") or {}
        if p.get("name") not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            out = TOOLS[p["name"]][1](p.get("arguments") or {})
            result = {"content": [{"type": "text", "text": json.dumps(out)}], "structuredContent": out}
        except Exception as e:
            result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main():
    """Reads stdin itself, so no line sits in a buffer, and when this file has changed since the process started, as
    when a merge reaches the Mac's checkout, lets the calls in flight finish, then runs the new code in this same process
    with the unread lines handed over, so the Claude app never needs a relaunch to pick up a change."""
    lock = threading.Condition()
    busy = [0]
    me = Path(__file__).resolve()
    born = me.stat().st_mtime

    def handle(msg):
        try:
            out = answer(msg)
            if out is not None:
                with lock:
                    sys.stdout.write(json.dumps(out) + "\n")
                    sys.stdout.flush()
        finally:
            with lock:
                busy[0] -= 1
                lock.notify_all()

    def changed():
        try:
            return me.stat().st_mtime != born
        except OSError:
            return False

    rest = os.environ.pop(PENDING, "").encode()
    try:
        while True:
            while b"\n" in rest:
                line, rest = rest.split(b"\n", 1)
                if changed():
                    with lock:
                        lock.wait_for(lambda: busy[0] == 0, timeout=60)
                    os.environ[PENDING] = (line + b"\n" + rest).decode("utf-8", "replace")
                    model.close()
                    os.execv(sys.executable, [sys.executable, str(me)])
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with lock:
                    busy[0] += 1
                threading.Thread(target=handle, args=(msg,), daemon=True).start()
            more = os.read(0, 65536)
            if not more:
                break
            rest += more
    finally:
        model.close()


if __name__ == "__main__":
    main()
