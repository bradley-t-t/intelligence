"""Reads the evidence the business reports are counted from: their run folders, the PDFs, Supabase and Stripe."""
import datetime
import hashlib
import json
import os
import re
import subprocess
from zoneinfo import ZoneInfo

H = "/home/sunday"
CW, PIPE = H + "/client-work", H + "/pipeline"
REPORTS, LOGS = H + "/Documents/Business", H + "/routine-logs"
CT = ZoneInfo("America/Chicago")
# The keys stay inside this child, which only reads.
CHILD = r'''
import json, os, sys, urllib.parse, urllib.request
a = json.loads(sys.argv[1])
SB = "https://gujgtjqqurildqurpffh.supabase.co/rest/v1/"
k = os.environ["SUPABASE_SERVICE_ROLE_KEY"]; sk = os.environ["STRIPE_API_KEY"]
def get(url, h):
    with urllib.request.urlopen(urllib.request.Request(url, headers=dict(h, **{"User-Agent": "results-count/1.0"})), timeout=60) as r:
        return json.loads(r.read())
sh = {"apikey": k, "Authorization": "Bearer " + k}
out = {}
out["leads"] = get(SB + "leads?" + urllib.parse.urlencode({"select": "id,source,path,email,name,phone,phone_digits,business,note,created_at,enquired_at,dismissed_at", "limit": "5000"}), sh)
out["start_leads"] = get(SB + "start_leads?" + urllib.parse.urlencode({"select": "id,email,created_at,enquired_at,bought_at,unsubscribed_at", "limit": "5000"}), sh)
out["chats"] = get(SB + "live_chat_sessions?" + urllib.parse.urlencode({"select": "id,created_at,lead_email,lead_phone,flagged", "or": "(lead_email.not.is.null,lead_phone.not.is.null)", "limit": "5000"}), sh)
th = {"Authorization": "Bearer " + sk}
ch, after = [], None
while True:
    q = {"created[gt]": a["c0"], "created[lte]": a["c1"], "limit": 100, "expand[]": "data.customer"}
    if after: q["starting_after"] = after
    d = get("https://api.stripe.com/v1/charges?" + urllib.parse.urlencode(q), th)
    for c in d["data"]:
        cu = c.get("customer") if isinstance(c.get("customer"), dict) else {}
        bd = c.get("billing_details") or {}
        ch.append({"id": c["id"], "status": c["status"], "paid": c["paid"], "refunded": c["refunded"],
                   "name": bd.get("name") or cu.get("name"), "email": bd.get("email") or c.get("receipt_email") or cu.get("email"),
                   "phones": [bd.get("phone"), cu.get("phone")]})
    if not d.get("has_more"): break
    after = d["data"][-1]["id"]
out["charges"] = ch
won = {}
for cid in a["won"]:
    try:
        c = get("https://api.stripe.com/v1/charges/" + cid, th)
        won[cid] = bool(c.get("paid")) and c.get("status") == "succeeded" and not c.get("refunded")
    except urllib.error.HTTPError as e:
        if e.code != 404: raise
        won[cid] = False
out["won"] = won
print(json.dumps(out))
'''


def load(path):
    with open(path) as f:
        return json.load(f)


def run(cmd, timeout=120, ok_codes=(0,)):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode not in ok_codes:
        raise RuntimeError("%s failed (%d): %s" % (cmd[0], p.returncode, (p.stderr or "")[-300:]))
    return p


def stamps(root):
    out = []
    for d in os.listdir(root + "/runs"):
        try:
            t = datetime.datetime.strptime(d, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)
        except ValueError:
            continue
        if os.path.isdir(os.path.join(root, "runs", d)):
            out.append((t, d))
    return sorted(out)


def norm(s):
    return re.sub(r"\s+", " ", (s or "").replace(" ", " ")).strip().lower()


def pdf_text(path):
    return norm(run(["pdftotext", path, "-"], 60).stdout)


def pages(path):
    m = re.search(r"^Pages:\s+(\d+)", run(["pdfinfo", path], 60).stdout, re.M)
    if not m:
        raise RuntimeError("pdfinfo gave no page count for " + path)
    return int(m.group(1))


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def delivered(src, name, log, end):
    """The run's PDF reached ~/Documents/Business: the same bytes are there now, a newer copy
    replaced it after the run, or (when a later run replaced it) the run's log names the save."""
    dst = os.path.join(REPORTS, name)
    if not os.path.exists(dst):
        return False
    if sha(dst) == sha(src):
        return True
    if os.path.getmtime(dst) >= os.path.getmtime(src) - 1:
        if os.path.getmtime(dst) > end.timestamp() or name == "Pipeline Report.pdf":
            # A later run (or the chat intake, for the pipeline) replaced it; the run's own
            # save is in its log.
            if not os.path.exists(log):
                raise RuntimeError("cannot read " + log)
            with open(log, errors="ignore") as f:
                return ("Documents/Business/" + name) in f.read()
    return False


def digits(s):
    d = re.sub(r"\D", "", str(s or ""))
    return d[-10:] if len(d) >= 10 else ""


def outside_records(w0, w1, won_ids):
    """What Supabase and Stripe hold: the contacts, the charges made between w0 and w1, and whether each won charge
    is still paid."""
    args = json.dumps({"c0": int(w0.timestamp()), "c1": int(w1.timestamp()), "won": [c for _, c in won_ids]})
    p = run([H + "/bin/with-credential.py", "supabase-service-role-sunday=SUPABASE_SERVICE_ROLE_KEY",
             "stripe-restricted-readonly-taylorurl=STRIPE_API_KEY", "--", "python3", "-c", CHILD, args], 240)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("the Supabase/Stripe read printed no result")
