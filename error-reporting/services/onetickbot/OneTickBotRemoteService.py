"""Runs git, ssh and scp and reads URLs for the OneTickBot update, and tells a machine or a network
that is away from a command that failed."""
import http.client
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

HOME = Path.home()
ROOT = HOME / "onetickbot-update"
REPO = ROOT / "repo"

# A lossy Tailscale link can take over 15 s for the ssh handshake, hence ConnectTimeout=25.
# ServerAlive ends a dead connection in seconds instead of leaving it to the Python cap.
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=25",
            "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3"]
# What ssh and scp say when the machine, or the path to it, is the problem
# rather than the command. Matched lowercase against stderr.
AWAY_SIGNS = (
    "connection timed out", "connection refused", "connection reset",
    "banner exchange", "kex_exchange_identification", "no route to host",
    "host is down", "network is unreachable", "operation timed out",
    "timeout, server not responding", "closed by remote host",
    "connection closed", "lost connection", "broken pipe",
    "name or service not known", "could not resolve hostname",
)
# Hitting a cap this short means the machine is away; a longer cap running out means the work
# itself stalled, which needs attention.
AWAY_CAP = 300

# A remote git call that failed is read the other way round: everything the transport can complain
# about is the internet, and only these say a person is needed. Naming the failures instead would
# mean naming every wording libcurl has, and each one missed ends a tick as a crash; these are
# finite, because they are the only answers another minute cannot mend.
NET_FATAL_SIGNS = (
    "authentication failed", "could not read username", "could not read password",
    "invalid username or password", "terminal prompts disabled",
    "support for password authentication was removed",
    "repository not found", "permission denied", "access denied",
    "does not appear to be a git repository",
    "returned error: 401", "returned error: 403", "returned error: 404",
)
# git prefixes every transport failure of an https remote with this line, whatever libcurl called
# the thing that broke: a dropped handshake, an SSL timeout, a 503, a reset mid-transfer.
NET_TRANSPORT_SIGNS = (
    "unable to access", "could not read from remote repository",
    "the remote end hung up unexpectedly", "rpc failed",
)
# Every URL and every remote git call is retried, so a dropped handshake or a single bad answer
# costs seconds rather than the tick; three tries fit inside the three-minute tick.
NET_TRIES = 3
NET_WAIT = 5


class HostAway(Exception):
    """The machine could not be reached or stopped answering. Not news: the step keeps its backoff
    and the next tick redoes it."""


class NetAway(Exception):
    """The internet could not be reached or dropped mid-request. Never news here: the next tick is
    three minutes away, and an outage this routine could report is one it could not send."""


def away(text):
    low = (text or "").lower()
    return any(sign in low for sign in AWAY_SIGNS)


def net_away(text):
    """True when a remote git call failed in the transport rather than at the far side's door."""
    low = (text or "").lower()
    if any(sign in low for sign in NET_FATAL_SIGNS):
        return False
    return any(sign in low for sign in NET_TRANSPORT_SIGNS)


def log(msg):
    print(time.strftime("%H:%M:%S ") + msg, flush=True)


def run(cmd, cwd=None, check=True, timeout=None, env=None, input=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                       env=env, input=input, shell=isinstance(cmd, str))
    if check and p.returncode != 0:
        raise RuntimeError(f"{cmd if isinstance(cmd, str) else ' '.join(map(str, cmd))} exited "
                           f"{p.returncode}: {(p.stderr or p.stdout)[-1500:]}")
    return p


def git(*args, check=True, timeout=600):
    """Runs git in the checkout here, retrying a call the internet spoiled. A network failure that
    survives every try raises NetAway, not an update failure. Only the calls that talk to a remote
    can fail this way, and those are safe to repeat: a fetch asks again, and a push that landed
    before the answer was lost comes back up to date."""
    for attempt in range(1, NET_TRIES + 1):
        try:
            return run(["git", "-C", str(REPO), *args], check=check, timeout=timeout)
        except RuntimeError as e:
            if not net_away(str(e)):
                raise
            said = str(e).strip().splitlines()[-1][:300]
            if attempt == NET_TRIES:
                raise NetAway(said) from None
            log(f"git {args[0]} did not get out ({said}); trying again")
            time.sleep(NET_WAIT * attempt)


def ssh(host, command, timeout=60, check=True):
    """Runs `command` on `host`. Exit 255 is ssh's own failure, never the command's: a transport
    failure raises HostAway, anything else 255 raises whatever `check` says."""
    cmd = ["ssh", *SSH_OPTS, host, command]
    try:
        p = run(cmd, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        if timeout and timeout <= AWAY_CAP:
            raise HostAway(f"{host} did not answer within {timeout}s") from None
        raise
    if p.returncode == 255:
        line = (p.stderr or "").strip().splitlines()
        line = line[-1] if line else "ssh exited 255 without saying why"
        if away(p.stderr):
            raise HostAway(f"{host} did not answer: {line}")
        raise RuntimeError(f"ssh to {host} failed: {line}")
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))} exited "
                           f"{p.returncode}: {(p.stderr or p.stdout)[-1500:]}")
    return p


def scp(src, dst, timeout=900):
    """Copies to or from a machine. scp exits 1 for a lost connection and a missing file alike,
    so its message decides between HostAway and an error."""
    cmd = ["scp", "-q", *SSH_OPTS, str(src), str(dst)]
    try:
        p = run(cmd, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        if timeout and timeout <= AWAY_CAP:
            raise HostAway(f"{dst} did not answer within {timeout}s") from None
        raise
    if p.returncode != 0:
        err = (p.stderr or p.stdout or "").strip()
        last = err.splitlines()[-1] if err else f"scp exited {p.returncode}"
        if away(err):
            raise HostAway(f"the copy stopped: {last}")
        raise RuntimeError(f"{' '.join(map(str, cmd))} exited {p.returncode}: {err[-1500:]}")
    return p


def fetch(url, timeout=30):
    """Reads a URL, retrying transport failures, 429 and 5xx; a run of them raises NetAway.
    Any other answer is returned or raised as is."""
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    said = "nothing"
    for attempt in range(1, NET_TRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            # Caught before OSError, or a 404 would be retried as an outage. A 4xx stands;
            # 429 and 5xx (Cloudflare's 52x too) are retried like a dropped connection.
            if e.code != 429 and e.code < 500:
                raise
            said = f"HTTP {e.code}"
        except (OSError, http.client.HTTPException) as e:
            said = f"{type(e).__name__}: {e}"
        if attempt == NET_TRIES:
            break
        log(f"{url} did not answer ({said}); trying again")
        time.sleep(NET_WAIT * attempt)
    raise NetAway(f"{url} did not answer in {NET_TRIES} tries: {said}")
