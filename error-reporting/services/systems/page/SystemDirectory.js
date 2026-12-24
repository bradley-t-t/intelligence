/* The directory: one category or all, two switches and a word, narrowed in place. */
const filter = { cat: '', changed: false, missing: false }, ftext = $('ftext'), pills = $('fpills'), cats = all('#list .cat');
const cards = all('#list .card');
function pill(words, n, pressed, press, home = pills) {
  const b = button('fpill', words); b.append(say('span', 'n', String(n)));
  b.addEventListener('click', () => { press(); find(); }); b.sync = () => b.setAttribute('aria-pressed', String(pressed()));
  home.append(b); return b;
}
pill('All', cards.length, () => !filter.cat && !filter.changed && !filter.missing, () => { Object.assign(filter, { cat: '', changed: false, missing: false }); });
cats.forEach(c => pill(c.dataset.cat, all('.card', c).length, () => filter.cat === c.dataset.cat, () => { filter.cat = c.dataset.cat; }));
pills.append(say('span', 'fsep'));
const lacking = cards.filter(c => +c.dataset.miss > 0).length;
const fresh = [pills, $('rpills')].map(home => {
  const b = pill('Changed', 0, () => filter.changed, () => { filter.changed = !filter.changed; }, home);
  pill(home === pills ? 'Missing a Loop' : 'Missing', lacking, () => filter.missing, () => { filter.missing = !filter.missing; }, home).title = 'Systems missing a feedback loop.';
  return b;
});
// The rail holds a row for every card, narrowed by the same filter, so the list a reader picks from stays beside what they open.
const rail = $('rail'), rlist = $('rlist'), rtext = $('rtext'), rows = new Map();
all('#list .proj').forEach(p => {
  const box = say('div'); box.append(say('h3', '', p.dataset.proj));
  all('.card', p).forEach(c => { const a = say('a', '', c.dataset.name); a.href = c.getAttribute('href'); a.dataset.open = c.dataset.open; rows.set(c.dataset.open, a); box.append(a); });
  rlist.append(box);
});
const walk = new Set();  // Under Changed, a system stays listed once it is opened, so the reader can step through them all.
need('missing', lacking ? 'live' : 'calm', lacking, lacking ? 'A feedback loop is known to be missing.' : 'Every known loop is in place.');
function find() {
  const words = ftext.value.trim().toLowerCase().split(/\s+/).filter(Boolean); let n = 0;
  if (filter.changed) cards.forEach(c => { if (c.dataset.fresh) walk.add(c.dataset.open); }); else walk.clear();
  cards.forEach(c => {
    const on = words.every(w => c.dataset.k.includes(w)) && (!filter.cat || c.dataset.cat === filter.cat) && (!filter.changed || walk.has(c.dataset.open)) && (!filter.missing || +c.dataset.miss > 0);
    c.hidden = !on; if (on) n++;
    const row = rows.get(c.dataset.open); row.dataset.on = on ? '1' : ''; row.hidden = !on && !row.hasAttribute('aria-current');
  });
  [...rlist.children].forEach(g => { g.hidden = !g.querySelector('a:not([hidden])'); });
  if (rtext.value !== ftext.value) rtext.value = ftext.value;
  $('rshow').textContent = `Showing ${n} of ${cards.length}`; $('rclear').hidden = n === cards.length;
  reads(); paged();
  all('#list .proj, #list .cat').forEach(g => { const some = all('.card:not([hidden])', g).length, n = g.querySelector('.cat-n .n'); g.hidden = !some; if (n) n.textContent = some; });
  fresh.forEach(b => { b.querySelector('.n').textContent = filter.changed ? walk.size : unread; b.disabled = !unread && !filter.changed; });
  all('.fpill').forEach(b => b.sync());
  $('showing').textContent = `Showing ${n} of ${cards.length}`;
  $('empty').hidden = n > 0;
}
function clearFilter() { Object.assign(filter, { cat: '', changed: false, missing: false }); ftext.value = ''; }
ftext.addEventListener('input', find);
ftext.addEventListener('keydown', e => { if (e.key === 'Escape') { ftext.value = ''; find(); } });
rtext.addEventListener('input', () => { ftext.value = rtext.value; find(); });
$('rclear').addEventListener('click', () => { clearFilter(); find(); reveal(); rtext.focus(); });
$('clear').addEventListener('click', () => { clearFilter(); find(); ftext.focus(); });
document.addEventListener('click', e => {
  const card = e.target.closest('[data-filter]');
  if (!card || e.metaKey || e.ctrlKey || e.shiftKey) return;
  e.preventDefault(); clearFilter(); filter[card.dataset.filter] = card.closest('.need').dataset.state === 'live'; find();
  $('directory').scrollIntoView({ behavior: calm.matches ? 'auto' : 'smooth' });
  $('directory').querySelector('h2').focus({ preventScroll: true });
});
