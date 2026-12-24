"""What one janitor run was asked to do, and the report it fills in and prints."""
import os
import socket
import sys

DRY = "--dry-run" in sys.argv
PUSH_ONLY = "--push-only" in sys.argv
OWNERS = {a.lower() for a in sys.argv[1:] if not a.startswith("--")}
ROOTS = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--root=")]
ROOT = ROOTS[0] if ROOTS else os.path.join(os.path.expanduser("~"), "Development")
DAY = 86400
report = {"host": socket.gethostname(), "checkouts": 0, "pushed": [], "swept": [], "left": [], "errors": [],
          "dropped": [], "kept": []}
