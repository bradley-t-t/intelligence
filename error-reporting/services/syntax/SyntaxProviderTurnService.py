"""The three Claude turns. One reads the pages and writes down what the services accept, one has to prove each
disagreement with a line on a page, and one changes Syntax. None can run a command or open a page."""
import json
import os
import shutil
import subprocess

from SyntaxProviderConstants import CLOSED_WORDS, OPEN_PATHS
from SyntaxProviderProbeService import malformed, unsettle
from SyntaxProviderReadService import PAGE_FOLDER, ROOT

MODEL = os.environ.get("ROUTINE_MODEL", "claude-opus-5-5")
MINUTES = 40
SHORTEST_QUOTE = 15
DESK = ROOT / "desk"
ACCEPTED = ROOT / "accepted.json"


def turn(prompt, folder):
    done = subprocess.run(
        ["claude", "-p", "--model", MODEL, "--tools", "Read,Grep,Glob,Edit,Write", "--permission-mode", "acceptEdits",
         "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence"],
        cwd=folder, input=f"[SCHEDULED TASK syntax-providers]\n\n{prompt}", capture_output=True, text=True,
        timeout=MINUTES * 60)
    print(f"turn ended {done.returncode}: {done.stdout[-900:].strip()}", flush=True)
    if done.returncode:
        raise RuntimeError(f"a turn stopped: {(done.stderr or done.stdout)[-300:]}")


def lay_out(accepted, checkout):
    """What a reading turn may see: the pages, the list, and what Syntax sends, without the settings it offers."""
    shutil.rmtree(DESK, ignore_errors=True)
    shutil.copytree(PAGE_FOLDER, DESK / "pages")
    shutil.copytree(checkout / "app/services/assistants", DESK / "syntax")
    shutil.copy(checkout / "app/constants/assistants/AssistantProviderConstants.swift", DESK / "syntax")
    (DESK / "accepted.json").write_text(json.dumps(accepted, indent=1))


def read_pages(changes, accepted, checkout):
    """What the services accept now, and what else the reader found, from the pages alone."""
    lay_out(accepted, checkout)
    (DESK / "changes.txt").write_text(changes)
    prompt = (ROOT / "syntax-reader.prompt.md").read_text()
    for _ in range(2):
        turn(prompt, DESK)
        try:
            found = json.loads((DESK / "accepted.json").read_text())
            verdict = json.loads((DESK / "verdict.json").read_text())
            fault = malformed(found)
        except (OSError, ValueError) as error:
            fault = str(error)
        if not fault:
            return found, verdict
        prompt += f"\n\nYour last answer could not be used: {fault}. Put it right."
    raise RuntimeError(f"the reader's list could not be used: {fault}")


def proven(faults, accepted, checkout):
    """The faults that a line on a page proves. The others are written into the list as unclear and dropped, so
    nothing in Syntax changes on a guess."""
    doubted = [one for one in faults if one.get("field") and one["field"] != "unknown"]
    if not doubted:
        return faults
    lay_out(accepted, checkout)
    (DESK / "faults.txt").write_text("\n".join(f"{number}. {one['text']}" for number, one in enumerate(doubted, 1)))
    turn((ROOT / "syntax-proof.prompt.md").read_text(), DESK)
    proof = json.loads((DESK / "proof.json").read_text())
    pages = {path.name: " ".join(path.read_text().split()) for path in (DESK / "pages").iterdir()}
    dropped = []
    for number, one in enumerate(doubted, 1):
        given = proof.get(str(number)) or {}
        quote = " ".join(str(given.get("quote", "")).split())
        if len(quote) < SHORTEST_QUOTE or quote not in pages.get(given.get("page"), ""):
            unsettle(accepted, one)
            dropped.append(one)
    print(f"proof: {len(doubted) - len(dropped)} of {len(doubted)} proven by a line on a page", flush=True)
    return [one for one in faults if one not in dropped]


def fix(checkout, changes, faults):
    prompt = (ROOT / "syntax-fixer.prompt.md").read_text()
    turn(prompt.replace("{{FAULTS}}", "\n".join(one["text"] for one in faults[:150])).replace("{{CHANGES}}", changes[:30000]), checkout)


def closed(changed, added):
    """Why a change may not be released, or None. The pages are other people's words, so what they led to is
    held to the files that describe the services, and may not reach anywhere new."""
    strange = [path for path in changed if not OPEN_PATHS.match(path)]
    if strange:
        return f"it touches {', '.join(strange[:5])}"
    word = CLOSED_WORDS.search("\n".join(added))
    return f"it adds {word.group(0)}" if word else None
