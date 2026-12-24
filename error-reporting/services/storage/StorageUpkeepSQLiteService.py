"""Finds the database files on every machine, and counts one SQLite file against the storage standard."""
import os
import re
import sqlite3
import subprocess
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

from StorageUpkeepConfig import SNAKE
from StorageUpkeepReadService import Unreadable, ident


def count_sqlite(ref, store):
    path = os.path.expanduser(ref.split(":", 1)[1])
    if not os.path.isfile(path):
        return [("unlisted", store["name"], "is listed and its file is gone")], []
    faults = []
    try:
        base = sqlite3.connect("file:%s?mode=ro" % urllib.parse.quote(path), uri=True, timeout=20)
        names = [r[0] for r in base.execute("select name from sqlite_master where type = 'table' and name not like "
                                            "'sqlite_%' and sql not like '%VIRTUAL%'")]
        shadows = tuple(r[0] + "_" for r in base.execute("select name from sqlite_master where sql like '%VIRTUAL TABLE%'"))
        names = [n for n in names if not (shadows and n.startswith(shadows))]
        for name in names:
            columns = base.execute("pragma table_info(%s)" % ident(name)).fetchall()
            for bad in [n for n in [name] + [c[1] for c in columns] if not SNAKE.match(n)]:
                faults.append(("name", name if bad == name else "%s.%s" % (name, bad), "is not snake_case"))
            if not any(c[5] for c in columns):
                faults.append(("primary_key", name, "has no primary key"))
            leads = [[c[2] for c in base.execute("pragma index_info(%s)" % ident(i[1]))][:1]
                     for i in base.execute("pragma index_list(%s)" % ident(name)).fetchall()]
            leads += [[c[1]] for c in columns if c[5] == 1]
            for k in base.execute("pragma foreign_key_list(%s)" % ident(name)).fetchall():
                if [k[3]] not in leads:
                    faults.append(("fk_index", "%s(%s)" % (name, k[3]), "is a foreign key with no index"))
        base.close()
    except sqlite3.Error as error:
        raise Unreadable("sqlite: %s" % error)
    return faults, names


APP_FILES = re.compile(r"/(Library|Pictures|node_modules|Archives|AppData|\.[^/]+|cdata|repair-work|storage-upkeep)(/|$)"
                       r"|first_party_sets|\.photoslibrary", re.I)
FIND = {
    "pi": "find ~ -xdev -maxdepth 6 \\( -name node_modules -o -name '.?*' -o -name Archives \\) -prune -o -type f "
          "\\( -name '*.sqlite' -o -name '*.sqlite3' -o -name '*.db' \\) -size +8k -print",
    "mac": "mdfind -onlyin ~ 'kMDItemFSName == \"*.sqlite\" || kMDItemFSName == \"*.sqlite3\" || kMDItemFSName == \"*.db\"'",
    # Only where code lives: a sweep of the whole profile takes the PC a minute and finds games.
    "pc": "dir /s /b /a-d Development\\*.sqlite Development\\*.sqlite3 Development\\*.db IdeaProjects\\*.sqlite "
          "IdeaProjects\\*.sqlite3 IdeaProjects\\*.db 2>nul",
}
MACHINES = (("pi", None, "pi"), ("mini", "trenton-mini", "mac"), ("macbook", "trenton-mac", "mac"), ("pc", "trentons-desktop", "pc"))


def database_files():
    """Every database file on every machine that no app owns: ({machine:path}, machines that did not answer)."""
    found, away = set(), []

    def one(machine):
        name, host, kind = machine
        cmd = ["bash", "-c", FIND[kind]] if not host else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, FIND[kind]]
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return name, None
        return name, done.stdout.splitlines() if done.returncode in (0, 1) else None
    with ThreadPoolExecutor(4) as pool:
        for name, lines in pool.map(one, MACHINES):
            if lines is None:
                away.append(name)
                continue
            for line in filter(None, (text.strip().replace("\\", "/") for text in lines)):
                path = re.sub(r"^(/home/[^/]+|/Users/[^/]+|[A-Z]:/Users/[^/]+)", "~", line)
                if not APP_FILES.search(path):
                    found.add("%s:%s" % (name, path))
    return found, away
