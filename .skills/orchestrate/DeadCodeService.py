#!/usr/bin/env python3
"""Count possible dead code in a git repo: retired names, and things defined but named nowhere else.

DeadCodeService.py <repo> [--list]   Prints leads, not proof. dead-code.md says how to prove one.
"""
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

CODE = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".swift", ".sh", ".java", ".go", ".rs", ".css"}
SKIP = re.compile(r"(^|/)(vendor|node_modules|dist|build)/|\.min\.|(^|/)(package-lock\.json|yarn\.lock|.*\.lock)$")
DEF = re.compile(
    r"^\s*(?:(?:export|default|public|private|internal|static|final|async|override|open|pub)\s+)*"
    r"(?:def|class|function\*?|func|fn|struct|enum|interface|type|const|let|var)\s+([A-Za-z_$][\w$]*)"
    r"|^([A-Z][A-Z0-9_]{2,})\s*=(?!=)|^([A-Za-z_]\w*)\s*\(\)\s*\{", re.M)
CSS = re.compile(r"\.(-?[A-Za-z_][\w-]*)(?=[^{}]*\{)")
WORD = re.compile(r"[A-Za-z_$][\w$]*")
CSSWORD = re.compile(r"-?[A-Za-z_][\w-]*")


def retired():
    for line in (Path(__file__).parent / "retired.md").read_text().splitlines():
        if line.startswith("|") and not re.match(r"\|\s*(Name|-)", line):
            names = line.split("|")[1]
            yield from (n.strip() for n in names.split(",") if n.strip())


def pattern(name):
    forms = "|".join(re.escape(f) for f in sorted({name, name.upper(), name.lower(), name.capitalize()}))
    return re.compile(rf"(?:(?<![A-Za-z])|(?<=[a-z])(?=[A-Z]))(?:{forms})(?![a-z])")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    repo, show = Path(sys.argv[1]).expanduser(), "--list" in sys.argv
    out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
    files = {}
    for name in out.decode().split("\0"):
        p = repo / name
        if not name or SKIP.search(name) or p.is_symlink() or not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        raw = p.read_bytes()
        if b"\0" not in raw[:8000]:
            files[name] = raw.decode("utf-8", "replace")

    pats = [(n, pattern(n)) for n in retired()]
    old = [(f, i, n, l.strip()) for f, t in files.items() for i, l in enumerate(t.splitlines(), 1)
           for n, p in pats if p.search(l)]
    old += [(f, 0, n, "(file name)") for f in files for n, p in pats if p.search(f)]

    words, csswords = Counter(), Counter()
    for t in files.values():
        words.update(w.lstrip("$") for w in WORD.findall(t))
        csswords.update(CSSWORD.findall(t))
    once = []
    for f, t in files.items():
        ext = Path(f).suffix
        if ext not in CODE or re.search(r"(^|/)tests?/", f):
            continue
        for m in (CSS if ext == ".css" else DEF).finditer(t):
            name = next(g for g in m.groups() if g)
            n = csswords[name.lstrip("$")] if ext == ".css" else words[name.lstrip("$")]
            if n == 1 and not name.startswith("__") and not re.match(r"test[_A-Z]|Test[A-Z]|.*Tests?$", name):
                at = m.start(m.lastindex)
                once.append((f, t.count("\n", 0, at) + 1, name))
    print(f"retired-name lines: {len(old)}")
    print(f"defined but named nowhere else: {len(once)}")
    if show:
        for f, i, n, l in old:
            print(f"retired\t{f}:{i}\t{n}\t{l[:120]}")
        for f, i, n in once:
            print(f"unused?\t{f}:{i}\t{n}")


main()
