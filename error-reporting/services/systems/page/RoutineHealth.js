/* What Alerts and Recap share. A routine that is not working now is `broken` and is an alert too. `nights` is the last nine nights, each with its recap or none. `fixes` holds the session started on a routine. */
let alerts = [], stalls = [], broken = null, fine = null, nights = [], drawAlerts = () => {}, showDay = () => {};
const fixes = new Map(), key = t => String(t || '').toLowerCase().replace(/[^a-z0-9]/g, '');
const named = v => (v && Array.isArray(v.attention) ? v.attention : []).filter(Boolean), same = (a, b) => key(a.name) === key(b.name) || (!!a.id && a.id === b.id);
const shortDay = d => new Date(d + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
const MARKS = [[/privacy/, 'eraser'], [/material.*sync|logistics/, 'refresh-cw-off'], [/mail/, 'mail-x'], [/browser|chrome/, 'ban'], [/report/, 'file-chart-column'], [/recap|schedule/, 'calendar-days'], [/guard|security/, 'shield-alert'], [/answer|voice|speech/, 'audio-lines'], [/usage|speed/, 'gauge'], [/review/, 'moon'], [/smyrna|repair|fix/, 'wrench'], [/disk|storage/, 'hard-drive'], [/watch|monitor/, 'eye'], [/ticket|error/, 'bug'], [/client|pipeline/, 'briefcase']];
function badgeOf(about, look) { const box = say('span', 'ln-i ' + look), hit = MARKS.find(([is]) => is.test(String(about || '').toLowerCase())); box.append(icon(look === 'ok' ? 'check' : !hit ? 'workflow' : look === 'ask' && hit[1] === 'mail-x' ? 'mail-open' : hit[1])); return box; }
function strip(n) {
  const box = say('span', 'strip'), bad = nights.filter(t => n && named(t.v).some(o => same(o, n)));
  nights.forEach(t => box.append(say('i', !t.v ? 'na' : bad.includes(t) ? 'no' : '')));
  box.setAttribute('role', 'img'); box.setAttribute('aria-label', bad.length ? 'Not working ' + bad.map(t => shortDay(t.day)).join('; ') : 'Fine every night'); return box;
}
function tally(...parts) {
  const box = say('div', 'tally');
  parts.forEach(([n, look, words]) => { const d = say('div'); d.append(say('b', look, String(n ?? '\u2013')), say('span', '', words)); box.append(d); });
  return box;
}
function saidOf(n) {
  const ul = say('ul', 'said-l');
  recaps.forEach(v => { const o = named(v).find(o => same(o, n)); if (o) { const li = say('li'); li.append(say('b', '', shortDay(v.day)), say('span', '', String(o.issue || ''))); ul.append(li); } });
  if (!ul.children.length && n.issue) { const li = say('li'); li.append(say('b', '', 'Now'), say('span', '', String(n.issue))); ul.append(li); }
  return ul;
}
