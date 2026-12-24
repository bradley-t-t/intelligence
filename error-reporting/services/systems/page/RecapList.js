/* Daily Recap: recap/<YYYY-MM-DD> in the page's store, one document a day, which the Routine Recap job on the Pi writes
   between midnight and 4 AM: a summary and the routines that need attention. runs/latest, which the Pi rewrites every three
   hours, holds each routine's newest run; a routine the newest recap named that has had a clean run since it was written
   has recovered and no longer counts as needing attention. */
(async () => {
  const list = $('recaplist');
  const fail = (text, short) => { list.replaceChildren(blank('cloud-off', text)); need('recap', 'off', '\u2013', short || text); icons(); };
  const db = await dbReady;
  if (!db) { fail('This view cannot reach the store, so the recap cannot be shown here.', 'The store cannot be reached.'); return; }
  let runs = {}, docs = [], opened = '', picked = '';
  const runOf = n => runs[n.id] || Object.entries(runs).find(([id]) => key(id) === key(n.name) || key(id) === 'mac' + key(n.name))?.[1];
  const recovered = (v, n) => { const r = runOf(n); return v === recaps[0] && r && r.outcome === 'ok' && typeof v.made === 'string' && r.at > v.made ? r : null; };
  const back = (d, n) => { const at = new Date(d + 'T12:00:00'); at.setDate(at.getDate() - n); return at.toLocaleDateString('en-CA'); };
  function dayBox(v) {
    const box = say('article', 'day-n'), head = say('div'), x = button('x', 'Close'), ul = say('ul', 'said-l');
    x.addEventListener('click', () => { picked = ''; draw(); });
    head.append(say('h2', '', dayName(v.day)), x); box.append(head, say('p', '', String(v.summary || '')));
    named(v).forEach(n => { const li = say('li'); li.append(say('b', '', String(n.name || '')), say('span', '', String(n.issue || ''))); ul.append(li); });
    if (ul.children.length) box.append(ul); return box;
  }
  function row(n, total) {
    const box = say('article', 'ln'), open = !!n && opened === key(n.name), head = n ? button('ln-h', '') : say('div', 'ln-h'), text = say('span', 'ln-t');
    const now = n && named(recaps[0]).find(o => same(o, n)), well = now && recovered(recaps[0], now);
    text.append(say('b', '', n ? n.name : total + plural(total, ' Other Routine', ' Other Routines')));
    head.append(badgeOf(n && (n.id || n.name), !n ? 'ok' : now && !well ? 'bad' : ''), text, say('span', 'ln-s ' + (now && !well ? 't-bad' : 't-ok'), well ? 'Recovered' : now ? 'Not Working' : 'Fine'), strip(n));
    box.append(head);
    if (n) { head.id = 'rc-' + key(n.name); head.setAttribute('aria-expanded', String(open)); head.addEventListener('click', () => { opened = open ? '' : key(n.name); draw(); }); }
    if (open) box.append(saidOf(n)); return box;
  }
  function draw() {
    const days = docs.map(d => d.data() || {}).filter(v => isDay(v.day)).sort((a, b) => b.day.localeCompare(a.day));
    recaps = days;
    if (!days.length) { broken = []; list.replaceChildren(blank('calendar-x', 'No recap has been written yet.')); need('recap', 'calm', '0', 'No recap has been written yet.'); icons(); drawAlerts(); return; }
    const [newest] = days, hurt = named(newest), all = Number((newest.counts || {}).total) || 0, last = newest.day >= back(new Date().toLocaleDateString('en-CA'), 1);
    broken = hurt.filter(n => !recovered(newest, n)); fine = all ? all - broken.length : null;
    nights = [...Array(9)].map((_, i) => back(newest.day, 8 - i)).map(day => ({ day, v: days.find(v => v.day === day) || null }));
    need('recap', broken.length ? 'live' : 'calm', broken.length, (broken.length ? 'Something is seriously broken as of ' : 'All good as of ') + dayName(newest.day) + '.');
    const kept = nights.filter(t => t.v), seenAt = [];
    [...kept].reverse().forEach(t => named(t.v).forEach(n => { const had = seenAt.find(o => same(o.n, n)); if (had) had.count++; else seenAt.push({ n, count: 1, now: t.v === newest }); }));
    seenAt.sort((a, b) => b.now - a.now || b.count - a.count);
    const box = say('section', 'set wide'), head = say('div', 'set-h'), dates = say('div', 'strip'), legend = say('p', 'key-n');
    nights.forEach(t => { const b = button('', String(+t.day.slice(8))); b.id = 'dn-' + t.day; b.disabled = !t.v; b.setAttribute('aria-label', dayName(t.day)); b.setAttribute('aria-pressed', String(picked === t.day)); b.addEventListener('click', () => { picked = picked === t.day ? '' : t.day; draw(); }); dates.append(b); });
    head.append(say('h2', '', 'Last Nine Nights'), dates); box.append(head, ...seenAt.map(o => row(o.n)));
    if (all > seenAt.length) box.append(row(null, all - seenAt.length));
    legend.append(say('i', 'no'), 'Not Working', say('i'), 'Fine', say('i', 'na'), 'No Recap');
    const parts = [tally([all ? all - hurt.length : null, 't-ok', last ? 'Ran Fine Last Night' : 'Ran Fine ' + shortDay(newest.day)], [hurt.length, 't-bad', 'Did Not Work'], [kept.filter(t => !named(t.v).length).length + ' of ' + kept.length, '', 'Recaps With No Trouble'])];
    const day = days.find(v => v.day === picked); if (day) parts.push(dayBox(day));
    const at = document.activeElement, id = at && list.contains(at) ? at.id : '';
    list.replaceChildren(...parts, box, legend); drawAlerts(); icons();
    if (id && $(id)) $(id).focus({ preventScroll: true });
  }
  showDay = day => { picked = day; draw(); scrollTo(0, 0); };
  const timer = setTimeout(() => fail('The recap did not load. Open this page again later.'), 10000);
  const wrong = () => { clearTimeout(timer); fail('The recap could not be read.'); };
  try {
    db.collection('recap').onSnapshot(snap => { clearTimeout(timer); docs = snap.docs || []; draw(); }, wrong);
    db.doc('runs/latest').onSnapshot(snap => { const v = snap.exists ? snap.data() : null; runs = v && v.runs && typeof v.runs === 'object' ? v.runs : {}; if (docs.length) draw(); }, () => { /* The recap stands without the newest runs. */ });
  } catch (e) { wrong(); }
})();
