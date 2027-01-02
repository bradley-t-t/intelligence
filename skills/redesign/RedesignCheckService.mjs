#!/usr/bin/env node
// Photographs a site, builds the page the choices are made from, and counts what a redesign broke.
//
//   shoot <dir> <label> --base <url> --routes </,/about,...> [--part <selector>]
//                                                               screenshots and facts for every route; with --part the
//                                                               board picture is that part alone and <route>-<size>-page.jpg
//                                                               keeps the whole page it sits on
//   links [<dir>] <url>                                         every same-site path reachable from <url>
//   board <dir> <label> <label> ... [--routes </,...>]          board.html with the labels side by side
//   compare <dir> <before> <after>                              prints each break, ends "breaks: N"
//   start <dir>                                                 starts the clock to the board (1h 30m from the request) in budget.json, prints what is left
//   budget <dir>                                                starts budget.json (3 hours, 2 rounds) once, prints what is left
//   round <dir>                                                 opens a review round; exit 1 once the hours or rounds are spent
//
// settled.json in <dir> holds what the owner agreed to at the stop: {"moved": {"/old": "/new"}, "dropped": ["/gone", "form:email+name", "tel:+1713..."]}.
// It only reads pages. It never submits a form.
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const SIZES = { desktop: [1440, 900], phone: [390, 844] };
const CHROMES = [
  process.env.CHROME,
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  '/usr/bin/chromium-browser',
  '/usr/bin/chromium',
  '/usr/bin/google-chrome',
  '/opt/pw-browsers/chromium',
].filter(Boolean);
const MAX_LINK_PAGES = 200;
const MAX_HEIGHT = 12000;

const fail = (text) => { console.error(text); process.exit(2); };
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
const fileFor = (route) => route.replace(/^\/|\/$/g, '').replace(/[^\w-]+/g, '_') || 'home';
const readJson = (path, fallback) => (existsSync(path) ? JSON.parse(readFileSync(path, 'utf8')) : fallback);

