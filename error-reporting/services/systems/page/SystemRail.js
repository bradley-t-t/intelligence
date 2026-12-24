/* The rail and the pager. The pager sits in the open system's heading and steps through what the rail lists. */
const pager = say('div', 'pager'), where = say('span', 'where'), browse = button('btn browse', 'Browse Systems', 'panel-left');
const turns = [['Previous System', 'chevron-left', -1], ['Next System', 'chevron-right', 1]].map(([name, mark, by]) => {
  const b = button('btn turn', '', mark); b.setAttribute('aria-label', name); b.addEventListener('click', () => step(by)); return b;
});
pager.append(browse, where, ...turns);
const listed = () => [...rows.values()].filter(a => !a.hidden);
function paged() {
  if (!shown || !isSystem(shown)) return;
  const row = listed(), i = row.findIndex(a => a.hasAttribute('aria-current'));
  where.textContent = `${i + 1} of ${row.length}`;
  turns.forEach((b, n) => { const to = row[i + (n ? 1 : -1)]; b.disabled = !to; b.title = to ? to.firstChild.textContent : ''; });
}
function step(by) {
  const row = listed(), to = row[row.findIndex(a => a.hasAttribute('aria-current')) + by];
  if (to) go(to.dataset.open);
  return !!to;
}
function beside(view) {
  const on = isSystem(view);
  $('main').classList.toggle('railed', on); drawer(false);
  rows.forEach((a, slug) => { if (on && slug === view.dataset.view) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  if (!on) walk.clear();
  if (seen) tag(); else find();
  if (!on) return;
  view.querySelector('.sys-n').append(pager); icons(); reveal();
}
// The rail alone scrolls to the open system, and only when its row is out of sight.
function reveal() {
  const a = rlist.querySelector('[aria-current]'); if (!a) return;
  const r = a.getBoundingClientRect(), l = rlist.getBoundingClientRect();
  if (r.top < l.top + 32 || r.bottom > l.bottom - 32) rlist.scrollTop += r.top - l.top - (l.height - r.height) / 2;
}
function drawer(open) {
  if (rail.classList.contains('out') === open) return;
  rail.classList.toggle('out', open);
  if (open) { rail.setAttribute('role', 'dialog'); rail.setAttribute('aria-modal', 'true'); } else { rail.removeAttribute('role'); rail.removeAttribute('aria-modal'); }
  document.documentElement.style.overflow = open ? 'hidden' : '';
  all('.top, .view').forEach(e => { e.inert = open; });
  if (open) { reveal(); $('rail-x').focus(); } else browse.focus({ preventScroll: true });
}
browse.addEventListener('click', () => drawer(true));
$('rail-x').addEventListener('click', () => drawer(false));
$('veil').addEventListener('click', () => drawer(false));
stacked.addEventListener('change', () => drawer(false));
rail.addEventListener('keydown', e => {
  if (e.key === 'Escape' && rail.classList.contains('out')) { e.stopPropagation(); drawer(false); return; }
  const row = listed(), at = row.indexOf(document.activeElement);
  if (e.target === rtext && e.key === 'Enter') { const to = row.find(a => a.dataset.on); if (to) { e.preventDefault(); go(to.dataset.open); } return; }
  const by = { ArrowDown: 1, ArrowUp: -1 }[e.key]; if (!by || (at < 0 && e.target !== rtext)) return;
  e.preventDefault(); (row[at + by] || (by < 0 ? rtext : row[at])).focus();
});
