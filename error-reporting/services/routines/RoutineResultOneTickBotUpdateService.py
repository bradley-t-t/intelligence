"""How much of the OneTickBot update's goal was due and met: the jar each machine holds."""


def onetickbot_update(now):
    """Due is two machines, the Mac and the PC, every night whether or not a game update came: each
    must hold a OneTickBot jar built on the current RuneLite release, which is the newest release on
    RuneLite's Maven repo that was published more than six hours before `now` (the six hours let the
    routine land, build and copy it). Met counts the machines whose jar, read on the machine itself,
    has runelite.title=OneTickBot and a runelite.version at or past that release: on the Mac, the jar
    the OneTickBot.app launcher would start (its own checkout build, or the Pi copy in
    ~/.runelite/onetickbot-dist when that one is newer); on the PC, %LOCALAPPDATA%\\OneTickBot\\
    OneTickBot.jar. Nothing the routine wrote is read. A machine that is off or asleep cannot be read
    and is left out of due for the night, since the routine can copy to it only once it wakes; when
    neither machine can be read the count raises, so the night is unknown, never a quiet pass."""
    import base64
    import email.utils
    import re
    import subprocess
    import urllib.request
    from datetime import timedelta

    grace = timedelta(hours=6)
    meta_url = "https://repo.runelite.net/net/runelite/injected-client/maven-metadata.xml"
    pom_url = "https://repo.runelite.net/net/runelite/injected-client/{v}/injected-client-{v}.pom"
    ssh_opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
                "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2"]

    def vt(v):
        return tuple(int(x) for x in re.findall(r"\d+", v or "0"))

    def get(url, method="GET"):
        req = urllib.request.Request(url, method=method, headers={"User-Agent": "Mozilla/5.0"})
        last = None
        for _ in range(3):
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.read().decode("utf-8", "replace"), r.headers
            except Exception as e:  # noqa: BLE001 - retried, then raised below
                last = e
        raise RuntimeError(f"{url} did not answer: {last}")

    # The release that must be installed: newest published at least `grace` before now.
    meta, _ = get(meta_url)
    releases = sorted({v for v in re.findall(r"<version>([^<]+)</version>", meta) if "SNAPSHOT" not in v}
                      | set(re.findall(r"<release>([^<]+)</release>", meta)), key=vt, reverse=True)
    required = None
    for v in releases[:4]:
        _, headers = get(pom_url.format(v=v), method="HEAD")
        published = email.utils.parsedate_to_datetime(headers["Last-Modified"])
        if published <= now - grace:
            required = v
            break
    if not required:
        raise RuntimeError("could not settle the RuneLite release that is due")

    def ssh(route, command, timeout=60):
        p = subprocess.run(["ssh", *ssh_opts, *route, command], capture_output=True, text=True,
                           timeout=timeout)
        if p.returncode == 255:
            raise ConnectionError((p.stderr or "ssh failed").strip().splitlines()[-1][:120])
        return p.stdout

    def reach(name, routes, command, timeout=60):
        errors = []
        for route in routes:
            try:
                return ssh(route, command, timeout)
            except (ConnectionError, subprocess.TimeoutExpired) as e:
                errors.append(f"{' -> '.join(route)}: {e}")
        unread.append(f"{name}: {'; '.join(errors)}")
        return None

    met, misses, unread = 0, [], []

    # The Mac: the same choice the OneTickBot.app launcher makes.
    mac_script = r"""
L=/Applications/OneTickBot.app/Contents/MacOS/OneTickBot
OWN=$HOME/Development/GitHub/Games/onetickbot/runelite-client/build/libs/onetickbot-0.1.0.jar
DIST=$HOME/.runelite/onetickbot-dist/OneTickBot.jar
p() { [ -f "$1" ] && unzip -p "$1" net/runelite/client/runelite.properties 2>/dev/null | sed -n "s/^runelite.$2=//p"; }
ok() { [ -f "$1" ] && unzip -tq "$1" >/dev/null 2>&1 && echo yes || echo no; }
if [ -x "$L" ]; then echo "launcher=$(grep -c onetickbot-dist "$L")"; else echo "launcher=none"; fi
echo "own_version=$(p "$OWN" version)"; echo "own_title=$(p "$OWN" title)"; echo "own_ok=$(ok "$OWN")"
echo "dist_version=$(p "$DIST" version)"; echo "dist_title=$(p "$DIST" title)"; echo "dist_ok=$(ok "$DIST")"
"""
    out = reach("the Mac", [["trenton-mac"]], mac_script, timeout=75)
    f = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line)
    if out is None:
        pass
    elif f.get("launcher") in (None, "", "none"):
        misses.append("Mac: no OneTickBot.app launcher to start a jar")
    else:
        own, dist = f.get("own_version", ""), f.get("dist_version", "")
        # The launcher only looks at the dist copy when its file exists and it names onetickbot-dist.
        use_dist = f.get("launcher") != "0" and dist and (not own or vt(dist) > vt(own))
        side = "dist" if use_dist else "own"
        version, title, intact = f.get(f"{side}_version", ""), f.get(f"{side}_title", ""), f.get(f"{side}_ok")
        if not version:
            misses.append("Mac: no OneTickBot jar to start")
        elif title != "OneTickBot" or intact != "yes":
            misses.append(f"Mac: the {side} jar it starts is {'damaged' if intact != 'yes' else 'not OneTickBot'}")
        elif vt(version) < vt(required):
            misses.append(f"Mac: plays {version}, not {required}")
        else:
            met += 1

    # The PC.
    ps = ("$f=Join-Path $env:LOCALAPPDATA 'OneTickBot\\OneTickBot.jar'; "
          "if (-not (Test-Path $f)) { 'state=missing'; exit 0 }; "
          "try { Add-Type -AssemblyName System.IO.Compression.FileSystem; "
          "$z=[IO.Compression.ZipFile]::OpenRead($f); "
          "$e=$z.GetEntry('net/runelite/client/runelite.properties'); "
          "$r=New-Object IO.StreamReader($e.Open()); $t=$r.ReadToEnd(); $r.Close(); $z.Dispose(); "
          "'state=ok'; $t } catch { 'state=damaged' }")
    enc = base64.b64encode(ps.encode("utf-16-le")).decode()
    command = f"powershell -NoProfile -EncodedCommand {enc}"
    out = reach("the PC", [["trentons-desktop"], ["trenton-mac", "ssh", *ssh_opts, "trentons-desktop"]],
                command, timeout=75)
    f = dict(line.strip().split("=", 1) for line in (out or "").splitlines() if "=" in line)
    state = f.get("state")
    if out is None:
        pass
    elif state == "missing":
        misses.append("PC: no OneTickBot.jar")
    elif state != "ok":
        misses.append("PC: OneTickBot.jar is damaged")
    elif f.get("runelite.title") != "OneTickBot":
        misses.append("PC: OneTickBot.jar is not a OneTickBot build")
    elif vt(f.get("runelite.version")) < vt(required):
        misses.append(f"PC: has {f.get('runelite.version') or 'no version'}, not {required}")
    else:
        met += 1

    if len(unread) == 2:
        raise RuntimeError("neither machine could be read: " + " | ".join(unread)[:180])
    return met, 2 - len(unread), misses[:10]