async function openChrome() {
  const path = CHROMES.find((p) => existsSync(p)) || fail('No Chrome found. Set CHROME to its path.');
  const profile = mkdtempSync(join(tmpdir(), 'redesign-chrome-'));
  const child = spawn(path, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--no-sandbox', '--hide-scrollbars', '--force-prefers-reduced-motion', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  const address = await new Promise((resolve, reject) => {
    let text = '';
    const timer = setTimeout(() => reject(new Error('Chrome did not start')), 20000);
    child.stderr.on('data', (d) => {
      text += d;
      const m = text.match(/ws:\/\/\S+/);
      if (m) { clearTimeout(timer); resolve(m[0]); }
    });
    child.on('exit', () => reject(new Error(`Chrome closed: ${text.slice(0, 300)}`)));
  });
  const socket = new WebSocket(address);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  let next = 0;
  const waiting = new Map();
  const listeners = new Set();
  socket.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (m.id) {
      const w = waiting.get(m.id);
      waiting.delete(m.id);
      if (m.error) w.reject(new Error(m.error.message)); else w.resolve(m.result);
    } else listeners.forEach((l) => l(m));
  };
  const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++next;
    waiting.set(id, { resolve, reject });
    socket.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const close = async () => {
    const gone = new Promise((r) => child.once('exit', r));
    try { await Promise.race([send('Browser.close'), pause(3000)]); } catch { /* already closing */ }
    child.kill();
    await Promise.race([gone, pause(3000)]);
    try { rmSync(profile, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch { /* the system temp folder clears it */ }
  };
  return { send, listeners, close };
}

// Runs in the page. Everything the comparison reads comes from here.
const FACTS = `(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  for (let y = 0; y < document.documentElement.scrollHeight && y < 40000; y += innerHeight) { scrollTo(0, y); await wait(120); }
  scrollTo(0, 0);
  await document.fonts.ready;
  await Promise.race([Promise.all([...document.images].filter((i) => !i.complete).map((i) => new Promise((r) => { i.onload = i.onerror = r; }))), wait(8000)]);
  await wait(300);
  const meta = (n) => document.querySelector('meta[name="' + n + '"],meta[property="' + n + '"]')?.content?.trim() || '';
  const hrefs = [...document.querySelectorAll('a[href]')].map((a) => a.href);
  const wide = document.documentElement.scrollWidth - document.documentElement.clientWidth;
  return {
    path: location.pathname,
    title: document.title.trim(),
    description: meta('description'),
    canonical: document.querySelector('link[rel=canonical]')?.href || '',
    robots: meta('robots'),
    h1: [...document.querySelectorAll('h1')].map((h) => h.innerText.trim()).filter(Boolean),
    schema: [...document.querySelectorAll('script[type="application/ld+json"]')].length,
    words: document.body.innerText.split(/\\s+/).filter(Boolean).length,
    links: [...new Set(hrefs.filter((h) => h.startsWith(location.origin)).map((h) => new URL(h).pathname))],
    contacts: [...new Set(hrefs.filter((h) => /^(tel|mailto|sms):/.test(h)).map((h) => decodeURI(h.split('?')[0])))],
    forms: [...document.forms].map((f) => [...new Set([...f.elements].filter((e) => !/^(submit|button|fieldset|reset)$/.test(e.type) && (e.name || e.id)).map((e) => e.name || e.id))].sort().join('+')).filter(Boolean),
    brokenImages: [...document.images].filter((i) => i.complete && !i.naturalWidth && i.currentSrc).map((i) => i.currentSrc.slice(0, 160)),
    overflow: wide > 1 ? wide : 0,
    height: document.documentElement.scrollHeight,
  };
})()`;

async function visit(chrome, url, size, shot, part) {
  const [width, height] = SIZES[size];
  const { targetId } = await chrome.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await chrome.send('Target.attachToTarget', { targetId, flatten: true });
  const call = (method, params) => chrome.send(method, params, sessionId);
  const errors = [];
  let status = 0;
  let loaded;
  const load = new Promise((r) => { loaded = r; });
  const listen = (m) => {
    if (m.sessionId !== sessionId) return;
    if (m.method === 'Page.loadEventFired') loaded();
    if (m.method === 'Runtime.exceptionThrown') {
      const d = m.params.exceptionDetails;
      errors.push((d.exception?.description || d.text).split('\n')[0].slice(0, 200));
    }
    if (m.method === 'Network.responseReceived' && m.params.type === 'Document' && m.params.frameId === targetId) status = m.params.response.status;
  };
  chrome.listeners.add(listen);
  try {
    await Promise.all([call('Page.enable'), call('Runtime.enable'), call('Network.enable')]);
    await call('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: size === 'phone' });
    const went = await call('Page.navigate', { url });
    if (went.errorText) return { status: 0, errors: [went.errorText] };
    await Promise.race([load, pause(30000)]);
    const { result, exceptionDetails } = await call('Runtime.evaluate', { expression: FACTS, awaitPromise: true, returnByValue: true });
    if (exceptionDetails) return { status, errors: [...errors, exceptionDetails.text] };
    const capture = async (file, clip) => {
      const { data } = await call('Page.captureScreenshot', { format: 'jpeg', quality: 78, captureBeyondViewport: true, clip });
      writeFileSync(file, Buffer.from(data, 'base64'));
    };
    if (shot) {
      const page = { x: 0, y: 0, width, height: Math.min(result.value.height, MAX_HEIGHT), scale: 1 };
      if (!part) await capture(shot, page);
      else {
        await capture(shot.replace(/\.jpg$/, '-page.jpg'), page);
        const box = (await call('Runtime.evaluate', { expression: `(() => { const e = document.querySelector(${JSON.stringify(part)}); if (!e) return null; const r = e.getBoundingClientRect(); return { x: r.left + scrollX, y: r.top + scrollY, width: r.width, height: r.height }; })()`, returnByValue: true })).result.value;
        if (!box || !box.width || !box.height) errors.push(`part ${part} not found`);
        else await capture(shot, { x: Math.max(0, box.x), y: Math.max(0, box.y), width: Math.min(box.width, width), height: Math.min(box.height, MAX_HEIGHT), scale: 1 });
      }
    }
    return { status, errors, ...result.value };
  } finally {
    chrome.listeners.delete(listen);
    await chrome.send('Target.closeTarget', { targetId });
  }
}

async function shoot(dir, label, base, routes, part) {
  const folder = join(dir, label);
  mkdirSync(folder, { recursive: true });
  const chrome = await openChrome();
  const pages = {};
  try {
    for (const route of routes) {
      pages[route] = {};
      for (const size of Object.keys(SIZES)) {
        const page = await visit(chrome, new URL(route, base).href, size, join(folder, `${fileFor(route)}-${size}.jpg`), part);
        pages[route][size] = page;
        console.log(`${label} ${route} ${size}: ${page.status}${page.overflow ? `, ${page.overflow}px too wide` : ''}${page.errors.length ? `, ${page.errors.length} errors` : ''}`);
      }
    }
  } finally { await chrome.close(); }
  const known = new Set(routes);
  const dead = [];
  for (const path of new Set(Object.values(pages).flatMap((p) => p.desktop.links || []))) {
    if (known.has(path)) continue;
    const answer = await fetch(new URL(path, base)).then((r) => { r.body?.cancel(); return r.status; }, () => 0);
    if (answer === 0 || answer >= 400) dead.push(path);
  }
  writeFileSync(join(dir, `${label}.json`), JSON.stringify({ base, part: part || null, pages, dead }, null, 1));
  console.log(`saved ${join(dir, `${label}.json`)}`);
}

async function links(start) {
  const chrome = await openChrome();
  const seen = new Set([new URL(start).pathname]);
  try {
    for (const path of seen) {
      if (seen.size > MAX_LINK_PAGES) break;
      if (/\.\w{2,5}$/.test(path)) continue;
      const page = await visit(chrome, new URL(path, start).href, 'desktop');
      (page.links || []).forEach((l) => seen.add(l));
    }
  } finally { await chrome.close(); }
  console.log([...seen].sort().join('\n'));
  if (seen.size > MAX_LINK_PAGES) console.log(`stopped past ${MAX_LINK_PAGES} paths`);
}

function board(dir, labels, only) {
  const runs = labels.map((l) => [l, readJson(join(dir, `${l}.json`)) || fail(`No ${l}.json in ${dir}. Run shoot first.`)]);
  const notes = readJson(join(dir, 'notes.json'), {});
  const routes = only || Object.keys(runs.at(-1)[1].pages);
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => `&#${c.charCodeAt(0)};`);
  const picture = (label, route, size) => {
    const path = join(dir, label, `${fileFor(route)}-${size}.jpg`);
    return existsSync(path) ? `<a class="${size}"><img alt="${esc(label)} ${esc(route)} ${size}" src="data:image/jpeg;base64,${readFileSync(path, 'base64')}"></a>` : '<p>No picture</p>';
  };
  const section = (route) => `<section><h2>${esc(route)}</h2>${Object.keys(SIZES).map((size) => `<div class="row ${size}">${runs.map(([label]) => `<figure><figcaption><b>${esc(notes[label]?.name || (label === 'before' ? 'Now' : label))}</b>${size === 'desktop' && notes[label]?.line ? `<span>${esc(notes[label].line)}</span>` : ''}</figcaption>${picture(label, route, size)}</figure>`).join('')}</div>`).join('')}</section>`;
  const html = `<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Compare</title><style>
:root{color-scheme:light dark;--b:light-dark(#d8d8d4,#3a3a38)}body{margin:0;padding:24px;font:15px/1.45 system-ui,sans-serif;background:light-dark(#f6f6f3,#191918);color:light-dark(#1b1b1a,#ececea)}
h2{font-size:20px;margin:32px 0 12px}.row{display:grid;grid-auto-flow:column;grid-auto-columns:minmax(300px,1fr);gap:16px;overflow-x:auto;margin-bottom:20px}.row.phone{grid-auto-columns:minmax(260px,390px)}
figure{margin:0;min-width:0}figcaption{min-height:44px;margin-bottom:8px}figcaption span{display:block}a{display:block;max-height:78vh;overflow-y:auto;border:1px solid var(--b);border-radius:8px}img{display:block;width:100%}
</style>${routes.map(section).join('')}</html>`;
  writeFileSync(join(dir, 'board.html'), html);
  console.log(join(dir, 'board.html'));
}

function compare(dir, beforeLabel, afterLabel) {
  const before = readJson(join(dir, `${beforeLabel}.json`)) || fail(`No ${beforeLabel}.json`);
  const after = readJson(join(dir, `${afterLabel}.json`)) || fail(`No ${afterLabel}.json`);
  const { moved = {}, dropped = [] } = readJson(join(dir, 'settled.json'), {});
  const breaks = [];
  const add = (route, text) => breaks.push(`${route}: ${text}`);
  const ok = (p) => p && p.status >= 200 && p.status < 400;
  for (const [route, was] of Object.entries(before.pages)) {
    if (!ok(was.desktop) || dropped.includes(route)) continue;
    const target = moved[route] || route;
    const now = after.pages[route] || after.pages[target];
    if (!now) { add(route, 'was not photographed after the redesign'); continue; }
    if (!ok(now.desktop)) { add(route, `answers ${now.desktop.status}`); continue; }
    if (moved[route] && now.desktop.path.replace(/\/$/, '') !== target.replace(/\/$/, '')) add(route, `should redirect to ${target}, landed on ${now.desktop.path}`);
    for (const key of ['title', 'description', 'canonical']) if (was.desktop[key] && !now.desktop[key]) add(route, `lost its ${key}`);
    if (was.desktop.schema && !now.desktop.schema) add(route, 'lost its structured data');
    if (!/noindex/.test(was.desktop.robots) && /noindex/.test(now.desktop.robots)) add(route, 'is now hidden from search');
  }
  for (const [route, now] of Object.entries(after.pages)) {
    if (!ok(now.desktop)) { if (!before.pages[route]) add(route, `answers ${now.desktop.status}`); continue; }
    if (now.desktop.h1.length !== 1) add(route, `has ${now.desktop.h1.length} h1 headings`);
    for (const size of Object.keys(SIZES)) {
      if (now[size].overflow) add(route, `is ${now[size].overflow}px too wide on ${size}`);
      for (const image of now[size].brokenImages || []) add(route, `broken image on ${size}: ${image}`);
      const old = before.pages[route]?.[size]?.errors || [];
      for (const error of new Set(now[size].errors)) if (!old.includes(error)) add(route, `new error on ${size}: ${error}`);
    }
  }
  const all = (run, key) => new Set(Object.values(run.pages).flatMap((p) => p.desktop[key] || []));
  for (const [key, name] of [['contacts', ''], ['forms', 'form:']]) {
    const has = all(after, key);
    for (const item of all(before, key)) if (!has.has(item) && !dropped.includes(name + item)) add('site', `lost ${name}${item}`);
  }
  for (const path of after.dead) add('site', `dead link to ${path}`);
  breaks.forEach((b) => console.log(b));
  for (const [from, to] of Object.entries(moved)) console.log(`agreed: ${from} moved to ${to}`);
  dropped.forEach((d) => console.log(`agreed: ${d} dropped`));
  console.log(`breaks: ${breaks.length}`);
  process.exitCode = breaks.length ? 1 : 0;
}

const HOURS = 3;
const ROUNDS = 2;
const BOARD_MINUTES = 90;
const MOCKUPS = 3;
const STALE_MS = 24 * 3600000;
const hm = (ms) => `${Math.floor(ms / 3600000)}h ${Math.floor((ms % 3600000) / 60000)}m`;
const budgetPath = (dir) => join(dir, 'budget.json');
const saveBudget = (dir, b) => { mkdirSync(dir, { recursive: true }); writeFileSync(budgetPath(dir), JSON.stringify(b, null, 2) + '\n'); };
const inRunFolder = (dir) => /[\\/]state[\\/]redesign[\\/]/.test(join(process.cwd(), dir)) || /[\\/]state[\\/]redesign[\\/]/.test(dir);
const boardLine = (b) => `${hm(Date.now() - Date.parse(b.requested))} of ${hm(b.boardMinutes * 60000)} to the board`;

// The stretch before the one stop: from the request to board.html. start writes it; shoot and links report it,
// and past it a run that already has the before and all three mockups shot is refused more shooting and told to board.
function start(dir) {
  const old = readJson(budgetPath(dir), null);
  const b = old?.requested && Date.now() - Date.parse(old.requested) < STALE_MS ? old : { requested: new Date().toISOString(), boardMinutes: BOARD_MINUTES, boardAt: null };
  if (b !== old) saveBudget(dir, b);
  console.log(b.boardAt ? `board shown ${hm(Date.parse(b.boardAt) - Date.parse(b.requested))} after the request` : boardLine(b));
  return b;
}

function shotLabels(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir).filter((f) => f.endsWith('.json')).filter((f) => { try { return 'pages' in JSON.parse(readFileSync(join(dir, f), 'utf8')); } catch { return false; } }).map((f) => f.slice(0, -5)).sort((x, y) => (y === 'before') - (x === 'before') || x.localeCompare(y));
}

