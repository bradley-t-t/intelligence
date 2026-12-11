#!/usr/bin/env python3
"""Checks each site in config.json and records when one goes down or comes back.
The status page reads state.json and history.jsonl; failures.jsonl logs when each failure starts."""

import http.client
import json
import os
import random
import socket
import ssl
import struct
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
# Where the device guard keeps what it knows about each machine, including which it has retired.
GUARD_STATE = os.path.join(os.path.expanduser("~"), "device-guard", "state.json")
STATE_PATH = os.path.join(BASE, "state.json")
HISTORY_PATH = os.path.join(BASE, "history.jsonl")
FAILURES_PATH = os.path.join(BASE, "failures.jsonl")
USER_AGENT = "sunday-uptime-monitor/1.0"
# What a client site's pause page carries; see check_site.
PAUSED_HEADER = "x-site-paused"
# Asked only for a `public_dns` site, and asked of two so one resolver having a
# bad minute does not read here as a door being shut.
PUBLIC_RESOLVERS = ("1.1.1.1", "8.8.8.8")
# Enough of a body to judge a health answer by, and not enough to hold a page.
MAX_BODY_BYTES = 65536
# While a site stays down, how often its failing checks keep being written
# down. The onset is what a diagnosis needs; the rest is just volume.
FAILURE_REPEAT_SECONDS = 3600


