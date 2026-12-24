"""What every part of routine-deliver.py reads: the owner's addresses and tickets repository, the
ticket labels, and how often one complaint is sent."""
from pathlib import Path


def _profile():
    """The owner's profile reader (owner_config.py): beside this file, in the checkout, or in ~/lib
    or ~/bin. Without it every setting falls back to empty: no tickets repository, no recipient."""
    import importlib.util
    here = Path(__file__).resolve().parent
    for path in (here / "owner_config.py",
                 here.parents[1] / "constants" / "profiles" / "ProfileConfig.py",
                 here.parent / "lib" / "owner_config.py",
                 Path.home() / "lib" / "owner_config.py",
                 Path.home() / "bin" / "owner_config.py"):
        if path.is_file():
            spec = importlib.util.spec_from_file_location("owner_config", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


def setting(key, default=None):
    """One value from the owner's profile, or the default where none is set."""
    module = _profile()
    return module.get(key, default) if module else default


# The only address this sends to: the owner's own, so a bad config edit can't mail anyone else.
RECIPIENT = setting("user.email", "")
FROM = setting("notify.mail_from", "")

# Where a failure is written down. Empty when the profile names no tickets repository: then
# nothing is filed, and the repair and the email still go.
TICKETS = setting("github.tickets", "")
# Its own label, so the error routine's `auto-report` queue and this work never
# read each other. Nothing claims these; the agent is already dispatched.
TICKET_LABEL = "routine-repair"
# Put on a ticket the repair agent fixed, until the next clean run closes it.
AWAITING_LABEL = "fixed-awaiting-run"

# How long the same failure stays quiet after its first send: a tight loop can't fill the inbox,
# and something still broken tomorrow says so again.
SUPPRESS_HOURS = 6

# The most times one complaint is emailed. The hold only spaces sends out, so a condition that
# lasts days would mail all day; after this, it waits for an ok run or a new complaint.
MAX_SENDS = 3

# Enough of the log to see what happened without pasting an hour of transcript.
TAIL = 4000

LOGS = Path.home() / "routine-logs"
