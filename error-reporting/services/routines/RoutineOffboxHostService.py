"""Reaches the hosts offbox.json names over ssh, and says which of them have been quiet too long."""
import json
import os
import subprocess

# How long a host may stay quiet before that is a problem. The Mac mini is always on, so its second
# missed hourly run in a row is reported. The MacBook may stay closed for good, so its silence never is.
SILENT_HOURS = {"trenton-mini": 1.5}
# One connection per host for the whole run: the aliveness check opens it and every probe to that
# host rides it, so a run makes two connections rather than one per entry. ControlPersist lets it
# close itself once the run is over.
CONTROL = os.path.expanduser("~/routine-logs/offbox-ssh-%h")
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ControlMaster=auto",
       "-o", "ControlPath=" + CONTROL, "-o", "ControlPersist=30"]
# Each try waits this long for the host to answer the command.
TRY_SECONDS = 40


def drop_master(host):
    """Close the shared connection to a host, so the next try opens a fresh one."""
    try:
        subprocess.run(SSH + ["-O", "exit", host], capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        pass


def carried(host, command, feed=None):
    """(result, "") once ssh carried the command to the host and the host answered it, or
    (None, why) when the connection itself never got it there. ssh's own 255 with nothing from the
    command is the connection failing rather than an answer about the job, so it is tried once more
    over a fresh connection: a stalled banner on one connection says nothing about the job."""
    why = "the connection timed out"
    for _ in (1, 2):
        try:
            done = subprocess.run(SSH + [host, command], input=feed, capture_output=True,
                                  text=True, timeout=TRY_SECONDS)
        except subprocess.TimeoutExpired:
            why = "the connection timed out"
        else:
            if done.returncode != 255 or done.stdout.strip():
                return done, ""
            why = said(done)
        drop_master(host)
    return None, why


def answers(host, cache):
    """True when the host takes an ssh connection. Asked once per host."""
    if host not in cache:
        done, _ = carried(host, "echo up")
        cache[host] = done is not None and done.stdout.strip().endswith("up")
    return cache[host]


def off_at_its_end(host):
    """True when the tailnet itself says this host is not on it while this machine's own link is
    working, so the host is off or asleep at its end and nothing here can wake it. A Mac asleep with
    its lid shut takes no ssh, holds no address on the home network, and refuses a wake over the
    network outright, so a repair turn sent after its silence can only hand the words back - which is
    what the 30-hour silence from 2026-12-20 05:40 UTC cost on 21 December.
    The link is counted as working only when tailscaled is Running and some other machine on the
    tailnet is online, because tailscaled keeps answering from its last netmap after this machine
    loses the network: without that clause a fault on this end would read as the far end sleeping.
    False whenever that cannot be shown, and false for a host the tailnet calls online, which is a
    machine that is awake and refusing this one - a fault with a cause here and worth a turn."""
    try:
        done = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True,
                              timeout=TRY_SECONDS)
        state = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False
    peers = list((state.get("Peer") or {}).values())
    if state.get("BackendState") != "Running" or not any(peer.get("Online") for peer in peers):
        return False
    short = host.split(".")[0].lower()
    for peer in peers:
        names = [peer.get("HostName") or "", (peer.get("DNSName") or "").split(".")[0]]
        if short in [name.lower() for name in names if name]:
            return peer.get("Online") is False
    # A host the tailnet has never heard of is not explained by sleep.
    return False


def silent(up, now, state):
    """(problems, calls) for each host in SILENT_HOURS that has not answered within its limit: the
    owner's call when the tailnet says it is off at its own end, and this machine's problem
    otherwise."""
    # Only a host in SILENT_HOURS is asked about, so only those keep a line.
    seen = state["hosts"] = {host: at for host, at in state["hosts"].items() if host in SILENT_HOURS}
    problems, calls = [], []
    for host, limit in sorted(SILENT_HOURS.items()):
        if answers(host, up):
            seen[host] = now
            continue
        # A host with no record yet starts its clock now.
        quiet = (now - seen.setdefault(host, now)) / 3600
        if quiet > limit:
            if off_at_its_end(host):
                calls.append("%s has not answered for %d hours; it is off or asleep at its own end,"
                             " and nothing here can wake it" % (host, quiet))
            else:
                problems.append("%s has not answered for %d hours" % (host, quiet))
    return problems, calls


def said(done):
    """One readable line of what a failed probe saw: whitespace collapsed and repeated lines dropped
    (schtasks prints a task once per trigger), so the state stays visible."""
    raw = done.stdout.strip() or done.stderr.strip()
    if not raw:
        return "no output"
    seen, rows = set(), []
    for line in raw.splitlines():
        line = " ".join(line.split())
        if line and line not in seen:
            seen.add(line)
            rows.append(line)
    return " | ".join(rows)[:200]
