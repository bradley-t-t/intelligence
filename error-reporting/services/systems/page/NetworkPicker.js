/* The network: a pick lights what the system touches and the panel says how. */
const net = $('net'), side = $('side'), nodes = all('.node', net), lines = all('.nline', net);
const home = [...side.children].map(c => c.cloneNode(true));
// A kind of link, pointed at in the panel, lights its lines alone.
side.addEventListener('pointerover', e => { const r = e.target.closest('[data-role]'); if (!r || net.classList.contains('picked')) return; side.parentElement.classList.add('kind'); lines.forEach(l => l.classList.toggle('lit', l.classList.contains('r-' + r.dataset.role))); });
side.addEventListener('pointerout', e => { const r = e.target.closest('[data-role]'); if (!r || r.contains(e.relatedTarget)) return; side.parentElement.classList.remove('kind'); lines.forEach(l => l.classList.remove('lit')); });
function rest() {
  net.classList.remove('picked');
  nodes.forEach(n => { n.classList.remove('near', 'self'); n.setAttribute('aria-pressed', 'false'); });
  lines.forEach(l => l.classList.remove('near'));
  side.replaceChildren(...home.map(c => c.cloneNode(true))); side.scrollTop = 0; icons();
}
function pick(slug) {
  const view = views.get(slug), near = new Set([slug]);
  if (!view) return;
  lines.forEach(l => { const on = l.dataset.a === slug || l.dataset.b === slug; l.classList.toggle('near', on); if (on) near.add(l.dataset.a).add(l.dataset.b); });
  nodes.forEach(n => { n.classList.toggle('near', near.has(n.dataset.pick)); n.classList.toggle('self', n.dataset.pick === slug); n.setAttribute('aria-pressed', String(n.dataset.pick === slug)); });
  net.classList.add('picked'); side.parentElement.classList.remove('kind'); lines.forEach(l => l.classList.remove('lit'));
  const acts = say('div', 'side-acts'), open = button('open', 'Open Its Chart'), drop = button('btn', 'Show All');
  open.dataset.open = slug; drop.addEventListener('click', () => { rest(); side.querySelector('h2').tabIndex = -1; side.querySelector('h2').focus({ preventScroll: true }); });
  acts.append(open, drop);
  const conns = view.querySelector('[data-panel="links"]').lastElementChild.cloneNode(true), n = near.size - 1;
  all('button', conns).forEach(b => { b.dataset.pick = b.dataset.open; delete b.dataset.open; });
  const more = [view.querySelector('.lede'), view.querySelector('.fact-b.stock')].filter(Boolean).map(e => e.cloneNode(true));
  side.replaceChildren(say('h2', '', view.querySelector('h1').textContent), ...more, acts, say('h2', '', `It Connects to ${n} System${n === 1 ? '' : 's'}`), conns);
  side.scrollTop = 0; icons();
  const spot = net.querySelector('.node.self'), box = net.parentElement;
  if (spot) box.scrollLeft += spot.getBoundingClientRect().left - box.getBoundingClientRect().left - (box.clientWidth - spot.getBoundingClientRect().width) / 2;
  if (stacked.matches) scrollTo(0, 0);
}
