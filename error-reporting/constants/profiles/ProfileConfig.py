#!/usr/bin/env python3
"""The owner's names and settings, from $OWNER_CONFIG or ~/.config/owner/owner.json. An unset key falls back to DEFAULTS, which name nobody.

  owner_config.py get <key> [default]   print one value by dotted key (a list or object as JSON)
  owner_config.py path                  print the file in use, or nothing
  owner_config.py show                  print the merged settings as JSON
  owner_config.py render <file> [name]  print a prompt file with the profile's values filled in
  owner_config.py overlay <file> <repository path>
                                        print a repository file with its private twin laid over it
"""
import copy
import json
import os
import sys
from pathlib import Path

DEFAULTS = {
    "user": {
        "name": "",
        "email": "",
        # The identity commits are made under on the host.
        "git_name": "",
        "git_email": "",
        # The words a prompt uses for the owner. A profile sets its own; these
        # read correctly for anyone.
        "pronouns": {"subject": "they", "object": "them", "possessive": "their"},
    },
    "assistant": {"name": "Sunday", "wake_word": "sunday"},
    "github": {
        # Owners whose repositories follow the one-branch workflow. Anything
        # else is somebody else's and is left alone.
        "owners": [],
        # The private repository the setup sync reconciles ~/.claude against.
        "mirror": "",
        # Where the host files tickets and the routines read them back.
        "tickets": "",
        # A repository whose deploys are watched under a different slug.
        "elsewhere": {},
    },
    "host": {
        # How this machine reaches the always-on host: ssh alias, public URL, the services'
        # account and home, and the voice server's port.
        "ssh": "",
        "url": "",
        "user": "",
        "home": "",
        "lan_name": "",
        "lan_ip": "",
        "tailnet_ip": "",
        "voice_port": 8794,
        # What the public status page calls everything behind the sites.
        "status_name": "Cloud Services",
    },
    # The owner's computer as the host reaches it (ssh alias), its home, and the session id of
    # the chat there that takes voice work.
    "desk": {"ssh": "", "home": "", "session": ""},
    # The sender of a routine's own mail and the credential name of its key; it only goes to user.email.
    "notify": {"mail_from": "", "mail_credential": "resend-api-key"},
    "secrets": {"backend": "env"},
    # The studio or agency the owner builds sites under, when there is one: its
    # own site, the checkout that holds it, and the bar every client site carries.
    "agency": {},
    "desktop": {"keep_folders": []},
    # Words the voice says wrong as written: [{"name", "pattern", "say"}], where
    # `pattern` is a regular expression whose group `w` is the word.
    "voice": {"pronounce": []},
}

_CACHE = {}

# Files that belong to a repository and stay out of it: each sits here at the path it would have there.
PRIVATE = Path.home() / ".config" / "owner" / "intelligence"
# What tells one object in a list from the next. A list item with none of these is only ever added.
IDENTITY = ("slug", "id", "key", "until")


def candidates():
    explicit = os.environ.get("OWNER_CONFIG")
    if explicit:
        return [Path(explicit).expanduser()]
    home = Path.home()
    return [home / ".config" / "owner" / "owner.json"]


def path():
    """The settings file in use, or None where none exists."""
    for candidate in candidates():
        if candidate.is_file():
            return candidate
    return None


