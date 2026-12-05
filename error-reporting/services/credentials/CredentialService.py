#!/usr/bin/env python3
"""Runs a command with credentials in its environment, so a secret never shows on a command line.

    ~/bin/with-credential.py <credential-name>=<ENV_VAR> [...] -- <command> [args...]

A credential the store doesn't hold is named on stderr and left unset. The store is `secrets.backend`
in the profile, or MTOA_SECRETS_BACKEND for one run: cryptofort, env, keychain or 1password.
A silent vault gets 20 seconds per call. Its handshake is retried with a growing pause, and the
first try waits only 5 seconds because a handshake that is going to answer answers in about one,
doubling toward the 20-second cap on each try, until a 150-second budget runs out
(MTOA_VAULT_START_FIRST_TIMEOUT, MTOA_VAULT_START_TIMEOUT, MTOA_VAULT_CALL_TIMEOUT,
MTOA_VAULT_START_BUDGET, MTOA_VAULT_START_TRIES).
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path



def _profile_value(key, default=None):
    """One value from the owner's profile (mtoa_config.py), or the default."""
    import importlib.util
    here = Path(__file__).resolve().parent
    for path in (here / "mtoa_config.py",
                 here.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 Path.home() / "bin" / "mtoa_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("mtoa_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.get(key, default)
    return default


# Seconds the vault gets to answer. A store that accepts the connection and then goes silent would
# otherwise hang the caller forever; past this, the credential is left unset.
VAULT_START_TIMEOUT = float(os.environ.get("MTOA_VAULT_START_TIMEOUT", "20"))
VAULT_CALL_TIMEOUT = float(os.environ.get("MTOA_VAULT_CALL_TIMEOUT", "20"))

# Handshake tries: the server answers nothing at all until its own storage has answered, so a store
# that is slow to open shows up here as an unanswered initialize. Those stalls have outlasted a
# single 20s try and cleared on their own inside a couple of minutes, so the tries share one
# wall-clock budget and the pause between them doubles, instead of all six landing in the first
# minute. Worst case is about 150s of tries plus 30s of pauses, under the 300s the watchdog gives
# its mail helper. Past the budget the credential is still left unset and still said out loud.
VAULT_START_BUDGET = float(os.environ.get("MTOA_VAULT_START_BUDGET", "150"))
VAULT_START_TRIES = max(1, int(os.environ.get("MTOA_VAULT_START_TRIES", "6")))
VAULT_RETRY_PAUSE = float(os.environ.get("MTOA_VAULT_RETRY_PAUSE", "1"))
VAULT_RETRY_PAUSE_CAP = float(os.environ.get("MTOA_VAULT_RETRY_PAUSE_CAP", "15"))

# What the FIRST handshake try waits, before the timeout doubles toward VAULT_START_TIMEOUT. A
# handshake that is going to answer answers fast: measured on this Pi at 1.0s idle, 1.3s for a whole
# read, and 2.3-2.9s for each of eight at once at load average 8. The stall is not the network -
# forty round trips to the vault's own Supabase project medianed 0.14s and peaked at 0.26s - it is a
# fresh node process that has not reached its first answer, and a fresh one almost always does.
# So the first try is sized to the slowest healthy handshake, not to the worst stall: a stall then
# costs about 5s before the next try instead of a full 20, which is what a routine firing every
# minute loses to it. Later tries grow back to the cap, so a store that really is slow to open still
# gets a long window, and the whole wait is still bounded by VAULT_START_BUDGET.
VAULT_START_FIRST_TIMEOUT = float(os.environ.get("MTOA_VAULT_START_FIRST_TIMEOUT", "5"))


class VaultUnreachable(RuntimeError):
    """The vault could not be reached or did not answer in time. Kept apart from a missing credential,
    which needs the opposite fix."""


SERVER = str(Path(_profile_value("secrets.cryptofort_launcher")
                  or Path.home() / ".claude" / "cryptofort-mcp.sh").expanduser())


class Vault:
    """One MCP session, opened once and reused for every credential asked for."""

    def __init__(self, start_timeout=None):
        # Read permission is asked for here, not in the launcher, so only this process can read values.
        # stderr is kept because it says what went wrong; secrets travel on stdout only.
        self.proc = subprocess.Popen(
            ["bash", SERVER, "--allow-secret-read"], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        self.lines = queue.Queue()
        self.notes = []
        self.reading = True
        for stream, sink in ((self.proc.stdout, self._answer),
                             (self.proc.stderr, self._note)):
            threading.Thread(target=self._drain, args=(stream, sink),
                             daemon=True).start()
        self.seq = 0
        try:
            self._call("initialize", {
                "protocolVersion": "2024-11-05", "capabilities": {},
                "clientInfo": {"name": "with-credential", "version": "1"}},
                VAULT_START_TIMEOUT if start_timeout is None else start_timeout)
            self._notify("notifications/initialized")
        except Exception:
            # Reap the server, or a down vault leaves one orphan process per attempt.
            self.close()
            raise

    def _drain(self, stream, sink):
        """One of the server's streams, moved off the pipe as it arrives."""
        try:
            for line in stream:
                sink(line)
        except Exception:
            pass
        finally:
            sink(None)

    def _answer(self, line):
        self.lines.put(line)

    def _note(self, line):
        # The last few lines are enough to name the fault, and a server in a
        # retry loop cannot grow this without bound.
        if line is not None and line.strip():
            self.notes.append(line.strip())
            del self.notes[:-5]

    def _said(self):
        """What the server complained about, for the end of a message."""
        return (": " + "; ".join(self.notes)) if self.notes else ""

    def _send(self, payload):
        try:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as problem:
            raise VaultUnreachable("the vault is not accepting requests (%s)%s"
                                   % (problem, self._said()))

    def _notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def _call(self, method, params, timeout=None):
        timeout = VAULT_CALL_TIMEOUT if timeout is None else timeout
        self.seq += 1
        self._send({"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise VaultUnreachable(
                    "the vault did not answer %s within %gs%s"
                    % (method, timeout, self._said()))
            try:
                line = self.lines.get(timeout=min(left, 0.5))
            except queue.Empty:
                continue
            if line is None:
                raise VaultUnreachable("the vault closed before answering%s"
                                       % self._said())
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == self.seq:
                if "error" in msg:
                    raise VaultUnreachable(msg["error"].get("message",
                                                            "unknown vault error"))
                return msg.get("result", {})

    def get(self, name):
        result = self._call("tools/call",
                            {"name": "credential_get", "arguments": {"name": name}})
        # An errored call means the vault's storage failed; a name it doesn't hold comes back as text.
        if result.get("isError"):
            raise VaultUnreachable("the vault could not read %s%s"
                                   % (name, self._errored(result) or self._said()))
        for block in result.get("content", []):
            if block.get("type") != "text":
                continue
            text = block.get("text", "")
            # The server answers a name it does not hold with this text rather
            # than an error, and passed on it would stand in for the secret.
            if text.startswith("not found:"):
                raise RuntimeError("the vault holds no %s" % name)
            try:
                payload = json.loads(text)
            except ValueError:
                return text.strip()
            if isinstance(payload, dict):
                for field in ("secret", "value", "password", "token"):
                    if payload.get(field):
                        return str(payload[field])
            return text.strip()
        raise VaultUnreachable("the vault returned no value for %s" % name)

    @staticmethod
    def _errored(result):
        """What the server said when it refused the call, if it said anything."""
        for block in result.get("content", []):
            said = (block.get("text") or "").strip()
            if said:
                return ": " + said
        return ""

    # A server that answered is reading stdin and ends on its own when it closes. One that stalled
    # before the handshake is not reading stdin at all, so closing it says nothing to it and waiting
    # five seconds for it only adds five seconds to every failed try. Ask, then insist.
    CLOSE_STEPS = ((None, 0.5), ("terminate", 1), ("kill", 1))

    def close(self):
        for step, grace in self.CLOSE_STEPS:
            try:
                if step is None:
                    self.proc.stdin.close()
                else:
                    getattr(self.proc, step)()
                self.proc.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue
            except Exception:
                continue


class EnvFile:
    """NAME=value lines in a file only its owner can read."""

    def __init__(self, path=None):
        self.path = Path(path or os.environ.get("MTOA_SECRETS_FILE")
                         or _profile_value("secrets.env_file")
                         or Path.home() / ".config" / "mtoa" / "secrets.env").expanduser()
        if not self.path.is_file():
            raise RuntimeError("no secrets file at %s" % self.path)
        if os.name == "posix" and self.path.stat().st_mode & 0o077:
            raise RuntimeError("%s is readable by others; chmod 600 it" % self.path)
        self.values = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            self.values[name.strip()] = value

    def get(self, name):
        if name not in self.values:
            raise RuntimeError("%s holds no %s" % (self.path, name))
        return self.values[name]

    def close(self):
        self.values = {}


class Command:
    """A store read one value at a time through its own command line tool."""

    def __init__(self, argv_for, label):
        self.argv_for, self.label = argv_for, label

    def get(self, name):
        try:
            done = subprocess.run(self.argv_for(name), capture_output=True, text=True,
                                  timeout=30)
        except (OSError, subprocess.SubprocessError) as problem:
            raise RuntimeError("%s is not reachable (%s)" % (self.label, problem))
        if done.returncode != 0 or not done.stdout.strip():
            raise RuntimeError("%s holds no %s" % (self.label, name))
        return done.stdout.rstrip("\n")

    def close(self):
        pass


def open_vault(tries=None, budget=None):
    """The vault, retrying a failed handshake until the tries or the budget run out. A missing name is
    never retried: that answer won't change."""
    tries = VAULT_START_TRIES if tries is None else tries
    budget = VAULT_START_BUDGET if budget is None else budget
    started = time.monotonic()
    deadline = started + budget
    pause = VAULT_RETRY_PAUSE
    want = min(VAULT_START_FIRST_TIMEOUT, VAULT_START_TIMEOUT)
    for attempt in range(1, tries + 1):
        # The last try gets whatever is left rather than a full timeout, so the budget is the whole
        # of what the caller waits for.
        left = deadline - time.monotonic()
        try:
            return Vault(round(max(1.0, min(want, left)), 1))
        except VaultUnreachable as exc:
            spent = time.monotonic() - started
            if attempt >= tries or spent + pause >= budget:
                raise VaultUnreachable("%s, in %d tr%s over %ds"
                                       % (exc, attempt, "y" if attempt == 1 else "ies",
                                          round(spent)))
            print("the vault did not answer (%s); trying again in %gs, %d of %d"
                  % (exc, pause, attempt + 1, tries), file=sys.stderr)
            time.sleep(pause)
            pause = min(pause * 2, VAULT_RETRY_PAUSE_CAP)
            want = min(want * 2, VAULT_START_TIMEOUT)


def open_backend():
    """The store the profile names, opened once for every credential asked for."""
    kind = (os.environ.get("MTOA_SECRETS_BACKEND")
            or _profile_value("secrets.backend") or "env").lower()
    if kind == "cryptofort":
        return open_vault()
    if kind == "env":
        return EnvFile()
    if kind == "keychain":
        return Command(lambda name: ["security", "find-generic-password", "-s", "mtoa",
                                     "-a", name, "-w"], "the Keychain")
    if kind in ("1password", "op"):
        vault = _profile_value("secrets.op_vault") or "mtoa"
        return Command(lambda name: ["op", "read", "op://%s/%s/credential" % (vault, name)],
                       "1Password")
    raise RuntimeError("secrets.backend %r is not one of cryptofort, env, keychain, "
                       "1password" % kind)


def main():
    argv = sys.argv[1:]
    if "--" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    split = argv.index("--")
    mappings, command = argv[:split], argv[split + 1:]
    if not command:
        print("nothing to run after --", file=sys.stderr)
        return 2

    env = dict(os.environ)
    vault, missing, down = None, [], None
    try:
        for pair in mappings:
            name, _, var = pair.partition("=")
            if not name or not var:
                print("%r is not <credential-name>=<ENV_VAR>" % pair, file=sys.stderr)
                return 2
            if down is not None:
                # The store is already known to be down, and asking it again
                # only spends another timeout per name on the same answer.
                missing.append("%s -> %s: %s" % (name, var, down))
                continue
            if vault is None:
                try:
                    vault = open_backend()
                except RuntimeError as exc:
                    print("unset: every credential (%s)" % exc, file=sys.stderr)
                    return subprocess.run(command, env=env).returncode
            try:
                env[var] = vault.get(name)
            except VaultUnreachable as exc:
                down = exc
                missing.append("%s -> %s: %s" % (name, var, exc))
            except RuntimeError as exc:
                missing.append("%s -> %s: %s" % (name, var, exc))
    finally:
        if vault is not None:
            vault.close()

    for row in missing:
        print("unset: %s" % row, file=sys.stderr)
    return subprocess.run(command, env=env).returncode


if __name__ == "__main__":
    sys.exit(main())
