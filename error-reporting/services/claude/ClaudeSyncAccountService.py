"""Puts the skills on the owner's Claude account, where Projects and cloud sessions load them from.

The account follows the marketplace file on main, which names one exact commit of this repository, held by a tag. That commit
is the public copy under the names Claude loads, so the account only ever gets files the door has passed."""

import base64
import json
import tempfile

from ClaudeSyncMainService import MAIN_URL, on_main
from ClaudeSyncRunService import REPO, public_path, run, write_files

MARKET = ".claude-plugin/marketplace.json"
PLUGIN = "sunday"
TAG = "account-skills"
# Sunday's own app icon, read from its repository so a new one reaches the plugin by itself.
LOGO = "repos/bradley-t-t/sunday/contents/clients/ios/app/Assets.xcassets/AppIcon.appiconset/icon.png"
MANIFEST = {"name": PLUGIN, "description": "The skills used in every session, from .skills in %s." % REPO,
            "author": {"name": "Trenton Taylor"}}


def plugin_files(source, public):
    """The plugin's files, as path -> (bytes, mode). public holds .skills as main will have it."""
    files = {rel: public[public_path(rel)] for rel in source.get("files") or {}
             if rel.startswith("skills/") and public_path(rel) in public}
    whole = {rel.split("/")[1] for rel in files if rel.endswith("/SKILL.md")}
    files = {rel: held for rel, held in files.items() if rel.split("/")[1] in whole}
    if not files:
        raise RuntimeError("no skill is public yet, so the account was given nothing")
    # No version is set: Claude then takes each new commit as an update.
    files[".claude-plugin/plugin.json"] = ((json.dumps(MANIFEST, indent=2) + "\n").encode(), None)
    files[".claude-plugin/icon.png"] = (base64.b64decode(run("gh", "api", LOGO, "--jq", ".content")), None)
    return files


def staged(files, folder):
    """Stages the plugin in a new repository. Returns its tree id."""
    run("git", "init", "--quiet", folder)
    write_files(folder, files)
    run("git", "add", "--all", cwd=folder)
    return run("git", "write-tree", cwd=folder).strip()


def is_current(files):
    """Whether the commit the marketplace file on main names holds exactly these files."""
    market = on_main(MARKET)
    if not market:
        return False
    pinned = json.loads(market)["plugins"][0]["source"]["sha"]
    with tempfile.TemporaryDirectory(prefix="account-skills-") as folder:
        tree = staged(files, folder)
    return run("gh", "api", "repos/%s/git/commits/%s" % (REPO, pinned), "--jq", ".tree.sha").strip() == tree


def publish(files):
    """Pushes the plugin under its tag. Returns the marketplace file that names the commit."""
    with tempfile.TemporaryDirectory(prefix="account-skills-") as folder:
        staged(files, folder)
        run("git", "commit", "--quiet", "-m", "Hold the skills as the account loads them", cwd=folder)
        commit = run("git", "rev-parse", "HEAD", cwd=folder).strip()
        run("git", "push", "--quiet", "--force", MAIN_URL, "HEAD:refs/tags/" + TAG, cwd=folder, timeout=300)
    source = {"source": "github", "repo": REPO, "ref": TAG, "sha": commit}
    market = {"name": "taylorurl", "owner": MANIFEST["author"],
              "plugins": [{"name": PLUGIN, "description": MANIFEST["description"], "source": source}]}
    return (json.dumps(market, indent=2) + "\n").encode()
