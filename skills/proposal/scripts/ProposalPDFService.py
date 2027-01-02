"""Counts the pages of the PDF and finds what runs past the sheet."""

import os
import re
import subprocess

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def pages(pdf):
    try:
        from pypdf import PdfReader
        return len(PdfReader(pdf).pages)
    except ImportError:
        data = open(pdf, "rb").read()
        return len(re.findall(rb"/Type\s*/Page[^s]", data))


def overflows(tmp, html_path):
    """True when the content runs past the bottom of the sheet.

    The page box is fixed at one letter page and clips what spills, so a PDF
    that counts one page can still have cut rows off the bottom, or run them
    under the line at the foot. Chrome is asked where the content really ends.
    """
    probe = os.path.join(tmp, "probe.html")
    src = open(html_path).read().replace(
        "</body>",
        "<script>const p=document.querySelector('.page'),f=document.querySelector('.foot');"
        "const end=Math.max(...[...p.children].filter(e=>e!==f).map(e=>e.getBoundingClientRect().bottom));"
        "document.title=String(end>f.getBoundingClientRect().top-36)</script></body>",
    )
    open(probe, "w").write(src)
    r = subprocess.run(
        [CHROME, "--headless=new", "--disable-gpu", "--virtual-time-budget=3000", "--dump-dom", "file://" + probe],
        capture_output=True, text=True,
    )
    m = re.search(r"<title>(true|false)</title>", r.stdout)
    return bool(m and m.group(1) == "true")
