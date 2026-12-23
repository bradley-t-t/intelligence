"""Turns a stored chart into a PNG with whichever Chrome, Chromium or Edge the machine has."""
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

import SystemColorService as colors

BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "chromium", "chromium-browser", "google-chrome",
)
# Space around the chart, in the chart's own background color.
MARGIN = 24
RENDER_SECONDS = 60


def browser():
    found = next((path for path in map(shutil.which, BROWSERS) if path), None)
    return found or sys.exit("No Chrome, Chromium or Edge is installed here, so the chart cannot be made a PNG.")


def picture(svg, name):
    """The path of a PNG of this chart at twice its size, in the dark theme the owner's app uses."""
    width, height = (round(float(size)) for size in re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', svg).groups())
    ground = re.search(r"--label:\s*(#\w+)", colors.css(dark=True)).group(1)
    page = (f'<!doctype html><meta charset="utf-8"><html data-mode="dark"><style>html,body{{margin:0;background:{ground}}}'
            f"body{{padding:{MARGIN}px;width:{width}px}}svg{{display:block}}</style><body>{svg}</body></html>")
    target = pathlib.Path(tempfile.gettempdir()) / "system-charts" / f"{name}.png"
    target.parent.mkdir(exist_ok=True)
    target.unlink(missing_ok=True)
    work = tempfile.mkdtemp(prefix="system-chart-")
    try:
        source = pathlib.Path(work) / "chart.html"
        source.write_text(page, encoding="utf-8")
        shot = pathlib.Path(work) / "chart.png"
        try:
            subprocess.run([browser(), "--headless", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                            f"--user-data-dir={work}/profile", "--force-device-scale-factor=2",
                            f"--window-size={width + 2 * MARGIN},{height + 2 * MARGIN}",
                            f"--screenshot={shot}", source.as_uri()],
                           capture_output=True, timeout=RENDER_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        if not shot.exists():
            sys.exit(f"The browser made no picture of {name}.")
        shutil.move(shot, target)
    finally:
        # The browser can still hold a file in its profile for a moment, which must not fail the picture.
        shutil.rmtree(work, ignore_errors=True)
    return target
