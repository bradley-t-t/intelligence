/* What Changed: the chart before and the chart now in one place, with a badge on each box the newest redraw touched. */
const SVGNS = SVG;
function badge(svg, id, word) {
  const box = all('[data-n]', svg).find(g => g.dataset.n === id), edge = box && box.querySelector(':scope > .hex, :scope > rect');
  if (!edge || box.querySelector('.badge')) return;
  const at = edge.getBBox(), x = at.x + at.width, y = at.y, wide = word.length * 6.2 + 16;
  const g = document.createElementNS(SVGNS, 'g'), r = document.createElementNS(SVGNS, 'rect'), t = document.createElementNS(SVGNS, 'text');
  g.setAttribute('class', 'badge');
  Object.entries({ x: x - wide - 8, y: y - 10, width: wide, height: 20, rx: 10 }).forEach(([k, v]) => r.setAttribute(k, v));
  r.setAttribute('style', 'fill:var(--accent-wash);stroke:var(--accent)');
  Object.entries({ x: x - 8 - wide / 2, y: y + 3.8, 'text-anchor': 'middle' }).forEach(([k, v]) => t.setAttribute(k, v));
  t.setAttribute('style', 'fill:var(--accent);font-size:10.5px;font-weight:600;letter-spacing:.02em');
  t.textContent = word; g.append(r, t); box.append(g);
}
function compared(view) {
  const plate = view.querySelector('.plate.was'), was = plate && plate.querySelector('.canvas > svg'), c = charts.get(view.querySelector('.panel[data-panel="chart"] .plate'));
  if (!was || !c || plate.dataset.ready) return;
  plate.dataset.ready = '1';
  const now = copyOf(c.svg), ids = k => (view.dataset[k] || '').split(' ').filter(Boolean);
  now.classList.add('now');
  lay(part(plate, now, c.mixes), false, new Set());
  ids('added').forEach(id => badge(now, id, 'Added')); ids('changed').forEach(id => badge(now, id, 'Changed')); ids('removed').forEach(id => badge(was, id, 'Removed'));
  was.classList.add('before'); was.after(now); plate.prepend(c.p.querySelector('.key').cloneNode(true));
  const flip = view.querySelector('.flip'), row = say('div', 'flip-row'); flip.before(row); row.append(flip, grower(plate));
  turn(view, 'now'); icons();
}
function turn(view, which) {
  all('[data-flip]', view).forEach(b => b.setAttribute('aria-pressed', String(b.dataset.flip === which)));
  const plate = view.querySelector('.plate.was');
  all('.canvas > svg', plate).forEach(s => s.classList.toggle('off', s.classList.contains('now') !== (which === 'now')));
}
document.addEventListener('click', e => { const b = e.target.closest('[data-flip]'); if (b) turn(b.closest('.view'), b.dataset.flip); });
