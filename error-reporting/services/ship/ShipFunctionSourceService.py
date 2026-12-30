#!/usr/bin/env python3
"""What an edge function is on main and what it is live: main's files for it, its live source and settings, the
deploy that makes them the same, and the harmless request that shows it starts. Decides nothing."""
import email
import json
import os
import re
import time
import tomllib
import urllib.error
import urllib.request
import uuid

API = "https://api.supabase.com/v1/projects/"
AGENT = "ship-functions/1.0"
TOP = "supabase/functions"
IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(?\s*)(['"])(\.{1,2}/[^'"]+)\1""")
COMMENT = re.compile(r"/\*.*?\*/|(?:^|(?<=\s))//[^\n]*", re.S)
# A function that answers a preflight, or turns a wrong method away, does no work on an OPTIONS request.
HARMLESS = re.compile(r"""['"]OPTIONS['"]|\.method\s*!==?\s*['"]""")


class Refused(RuntimeError):
    """Supabase answered no, or a file on main asks for something this step does not know how to deploy."""


class Lost(RuntimeError):
    """Supabase could not be reached or answered with a fault of its own, which says nothing about the function."""


def call(path, token, body=None, kind=None, accept="application/json", tries=3):
    """One Management API call. A read is asked again after a fault; a call with a body never is."""
    head = {"Authorization": "Bearer " + token, "User-Agent": AGENT, "Accept": accept}
    if kind:
        head["Content-Type"] = kind
    for attempt in range(1, tries + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(API + path, data=body, headers=head), timeout=90) as answer:
                return answer.headers.get("content-type", ""), answer.read()
        except urllib.error.HTTPError as error:
            again = error.code == 429 or error.code >= 500
            fault = (Lost if again else Refused)(
                "Supabase answered %d: %s" % (error.code, error.read().decode("utf-8", "replace")[:300]))
        except (urllib.error.URLError, OSError) as error:
            fault, again = Lost("Supabase could not be reached: %s" % error), True
        if body is not None or not again or attempt == tries:
            raise fault
        time.sleep(4 * attempt)


def live_functions(ref, token):
    return {one["slug"]: one for one in json.loads(call(ref + "/functions", token)[1])}


def live_files(ref, slug, token):
    """The live source as {path under supabase/functions: text}, or None when it was bundled too long ago to read."""
    kind, body = call("%s/functions/%s/body" % (ref, slug), token, accept="multipart/form-data")
    if "multipart" not in kind:
        return None
    parts = email.message_from_bytes(b"Content-Type: " + kind.encode() + b"\r\n\r\n" + body).get_payload()
    files, entry = {}, None
    for part in parts:
        name, held = part.get_filename(), part.get_payload(decode=True)
        if name:
            files[name] = held.decode("utf-8")
        else:
            entry = json.loads(held).get("deno2_entrypoint_path")
    if not entry:
        return None
    home, own = os.path.dirname(entry), slug + "/index.ts"
    # The paths keep whatever folder the deploy was run from, so they are put back under the functions folder.
    if entry == own or entry.endswith("/" + own):
        top = entry[:-len(own)]
        return {name[len(top):] if name.startswith(top) else name: text for name, text in files.items()}
    return {os.path.normpath(os.path.join(slug, os.path.relpath(name, home))): text for name, text in files.items()}


def settings(root):
    """What supabase/config.toml says of each function."""
    try:
        with open(os.path.join(root, "supabase", "config.toml"), "rb") as handle:
            return tomllib.load(handle).get("functions") or {}
    except FileNotFoundError:
        return {}


def names(root):
    top = os.path.join(root, TOP)
    if not os.path.isdir(top):
        return []
    return sorted(n for n in os.listdir(top) if n[0] not in "_." and os.path.isfile(os.path.join(top, n, "index.ts")))


def read(root, path):
    with open(os.path.join(root, TOP, path), encoding="utf-8", newline="") as handle:
        return handle.read()


def main_files(root, slug):
    """Every file main holds for one function: its entry, all it imports, directly or through another, and the
    import map. Returns (the files, the import map's path or None)."""
    extra = set(settings(root).get(slug) or {}) - {"verify_jwt"}
    if extra:
        raise Refused("supabase/config.toml sets %s for it, which this step does not deploy" % ", ".join(sorted(extra)))
    files, waiting = {}, [slug + "/index.ts"]
    while waiting:
        path = waiting.pop()
        if path in files or path.startswith("..") or not os.path.isfile(os.path.join(root, TOP, path)):
            continue
        files[path] = read(root, path)
        if not path.endswith(".json"):
            waiting += [os.path.normpath(os.path.join(os.path.dirname(path), found))
                        for _, found in IMPORT.findall(COMMENT.sub("", files[path]))]
    maps = [m for m in (slug + "/deno.json", slug + "/deno.jsonc", "import_map.json")
            if os.path.isfile(os.path.join(root, TOP, m))]
    if maps:
        files[maps[0]] = read(root, maps[0])
    return files, maps[0] if maps else None


def same(live, files, slug):
    """Whether what is live is what main holds. A file main has and the bundle lacks holds types alone, because
    a new import that carries code changes the file that imports it."""
    return bool(live) and slug + "/index.ts" in live and all(files.get(path) == text for path, text in live.items())


def deploy(ref, slug, files, import_map, verify_jwt, token):
    mark = uuid.uuid4().hex
    about = {"name": slug, "entrypoint_path": "%s/%s/index.ts" % (TOP, slug), "verify_jwt": verify_jwt}
    if import_map:
        about["import_map_path"] = "%s/%s" % (TOP, import_map)
    parts = [('name="metadata"', "application/json", json.dumps(about))]
    parts += [('name="file"; filename="%s/%s"' % (TOP, path), "application/octet-stream", text)
              for path, text in sorted(files.items())]
    body = "".join("--%s\r\nContent-Disposition: form-data; %s\r\nContent-Type: %s\r\n\r\n%s\r\n" % (mark, name, kind, text)
                   for name, kind, text in parts) + "--%s--\r\n" % mark
    return json.loads(call("%s/functions/deploy?slug=%s" % (ref, slug), token, body.encode("utf-8"),
                           "multipart/form-data; boundary=" + mark)[1])


def starts(ref, slug, files):
    """Asks the live function for a preflight, which no handler does work on. Returns why it did not start, "" when it
    did, or None when its code has nothing that turns such a request away, so it was not asked. Raises Lost when it
    could not be reached at all, which says nothing of the code."""
    if not HARMLESS.search(COMMENT.sub("", "\n".join(files.values()))):
        return None
    ask = urllib.request.Request("https://%s.supabase.co/functions/v1/%s" % (ref, slug), method="OPTIONS", headers={
        "User-Agent": AGENT, "Origin": "https://example.com", "Access-Control-Request-Method": "POST"})
    why = lost = ""
    for attempt in range(3):
        if attempt:
            time.sleep(4)
        try:
            with urllib.request.urlopen(ask, timeout=30) as answer:
                status, head = answer.status, answer.headers
        except urllib.error.HTTPError as error:
            status, head = error.code, error.headers
        except (urllib.error.URLError, OSError) as error:
            lost = "it could not be reached: %s" % error
            continue
        # Only a request the function itself handled carries this header; the gateway's own answers do not.
        if status < 500 and head.get("x-deno-execution-id"):
            return ""
        why = "it answered %d %s" % (status, head.get("sb-error-code") or "")
    if not why:
        raise Lost(lost)
    return why.strip()