def _a_records(host, resolver, timeout):
    """One A query, asked of one resolver. There is no stdlib client for this."""
    header = struct.pack(">HHHHHH", random.randint(0, 0xFFFF), 0x0100, 1, 0, 0, 0)
    question = b"".join(bytes([len(p)]) + p.encode("idna") for p in host.split(".")) + b"\x00"
    packet = header + question + struct.pack(">HH", 1, 1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.settimeout(timeout)
        sock.sendto(packet, (resolver, 53))
        data, _ = sock.recvfrom(4096)
    finally:
        sock.close()

    if data[:2] != packet[:2]:
        raise ValueError("answered a different query")

    at = 12
    while data[at]:
        at += data[at] + 1
    at += 5

    found = []
    for _ in range(struct.unpack(">H", data[6:8])[0]):
        while True:
            label = data[at]
            if label & 0xC0:  # a compression pointer ends the name
                at += 2
                break
            at += 1
            if not label:
                break
            at += label
        rtype, _klass, _ttl, length = struct.unpack(">HHIH", data[at:at + 10])
        at += 10
        if rtype == 1 and length == 4:
            found.append(socket.inet_ntoa(data[at:at + length]))
        at += length
    return found


def resolve_public(host, timeout):
    """The addresses the internet reaches a name at, and why if none."""
    fault = "no resolver answered"
    for resolver in PUBLIC_RESOLVERS:
        try:
            found = _a_records(host, resolver, timeout)
        except Exception as error:
            fault = "%s: %s" % (resolver, error or type(error).__name__)
            continue
        if found:
            return found, None
        fault = "%s has no address for it" % resolver
    return [], fault


def fetch_pinned(url, timeout):
    """The same request, sent to the address the internet would reach.
    The name still goes in SNI and the Host header, so the same virtual host answers."""
    parts = urlsplit(url)
    host = parts.hostname
    port = parts.port or (80 if parts.scheme == "http" else 443)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query

    addresses, fault = resolve_public(host, timeout)
    if not addresses:
        return None, b"", {}, "public DNS for %s: %s" % (host, fault)

    faults = []
    for address in addresses:
        connection = None
        try:
            raw = socket.create_connection((address, port), timeout=timeout)
            if parts.scheme == "https":
                raw = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            connection = http.client.HTTPSConnection(host, port, timeout=timeout)
            connection.sock = raw
            connection.request("GET", target, headers={"Host": host, "User-Agent": USER_AGENT})
            response = connection.getresponse()
            return response.status, response.read(MAX_BODY_BYTES), dict(response.getheaders()), None
        except Exception as error:
            faults.append("%s: %s" % (address, error or type(error).__name__))
        finally:
            if connection is not None:
                connection.close()
    return None, b"", {}, "; ".join(faults)


def body_says_up(body, expect):
    """Whether the body carries what a healthy answer carries."""
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return False, "the body is not JSON"
    if not isinstance(payload, dict):
        return False, "the body is not a JSON object"
    for key, wanted in expect.items():
        if payload.get(key) != wanted:
            return False, "%s is %s, not %s" % (
                key, json.dumps(payload.get(key)), json.dumps(wanted))
    return True, None


def check_site(site, timeout):
    """Whether the site answered, what it said, and whether it is paused on purpose."""
    url = site["url"]
    accept = tuple(site.get("accept", ()))
    expect = site.get("expect_json") or {}

    if site.get("public_dns"):
        status, body, headers, fault = fetch_pinned(url, timeout)
        if fault:
            return False, fault, False
        paused = status == 503 and headers.get(PAUSED_HEADER)
        if paused:
            return True, "paused (%s)" % paused, True
        if not 200 <= status < 400 and status not in accept:
            return False, "HTTP %d" % status, False
        if expect:
            ok, why = body_says_up(body, expect)
            if not ok:
                return False, "HTTP %d but %s" % (status, why), False
        return True, "HTTP %d" % status, False

    request = Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            if expect:
                ok, why = body_says_up(response.read(MAX_BODY_BYTES), expect)
                if not ok:
                    return False, "HTTP %d but %s" % (response.status, why), False
            return True, "HTTP %d" % response.status, False
    except HTTPError as error:
        # A site paused over an unpaid invoice answers 503 with this header.
        # It is down on purpose, so it counts as up and nobody is alerted.
        if error.code == 503 and error.headers.get(PAUSED_HEADER):
            return True, "paused (%s)" % error.headers.get(PAUSED_HEADER), True
        # Some backends answer probes with an auth challenge; a listed status
        # still proves the host is up, unlike the DNS failure a dead one gives.
        return error.code in accept, "HTTP %d" % error.code, False
    except URLError as error:
        return False, str(error.reason), False
    except Exception as error:
        return False, str(error) or type(error).__name__, False


def humanize(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return "%d min" % max(1, seconds // 60)
    if seconds < 86400:
        return "%dh %dm" % (seconds // 3600, seconds % 3600 // 60)
    return "%dd %dh" % (seconds // 86400, seconds % 86400 // 3600)


def load_state():
    try:
        with open(STATE_PATH) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w") as handle:
        json.dump(state, handle, indent=2)
    os.replace(tmp_path, STATE_PATH)


def retired_devices():
    """The machines the device guard has retired after days without an answer. It drops `retired` the moment
    one answers again, so a site it serves is checked again from the next run with nothing else to change."""
    try:
        with open(GUARD_STATE) as handle:
            devices = json.load(handle).get("devices") or {}
    except (OSError, ValueError, AttributeError):
        return set()
    return {name for name, entry in devices.items() if isinstance(entry, dict) and entry.get("retired")}


def main():
    with open(CONFIG_PATH) as handle:
        config = json.load(handle)
    sites = config["sites"]
    timeout = config.get("timeout_seconds", 12)
    threshold = config.get("fail_threshold", 3)

    state = load_state()
    now = time.time()

    # A site served by a machine the device guard has retired is not down, it is gone: it cannot come back
    # until the machine does, so checking it reports an outage that only grows and that nothing here can
    # end. It leaves the list with its machine, and its record goes with it so the status page and anything
    # reading state.json stop counting the outage. `device` on a site is the whole tie between the two, so
    # the next machine retired needs no change here - only that its sites name it.
    retired = retired_devices()
    parked = [site for site in sites if site.get("device") in retired]
    sites = [site for site in sites if site.get("device") not in retired]
    for site in parked:
        state.pop(site["url"], None)
        print("%s left out: %s is retired" % (site["name"], site["device"]))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda site: check_site(site, timeout), sites))

    # One history line per transition, never one per failing check.
    transitions = []
    # Every failing check's onset, which is a different question from alerting.
    failures = []

    for site, (ok, detail, paused) in zip(sites, results):
        entry = state.setdefault(site["url"], {"fails": 0, "down": False, "down_since": None})
        # The status page reads this to leave the site off while the pause lasts.
        if paused:
            entry["paused"] = True
        else:
            entry.pop("paused", None)
        if ok:
            if entry["down"]:
                print("%s is back up after %s (%s)" % (
                    site["name"], humanize(now - (entry["down_since"] or now)), detail))
                transitions.append((site, "up", detail))
                entry["down"] = False
                entry["down_since"] = None
            entry["fails"] = 0
            entry.pop("failure_logged", None)
        else:
            entry["fails"] += 1
            if entry["fails"] == 1:
                entry["down_since"] = now
            print("%s failing (%d/%d): %s" % (site["name"], entry["fails"], threshold, detail))
            last_logged = entry.get("failure_logged") or 0
            if entry["fails"] <= threshold or now - last_logged >= FAILURE_REPEAT_SECONDS:
                failures.append((site, entry["fails"], detail))
                entry["failure_logged"] = now
            if entry["fails"] >= threshold and not entry["down"]:
                transitions.append((site, "down", detail))
                entry["down"] = True

    if transitions:
        with open(HISTORY_PATH, "a") as handle:
            for site, change, detail in transitions:
                handle.write(json.dumps({"at": now, "url": site["url"], "name": site["name"], "state": change, "detail": detail}) + "\n")

    if failures:
        with open(FAILURES_PATH, "a") as handle:
            for site, fails, detail in failures:
                handle.write(json.dumps({"at": now, "url": site["url"], "name": site["name"], "fails": fails, "detail": detail}) + "\n")

    save_state(state)

    # Always ok: routine-deliver.py needs it to close the ticket, and a down site already has its
    # own alert, so raising it here would report one outage twice.
    down = [site["name"] for site in sites if state.get(site["url"], {}).get("down")]
    print("ROUTINE-STATUS: ok checked %d site(s)%s" % (
        len(sites), "; %d still down: %s" % (len(down), ", ".join(down)) if down else ""))


if __name__ == "__main__":
    main()
