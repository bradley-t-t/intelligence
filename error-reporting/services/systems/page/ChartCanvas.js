// A name set at one size: how many lines it takes in its column, and how wide they are.
function nameAt(c, s) {
  const most = c.col - 10, space = 0.26 * s; let lines = 1, used = 0, wide = 0;
  c.words.forEach(w => { const n = w * s / 30; if (used && used + space + n > most) { lines++; used = 0; } used += n + (used ? space : 0); wide = Math.max(wide, used); });
  return { lines, wide };
}
function nameSize(c) {
  for (let s = (c.col - 10) * 0.98 * 30 / Math.max(...c.words); ; s *= 0.94) if (nameAt(c, s).lines <= 4) return s;
}
function canvas() {
  if (chartsAll) return chartsAll;
  const plan = placed(Math.max(0.6, Math.min(2.2, stage.clientWidth / stage.clientHeight))), el = say('div', 'world'), svg = drawn('svg', { class: 'lanes', width: plan.w, height: plan.h, 'aria-hidden': 'true' });
  el.style.width = plan.w + 'px'; el.style.height = plan.h + 'px';
  const spot = (e, c) => { e.style.cssText = `left:${c.x}px;top:${c.y}px;width:${c.w}px;height:${c.h}px`; return e; };
  el.append(svg);
  plan.lanes.forEach(l => {
    const d = course(l.points); l.line = drawn('path', { class: 'lane', d }); l.hit = drawn('path', { class: 'lane-hit', d }); l.hit.lane = l;
    l.dots = [l.points[0], l.points[l.points.length - 1]].map(([cx, cy]) => drawn('circle', { class: 'lane-end', cx, cy, r: 6 }));
    svg.append(l.line, l.hit, ...l.dots);
  });
  plan.cells.forEach(c => {
    c.el = spot(say('div', 'cell'), c); c.el.dataset.cell = c.slug;
    c.el.style.setProperty('--col', c.col - 10 + 'px');  c.el.style.setProperty('--foot', c.lift + 18 + 'px'); c.el.style.setProperty('--fit', c.fit + 'px');
    c.label = say('b'); c.label.append(say('span', '', c.name)); c.el.append(c.label); el.append(c.el);
  });
  chartsAll = { ...plan, el, all: true, on: null, sized: [svg, ...plan.cells.map(c => c.label)] };
  return chartsAll;
}
// A chart joins the canvas when it first comes into sight, and only those in sight are drawn.
function cull() {
  if (!world || !world.all) return;
  const far = cam.k < FAR, x0 = -cam.x / cam.k, y0 = -cam.y / cam.k, x1 = x0 + stage.clientWidth / cam.k, y1 = y0 + stage.clientHeight / cam.k;
  world.el.classList.toggle('far', far);
  world.cells.forEach(c => {
    const show = c === world.on || (c.x < x1 && c.x + c.w > x0 && c.y < y1 && c.y + c.h > y0);
    // A name that outgrows its chart moves only as far as it must to stay in its column.
    const half = nameAt(c, Math.max(30, Math.min(14 / cam.k, c.fit))).wide / 2, left = (c.w - c.col) / 2 + 5 + half, right = (c.w + c.col) / 2 - 5 - half;
    const mid = Math.round(left > right ? c.w / 2 : Math.max(left, Math.min(right, c.mid)));
    if (mid !== c.now) { c.now = mid; c.label.style.setProperty('--mid', mid + 'px'); }
    if (show) chartIn(c);
    if (c.svg) c.svg.style.display = show ? '' : 'none';
  });
}
function chartIn(c) {
  if (c.svg) return c.svg;
  c.svg = copyOf(c.chart.svg); all('[tabindex]', c.svg).forEach(e => e.removeAttribute('tabindex'));
  lay(part(c.el, c.svg, c.chart.mixes), false, new Set()); c.svg.style.width = c.chart.base.w + 'px'; c.svg.style.top = c.lift + HEADC + 'px'; c.el.append(c.svg);
  return c.svg;
}
function choose1(c, box) {
  world.on = c;
  world.el.classList.toggle('chosen', !!c);
  world.cells.forEach(o => { o.el.classList.toggle('on', o === c); o.el.classList.toggle('aim', !!box && o !== c && c.to[box].includes(o.slug)); });
  world.lanes.forEach(l => { const near = !!c && ((l.a === c && (!box || l.an === box)) || (l.b === c && (!box || l.bn === box))); [l.line, ...l.dots].forEach(e => e.classList.toggle('near', near)); });
  jump.value = c ? c.slug : ''; $('zoom-name').textContent = c ? c.name : 'All Systems';
  live = c ? chartIn(c) : null; zoom.querySelector('.play').hidden = !c; $('zoom-page').hidden = !c; if (c) c.svg.style.display = '';
  cue();
}
// A chosen chart fills most of the width, which leaves its lanes in view on both sides.
function visit(slug, now) {
  const c = world.by.get(slug); if (!c) return;
  choose1(c);
  const small = stage.clientWidth < 820, k = small ? 0.95 : Math.max(0.85, Math.min(1, stage.clientWidth * 0.72 / c.w)), wide = c.w * k, tall = (c.h - c.lift) * k;
  // A phone starts at the chart's first box, at a size that reads.
  const mid = wide > stage.clientWidth ? c.mid : c.w / 2;
  move(stage.clientWidth / 2 - (c.x + mid) * k, Math.max(24, (stage.clientHeight - tall) / 2) - (c.y + c.lift) * k, k, now);
}
function press(on) {
  if (!world.all) return;
  if (on.lane) { visit((world.on === on.lane.a ? on.lane.b : on.lane.a).slug); return; }
  const cell = on.closest('[data-cell]'); if (!cell) { choose1(null); return; }
  const c = world.by.get(cell.dataset.cell), box = on.closest('.go, .row[role="link"]'), to = box && cam.k >= FAR ? (c.to[box.dataset.n] || []).filter(s => world.by.has(s) && s !== c.slug) : [];
  if (to.length === 1) { visit(to[0]); return; }
  if (to.length) {
    // A box that stands for several systems brings all of them into view.
    const set = [c, ...to.map(s => world.by.get(s))], x = Math.min(...set.map(o => o.x)), y = Math.min(...set.map(o => o.y));
    choose1(c, box.dataset.n); frameIn({ x, y, w: Math.max(...set.map(o => o.x + o.w)) - x, h: Math.max(...set.map(o => o.y + o.h)) - y });
    return;
  }
  if (world.on !== c || cam.k < FAR) visit(c.slug);
}
{
  jump.append(new Option('All Systems', ''));
  all('#list .proj').forEach(p => { const g = document.createElement('optgroup'); g.label = p.dataset.proj; all('.card', p).forEach(c => g.append(new Option(c.dataset.name, c.dataset.open))); jump.append(g); });
}
jump.addEventListener('change', () => { if (jump.value) visit(jump.value); else fit(); });
function fit(now) {
  if (!world) return;
  if (world.all) { choose1(null); 
    // On a phone the canvas fills the width, and a drag shows the rest.
    if (stage.clientWidth < 820) { const k = (stage.clientWidth - 16) / world.w; move(8, Math.max(8, (stage.clientHeight - world.h * k) / 2), k, now); } else frameIn({ x: 0, y: 0, w: world.w, h: world.h }, now);
    return;
  }
  // One chart fits the width, so its words are as large as the screen allows, and a drag shows the rest.
  const k = Math.min(1.2, (stage.clientWidth - 48) / world.w); move((stage.clientWidth - world.w * k) / 2, 24, k, now);
}
function enlarge(p, from) {
  const view = p && p.closest('.view'), every = !p || (isSystem(view) && !p.classList.contains('was'));
  back = from; zoom.hidden = false; document.documentElement.style.overflow = 'hidden';
  all('.top, main').forEach(e => { e.inert = true; });
  jump.hidden = !every; $('zoom-name').classList.toggle('sr', every); $('zoom-fit').textContent = every ? 'See All' : 'Fit';
  if (every) world = canvas();
  else {
    const svg = copyOf(p.querySelector('.canvas > svg:not(.off)')), box = svg.viewBox.baseVal, el = say('div', 'world');
    all('[tabindex]', svg).forEach(e => e.removeAttribute('tabindex')); svg.style.width = box.width + 'px'; svg.style.maxWidth = 'none'; el.append(svg);
    world = { el, w: box.width, h: box.height }; live = svg; zoom.querySelector('.play').hidden = false; $('zoom-name').textContent = view.querySelector('h1').textContent;
  }
  stage.replaceChildren(world.el); icons();
  least = Math.min(0.2, Math.min(stage.clientWidth / world.w, stage.clientHeight / world.h) * 0.7);
  if (every && p) visit(view.dataset.view, true); else fit(true);
  // Full screen is a step of its own in the history, so the browser's Back closes it.
  try { history.pushState({ chart: true }, ''); stepped = true; } catch (e) { /* Close and Escape still work. */ }
  stage.focus({ preventScroll: true }); cue();
}
function shut() {
  if (zoom.hidden) return;
  cancelAnimationFrame(flight); held.clear(); grip = null; stage.classList.remove('drag'); halt();
  zoom.hidden = true; $('zoom-page').hidden = true; world = live = null; stage.replaceChildren(); document.documentElement.style.overflow = '';
  all('.top, main').forEach(e => { e.inert = false; });
  if (back) back.focus({ preventScroll: true });
  cue();
  if (stepped) { stepped = false; history.back(); }
}
// Leaving for a system's page waits for the step back, so the address it sets is the one that stays.
function leave(slug) {
  if (stepped) addEventListener('popstate', () => setTimeout(() => go(slug)), { once: true }); else setTimeout(() => go(slug));
  shut();
}
addEventListener('popstate', () => { stepped = false; shut(); });
$('zoom-close').addEventListener('click', shut);
$('zoom-page').addEventListener('click', () => leave(world.on.slug));
$('zoom-fit').addEventListener('click', () => fit());
all('.canvas-all').forEach(b => b.addEventListener('click', () => enlarge(null, b)));
