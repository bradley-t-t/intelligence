"""Lays out one alarm as text and HTML and mails it to the owner through Resend."""
import html
import json
import os
import sys
import textwrap
import time
import urllib.error
import urllib.request

from RoutineDeliverConfig import FROM, RECIPIENT
from RoutineDeliverProseUtility import WIDTH, plain, title, wrap

RESEND = "https://api.resend.com/emails"

# Cloudflare in front of Resend refuses urllib's default user agent with a 403 ("error code:
# 1010"); a request that names itself gets through.
USER_AGENT = "sunday-routine-deliver/1.0"

# One subject for every message, so the alarms file together and a mail rule can catch them.
# What the alarm is about is the message's first line.
SUBJECT = "Error Alarm"

# The red the alarm is marked with: dark enough to read on a white page and
# light enough to read on a dark one, since the client picks the background.
ALARM_RED = "#d93025"
# Small print. A middle grey reads on either background.
QUIET = "#8a8a8a"


def alarm(headline, wrong, todo, done=(), footer=()):
    """One alarm: headline, what's wrong, the owner's steps, and what the machine did, all in plain
    English. Files, commits and logs go on the ticket."""
    return {"headline": headline, "wrong": list(wrong), "todo": list(todo),
            "done": list(done), "footer": list(footer)}


def as_text(routine, when, message):
    """The alarm for a client that shows no HTML."""
    parts = ["ERROR ALARM\n%s\n%s · %s" % (wrap(plain(message["headline"])),
                                          title(routine), when)]
    if message["wrong"]:
        parts.append("WHAT'S WRONG\n" + "\n\n".join(
            wrap(plain(para)) for para in message["wrong"]))
    if message["todo"]:
        parts.append("WHAT TO DO\n" + "\n".join(
            textwrap.fill(plain(step), WIDTH, initial_indent="%d. " % number,
                          subsequent_indent="   ", break_long_words=False,
                          break_on_hyphens=False)
            for number, step in enumerate(message["todo"], 1)))
    if message["done"]:
        parts.append("WHAT'S BEEN DONE\n" + "\n".join(
            textwrap.fill(plain(item), WIDTH, initial_indent="- ",
                          subsequent_indent="  ", break_long_words=False,
                          break_on_hyphens=False)
            for item in message["done"]))
    if message["footer"]:
        parts.append("\n".join(wrap(plain(line)) for line in message["footer"]))
    return "\n\n".join(parts) + "\n"


def as_html(routine, when, message):
    """The same alarm as HTML. It sets no background or body colour, so it reads in light and dark
    inboxes; the only colours are the alarm red and the small-print grey."""
    esc = html.escape

    def label(text, colour=QUIET, cls="label"):
        return ('<p class="%s" style="margin:0 0 8px;font-size:12px;'
                'font-weight:700;letter-spacing:.08em;text-transform:uppercase;'
                'color:%s">%s</p>' % (cls, colour, esc(text)))

    out = [
        '<!doctype html><html><head><meta charset="utf-8">',
        # Without this a phone lays the message out at desktop width and then
        # shows the reader the left seven-tenths of it.
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        '<meta name="color-scheme" content="light dark">',
        '<meta name="supported-color-schemes" content="light dark">',
        "<style>@media (prefers-color-scheme:dark){"
        ".alarm-text{color:#ff7b70!important}"
        ".alarm-edge{border-color:#ff7b70!important}}"
        "</style></head><body>",
        '<div style="max-width:600px;font-family:-apple-system,'
        "BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;"
        'font-size:15px;line-height:1.6">',
        # The headline, behind a red rule: what this alarm is about.
        '<div class="alarm-edge" style="border-left:4px solid %s;'
        'padding:2px 0 2px 16px;margin:0 0 28px">' % ALARM_RED,
        label("Error alarm", ALARM_RED, "alarm-text").replace("0 0 8px", "0 0 4px"),
        '<p style="margin:0 0 6px;font-size:22px;line-height:1.3;'
        'font-weight:700">%s</p>' % esc(plain(message["headline"])),
        '<p style="margin:0;font-size:13px;color:%s">%s &middot; %s</p>'
        % (QUIET, esc(title(routine)), esc(when)),
        "</div>",
    ]
    if message["wrong"]:
        out.append('<div style="margin:0 0 24px">')
        out.append(label("What's wrong"))
        for para in message["wrong"]:
            out.append('<p style="margin:0 0 10px">%s</p>' % esc(plain(para)))
        out.append("</div>")
    if message["todo"]:
        # The part the owner acts on, so it is the one thing outlined.
        out.append('<div class="alarm-edge" style="border:1px solid %s;'
                   'border-radius:10px;padding:16px 20px 6px;margin:0 0 24px">'
                   % ALARM_RED)
        out.append(label("What to do", ALARM_RED, "alarm-text"))
        out.append('<ol style="margin:0 0 10px;padding-left:22px">')
        for step in message["todo"]:
            out.append('<li style="margin:0 0 6px;font-weight:600">%s</li>'
                       % esc(plain(step)))
        out.append("</ol></div>")
    if message["done"]:
        out.append('<div style="margin:0 0 24px">')
        out.append(label("What's been done"))
        out.append('<ul style="margin:0;padding-left:22px">')
        for item in message["done"]:
            out.append('<li style="margin:0 0 6px">%s</li>' % esc(plain(item)))
        out.append("</ul></div>")
    for line in message["footer"]:
        out.append('<p style="margin:0 0 4px;font-size:13px;color:%s">%s</p>'
                   % (QUIET, esc(plain(line))))
    out.append("</div></body></html>")
    return "".join(out)


def send(key, routine, message):
    """Send one alarm. Every alarm has the same subject and layout, whether it is a new failure
    or a repair that could not finish."""
    when = time.strftime("%A %-d %B, %-I:%M %p", time.localtime())
    body = json.dumps({
        "from": FROM, "to": [RECIPIENT], "subject": SUBJECT,
        "text": as_text(routine, when, message),
        "html": as_html(routine, when, message),
    }).encode()

    request = urllib.request.Request(
        RESEND, data=body, method="POST",
        headers={"Authorization": "Bearer %s" % key,
                 "Content-Type": "application/json",
                 "User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read().decode()).get("id")


def key_or_die():
    if not RECIPIENT or not FROM:
        sys.exit("The profile names no user.email or notify.mail_from, so there is "
                 "nobody this may send to.")
    key = os.environ.get("RESEND_API_KEY")
    if not key:
        sys.exit("RESEND_API_KEY is not set. Pass it in with with-credential.py.")
    return key


def deliver(routine, message):
    """Send, or fail loudly. The caller decides what to say; this posts it."""
    try:
        return send(key_or_die(), routine, message)
    except urllib.error.HTTPError as err:
        # The body holds the reason: a bare status makes a Cloudflare refusal look like a
        # rejected key.
        sys.exit("not sent: HTTP %s: %s"
                 % (err.code, err.read().decode(errors="ignore")[:300]))
    except (urllib.error.URLError, OSError, ValueError) as err:
        sys.exit("not sent: %s" % err)
