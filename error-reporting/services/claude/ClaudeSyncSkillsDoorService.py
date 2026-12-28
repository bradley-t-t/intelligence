"""What a skill's text must pass before it is public: no client's name, no secret, and a reader that finds nothing private."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor

from ClaudeSyncStateService import BASE

ORGANIZATION = "TaylorURL"
# The organization's repositories that are not a client's. Any other is taken for a client's until it is listed here.
OWN = {".github", ".shared", "taylorurl-com", "domebreak-com", "smyrnatools-com", "tiretracker"}
# Names no repository shows, one a line. The file is private because the names are.
MORE_NAMES = os.path.expanduser("~/.config/owner/intelligence/error-reporting/constants/claude/private-names.txt")
# The shared check's own scan, so a value it would refuse on GitHub never gets there.
SCAN = ("TaylorURL/.github", "ship/leaks.mjs")
PROMPT = os.path.join(BASE, "skills-reader.txt")
MODEL = "opus"
READ_SECONDS = 300
READERS = 3
BATCH = 60000
SCHEMA = {"type": "object", "required": ["lines"], "additionalProperties": False, "properties": {"lines": {
    "type": "array", "items": {"type": "object", "required": ["path", "line", "kind"], "additionalProperties": False,
                               "properties": {"path": {"type": "string"}, "line": {"type": "integer"},
                                              "kind": {"type": "string"}}}}}}
WORD = re.compile(r"[A-Za-z]{5,}")


class Undecided(Exception):
    pass


def client_names():
    """Every client's name as one lowercase word, from the live list of repositories, their sites and the private list."""
    done = subprocess.run(["gh", "repo", "list", ORGANIZATION, "--limit", "500", "--json", "name,homepageUrl"],
                          capture_output=True, text=True, timeout=120)
    found = json.loads(done.stdout) if done.returncode == 0 else []
    if not OWN & {repo["name"] for repo in found}:
        raise RuntimeError("the list of client repositories could not be read, so no skill was copied")
    names = set()
    for repo in found:
        if repo["name"] in OWN or repo["name"].startswith(tuple(own + "-" for own in OWN)):
            continue
        site = re.sub(r"^https?://(www\.)?", "", repo["homepageUrl"] or "").split("/")[0]
        names |= {repo["name"].rsplit("-", 1)[0], site.split(".")[0]}
    with open(MORE_NAMES, encoding="utf-8") as handle:
        names |= {line.strip() for line in handle if line.strip()}
    return {re.sub(r"[^a-z]", "", name.lower()) for name in names} - {""}


def is_name(word, names):
    """Whether a word is a client's name or its start, as "Acme" is of "acmeplumbing". A short word counts only as a name is
    written, with a capital."""
    low = word.lower()
    return low in names or ((word[0].isupper() or len(low) > 8) and any(name.startswith(low) for name in names))


def named(text, names):
    """The numbers of the lines that name a client."""
    return [at for at, line in enumerate(text.splitlines(), 1) if any(is_name(w, names) for w in WORD.findall(line))]


def without_names(text, names):
    """The text with each client's name put as "a client", or "client" inside a path or a run's name."""
    def swap(found):
        if not is_name(found.group(), names):
            return found.group()
        around = text[max(found.start() - 1, 0):found.start()] + text[found.end():found.end() + 1]
        return "client" if re.search(r"[-/_@]", around) else "a client"
    return WORD.sub(swap, text)


def secret_lines(checkout):
    """What the shared scan refuses in the checkout's newest commit, one line each. A scan that cannot run raises."""
    shown = subprocess.run(["gh", "api", "repos/%s/contents/%s" % SCAN, "-H", "Accept: application/vnd.github.raw"],
                           capture_output=True, text=True, timeout=60)
    if shown.returncode or "Nothing private is added." not in shown.stdout:
        raise RuntimeError("the shared secret scan could not be fetched")
    with tempfile.TemporaryDirectory() as folder:
        script = os.path.join(folder, "leaks.mjs")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(shown.stdout)
        done = subprocess.run(["node", script], cwd=checkout, capture_output=True, text=True, timeout=180)
    if done.returncode == 0 and "Nothing private is added." in done.stdout:
        return []
    return [line.split("::")[-1] for line in done.stdout.splitlines() if line.startswith("::error")] or [
        "the scan stopped: %s" % (done.stderr or done.stdout).strip()[-200:]]


def batches(fresh):
    """The new lines of every file as texts the reader can take in one go, a file cut only where it is longer than one."""
    text = ""
    for path, lines in fresh.items():
        text += "=== %s\n" % path
        for at, line in lines:
            row = "%d %s\n" % (at, line)
            if len(text) + len(row) > BATCH:
                yield text
                text = "=== %s\n" % path
            text += row
    if text:
        yield text


def read(prompt, text):
    """What the reader reports in one batch, as a list of {path, line, kind}."""
    command = [shutil.which("claude") or "/usr/bin/claude", "-p", "--safe-mode", "--tools", "",
               "--no-session-persistence", "--model", MODEL, "--output-format", "json", "--json-schema", json.dumps(SCHEMA)]
    try:
        done = subprocess.run(command, input=prompt + "\n" + text, capture_output=True, text=True, timeout=READ_SECONDS,
                              cwd=tempfile.gettempdir(), env=dict(os.environ, LOCAL_FIRST="off"))
        return json.loads(done.stdout)["structured_output"]["lines"]
    except subprocess.TimeoutExpired:
        raise Undecided("no answer in %d seconds" % READ_SECONDS)
    except (ValueError, KeyError, TypeError):
        raise Undecided("exit %d with no verdict" % done.returncode)


def private_lines(fresh):
    """path -> why, for each file with a line the reader says must not be public. No clear answer raises Undecided."""
    with open(PROMPT, encoding="utf-8") as handle:
        prompt = handle.read()
    found = {}
    with ThreadPoolExecutor(READERS) as pool:
        answers = list(pool.map(lambda text: read(prompt, text), batches(fresh)))
    for one in sum(answers, []):
        if one["path"] not in fresh:
            raise Undecided("it named a file it was not given")
        found.setdefault(one["path"], []).append("line %d: %s" % (one["line"], one["kind"][:60]))
    return {path: ", ".join(whys[:5]) for path, whys in found.items()}
