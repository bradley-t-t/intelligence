"""What one Storage Upkeep run is set to: dry or not, its day, its folders and the limits both counts share."""
import datetime
import os
import re
import sys

DRY = "--dry-run" in sys.argv
HOME = os.environ.get("STORAGE_UPKEEP_HOME", os.path.expanduser("~/storage-upkeep"))
STATE, CLONES, SAVED = (os.path.join(HOME, n) for n in ("state.json", "repos", "saved"))
API = "https://api.supabase.com"
TODAY = datetime.date.today()
DEAD_DAYS, RETIRED_DAYS = 90, 30
SNAKE = re.compile(r"^[a-z][a-z0-9_]*$")
