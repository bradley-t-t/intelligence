"""How Storage Upkeep reaches a store: HTTPS, commands, and one statement run on a database."""
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from StorageUpkeepConfig import API


class Unreadable(RuntimeError):
    """A store, or part of one, that could not be read or changed."""


def ident(name):
    return '"%s"' % name.replace('"', '""')


def call(url, headers=None, body=None, timeout=60, again=True):
    """One HTTPS call. A read is asked again after a gateway fault; a change never is."""
    host = urllib.parse.urlsplit(url).netloc
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers=dict(
        {"User-Agent": "sunday-storage-upkeep/1.0", "Content-Type": "application/json"}, **(headers or {})))
    for attempt in (1, 2, 3):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as answer:
                return json.loads(answer.read().decode() or "null")
        except urllib.error.HTTPError as error:
            fault = Unreadable("%s answered %d %s" % (host, error.code, error.read().decode("utf-8", "replace")[:200]))
            if not again or error.code not in (429, 500, 502, 503, 504):
                raise fault
        except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError) as error:
            fault = Unreadable("%s: %s" % (host, getattr(error, "reason", error)))
            if not again:
                raise fault
        if attempt < 3:
            time.sleep(4 * attempt)
    raise fault


def run(cmd, timeout=300, **more):
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **more)
    if done.returncode:
        raise Unreadable("%s: %s" % (" ".join(cmd[:3]), (done.stderr or done.stdout).strip()[-250:]))
    return done.stdout


def supabase_token():
    token = os.environ.get("SUPABASE_ACCESS_TOKEN")
    if not token:
        raise Unreadable("SUPABASE_ACCESS_TOKEN is not set; run under with-credential.py")
    return {"Authorization": "Bearer " + token}


def reader(ref, store):
    """A function that runs one statement on the store and returns its rows."""
    if store["how"] == "supabase":
        url = "%s/v1/projects/%s/database/query" % (API, ref)
        return lambda text, change=False: call(url, supabase_token(), {"query": text}, again=not change) or []
    env = dict(line.split("=", 1) for line in os.environ.get(store["env"], "").splitlines() if "=" in line)
    address = env.get(store["key"], "").strip().strip("\"'")
    host = re.search(r"@([^/:?]+)", address)
    if not host:
        raise Unreadable("%s holds no %s" % (store["env"], store["key"]))
    return lambda text, change=False: call("https://%s/sql" % host.group(1), {"Neon-Connection-String": address},
                                           {"query": text, "params": []}, again=not change)["rows"]


def number(value):
    return float(value or 0)
