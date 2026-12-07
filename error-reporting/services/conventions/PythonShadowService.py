#!/usr/bin/env python3
"""Finds a function that reads one of its module's own functions and then gives a local that name.
Python makes the name local for the whole function, so the earlier read raises UnboundLocalError,
which compiling the file never finds and only the run that reaches that line does.
Usage: PythonShadowService.py <file-or-directory> [...]. Prints one line per find; exits 1 when it finds any."""
import ast
import os
import sys


def files(paths):
    for path in paths:
        if os.path.isdir(path):
            for root, _, names in os.walk(path):
                for name in sorted(names):
                    if name.endswith(".py"):
                        yield os.path.join(root, name)
        elif path.endswith(".py"):
            yield path


def finds(path, tree):
    """One line per local that shadows a module function the same function already read."""
    top = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    for fn in [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]:
        # A nested function or lambda has a scope of its own, so its names are not this one's.
        nested = [n for n in ast.walk(fn) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                  and n is not fn]
        apart = {m for n in nested for m in ast.walk(n)}
        declared = {name for n in ast.walk(fn) if isinstance(n, ast.Global) for name in n.names}
        first = {"set": {}, "read": {}}
        for node in ast.walk(fn):
            if node in apart or not isinstance(node, ast.Name):
                continue
            seen = first["set" if isinstance(node.ctx, (ast.Store, ast.Del)) else "read"]
            seen[node.id] = min(seen.get(node.id, node.lineno), node.lineno)
        for name, line in sorted(first["set"].items()):
            if name in top and name not in declared and first["read"].get(name, line) < line:
                yield "%s:%d: %s() reads the module's %s() at line %d, then gives a local that name" % (
                    path, line, fn.name, name, first["read"][name])


def main(paths):
    found = 0
    for path in files(paths):
        try:
            tree = ast.parse(open(path, "rb").read(), path)
        except SyntaxError as error:
            print("%s: could not be read (%s)" % (path, error))
            found += 1
            continue
        for line in finds(path, tree):
            print(line)
            found += 1
    print("locals shadowing a function the same function read: %d" % found)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["."]))
