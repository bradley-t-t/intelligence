"""Tries a Syntax checkout on the stand-in service and says what the services would refuse, and what they
accept that Syntax does not offer. The Mac mini builds the app and runs the probe."""
import json
import re
import shutil
import subprocess
from pathlib import Path

from SyntaxProviderConstants import EFFORT_FIELDS, LEFT_OUT, SAME_SPEED, USUAL
from SyntaxProviderReadService import PAGE_FOLDER, ROOT

BUILD = Path.home() / ".config/owner/syntax/scripts/mini-build.sh"
PROBE = ROOT / "probe"
BUILD_ID = "providers"
MINI = "trenton-mini"
SERVICES = {"claude", "openai", "gemini", "grok", "mistral", "deepseek", "groq", "ollama", "lmstudio", "llamacpp", "custom"}
FIELDS = {*EFFORT_FIELDS, "verbosity", "service_tier", "speed", "temperature", "thinking.type", "thinking.budget_tokens",
          "never_together", "unclear"}
REFUSED = "is sent and not accepted"
MISSING = "is accepted and not offered"


def malformed(accepted):
    """Why the list of what services accept cannot be used, or None."""
    if set(accepted) != SERVICES:
        return f"the services must be exactly {sorted(SERVICES)}"
    for service, models in accepted.items():
        if not isinstance(models, dict) or not models:
            return f"{service} has no models"
        for model, rules in models.items():
            unclear = rules.get("unclear", {})
            if not isinstance(unclear, dict) or not all(isinstance(values, list) for values in unclear.values()):
                return f"{service} {model} unclear must hold a list for each field"
            strange = (set(rules) | set(unclear)) - FIELDS
            if strange:
                return f"{service} {model} has unknown fields {sorted(strange)}"
            for field, values in rules.items():
                if field != "unclear" and not isinstance(values, list) and not (field == "temperature" and values is True):
                    return f"{service} {model} {field} must be a list"
    return None


def fault(service, model, field, value, kind):
    return {"service": service, "model": model, "field": field, "value": value, "kind": kind,
            "text": f"{service} {model}: {field} {value} {kind}"}


def refused(requests):
    """What Syntax sent and the services do not take, each once."""
    found = {}
    for request in requests:
        if request["refused"]:
            field, _, value = request["refused"].partition(" ")
            one = fault(request["service"], request["model"], field, value, REFUSED)
            found[one["text"]] = one
    return list(found.values())


def not_offered(accepted, requests):
    """Values a service takes that Syntax never sent, for the settings a user would want to choose."""
    sent = {}
    for request in requests:
        for field, value in request.items():
            sent.setdefault((request["service"], request["model"], field), set()).add(value)
    missing = []
    for service, models in accepted.items():
        for model, rules in models.items():
            for field in (*EFFORT_FIELDS, "verbosity", "service_tier", "speed"):
                wanted = set(rules.get(field) or []) - LEFT_OUT - USUAL
                if field == "service_tier":
                    wanted = {SAME_SPEED.get(value, value) for value in wanted}
                elif field != "speed" and len(wanted) < 2:
                    continue
                missing += [fault(service, model, field, value, MISSING)
                            for value in sorted(wanted - sent.get((service, model, field), set()))]
    return missing


def unsettle(accepted, one):
    """Writes down that the pages do not settle a value, so it is neither refused nor asked for."""
    rules = accepted[one["service"]][one["model"]]
    if one["field"] == "never":
        rules.pop("never_together", None)
        return
    values = rules.get(one["field"])
    if isinstance(values, list):
        same = {value for value in values if SAME_SPEED.get(value, value) == one["value"]}
        rules[one["field"]] = [value for value in values if value not in same]
    unclear = rules.setdefault("unclear", {})
    if one["field"] == "temperature":
        unclear["temperature"] = []
    elif unclear.get(one["field"]) != []:
        unclear[one["field"]] = sorted({*unclear.get(one["field"], []), one["value"]})


def probe(checkout, accepted):
    """Every fault found, or an empty list. One that is about a setting names it. Raises when the probe itself could
    not run."""
    beside = checkout / "provider-probe"
    shutil.rmtree(beside, ignore_errors=True)
    shutil.copytree(PROBE, beside)
    (beside / "accepted.json").write_text(json.dumps(accepted))
    shutil.copy(PAGE_FOLDER / "openrouter-models.json", beside)
    folder = f"/private/tmp/runs-syntax-{BUILD_ID}"
    source = f"{folder}/src"
    # One run at a time holds the lock, so a folder that is already there was left by one that was stopped.
    subprocess.run(["ssh", "-n", "-o", "BatchMode=yes", MINI, f"rm -rf {folder}"], timeout=120, check=False)
    done = subprocess.run([str(BUILD), str(checkout), BUILD_ID, f"zsh {source}/provider-probe/probe.sh"],
                          capture_output=True, text=True, timeout=1800, stdin=subprocess.DEVNULL)
    shutil.rmtree(beside)
    lines = done.stdout.splitlines()
    errors = [line for line in lines if "error:" in line]
    # The app itself built, so these are the probe's own, and no change to Syntax's settings can settle them.
    if "FAILED compile" in lines:
        raise RuntimeError(f"the probe could not be built against Syntax: {' | '.join(errors)[:400]}")
    if errors:
        return [{"text": line} for line in errors[:20]]
    if not any(line.startswith("BUILT") for line in lines):
        raise RuntimeError(f"the Mac mini could not build Syntax: {(done.stdout + done.stderr)[-400:]}")
    tried = next((int(line.split()[1]) for line in lines if re.fullmatch(r"TRIED \d+", line)), 0)
    requests = [json.loads(line) for line in lines if line.startswith("{")]
    if not tried or not requests:
        raise RuntimeError(f"the probe did not finish: {(done.stdout[-300:] + done.stderr[-300:])}")
    faults = refused(requests)
    told = {(one["service"], one["model"]) for one in faults}
    for line in sorted({line.removeprefix("FAILED ") for line in lines if line.startswith("FAILED ")}):
        if tuple(line.split(":")[0].split(" ", 1)) not in told:
            faults.append({"text": line})
    missing = not_offered(accepted, requests)
    print(f"probe: {tried} tried, {len(faults)} not accepted, {len(missing)} not offered", flush=True)
    return faults + missing