def _merge(base, over):
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load():
    """DEFAULTS with the settings file laid over them, reread when the file changes. A file that
    doesn't parse is reported and ignored, so a typo can't break a hook that runs on every call."""
    found = path()
    key = None
    if found is not None:
        try:
            key = (str(found), found.stat().st_mtime_ns)
        except OSError:
            found = None
    if key in _CACHE:
        return copy.deepcopy(_CACHE[key])
    merged = copy.deepcopy(DEFAULTS)
    if found is not None:
        try:
            data = json.loads(found.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _merge(merged, data)
        except (OSError, ValueError) as problem:
            sys.stderr.write("owner_config: %s is unreadable (%s); using defaults\n"
                             % (found, problem))
    _CACHE.clear()
    _CACHE[key] = merged
    return copy.deepcopy(merged)


def get(key, default=None):
    """One value by dotted key, or `default` where it is missing or empty."""
    node = load()
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    if node in (None, "", [], {}):
        return default
    return node


def private_file(repo_path):
    """The private twin of a repository path, or None where this machine holds none."""
    twin = PRIVATE / repo_path
    return twin if twin.is_file() else None


def _identity(item):
    if isinstance(item, dict):
        return next((item[k] for k in IDENTITY if k in item), None)
    return item[0] if isinstance(item, list) and item and isinstance(item[0], str) else None


def overlaid(base, over):
    """`over` laid on `base`: objects merge by key, a list of objects or rows by what identifies each item, a
    list of plain values gains the new ones, and null leaves the base's value. Neither argument is changed."""
    if over is None:
        return copy.deepcopy(base)
    if isinstance(base, dict) and isinstance(over, dict):
        return {**copy.deepcopy(base), **{k: overlaid(base.get(k), v) for k, v in over.items()}}
    if not (isinstance(base, list) and isinstance(over, list)):
        return copy.deepcopy(over)
    out = copy.deepcopy(base)
    for item in over:
        name = _identity(item)
        at = next((i for i, held in enumerate(out) if name is not None and _identity(held) == name), None)
        if at is None:
            if isinstance(item, (dict, list)) or item not in out:
                out.append(copy.deepcopy(item))
        elif isinstance(item, dict):
            out[at] = overlaid(out[at], item)
        else:
            # A row is read by position, so each place in it is laid over the same place.
            row = out[at] + [None] * (len(item) - len(out[at]))
            out[at] = [overlaid(held, new) for held, new in zip(row, item)] + row[len(item):]
    return out


def overlay_text(text, repo_path):
    """A repository file's text with its private twin laid over it: JSON is merged, anything else is followed by it."""
    twin = private_file(repo_path)
    if twin is None:
        return text
    more = twin.read_text(encoding="utf-8")
    if str(repo_path).endswith(".json"):
        return json.dumps(overlaid(json.loads(text), json.loads(more)), indent=2, ensure_ascii=False) + "\n"
    return text.rstrip("\n") + "\n" + more


def owners():
    """The GitHub owners as slug prefixes, ready for str.startswith."""
    return tuple(o.strip().rstrip("/") + "/" for o in (get("github.owners") or [])
                 if o and o.strip())


def render(text, extra=None):
    """Fill the profile's values into text: each key of `values` below as `{key}`, plus `extra`.
    Only those exact tokens change, so other braces (code, JSON) are left alone."""
    pron = get("user.pronouns") or {}
    values = {
        "user": get("user.name") or "the owner",
        "assistant": get("assistant.name") or "Sunday",
        "he": pron.get("subject") or "they",
        "him": pron.get("object") or "them",
        "his": pron.get("possessive") or "their",
        "git_name": get("user.git_name") or get("user.name") or "",
        "git_email": get("user.git_email") or get("user.email") or "",
        "tickets": get("github.tickets") or "",
        "mirror": get("github.mirror") or "",
        "host_ssh": get("host.ssh") or "",
        "host_lan": get("host.lan_name") or get("host.ssh") or "",
        "host_url": get("host.url") or "",
        "host_home": get("host.home") or str(Path.home()),
        "desk_ssh": get("desk.ssh") or "",
        "agency": get("agency.name") or "",
        "agency_domain": get("agency.domain") or "",
    }
    values.update(extra or {})
    for name, value in values.items():
        text = text.replace("{%s}" % name, str(value))
        cap = "{%s}" % (name[:1].upper() + name[1:])
        if cap in text:
            text = text.replace(cap, str(value)[:1].upper() + str(value)[1:])
    return text


def _print(value):
    if isinstance(value, (dict, list)):
        print(json.dumps(value))
    elif value is not None:
        print(value)


def main(argv):
    verb = argv[1] if len(argv) > 1 else ""
    if verb == "get" and len(argv) >= 3:
        _print(get(argv[2], argv[3] if len(argv) > 3 else None))
        return 0
    if verb == "path":
        found = path()
        if found:
            print(found)
        return 0 if found else 1
    if verb == "show":
        print(json.dumps(load(), indent=2))
        return 0
    if verb == "overlay" and len(argv) == 4:
        sys.stdout.write(overlay_text(Path(argv[2]).read_text(encoding="utf-8"), argv[3]))
        return 0
    if verb == "render" and len(argv) >= 3:
        # The prompt with every placeholder filled, plus this routine's own passages from the
        # profile (`routines.<name>`), each in place of its {placeholder}.
        try:
            text = Path(argv[2]).read_text(encoding="utf-8")
        except OSError as problem:
            sys.stderr.write("owner_config: cannot read %s (%s)\n" % (argv[2], problem))
            return 1
        own = get("routines.%s" % argv[3]) if len(argv) > 3 else None
        extra = {k: v for k, v in (own or {}).items() if isinstance(v, str)}
        sys.stdout.write(render(text, extra))
        return 0
    sys.stderr.write(__doc__.split("\n\n", 4)[-1] + "\n")
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv))
