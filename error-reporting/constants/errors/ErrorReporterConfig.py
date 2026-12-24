"""The reporter's config.json, read once and shared by every module of the service."""

import json
import os

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")

with open(CONFIG_PATH) as handle:
    CONFIG = json.load(handle)
