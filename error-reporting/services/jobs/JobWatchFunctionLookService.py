"""How Job Watch sees whether every edge function runs the code main holds. Ship Watch deploys them and keeps its own
record; nothing here reads that record or shares its code. Both sides are asked again: Supabase and GitHub."""
import concurrent.futures
import email
import hashlib
import json
import os
import sys
import tomllib
import urllib.error
import urllib.request

from JobWatchReadService import USER_AGENT, Unreadable, gh, gh_text, http_json, management_token

sys.path.insert(0, os.path.join(os.path.expanduser("~"), ".claude", "skills", "conventions"))
try:
    from PersonalReposService import not_his  # noqa: E402
except ModuleNotFoundError:
    from personal_repos import not_his  # noqa: E402

API = "https://api.supabase.com/v1/projects/%s/functions"
HOLDERS = """query($o: String!) { repositoryOwner(login: $o) { repositories(first: 100, isArchived: false,
  ownerAffiliations: OWNER) { nodes { nameWithOwner object(expression: "HEAD:supabase/functions") { oid } } } } }"""


def blob(data):
    """The name git gives a file with this content."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def running(token, ref, slug):
    """{path under supabase/functions: git's name for the content} of one live function, or None when Supabase cannot
    give its source back."""
    request = urllib.request.Request((API + "/%s/body") % (ref, slug), headers={
        "Authorization": "Bearer " + token, "User-Agent": USER_AGENT, "Accept": "multipart/form-data"})
    try:
        with urllib.request.urlopen(request, timeout=45) as answer:
            kind, body = answer.headers.get("content-type", ""), answer.read()
    except (urllib.error.URLError, OSError) as error:
        raise Unreadable("the live source of %s: %s" % (slug, error))
    if "multipart" not in kind:
        return None
    entry, held = None, {}
    for part in email.message_from_bytes(b"Content-Type: " + kind.encode() + b"\r\n\r\n" + body).get_payload():
        if part.get_filename():
            held[part.get_filename()] = blob(part.get_payload(decode=True))
        else:
            entry = json.loads(part.get_payload(decode=True)).get("deno2_entrypoint_path")
    if not entry:
        return None
    folder = os.path.dirname(entry)
    return {os.path.normpath(os.path.join(slug, os.path.relpath(name, folder))): mark for name, mark in held.items()}


def one_repo(token, repo, ref):
    """What is wrong with the live functions of one repo."""
    tree = gh("api", "repos/%s/git/trees/HEAD?recursive=1" % repo)
    if tree.get("truncated"):
        raise Unreadable("%s: GitHub cut its list of files short" % repo)
    top = "supabase/functions/"
    main = {one["path"][len(top):]: one["sha"] for one in tree["tree"] if one["path"].startswith(top)}
    slugs = sorted(path.split("/")[0] for path in main if path.count("/") == 1 and path.endswith("/index.ts"))
    wanted = {}
    if any(one["path"] == "supabase/config.toml" for one in tree["tree"]):
        wanted = tomllib.loads(gh_text("api", "repos/%s/contents/supabase/config.toml" % repo, "-H",
                                       "Accept: application/vnd.github.raw")).get("functions") or {}
    live = {one["slug"]: one for one in http_json(API % ref, {"Authorization": "Bearer " + token})[0]}

    def wrong(slug):
        if slug not in live:
            return "is not live at all"
        if live[slug]["verify_jwt"] != (wanted.get(slug) or {}).get("verify_jwt"):
            return "does not check sign-ins the way supabase/config.toml says"
        held = running(token, ref, slug)
        if held is None:
            return "gives no live source back to compare"
        # A file that holds types alone is left out of what goes live, so only what is live is compared.
        apart = sorted(path for path, mark in held.items() if main.get(path) != mark)
        if apart or slug + "/index.ts" not in held:
            return "runs code main does not hold: %s" % (", ".join(apart[:3]) or "its entry file is missing")
        return ""

    with concurrent.futures.ThreadPoolExecutor(6) as pool:
        return ["%s %s %s" % (repo, slug, why) for slug, why in zip(slugs, pool.map(wrong, slugs)) if why]


def functions(conf):
    """Every live edge function that is not what main holds, and every repo with functions nothing deploys."""
    with open(os.path.expanduser(conf["projects"])) as handle:
        refs = {one["repo"]: ref for ref, one in json.load(handle)["stores"].items()
                if one["how"] == "supabase" and one.get("repo")}
    token, out = management_token(), []
    for owner in conf["owners"]:
        found = gh("api", "graphql", "-f", "query=" + HOLDERS, "-f", "o=" + owner)
        for one in found["data"]["repositoryOwner"]["repositories"]["nodes"]:
            repo = one["nameWithOwner"]
            if one["object"] and not not_his(repo):
                out += one_repo(token, repo, refs[repo]) if repo in refs else [
                    "%s holds edge functions and no Supabase project is listed for it, so nothing deploys them" % repo]
    return out
