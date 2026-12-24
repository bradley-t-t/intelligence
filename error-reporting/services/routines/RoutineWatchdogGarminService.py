"""Checks that Garmin still answers Sunday's live picture."""
import json
import os

HOME = os.path.expanduser("~")
# The live picture itself. Its watch section carries `read_at`, when Garmin last answered, which
# moves every ten minutes whether or not the owner wears the watch.
LIVE_PICTURE = os.path.join(HOME, "voice-assistant", "data", "live.json")
GARMIN_ID, GARMIN_LIMIT = "garmin-watch", 6 * 3600


class GarminWatch:
    def __init__(self, record, deliveries):
        self.now = record.now
        self.append, self.has_row, self.clean = record.append, record.has_row, deliveries.clean

    def garmin(self):
        """Once an hour: Garmin must have answered Sunday's live picture within GARMIN_LIMIT. Says only
        how old the read is, never a figure from the watch."""
        if self.has_row(GARMIN_ID, self.now - 3600):
            return
        try:
            with open(LIVE_PICTURE) as handle:
                read_at = json.load(handle)["watch"]["read_at"]
            stale = self.now - read_at > GARMIN_LIMIT
        except (OSError, ValueError, KeyError, TypeError):
            stale = True
        if stale:
            self.append(GARMIN_ID, "fail", "Garmin has not answered Sunday's live picture in %d hours. On the "
                        "Pi, ~/voice-assistant/services/watches/GarminService.py now says why. A refused key "
                        "needs a new one from the owner, made in Garmin Connect and saved as "
                        "garmin-gcdc-api-key" % (GARMIN_LIMIT // 3600), deliver=True)
        else:
            self.append(GARMIN_ID, "ok", "Garmin answered Sunday's live picture")
            self.clean(GARMIN_ID, "Garmin answered Sunday's live picture")
