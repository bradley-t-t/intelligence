"""One run of the swarm: its folder, its tasks and where each one stands."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from LocustModelService import WINDOWS

ROOT = Path.home() / "Locust"               # never under ~/.claude: Claude Code refuses every edit there
printing = threading.Lock()


def die(why):
    sys.exit("locust: " + why)


def git(repo, *args, data=None, ok=(0,)):
    p = subprocess.run(["git", "-C", str(repo), *args], input=data, capture_output=True)
    if p.returncode not in ok:
        raise RuntimeError("git %s: %s" % (args[0], p.stderr.decode(errors="replace").strip()[-400:]))
    return p.stdout


class Run:
    def __init__(self, folder):
        self.dir = Path(folder)
        self.plan = json.loads((self.dir / "tasks.json").read_text(encoding="utf-8"))
        self.tasks = {t["id"]: t for t in self.plan["tasks"]}
        self.repo = self.plan.get("repo")
        self.ask = bool(self.plan.get("ask"))
        self.lock, self.saving = threading.Lock(), threading.Lock()
        f = self.dir / "state.json"
        self.state = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        for i in self.tasks:
            self.state.setdefault(i, {"status": "open", "tries": 0, "note": ""})

    def save(self, task_id=None, **new):
        """Change one task. The session takes and sends back work while the runner is going, so the file
        is read again under a lock and nobody writes over another's change."""
        held, path = self.dir / "state.lock", self.dir / "state.json"
        with self.saving:
            for _ in range(200):
                try:
                    os.close(os.open(held, os.O_CREAT | os.O_EXCL))
                    break
                except (FileExistsError, PermissionError):      # Windows says the second while it is being removed
                    time.sleep(0.05)                # ten seconds at most: a lock older than that was left by a crash
            try:
                if path.exists():
                    self.state.update(json.loads(path.read_text(encoding="utf-8")))
                if task_id:
                    self.state[task_id].update(new)
                tmp = self.dir / "state.tmp"
                tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
                os.replace(tmp, path)
            finally:
                held.unlink(missing_ok=True)

    def count(self, *statuses):
        return sum(s["status"] in statuses for s in self.state.values())

    def say(self, line):
        with printing:
            if not self.ask:
                print(line, flush=True)
            with open(self.dir / "events.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")


def find(name):
    folder = ROOT / name
    if not (folder / "tasks.json").exists():
        die("no run called %s. `status` lists them." % name)
    return Run(folder)


def alive(pid):
    if WINDOWS:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
