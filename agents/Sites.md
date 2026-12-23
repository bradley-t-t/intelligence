# Sites

Adding a site to error reporting takes six steps. A site counts as added only when step 6 passes: a real error thrown on the live site opens a ticket and shows on the status page. A half-added site looks healthy while reporting nothing.

Before starting, get:
- the site's repo, and the file that holds its `<head>` (usually `index.html`; `public/index.html` in a Create React App project);
- the domain the site serves on, and every other origin it answers from (apex, `www`, any second brand domain on the same deployment);
- SSH to the Pi (`sunday-pi` on the LAN, `sunday` over Tailscale).

The status page reads the reporter's `status.json`, which is built from the uptime monitor's site list. A site enters that list once, in step 4, and shows on the page within two minutes.

## 1. Put the snippet in the site

Copy `error-reporting/constants/errors/reporter.html` into the site's `<head>`, right before `</head>`. Replace `__SITE__` with the site's display name. That name joins the ticket title and the status page row, so it must match the name in steps 3 and 4 exactly.

Keep it inline and first, never bundled or moved into a module, so it listens before the app's own code runs. It reports and then hides each error, so the console stays empty. It caps itself at ten reports per page load.

## 2. Land it and check it is live

Land the change the way that repo lands anything, then check the built page:

```bash
curl -sL https://<domain>/ | grep -c "sunday.tail1f78d7.ts.net/report"
```

Grep for the endpoint, not a variable name: a minified build renames them.

## 3. Let the reporter accept the site

The reporter refuses origins it does not know. Add every origin to `allowed_origins`, and map the display name to its repo in `repo_map`. A ticket with no known repo cannot be fixed by an agent and is closed as unreachable.

```bash
ssh sunday-pi "python3 - <<'PY'
import json
path = '/home/sunday/error-reporter/config.json'
config = json.load(open(path))
config['allowed_origins'] += ['https://example.com', 'https://www.example.com']
config['repo_map']['Example Site'] = 'TaylorURL/example-com'
json.dump(config, open(path, 'w'), indent=2)
PY
sudo systemctl restart error-reporter"
```

## 4. Add the site to the uptime monitor

The name and URL given here are what the status page shows.

```bash
ssh sunday-pi "python3 - <<'PY'
import json
path = '/home/sunday/uptime-monitor/config.json'
config = json.load(open(path))
config['sites'].append({'name': 'Example Site', 'url': 'https://example.com/'})
json.dump(config, open(path, 'w'), indent=2)
PY"
```

Use the canonical URL, the one that answers `200` without a redirect. Keys an entry can carry (see `services/uptime/config.example.json`):

- `accept`: the status codes that count as up. A backend's health URL that answers unauthenticated requests with 401 gets `"accept": [401]`, so a paused backend shows as an outage, not a later login failure:
  ```json
  { "name": "Example Site Backend", "url": "https://<ref>.supabase.co/auth/v1/health", "accept": [401] }
  ```
- A backend on a host of its own (a VPS, a game server, an API box) gets one entry per hostname that serves something, using the health URL its deploy script already polls. A Vercel front end keeps answering `200` when that host is dark.
- `expect_json`: keys a healthy answer's body must carry. Use it for an endpoint that answers `200` and says in its body that the thing behind it is down:
  ```json
  { "name": "Example Site Chat Backend", "url": "https://www.example.com/api/live-chat", "expect_json": {"up": true} }
  ```
- `public_dns`: required for a Funnel (`ts.net`) hostname. From the Pi, MagicDNS resolves it to the Pi itself, so the check would pass with the public door shut. `public_dns` resolves it the way the internet does and keeps the name in SNI and `Host`:
  ```json
  { "name": "Example Assistant Backend", "url": "https://node.example-tailnet.ts.net/agent/healthz", "public_dns": true, "expect_json": {"ok": true} }
  ```

An entry whose name ends in `Backend` is checked but kept off the page. To keep any other site off the page (an internal tool, a staging deployment), add it to `status_exclude` in the reporter's config; it is still checked every minute.

## 5. Check the feed

The site must show with its name and status `operational`:

```bash
curl -s "https://sunday.tail1f78d7.ts.net/status.json?t=$(date +%s)" \
  | python3 -c 'import json,sys; print([s for s in json.load(sys.stdin)["sites"] if "Example" in s["name"]])'
```

The status page needs no change: it renders whatever the feed carries and polls every thirty seconds.

## 6. Prove it end to end

Open the live site in a browser and throw a real error:

```js
setTimeout(() => { throw new Error("Onboarding check for Example Site") }, 100)
```

The console must stay empty. `__reporter.replay()` on that page must return the error; an empty console and an empty replay mean the snippet never ran. Then check, in order:

1. A ticket with the site's name is in the queue: `tickets issue list --search '"<site>" in:title'` on the Pi.
2. The status page shows the site amber within a minute.

Close the test ticket.

## A site built from somewhere else

When a site's pages come from a released artifact or another repo, not its own checkout, the snippet must enter through whatever builds the deployed pages, gated to the hosted domain so self-hosted copies leave it out. Treat that as its own piece of work, not these steps.
