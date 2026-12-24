"""The Pipeline Report's page size, fonts, palette and stage colors."""
import os

from reportlab.lib.pagesizes import letter

HERE = os.path.dirname(os.path.abspath(__file__))

FONT_DIR = os.path.join(HERE, "fonts")
F = {"r": "Inter", "m": "Inter-Medium", "sb": "Inter-SemiBold", "b": "Inter-Bold", "xb": "Inter-ExtraBold"}
_files = {"r": "Inter-Regular.ttf", "m": "Inter-Medium.ttf", "sb": "Inter-SemiBold.ttf", "b": "Inter-Bold.ttf", "xb": "Inter-ExtraBold.ttf"}

INK = "#0E1530"; NAVY = "#111B47"; NAVY2 = "#1E2A6B"; MUTED = "#6B7393"; FAINT = "#A3A9C2"
BG = "#F4F6FB"; CARD = "#FFFFFF"; TRACK = "#EEF1F7"
INDIGO = "#5B5BF0"; TEAL = "#12B8A6"; TEAL_D = "#0A8F82"; CORAL = "#FF6B5E"; CORAL_D = "#E24A3D"
AMBER = "#F5A623"; BLUE = "#38A3F5"; PURPLE = "#9B6BF2"; GRAY = "#B6BBD0"
CIRCLE_A = "#393EA3"; CIRCLE_B = "#113D5B"
LEAD_COLORS = [INDIGO, TEAL, CORAL, AMBER, BLUE, PURPLE]
STAGES = ["New", "Talking", "Proposal out", "Waiting on timing"]
STAGE_COLORS = {"New": BLUE, "Talking": INDIGO, "Proposal out": AMBER, "Waiting on timing": PURPLE,
                "Won": TEAL, "Lost": GRAY}

PW, PH = letter
M = 36
CW = PW - 2 * M
