"""Client Work.pdf's own look: the palette and the page metrics.

These values started as the Pipeline Report's and are meant to match it, but they
are this document's own copy. The Pipeline Report is free to change, drop or rename
any of its colours without this document failing to build, which is what happened
on 2026-12-03 when it dropped HAIR and Client Work stopped producing a PDF.

The fonts and the drawing code (Pen, stat_card, wrap, mix, hexc) are still shared
from ~/pipeline/build_report.py on purpose: those are behaviour, not look, and they
take their colours as arguments.
"""
from reportlab.lib.pagesizes import letter

PW, PH = letter
M = 36
CW = PW - 2 * M

INK = "#0E1530"; NAVY = "#111B47"; NAVY2 = "#1E2A6B"; MUTED = "#6B7393"; FAINT = "#A3A9C2"
HAIR = "#E7EAF3"; BG = "#F4F6FB"; CARD = "#FFFFFF"; TRACK = "#EEF1F7"
INDIGO = "#5B5BF0"; TEAL = "#12B8A6"; TEAL_D = "#0A8F82"; CORAL = "#FF6B5E"; CORAL_D = "#E24A3D"
AMBER = "#F5A623"; BLUE = "#38A3F5"; PURPLE = "#9B6BF2"; GRAY = "#B6BBD0"
CIRCLE_A = "#393EA3"; CIRCLE_B = "#113D5B"
