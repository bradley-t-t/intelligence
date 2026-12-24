/* The flow: a bright dot runs each arrow of the open chart in the order the system works, what moves the stock first and then
   the feedback, and a stream follows it until the round ends. A box lights as a dot reaches it, with the loops inside it in
   turn. A missing loop's dot fades out on the way, over and over. */
const FLOW = 'systems-index-flow', SVG = 'http://www.w3.org/2000/svg', GAP = 64, DASH = 14, HOLD = 3.5, FADE = 0.8;
let paused = calm.matches, run = null, cued = 0, live = null;  // live: the chart that plays at full screen.
try { const kept = localStorage.getItem(FLOW); if (kept) paused = kept === 'off'; } catch (e) { /* It plays unless motion is reduced. */ }
function playing() {
  if (!$('zoom').hidden) return live;
  const svg = document.querySelector('.view.on .plate:not(.was) > .canvas > svg'), panel = svg && svg.closest('.panel');
  return panel && !panel.classList.contains('on') ? null : svg;
}
const drawn = (tag, attrs) => { const e = document.createElementNS(SVG, tag); Object.entries(attrs).forEach(([k, v]) => e.setAttribute(k, v)); return e; };
function plan(svg) {
  const seen = s => all(s, svg).filter(e => !e.classList.contains('gone')), arrows = seen('[data-e]'), boxes = new Map(seen('[data-n]').reverse().map(g => [g.dataset.n, g]));  // A docked tool's mark is a second group with its name; the first is the box.
  const rows = seen('[data-in]'), dots = [], lights = new Map(), layer = drawn('g', { class: 'flow' });
  const light = (id, at, hue) => {
    const g = boxes.get(id), first = !lights.has(id); if (!g) return;
    if (first) {
      const hex = g.querySelector(':scope > .hex'), r = hex ? null : g.querySelector(':scope > rect'), b = r ? null : g.getBBox(), of = k => r ? r.getAttribute(k) : b[k];
      // A gate lights along its own six sides.
      const ring = hex ? drawn('path', { class: 'flow', d: hex.getAttribute('d'), opacity: 0 }) : drawn('rect', { class: 'flow', x: of('x'), y: of('y'), width: of('width'), height: of('height'), rx: r ? r.getAttribute('rx') : 6, opacity: 0 });
      ring.style.cssText = `fill:${hue};fill-opacity:.14;stroke:${hue};stroke-width:3`;
      if (hue.includes('--miss')) { ring.style.fill = 'none'; ring.style.strokeDasharray = '4 4'; }
      g.append(ring); lights.set(id, { ring, at: [] });
    }
    lights.get(id).at.push(at);
    if (first) rows.filter(e => e.dataset.in === id).forEach((e, i) => {
      const own = (e.querySelector('rect').getAttribute('style').match(/var\(--(?:loop|miss|system|good|bad)\)/) || [hue])[0];
      light(e.dataset.n, at + 0.3 + i * 0.25, own);
    });
  };
  // An arrow between two numbered steps goes with the flow, so the steps light in their order.
  const step = id => { const st = boxes.has(id) && boxes.get(id).querySelector('.st'); return st ? parseInt(st.textContent.replace(/\D/g, ''), 10) || 0 : 0; };
  const first = ({ dataset: d }) => d.way === 'flow' || (d.way !== 'miss' && step(d.from) > 0 && step(d.from) < step(d.to));
  let end = 0;
  [true, false].forEach(early => {
    const ways = arrows.filter(p => first(p) === early), waits = new Map(), at = new Map(), start = end;
    ways.forEach(({ dataset: d }) => { waits.set(d.from, waits.get(d.from) || 0); if (d.way !== 'miss') waits.set(d.to, (waits.get(d.to) || 0) + 1); });
    while (waits.size) {
      // The next box is one that everything has reached. In a circle it is one that something has, else the first.
      const open = [...waits.keys()], next = open.find(id => !waits.get(id)) || open.find(id => at.has(id)) || open[0], from = at.has(next) ? at.get(next) : start;
      waits.delete(next);
      ways.filter(p => p.dataset.from === next).forEach(p => {
        const to = p.dataset.to, miss = p.dataset.way === 'miss', stock = p.dataset.way === 'flow', hue = p.style.stroke, leave = from + 0.3, long = Math.min(2, Math.max(0.6, p.getTotalLength() / 260)), there = leave + long;
        if (!at.has(next)) light(next, start, hue);
        // The stream is the arrow's own course, drawn as dashes that move. Its color is the arrow's, taken toward the text's to stand out.
        const bright = `color-mix(in srgb, ${hue} 55%, var(--ink))`, stream = drawn('path', { fill: 'none', 'stroke-linecap': 'round', 'stroke-width': stock ? 5 : 3.6, opacity: 0 });
        const halo = drawn('circle', { r: stock ? 13 : 10, opacity: 0 }), head = drawn('circle', { r: stock ? 6 : 4.8, opacity: 0 });
        stream.style.stroke = head.style.fill = bright; halo.style.fill = hue;
        layer.append(stream, halo, head); dots.push({ p, miss, leave, long, stream, halo, head });
        end = Math.max(end, there);
        if (miss) return;
        light(to, there, hue);
        if (waits.has(to)) { waits.set(to, waits.get(to) - 1); at.set(to, Math.max(at.get(to) || 0, there)); }
      });
    }
  });
  // The dots pass under the labels, as the arrows do.
  const over = svg.querySelector('[data-n]'); if (over) over.before(layer);
  return { svg, dots, layer, lights: [...lights.values()], end: Math.max(end, ...[...lights.values()].flatMap(l => l.at)) + HOLD, t: -0.5, last: 0 };
}
function paint({ dots, lights, layer, t, end }) {
  layer.setAttribute('opacity', Math.max(0, Math.min(1, (end - t) / FADE)));
  dots.forEach(({ p, miss, leave, long, stream, halo, head }) => {
    const full = p.getTotalLength(), stop = miss ? full * 0.6 : full, gone = Math.max(0, t - leave) / long * full, hid = t < leave || p.classList.contains('swap');
    const x = miss ? gone % (stop + GAP) : gone, on = !hid && x < stop, show = on ? miss ? 1 - x / stop : 1 : 0;
    if (on) { const at = p.getPointAtLength(x); [halo, head].forEach(c => { c.setAttribute('cx', at.x); c.setAttribute('cy', at.y); }); }
    head.setAttribute('opacity', show); halo.setAttribute('opacity', show * 0.3);
    if (miss || hid) { stream.setAttribute('opacity', 0); return; }
    // Dashes stand a gap apart behind the head and end short of the arrow's point.
    const dashes = [], last = Math.min(gone, full - 10); let first = 0, from = 0;
    for (let tip = gone % GAP; tip - DASH < last; tip += GAP) {
      const s = Math.max(0, tip - DASH), to = Math.min(last, tip); if (to <= s) continue;
      if (dashes.length) dashes.push((s - from).toFixed(1)); else first = s;
      dashes.push((to - s).toFixed(1)); from = to;
    }
    stream.setAttribute('d', p.getAttribute('d')); stream.setAttribute('opacity', dashes.length ? 0.9 : 0);
    if (dashes.length) { stream.setAttribute('stroke-dasharray', dashes.join(' ') + ' ' + full * 2); stream.setAttribute('stroke-dashoffset', (-first).toFixed(1)); }
  });
  lights.forEach(({ ring, at }) => ring.setAttribute('opacity', Math.max(0, ...at.map(a => t < a ? 0 : Math.min((t - a) / 0.15, 1, 1 - (t - a - 0.5) / 0.7))).toFixed(3)));
}
function tick(now) {
  const me = run; if (!me || paused) return;
  me.t += me.last ? Math.min(0.05, (now - me.last) / 1000) : 0; me.last = now;
  if (me.t > me.end) me.t = 0;
  paint(me); me.frame = requestAnimationFrame(tick);
}
function halt() { if (run) { cancelAnimationFrame(run.frame); all('.flow', run.svg).forEach(e => e.remove()); run = null; } }
// Whatever changes the chart on screen calls this, and the flow starts over on the chart that is there now.
function cue() {
  halt(); cancelAnimationFrame(cued);
  cued = requestAnimationFrame(() => { const svg = playing(); if (svg && !paused) { run = plan(svg); run.frame = requestAnimationFrame(tick); } });
}
const players = [];
function player() { const b = button('play', ''); b.addEventListener('click', () => pause(!paused, true)); players.push(b); return b; }
function pause(to, chosen) {
  paused = to;
  if (chosen) try { if (paused === calm.matches) localStorage.removeItem(FLOW); else localStorage.setItem(FLOW, paused ? 'off' : 'on'); } catch (e) { /* The choice lasts this visit only. */ }
  players.forEach(b => { b.replaceChildren(icon(paused ? 'play' : 'pause'), say('span', '', paused ? 'Play' : 'Pause')); b.title = paused ? 'Play the animation' : 'Pause the animation'; b.setAttribute('aria-label', b.title); });
  icons();
  if (paused) { if (run) { cancelAnimationFrame(run.frame); run.last = 0; } } else if (run && run.svg === playing()) run.frame = requestAnimationFrame(tick); else cue();
}
calm.addEventListener('change', () => { let kept = null; try { kept = localStorage.getItem(FLOW); } catch (e) { /* Nothing kept. */ } if (!kept) pause(calm.matches); });

function switched() {
  all('.chip').forEach(c => c.setAttribute('aria-pressed', String(!off.has(c.dataset.kind))));
  try { localStorage.setItem('systems-index-off', JSON.stringify([...off])); } catch (e) { /* The choice lasts this visit only. */ }
  charts.forEach(c => lay(c, ready && !calm.matches && !!c.p.closest('.view.on')));
  ready = true;
}
document.addEventListener('click', e => {
  const chip = e.target.closest('.chip');
  if (!chip) return;
  const k = chip.dataset.kind;
  if (off.has(k)) off.delete(k); else off.add(k);
  switched();
});
// A copy has ids of its own: an arrowhead is not drawn from an original that is hidden.
function copyOf(svg) {
  const copy = svg.cloneNode(true), end = '-c' + (++copies);
  all('.spot', copy).forEach(e => e.classList.remove('spot')); all('.flow', copy).forEach(e => e.remove());
  all('[id]', copy).forEach(e => { e.id += end; });
  all('*', copy).forEach(e => ['style', 'marker-end'].forEach(k => { const v = e.getAttribute(k); if (v && v.includes('url(')) e.setAttribute(k, v.replace(/url\((["']?)#([^)"']+)\1\)/g, `url(#$2${end})`)); }));
  return copy;
}
