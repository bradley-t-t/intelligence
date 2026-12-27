#!/usr/bin/env python3
"""Runs the Supabase CLI in the Mac's GUI session, where its keychain login works.
SSH only queues a job. Job files never hold a credential, and command output is never logged.
It also lends SSH shells the keychain's GitHub login over a socket only this user can open, never on disk."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

HOME = Path.home()
APP_SUPPORT = HOME / "Library/Application Support/mac-cli-runner"
JOBS = APP_SUPPORT / "jobs"
GITHUB_SOCKET = APP_SUPPORT / "github.sock"
GITHUB_STATE = APP_SUPPORT / "github-login.json"
LOGIN_GRACE = 60 * 60
ENTRY = HOME / "bin/mac-supabase"
SUPABASE = os.environ.get("SUPABASE_BIN") or (
    "/opt/homebrew/bin/supabase" if os.path.exists("/opt/homebrew/bin/supabase") else shutil.which("supabase")
)
DEFAULT_TIMEOUT = 15 * 60
POLL = 0.1


def jobs_dir() -> Path:
    JOBS.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(APP_SUPPORT, 0o700)
        os.chmod(JOBS, 0o700)
    except OSError:
        pass
    return JOBS


def atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data) + "\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def ensure_project_ref(workdir: str) -> None:
    """If this checkout is linked but missing supabase/.temp/project-ref, write the public ref."""
    root = Path(workdir)
    linked = root / "supabase/.temp/linked-project.json"
    ref_file = root / "supabase/.temp/project-ref"
    if ref_file.exists() or not linked.exists():
        return
    try:
        ref = json.loads(linked.read_text()).get("ref") or ""
    except (OSError, ValueError):
        return
    if not ref:
        return
    ref_file.parent.mkdir(parents=True, exist_ok=True)
    ref_file.write_text(ref)
    try:
        os.chmod(ref_file, 0o600)
    except OSError:
        pass


def run_supabase(workdir: str, args: list, timeout: int) -> dict:
    if not SUPABASE:
        return {"exit": 127, "stdout": "", "stderr": "supabase CLI is not installed on this Mac\n"}
    workdir = os.path.expanduser(workdir or "") or os.getcwd()
    ensure_project_ref(workdir)
    env = os.environ.copy()
    env["PATH"] = "/opt/homebrew/bin:" + env.get("PATH", "")
    try:
        done = subprocess.run(
            [SUPABASE, *args],
            cwd=workdir,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        return {"exit": done.returncode, "stdout": done.stdout or "", "stderr": done.stderr or ""}
    except subprocess.TimeoutExpired:
        return {"exit": 124, "stdout": "", "stderr": "supabase timed out after %d seconds\n" % timeout}
    except OSError as e:
        return {"exit": 127, "stdout": "", "stderr": "could not run supabase: %s\n" % e}


def finish(running: Path, data: dict) -> None:
    atomic_write(running.with_suffix(".ok"), data)
    running.unlink(missing_ok=True)


def daemon_once(path: Path) -> None:
    if path.suffix != ".json" or path.name.endswith(".tmp"):
        return
    result = path.with_suffix(".ok")
    if result.exists():
        return
    running = path.with_suffix(".running")
    # Claimed before the command starts, so neither a restart nor a request taken back can run it twice.
    try:
        os.rename(path, running)
    except FileNotFoundError:
        return
    try:
        job = json.loads(running.read_text())
    except (OSError, ValueError):
        finish(running, {"exit": 2, "stdout": "", "stderr": "job file was not valid JSON\n"})
        return
    workdir = str(job.get("workdir") or "")
    args = list(job.get("args") or [])
    if not args:
        finish(running, {"exit": 2, "stdout": "", "stderr": "job had no supabase arguments\n"})
        return
    try:
        timeout = int(job.get("timeout") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(30, min(timeout, 60 * 60))
    finish(running, run_supabase(workdir, args, timeout))


def prune(now: float) -> None:
    for p in jobs_dir().iterdir():
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if p.suffix == ".ok" and age > 10 * 60:
            try:
                p.unlink()
                p.with_suffix(".json").unlink(missing_ok=True)
            except OSError:
                pass
        elif p.suffix == ".json" and age > 2 * 60 * 60:
            try:
                p.unlink()
            except OSError:
                pass


def keep_entry_point() -> None:
    """Puts ~/bin/mac-supabase back when it is gone, since every SSH caller reaches the runner through it."""
    if ENTRY.is_symlink() or ENTRY.exists():
        return
    try:
        ENTRY.parent.mkdir(parents=True, exist_ok=True)
        ENTRY.symlink_to(Path(__file__).resolve())
        print("put back %s" % ENTRY, file=sys.stderr, flush=True)
    except OSError as e:
        print("could not put back %s: %s" % (ENTRY, type(e).__name__), file=sys.stderr, flush=True)


class Stamped:
    """Puts the UTC time at the start of every line the agent writes to its log."""

    def __init__(self, stream):
        self.stream, self.fresh = stream, True

    def write(self, text: str) -> int:
        for part in text.splitlines(keepends=True):
            if self.fresh:
                self.stream.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()))
            self.stream.write(part)
            self.fresh = part.endswith("\n")
        return len(text)

    def flush(self) -> None:
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def login_record() -> dict:
    try:
        return json.loads(GITHUB_STATE.read_text())
    except (OSError, ValueError):
        return {}


def note_login(outcome: str) -> None:
    """Keeps when the GitHub login was last lent and when it began to fail, for the hourly watch."""
    record = login_record()
    # Every shell asks for the login, the watch's own too, so a later failure must not start the hour again.
    if outcome == "last_failure" and record.get("last_failure", 0) > record.get("last_success", 0):
        return
    record[outcome] = time.time()
    try:
        atomic_write(GITHUB_STATE, record)
    except OSError as e:
        print("github login record not written: %s" % type(e).__name__, file=sys.stderr, flush=True)


def login_status() -> int:
    """Exit 0 unless the login has failed and nothing was lent since, for over an hour."""
    record, now = login_record(), time.time()
    failed, lent = record.get("last_failure", 0), record.get("last_success", 0)
    stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else "never"
    if failed > lent and now - failed > LOGIN_GRACE:
        print("login failing: last lent %s, failing since %s" % (stamp(lent), stamp(failed)))
        return 1
    print("login ok: last lent %s, last failure %s" % (stamp(lent), stamp(failed)))
    return 0


def github_token() -> bytes:
    """gh's keychain login, asked twice when the first ask times out."""
    for wait in (10, 30):
        try:
            return subprocess.run(["/opt/homebrew/bin/gh", "auth", "token"], capture_output=True,
                                  timeout=wait).stdout.strip()
        except subprocess.TimeoutExpired:
            print("github login timed out after %ds" % wait, file=sys.stderr, flush=True)
    raise subprocess.TimeoutExpired("gh auth token", 30)


