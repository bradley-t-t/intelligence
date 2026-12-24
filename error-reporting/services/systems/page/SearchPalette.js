/* Search: one palette over every view, system, recap day, alert and request. */
const palette = $('palette'), pq = $('pal-q'), plist = $('pal-list');
let hits = [], at = 0;
function sources() {
  const page = [['systems', 'Systems', 'What needs you, and every system', 'layout-grid'], ['overview', 'Overview', 'How every system is watched and corrected', 'scan-eye'], ['network', 'Network', 'How the systems connect', 'share-2'], ['alerts', 'Alerts', 'Problems that need you', 'triangle-alert'], ['recap', 'Recap', 'Where every routine stands each night', 'calendar-days'], ['approvals', 'Approvals', 'Requests that wait for your answer', 'circle-check']];
  return [
    ['Systems', cards.map(c => ({ icon: 'workflow', name: c.dataset.name, meta: c.dataset.proj, k: c.dataset.k, run: () => go(c.dataset.open) }))],
    ['Views', page.map(([slug, name, meta, icon]) => ({ icon, name, meta, k: (name + ' ' + meta).toLowerCase(), run: () => go(slug) }))],
    ['Recap Days', recaps.map(v => ({ icon: 'calendar-days', name: dayName(v.day), meta: String(v.summary || ''), k: (dayName(v.day) + ' ' + v.day + ' ' + (v.summary || '')).toLowerCase(), run: () => { go('recap'); showDay(v.day); } }))],
    ['Alerts', [...(broken || []).map(n => ({ icon: 'triangle-alert', name: String(n.title || n.name), meta: 'Not Working', k: `${n.title || ''} ${n.name} ${n.id || ''}`.toLowerCase(), run: () => go('alerts') })), ...alerts.map(d => ({ d, v: d.data() || {} })).filter(({ v }) => !v.answer).map(({ d, v }) => ({ icon: 'triangle-alert', name: String(v.problem || 'Ticket ' + d.id), meta: 'Waiting', k: `${v.problem || ''} ${v.system || ''} ${d.id}`.toLowerCase(), run: () => go('alerts') }))]],
    ['Approvals', requests.map(d => ({ d, v: d.data() || {} })).map(({ d, v }) => ({ icon: 'circle-check', name: String(v.title || 'Ticket ' + d.id), meta: v.decision === 'approved' ? 'Approved' : v.decision === 'declined' ? 'Declined' : 'Waiting', k: `${v.title || ''} ${v.system || ''} ${d.id}`.toLowerCase(), run: () => go('approvals') }))],
  ];
}
function look() {
  const words = pq.value.trim().toLowerCase().split(/\s+/).filter(Boolean), typed = words.join(' ');
  const rank = o => { const n = o.name.toLowerCase(); return n.startsWith(typed) ? 0 : words.every(w => n.includes(w)) ? 1 : 2; };
  let groups = sources().map(([name, list]) => [name, list.filter(o => words.every(w => o.k.includes(w) || o.name.toLowerCase().includes(w)))]);
  if (words.length) {
    groups.forEach(g => g[1].sort((a, b) => rank(a) - rank(b)));
    groups = groups.filter(g => g[1].length).sort((a, b) => rank(a[1][0]) - rank(b[1][0]));
  } else groups = [groups[1], groups[0]];
  hits = []; at = 0; plist.replaceChildren();
  groups.forEach(([name, list], g) => {
    if (!list.length) return;
    const box = say('div'), head = say('div', 'pal-g', name); box.setAttribute('role', 'group'); head.id = 'pal-g' + g; box.setAttribute('aria-labelledby', head.id); box.append(head);
    list.forEach(o => { const row = say('div', 'pal-o', o.name), i = hits.length; row.id = 'pal-o' + i; row.setAttribute('role', 'option'); row.prepend(icon(o.icon)); if (o.meta) row.append(say('span', '', o.meta)); row.addEventListener('click', () => choose(i)); row.addEventListener('pointermove', () => { if (at !== i) mark(i); }); hits.push({ o, row }); box.append(row); });
    plist.append(box);
  });
  if (!hits.length) plist.append(say('p', 'pal-none', 'Nothing matches.'));
  mark(0); plist.scrollTop = 0; icons();
}
function mark(i, scroll) {
  at = i; hits.forEach((h, n) => h.row.setAttribute('aria-selected', String(n === i)));
  if (hits[i]) { pq.setAttribute('aria-activedescendant', hits[i].row.id); if (scroll) hits[i].row.scrollIntoView({ block: 'nearest' }); } else pq.removeAttribute('aria-activedescendant');
}
function choose(i) { const h = hits[i]; if (!h) return; palette.close(); h.o.run(); }
function search() { if (palette.open || work.open || !zoom.hidden || rail.classList.contains('out')) return; pq.value = ''; look(); palette.showModal(); pq.focus(); }
$('find').addEventListener('click', search);
$('pal-x').addEventListener('click', () => palette.close());
palette.addEventListener('click', e => { if (e.target === palette) palette.close(); });
pq.addEventListener('input', look);
pq.addEventListener('keydown', e => {
  if (e.key === 'Enter') { e.preventDefault(); choose(at); return; }
  const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
  if (step && hits.length) { e.preventDefault(); mark((at + step + hits.length) % hits.length, true); }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') { shut(); return; }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); search(); return; }
  if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.target.closest('input, textarea, dialog') || !zoom.hidden) return;
  if (e.key === '/') { e.preventDefault(); search(); return; }
  // Left and right step through the systems the rail lists.
  const by = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (by && shown && isSystem(shown) && step(by)) e.preventDefault();
});