function beforeBoard(dir) {
  let b = readJson(budgetPath(dir), null);
  if (!b?.requested) { if (!inRunFolder(dir)) return; b = start(dir); }
  if (b.boardAt) return;
  const labels = shotLabels(dir);
  if (Date.now() - Date.parse(b.requested) >= b.boardMinutes * 60000 && labels.length > MOCKUPS) {
    console.log(`time to the board spent: ${boardLine(b)}. Build nothing more before the stop: node RedesignCheckService.mjs board ${dir} ${labels.join(' ')} and show it now.`);
    process.exit(1);
  }
  console.log(boardLine(b));
}

function boardShown(dir) {
  const b = readJson(budgetPath(dir), null);
  if (!b?.requested || b.boardAt) return;
  b.boardAt = new Date().toISOString();
  saveBudget(dir, b);
  console.log(`board shown ${hm(Date.parse(b.boardAt) - Date.parse(b.requested))} after the request (limit ${hm(b.boardMinutes * 60000)})`);
}

function budget(dir, take) {
  const b = readJson(budgetPath(dir), null) || {};
  if (!b.start) {
    Object.assign(b, { start: new Date().toISOString(), hours: HOURS, rounds: ROUNDS, used: [] });
    if (b.requested && !b.boardAt) b.boardAt = b.start;
    saveBudget(dir, b);
  }
  const spent = Date.now() - Date.parse(b.start);
  const status = `${b.used.length} of ${b.rounds} rounds, ${hm(spent)} of ${b.hours}h used`;
  if (!take) { console.log(status); return; }
  if (b.used.length >= b.rounds || spent >= b.hours * 3600000) {
    console.log(`budget spent: ${status}. Start no new review or re-check. Land what passes with /ship and put each fault still open in one line of the closing report; only breaks over 0 or a lost form, payment or page holds the landing.`);
    process.exitCode = 1;
    return;
  }
  b.used.push(new Date().toISOString());
  saveBudget(dir, b);
  console.log(`round ${b.used.length} of ${b.rounds}, ${hm(spent)} of ${b.hours}h used`);
}

const args = process.argv.slice(2);
const flag = (name) => { const i = args.indexOf(`--${name}`); return i < 0 ? undefined : args.splice(i, 2)[1]; };
const base = flag('base');
const part = flag('part');
const routes = flag('routes')?.split(',').map((r) => r.trim()).filter(Boolean);
const [command, dir, ...rest] = args;
if (command === 'shoot' && dir && rest[0] && base && routes?.length) { beforeBoard(dir); await shoot(dir, rest[0], base, routes, part); }
else if (command === 'links' && dir && rest[0]) { beforeBoard(dir); await links(rest[0]); }
else if (command === 'links' && dir) await links(dir);
else if (command === 'board' && dir && rest.length) { board(dir, rest, routes); boardShown(dir); }
else if (command === 'start' && dir) start(dir);
else if (command === 'compare' && rest.length === 2) compare(dir, ...rest);
else if (command === 'budget' && dir) budget(dir, false);
else if (command === 'round' && dir) budget(dir, true);
else fail('usage: RedesignCheckService.mjs shoot <dir> <label> --base <url> --routes </,...> [--part <selector>] | links [<dir>] <url> | board <dir> <label>... [--routes] | compare <dir> <before> <after> | start <dir> | budget <dir> | round <dir>');
