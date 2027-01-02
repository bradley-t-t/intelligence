"""The client's saved profile on taylorurl.com and the QR code that opens it."""

import json
import os
import secrets
import shutil
import subprocess
import urllib.request

from ProposalFormatUtility import die, generated, month_later
from ProposalPriceService import addons, services, slug

PAY_BASE = "https://www.taylorurl.com"
QR_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qr", "QRCodeService.mjs")


def save_sql(spec):
    """The statement that saves this sheet as the client's profile, and answers its key.

    Dollar-quoted under a tag nothing in the sheet can contain, so a name with
    an apostrophe or a quote in it goes in as written.
    """
    made = generated(spec)
    body = json.dumps(spec) + json.dumps(services(spec)) + json.dumps(addons(spec)) + spec["client"]
    tag = "$p" + secrets.token_hex(4) + "$"
    while tag in body:
        tag = "$p" + secrets.token_hex(4) + "$"
    q = lambda text: f"{tag}{text}{tag}"
    return (
        "select key, status, created from public.proposal_save(\n"
        f"  p_slug => '{slug(spec['short'])}',\n"
        f"  p_client => {q(spec['client'])},\n"
        f"  p_spec => {q(json.dumps(spec))}::jsonb,\n"
        f"  p_items => {q(json.dumps(services(spec)))}::jsonb,\n"
        f"  p_addons => {q(json.dumps(addons(spec)))}::jsonb,\n"
        f"  p_generated => '{made.isoformat()}',\n"
        f"  p_good_until => '{month_later(made).isoformat()}',\n"
        f"  p_reopen => {'true' if spec.get('reopen') else 'false'}\n"
        ");"
    )


def pay_url(base, key):
    return f"{base}/pay?p={key}"


def pay_live(base, key):
    """Whether the pay page answers for this key, which is the only time a sheet may point at it."""
    try:
        with urllib.request.urlopen(f"{base}/api/proposal?p={key}", timeout=10) as r:
            return r.status == 200 and json.load(r).get("client") is not None
    except Exception:
        return False


def qr_svg(text):
    node = shutil.which("node")
    if not node:
        die("node is needed to draw the QR code")
    r = subprocess.run([node, QR_SCRIPT, text], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.startswith("<svg"):
        die(f"the QR code could not be drawn: {r.stderr.strip()}")
    return r.stdout