def lend_github_login() -> None:
    """Answers each connection with the login gh keeps in the keychain, or nothing when gh has none."""
    GITHUB_SOCKET.unlink(missing_ok=True)
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(GITHUB_SOCKET))
    os.chmod(GITHUB_SOCKET, 0o600)
    server.listen(8)
    while True:
        connection, _ = server.accept()
        with connection:
            try:
                token = github_token()
            except (OSError, subprocess.TimeoutExpired) as e:
                print("github login not lent: %s" % type(e).__name__, file=sys.stderr, flush=True)
                note_login("last_failure")
                continue
            if not token:
                print("github login not lent: gh has no login", file=sys.stderr, flush=True)
                note_login("last_failure")
                continue
            note_login("last_success")
            try:
                connection.sendall(token)
            except OSError as e:
                print("github login not sent: %s" % type(e).__name__, file=sys.stderr, flush=True)


def daemon() -> int:
    sys.stdout, sys.stderr = Stamped(sys.stdout), Stamped(sys.stderr)
    print("agent started", file=sys.stderr, flush=True)
    jobs_dir()
    for left in jobs_dir().glob("*.running"):
        if left.with_suffix(".ok").exists():
            left.unlink()
            continue
        finish(left, {"exit": 1, "stdout": "", "stderr": "the agent restarted while this command ran, so it may have "
                                                         "finished; check before running it again\n"})
    threading.Thread(target=lend_github_login, daemon=True).start()
    while True:
        now = time.time()
        for path in sorted(jobs_dir().glob("*.json")):
            try:
                daemon_once(path)
            except Exception as e:  # noqa: BLE001 — keep the agent up; the client sees a failed job
                try:
                    finish(path.with_suffix(".running"), {
                        "exit": 1, "stdout": "", "stderr": "agent failed: %s\n" % type(e).__name__,
                    })
                except OSError:
                    pass
        prune(now)
        keep_entry_point()
        time.sleep(POLL)


def client(workdir: str, args: list, timeout: int) -> int:
    if not args:
        print("usage: mac-supabase [--workdir DIR] [--timeout SEC] <supabase args>", file=sys.stderr)
        return 2
    jobs_dir()
    job_id = uuid.uuid4().hex
    req = jobs_dir() / (job_id + ".json")
    res = jobs_dir() / (job_id + ".ok")
    atomic_write(req, {"workdir": workdir or os.getcwd(), "args": args, "timeout": timeout})
    deadline = time.time() + timeout + 30
    while time.time() < deadline:
        if res.exists():
            try:
                data = json.loads(res.read_text())
            except (OSError, ValueError):
                time.sleep(POLL)
                continue
            sys.stdout.write(data.get("stdout") or "")
            sys.stderr.write(data.get("stderr") or "")
            try:
                res.unlink()
                req.unlink(missing_ok=True)
            except OSError:
                pass
            return int(data.get("exit") or 0)
        time.sleep(POLL)
    req.unlink(missing_ok=True)
    print("mac-supabase: the GUI-session agent did not answer in time. "
          "Is com.taylorurl.mac-cli-runner loaded?", file=sys.stderr)
    return 1


def main(argv: list | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--login-status", action="store_true")
    parser.add_argument("--workdir")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    # Everything after the flags, or after --, is forwarded to supabase.
    args, rest = parser.parse_known_args(argv)
    if rest and rest[0] == "--":
        rest = rest[1:]
    if args.daemon:
        return daemon()
    if args.login_status:
        return login_status()
    workdir = os.path.expanduser(args.workdir) if args.workdir else os.getcwd()
    return client(workdir, rest, args.timeout or DEFAULT_TIMEOUT)


if __name__ == "__main__":
    sys.exit(main())
