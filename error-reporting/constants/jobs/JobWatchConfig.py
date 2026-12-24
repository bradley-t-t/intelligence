"""What one Job Watch run is set to: whether it is a dry run, and the moment every source reads as now."""
import datetime
import sys

DRY = "--dry-run" in sys.argv
UTC = datetime.timezone.utc
NOW = datetime.datetime.now(UTC)
