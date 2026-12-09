"""Client Work.pdf's own palette and page metrics: a copy, so Pipeline Report colour changes
can't break this build. Fonts and drawing code still come from ~/pipeline/build_report.py."""
from reportlab.lib.pagesizes import letter

PW, PH = letter
M = 36
CW = PW - 2 * M

INK = "#0E1530"; NAVY = "#111B47"; NAVY2 = "#1E2A6B"; MUTED = "#6B7393"; FAINT = "#A3A9C2"
HAIR = "#E7EAF3"; BG = "#F4F6FB"; CARD = "#FFFFFF"; TRACK = "#EEF1F7"
INDIGO = "#5B5BF0"; TEAL = "#12B8A6"; TEAL_D = "#0A8F82"; CORAL = "#FF6B5E"; CORAL_D = "#E24A3D"
AMBER = "#F5A623"; BLUE = "#38A3F5"; PURPLE = "#9B6BF2"; GRAY = "#B6BBD0"
CIRCLE_A = "#393EA3"; CIRCLE_B = "#113D5B"
