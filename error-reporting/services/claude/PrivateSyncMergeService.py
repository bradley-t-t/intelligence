#!/usr/bin/env python3
"""Joins two edits of one JSON list when they are to different entries, for private-sync.sh.

  PrivateSyncMergeService.py <agreed> <mac> <pi> <out>   write both edits to <out>; exit 1, writing nothing, when they meet

An item of a list whose items all have a slug is one entry, taken whole from the side that changed it.
Anything else both sides changed is left for a person: choosing one would lose the other.
"""
import json
import sys

GONE = object()


class Meet(Exception):
    """Both sides changed the same thing."""


def same(a, b):
    if a is GONE or b is GONE:
        return a is b
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def by_slug(value):
    """The list's items by slug, or None when they can't be told apart."""
    if not isinstance(value, list) or not all(isinstance(item, dict) and isinstance(item.get("slug"), str) for item in value):
        return None
    items = {item["slug"]: item for item in value}
    return items if len(items) == len(value) else None


def merge(agreed, mac, pi, whole=False):
    if same(mac, pi) or same(pi, agreed):
        return mac
    if same(mac, agreed):
        return pi
    if whole:
        raise Meet
    if all(isinstance(side, dict) for side in (agreed, mac, pi)):
        return merge_items(agreed, mac, pi)
    sides = [by_slug(side) for side in (agreed, mac, pi)]
    if None in sides:
        raise Meet
    # Joined by slug, an order only one side changed would be dropped without a word.
    kept = [[slug for slug in side if all(slug in other for other in sides)] for side in sides]
    if not kept[0] == kept[1] == kept[2]:
        raise Meet
    return list(merge_items(*sides, whole=True).values())


def merge_items(agreed, mac, pi, whole=False):
    joined = {}
    for key in dict.fromkeys([*pi, *mac]):
        value = merge(agreed.get(key, GONE), mac.get(key, GONE), pi.get(key, GONE), whole)
        if value is not GONE:
            joined[key] = value
    return joined


def main(agreed, mac, pi, out):
    try:
        sides = []
        for path in (agreed, mac, pi):
            with open(path, encoding="utf-8") as file:
                sides.append(json.load(file))
        text = json.dumps(merge(*sides), indent=1, ensure_ascii=False) + "\n"
    except (Meet, OSError, ValueError):
        return 1
    with open(out, "w", encoding="utf-8") as file:
        file.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]) if len(sys.argv) == 5 else __doc__)
