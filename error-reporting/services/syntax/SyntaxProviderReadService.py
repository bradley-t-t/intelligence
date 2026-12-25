"""Reads what each AI service says it accepts and boils it down to the lines that matter to Syntax."""
import html
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path

from SyntaxProviderConstants import (
    CODEX_LATEST, OPENAI_CATALOGUE, OPENROUTER, PAGES, SETTING, VENDORS)

ROOT = Path.home() / "syntax-providers"
PAGE_FOLDER = ROOT / "pages"
CODEX = ROOT / "codex"
MACS = ("trenton-mini", "trenton-mac")
RECORDED = "/usr/bin/log show --last 7d --style compact --predicate 'subsystem == \"com.taylorurl.Syntax\"'"


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                return answer.read().decode("utf-8", "replace")
        except OSError:
            if attempt == 2:
                raise


def setting_lines(text):
    if re.search(r"<html|<!doctype html", text[:2000], re.I):
        text = re.sub(r"(?s)<(script|style).*?</\1>", "", text)
        text = html.unescape(re.sub(r"<[^>]+>", "\n", text))
    lines = (" ".join(line.split()) for line in text.splitlines())
    return sorted({line[:600] for line in lines if SETTING.search(line)})


def page(name):
    text = fetch(PAGES[name][1])
    (PAGE_FOLDER / f"{name}.txt").write_text(text)
    return setting_lines(text)


def catalogue():
    text = fetch(OPENAI_CATALOGUE)
    (PAGE_FOLDER / "openai-catalogue.txt").write_text(text)
    # One line for each model, so a new or changed model shows as one.
    code = " ".join(line for line in text.splitlines() if not line.strip().startswith(("//", "*", "/*")))
    return sorted(set(re.findall(r"'?gpt-[\w.-]+'?: ?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", " ".join(code.split()))
                      or setting_lines(text)))


def openrouter():
    text = fetch(OPENROUTER)
    (PAGE_FOLDER / "openrouter-models.json").write_text(text)
    lines = []
    for model in json.loads(text)["data"]:
        if model["id"].startswith(VENDORS) and ":" not in model["id"]:
            efforts = (model.get("reasoning") or {}).get("supported_efforts") or []
            lines.append(f"{model['id']}: efforts {' '.join(sorted(efforts)) or 'none'}")
    return sorted(lines)


def output(command, **options):
    done = subprocess.run(command, capture_output=True, text=True, timeout=300, **options)
    if done.returncode:
        raise RuntimeError(f"{command[0]} exited {done.returncode}: {(done.stderr or done.stdout)[-300:]}")
    return done.stdout


def flags(text):
    """Every flag by name, so one that goes shows as a change, and the lines about settings in full."""
    return sorted(set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", text)) | set(setting_lines(text)))


def claude_code():
    return flags(output(["claude", "--help"]))


def codex():
    version = json.loads(fetch(CODEX_LATEST))["version"]
    installed = CODEX / "node_modules/@openai/codex/package.json"
    if not installed.exists() or json.loads(installed.read_text())["version"] != version:
        CODEX.mkdir(parents=True, exist_ok=True)
        output(["npm", "install", "--silent", "--no-fund", "--no-audit", "--prefix", str(CODEX),
                f"@openai/codex@{version}"])
    home = ROOT / "codex-home"
    home.mkdir(exist_ok=True)
    program = str(CODEX / "node_modules/.bin/codex")
    return flags(output([program, "exec", "--help"], env=dict(os.environ, CODEX_HOME=str(home))))


def recorded():
    """What Syntax on the Macs could not send. It records the model and settings, never the words.
    A Mac that is asleep is read on a later day: its record goes back a week."""
    found, answered = set(), 0
    for mac in MACS:
        try:
            text = output(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", mac, RECORDED])
        except (RuntimeError, subprocess.TimeoutExpired):
            continue
        answered += 1
        found.update(re.findall(r"unsupported request: (.+)", text))
    if not answered:
        raise RuntimeError("neither Mac could be asked")
    return sorted(found)


SOURCES = {name: (service, lambda name=name: page(name)) for name, (service, _) in PAGES.items()}
SOURCES.update({
    "openai-catalogue": ("OpenAI", catalogue),
    "openrouter-models": ("OpenRouter", openrouter),
    "claude-code-help": ("Claude Code", claude_code),
    "codex-help": ("Codex", codex),
    "recorded-on-the-macs": ("Syntax", recorded),
})
