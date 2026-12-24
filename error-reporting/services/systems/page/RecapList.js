/* Daily Recap: recap/<YYYY-MM-DD> in the page's store, one document a day, which the Routine Recap job on the Pi writes
   between midnight and 4 AM: a summary and the routines that need attention. health/latest holds the routines that are not
   working now: a check on the Pi every minute rewrites it when that changes. runs/<routine>
   holds the newest run of each routine that runs off the Pi, written by that run as it ends. A routine the newest recap named that is not in
   it has recovered. Until it loads, the newest recap stands in for it. */
(async () => {
  const list = $('recaplist');
  const fail = (text, short) => { list.replaceChildren(blank('cloud-off', text)); need('recap', 'off', '\u2013', short || text); icons(); };
  const db = await dbReady;
  if (!db) { fail('This view cannot reach the store, so the recap cannot be shown here.', 'The store cannot be reached.'); return; }
  let health = null, docs = [], opened = '', picked = '';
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
    const down = n && (broken || []).some(o => same(o, n)), well = n && !down && named(recaps[0]).some(o => same(o, n));
    text.append(say('b', '', n ? n.name : total + plural(total, ' Other Routine', ' Other Routines')));
    head.append(badgeOf(n && (n.id || n.name), !n ? 'ok' : down ? 'bad' : ''), text, say('span', 'ln-s ' + (down ? 't-bad' : 't-ok'), well ? 'Recovered' : down ? 'Not Working' : 'Fine'), strip(n));
    box.append(head);
    if (n) { head.id = 'rc-' + key(n.name); head.setAttribute('aria-expanded', String(open)); head.addEventListener('click', () => { opened = open ? '' : key(n.name); draw(); }); }
    if (open) box.append(saidOf(n)); return box;
  }
  function draw() {
    const days = docs.map(d => d.data() || {}).filter(v => isDay(v.day)).sort((a, b) => b.day.localeCompare(a.day));
    recaps = days;
    if (!days.length) { broken = notWorking(health); list.replaceChildren(blank('calendar-x', 'No recap has been written yet.')); need('recap', 'calm', '0', 'No recap has been written yet.'); icons(); drawAlerts(); return; }
    const [newest] = days, hurt = named(newest), all = Number((newest.counts || {}).total) || 0, last = newest.day >= back(new Date().toLocaleDateString('en-CA'), 1);
    const count = Number((health || {}).total) || all;
    broken = health ? notWorking(health) : hurt; fine = count ? count - broken.length : null;
    nights = [...Array(9)].map((_, i) => back(newest.day, 8 - i)).map(day => ({ day, v: days.find(v => v.day === day) || null }));
    need('recap', broken.length ? 'live' : 'calm', broken.length, health ? (broken.length ? 'Something is seriously broken now.' : 'Every routine is working now.') : (broken.length ? 'Something is seriously broken as of ' : 'All good as of ') + dayName(newest.day) + '.');
    const kept = nights.filter(t => t.v), seenAt = [];
    [...kept].reverse().forEach(t => named(t.v).forEach(n => { const had = seenAt.find(o => same(o.n, n)); if (had) had.count++; else seenAt.push({ n, count: 1, now: t.v === newest }); }));
    broken.forEach(n => { const had = seenAt.find(o => same(o.n, n)); if (had) had.now = true; else seenAt.push({ n, count: 0, now: true }); });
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
    db.doc('health/latest').onSnapshot(snap => { const v = snap.exists ? snap.data() : null; health = v && Array.isArray(v.attention) ? v : null; if (docs.length) draw(); }, () => { /* The newest recap then stands in for it. */ });
    db.collection('runs').onSnapshot(snap => { reports.clear(); (snap.docs || []).forEach(d => reports.set(d.id, d.data() || {})); if (docs.length) draw(); }, () => { /* health/latest then stands on its own. */ });
    setInterval(() => { if (docs.length && health && key(notWorking(health).map(n => n.id).join()) !== key(broken.map(n => n.id).join())) draw(); }, 60000);
  } catch (e) { wrong(); }
})();
