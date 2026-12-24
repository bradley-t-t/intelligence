/* The canvas: every chart on one surface, packed in columns. Systems that share a lane are placed near each other. A lane
   leaves its box sideways, runs up or down between two columns, and crosses a column in the space between two charts. */
const HEADC = 56, TRACK = 15, EDGE = 26, REST = 34;
let chartsAll = null;
// Trades places between charts, from the directory's order, and keeps what shortens the lanes and closes the surface up.
function pack(cells, pairs, cols, wide) {
  const n = cells.length, at = Array.from({ length: cols }, () => []), col = new Int32Array(n), cy = new Float64Array(n), cx = new Float64Array(cols), tall = new Float64Array(cols), broad = new Float64Array(cols);
  let seed = 7; const chance = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const stack = c => { let y = 0, w = 0; at[c].forEach(i => { col[i] = c; cy[i] = y + cells[i].h / 2; y += cells[i].h + 130; w = Math.max(w, cells[i].least); }); tall[c] = y; broad[c] = w; };
  const cost = () => {
    let x = 0, h = 0, s = 0; for (let c = 0; c < cols; c++) { cx[c] = x + broad[c] / 2; x += broad[c] + 220; h = Math.max(h, tall[c]); }
    for (const [a, b] of pairs) s += Math.abs(cx[col[a]] - cx[col[b]]) + Math.abs(cy[a] - cy[b]);
    return s + x * h / 60 + Math.abs(Math.log(x / h / wide)) * 250000;
  };
  cells.forEach((c, i) => { const least = at.map(l => l.reduce((s, j) => s + cells[j].h + 130, 0)); at[least.indexOf(Math.min(...least))].push(i); });
  at.forEach((_, c) => stack(c));
  let now = cost(); const rounds = 24000;
  for (let i = 0; i < rounds; i++) {
    const heat = 40000 * (1 - i / rounds) ** 2, a = Math.floor(chance() * n), b = Math.floor(chance() * n); if (a === b) continue;
    const ca = col[a], cb = col[b], ia = at[ca].indexOf(a), ib = at[cb].indexOf(b), swap = chance() < 0.6;
    if (!swap && at[ca].length < 2) continue;
    const keepA = at[ca].slice(), keepB = at[cb].slice();
    if (swap) { at[ca][ia] = b; at[cb][ib] = a; } else { at[ca].splice(ia, 1); at[cb].splice(at[cb].indexOf(b) + (chance() < 0.5 ? 1 : 0), 0, a); }
    stack(ca); if (cb !== ca) stack(cb);
    const next = cost();
    if (next < now || chance() < Math.exp((now - next) / (heat + 1))) now = next;
    else { at[ca] = keepA; at[cb] = keepB; stack(ca); if (cb !== ca) stack(cb); }
  }
  return at;
}
function placed(wide) {
  const said = JSON.parse($('links').textContent), pen = document.createElement('canvas').getContext('2d'); pen.font = '650 30px ' + getComputedStyle(document.body).fontFamily;
  const cells = cards.map(c => {
    const slug = c.dataset.open, view = views.get(slug), chart = charts.get(view.querySelector('.panel[data-panel="chart"] .plate')), boxes = new Map();
    chart.boxes.forEach(g => {
      const hex = g.querySelector(':scope > .hex'), rect = g.querySelector(':scope > rect'); let b;
      if (hex) { const n = hex.getAttribute('d').match(/-?\d*\.?\d+/g).map(Number), xs = n.filter((_, i) => i % 2 === 0), ys = n.filter((_, i) => i % 2); b = { x: Math.min(...xs), y: Math.min(...ys) }; b.w = Math.max(...xs) - b.x; b.h = Math.max(...ys) - b.y; }
      else if (rect) b = { x: +rect.getAttribute('x'), y: +rect.getAttribute('y'), w: +rect.getAttribute('width'), h: +(rect.dataset.h || rect.getAttribute('height')) };
      if (b) boxes.set(g.dataset.n, { ...b, y: b.y - chart.head + HEADC, in: g.dataset.in || '' });
    });
    // The chart's own arrows and labels, which a lane keeps clear of.
    const inner = [], worded = new Map(chart.labels.map(g => [g.dataset.l, g.textContent.trim().length * 6.2 + 10]));
    Object.entries(chart.base.e).forEach(([k, [d, x, y]]) => {
      const n = d.match(/-?\d*\.?\d+/g).map(Number); for (let i = 0; i + 3 < n.length; i += 2) inner.push({ x0: Math.min(n[i], n[i + 2]) - 3, x1: Math.max(n[i], n[i + 2]) + 3, y0: Math.min(n[i + 1], n[i + 3]) - chart.head + HEADC, y1: Math.max(n[i + 1], n[i + 3]) - chart.head + HEADC });
      // The head at the arrow's end, which no lane may cover or cross.
      const [px, py, tx, ty] = n.slice(-4), back = [tx - 18 * Math.sign(tx - px), ty - 18 * Math.sign(ty - py)];
      inner.push({ label: true, x0: Math.min(tx, back[0]) - 8, x1: Math.max(tx, back[0]) + 8, y0: Math.min(ty, back[1]) - 8 - chart.head + HEADC, y1: Math.max(ty, back[1]) + 8 - chart.head + HEADC });
      if (worded.get(k)) inner.push({ label: true, x0: x - worded.get(k) / 2, x1: x + worded.get(k) / 2, y0: y - chart.head + HEADC - 11, y1: y - chart.head + HEADC + 9 });
    });
    // The name stands over the chart's first box, as far as the chart's own width lets it.
    const first = [...boxes.values()].sort((a, b) => a.y - b.y)[0], title = Math.min(chart.base.w, pen.measureText(c.dataset.name).width);
    const mid = Math.max(title / 2, Math.min(chart.base.w - title / 2, first.x + first.w / 2));
    return { slug, name: c.dataset.name, words: c.dataset.name.split(' ').map(w => pen.measureText(w).width), mid, chart, boxes, inner, lift: 0, to: said[slug] || {}, w: chart.base.w, h: chart.base.f + 14 - chart.head + HEADC, title };
  });
  const by = new Map(cells.map(c => [c.slug, c])), sum = list => list.reduce((a, b) => a + b, 0);

  // One lane for each linked box. Where two systems point at each other, one lane joins their boxes.
  const lanes = [], pairs = [], done = new Set();
  cells.forEach(a => Object.values(a.to).flat().forEach(slug => {
    const b = by.get(slug), key = [a.slug, slug].sort().join(' '); if (!b || a === b || done.has(key)) return;
    done.add(key); pairs.push([cells.indexOf(a), cells.indexOf(b)]);
    const from = Object.keys(a.to).filter(n => a.to[n].includes(b.slug) && a.boxes.has(n)), to = Object.keys(b.to).filter(n => b.to[n].includes(a.slug) && b.boxes.has(n));
    for (let i = 0; i < Math.max(from.length, to.length, 1); i++) lanes.push({ a, b, an: from[Math.min(i, from.length - 1)], bn: to[Math.min(i, to.length - 1)] });
  }));

  const area = sum(cells.map(c => (c.w + 220) * (c.h + 130))) * 1.25, mean = sum(cells.map(c => c.w)) / cells.length + 220;
  const cols = Math.max(2, Math.min(Math.round(Math.sqrt(area * wide) / mean), Math.max(3, Math.floor(stage.clientWidth / 110))));
  // A column is at least as wide as the longest word of its names when the whole canvas is in view.
  cells.forEach(c => { c.least = Math.max(c.w, Math.max(...c.words) * 13 / 30 * cols * mean / stage.clientWidth); });
  const grid = pack(cells, pairs, cols, wide), broad = grid.map(l => Math.max(...l.map(i => cells[i].least)));
  // A column's gaps: above its first chart, between two charts, and below its last.
  const gaps = grid.map(l => Array.from({ length: l.length + 1 }, () => ({ y: 0, runs: 0 })));
  const stack = () => grid.forEach((l, c) => { let y = 0; gaps[c].forEach((g, i) => { g.y = y; y += i || g.runs ? REST * 2 + Math.max(0, g.runs - 1) * TRACK : 0; if (i < l.length) { const o = cells[l[i]]; o.c = c; o.y = y; o.col = broad[c]; y += o.h; } g.end = y; }); });
  const line = room => { let x = 0; const V = []; broad.forEach((w, c) => { V.push(x); x += room[c]; grid[c].forEach(i => { cells[i].x = x + (w - cells[i].w) / 2; }); x += w; }); V.push(x); return { V, w: x + room[cols] }; };
  // Above each chart stands the room its name needs when the whole canvas is in view.
  const lift = (o, k) => { const s = Math.max(30, Math.min(14 / k, o.fit)); return Math.max(0, Math.round(nameAt(o, s).lines * 1.2 * s - 36)); };
  grid.forEach((l, c) => l.forEach(i => { cells[i].col = broad[c]; cells[i].fit = nameSize(cells[i]); }));
  let far = (stage.clientWidth - 48) / (sum(broad) + cols * 170);
  if (stage.clientWidth >= 820) for (let n = 0; n < 4; n++) far = Math.min(far, (stage.clientHeight - 48) / Math.max(...grid.map(l => sum(l.map(i => cells[i].h + lift(cells[i], far) + 160)))));
  const raise = (o, by) => { o.lift += by; o.h += by; o.boxes.forEach(b => { b.y += by; }); o.inner.forEach(b => { b.y0 += by; b.y1 += by; }); };
  cells.forEach(o => raise(o, lift(o, far)));
  stack(); let across = line(Array(cols + 1).fill(180));

  // Where a lane leaves a chart: the edge of its box, or the system's name when no box there points back.
  const exit = (c, n, side) => {
    if (n === undefined) return { x: c.mid + (side === 'l' ? -1 : 1) * (c.title / 2 + 18), want: c.lift + 18, cross: 0, name: true };
    const b = c.boxes.get(n); let top = b, own = n; while (top.in && c.boxes.has(top.in)) { own = top.in; top = c.boxes.get(own); }
    const y = b.y + b.h / 2, x = side === 'l' ? top.x : top.x + top.w;
    // The heights at which another box stands between this one and the corridor.
    const shut = [...c.boxes.values()].filter(o => o !== top && !o.in && (side === 'l' ? o.x < x : o.x + o.w > x)).map(o => [o.y - 6, o.y + o.h + 6]);
    const beside = [...c.boxes.values()].filter(o => o !== top && !o.in);
    // A docked tool goes behind the box it serves, so no lane leaves it on that side.
    const under = beside.some(o => x > o.x && x < o.x + o.w && y > o.y && y < o.y + o.h);
    return { x, side, under, own: c.slug + ' ' + own + ' ' + side, beside, shut, lo: b.y + Math.min(8, b.h / 3), hi: b.y + b.h - Math.min(8, b.h / 3), want: y, cross: shut.some(s => y > s[0] && y < s[1]) };
  };
  // The gaps a lane crosses on its way from one corridor to another, each the least detour, with a full gap costing more.
  const way = (va, vb, ya, yb) => {
    const hops = []; let y = ya, len = 0;
    for (let v = va; v !== vb; v += Math.sign(vb - va)) {
      const c = vb > va ? v : v - 1; let best = null, low = Infinity;
      gaps[c].forEach((g, i) => { const m = i ? g.y + REST : -REST, d = Math.abs(m - y) + Math.abs(m - yb) + g.runs * 45; if (d < low) { low = d; best = { c, g, m }; } });
      len += Math.abs(best.m - y) + broad[c] + best.g.runs * 45; y = best.m; hops.push(best);
    }
    return { hops, len: len + Math.abs(yb - y) };
  };
  lanes.forEach(l => {
    let best = Infinity;
    ['l', 'r'].forEach(sa => ['l', 'r'].forEach(sb => {
      const ea = exit(l.a, l.an, sa), eb = exit(l.b, l.bn, sb), va = l.a.c + (sa === 'r'), vb = l.b.c + (sb === 'r'), w = way(va, vb, l.a.y + ea.want, l.b.y + eb.want);
      const cost = w.len + (sa === 'l' ? ea.x : l.a.w - ea.x) + (sb === 'l' ? eb.x : l.b.w - eb.x) + (ea.cross + eb.cross) * 500 + ((ea.under || 0) + (eb.under || 0)) * 100000;
      if (cost < best) { best = cost; Object.assign(l, { ea, eb, sa, sb, va, vb, hops: w.hops }); }
    }));
    l.hops.forEach(h => { h.g.runs++; });
  });
  // The heights taken in each corridor. Every lane enters one at a height of its own, a track or more from the next.
  const used = across.V.map(() => []);
  const turns = new Map(), marks = new Map(), left = new Map();
  const pin = (c, v, e) => {
    let y = null; const near = marks.get(e.own) || [], open = (t, more) => !e.shut.some(s => t > s[0] - more && t < s[1] + more);
    // A crowded box lets its lanes stand closer together.
    const seek = (lo, hi, apart, ok) => { for (let i = 0; y === null && i < 4000; i++) { const t = e.want + (i % 2 ? 1 : -1) * Math.ceil(i / 2); if (t >= lo && t <= hi && ok(t) && used[v].every(u => Math.abs(u - c.y - t) >= apart)) y = c.y + t; } };
    const out = e.side === 'l' ? -1 : 1;
    const flat = (t, x, gap) => { const a = out < 0 ? 0 : x, b = out < 0 ? x : c.w; return !c.inner.some(o => o.x0 < b && o.x1 > a && (o.label ? t > o.y0 && t < o.y1 : Math.min(Math.abs(o.y0 - t), Math.abs(o.y1 - t)) < gap && o.y1 - o.y0 < 12)); };
    const down = (x, a, b, gap) => !c.inner.some(o => o.y0 < Math.max(a, b) + 3 && o.y1 > Math.min(a, b) - 3 && (o.label ? x > o.x0 && x < o.x1 : o.x1 - o.x0 < 18 && x > o.x0 + 3 - gap && x < o.x1 - 3 + gap));
    // A lane leaves straight when it can. With a box, an arrow or a label in the way, it turns beside its own box and leaves at the nearest height that is clear.
    // `gap` is how far it keeps from an arrow beside it: a clear space first, then a narrow one, then none.
    for (const [gap, apart] of [12, 5, 0].flatMap(gap => [TRACK, 10, 7, 5, 4].map(n => [gap, n]))) {
      const more = gap > 5 ? 6 : 0;
      if (y !== null) break;
      seek(e.lo, e.hi, apart, t => open(t, more) && near.every(u => Math.abs(u - t) >= apart) && (left.get(c.slug) || []).every(u => Math.abs(u - t) >= apart) && (!gap || flat(t, e.x, gap)));
      if (y !== null) break;
      const crowd = turns.get(c.slug) || [];
      const clear = t => !c.inner.some(o => !o.label && o.y1 - o.y0 < 12 && o.x0 < Math.max(e.x, e.x + out * 40) && o.x1 > Math.min(e.x, e.x + out * 40) && Math.min(Math.abs(o.y0 - t), Math.abs(o.y1 - t)) < gap);
      // It may start near its box's middle, top or bottom.
      const start = at => { for (let i = 0; i < 400; i++) { const t = at + (i % 2 ? 1 : -1) * Math.ceil(i / 2); if (t >= e.lo && t <= e.hi && (!gap || clear(t)) && near.every(u => Math.abs(u - t) >= apart)) return t; } return null; };
      const starts = [...new Set([e.want, e.lo, e.hi].map(start))].filter(t => t !== null);
      for (let x = e.x + out * 10; y === null && Math.abs(x - e.x) < 160; x += out * 5) for (const y0 of starts) {
        if (y !== null) break;
        seek(c.lift + 48, c.h - 6, apart, t => open(t, more) && (left.get(c.slug) || []).every(u => Math.abs(u - t) >= apart) && !e.beside.some(o => x > o.x - 4 - more && x < o.x + o.w + 4 + more && Math.max(t, y0) > o.y - 4 && Math.min(t, y0) < o.y + o.h + 4) && crowd.every(k => Math.abs(k.x - x) >= apart || Math.max(t, y0) < k.lo - 4 || Math.min(t, y0) > k.hi + 4) && (!gap || (flat(t, x, gap) && down(x, t, y0, gap))));
        if (y !== null) { const t = y - c.y; turns.set(c.slug, [...crowd, { x, lo: Math.min(t, y0), hi: Math.max(t, y0) }]); marks.set(e.own, [...near, y0]); e.turn = { x, y: c.y + y0 }; }
      }
    }
    if (y === null) y = c.y + e.want;
    if (!e.turn) marks.set(e.own, [...near, y - c.y]);
    left.set(c.slug, [...(left.get(c.slug) || []), y - c.y]); used[v].push(y); return y;
  };
  // Down each column in turn: the lanes that cross a gap, then the chart below it with the lanes that end there. A gap opens
  // as far as its lanes need, and so does the room beside a name, where the lanes that end at it come in one under another.
  const ends = new Map(cells.map(c => [c, []])), through = new Map();
  lanes.forEach(l => { ends.get(l.a).push([l, 'a']); ends.get(l.b).push([l, 'b']); l.hops.forEach(h => { through.set(h.g, [...(through.get(h.g) || []), h]); }); });
  const free = (from, ...at) => { let t = Math.ceil(from); while (at.some(v => used[v].some(u => Math.abs(u - t) < TRACK))) t++; at.forEach(v => used[v].push(t)); return t; };
  grid.forEach((list, c) => {
    let y = 0;
    gaps[c].forEach((g, i) => {
      const cross = through.get(g) || []; let t = y + REST - TRACK;
      cross.forEach(h => { h.y = t = free(t + TRACK, c, c + 1); });
      g.y = y; if (i || cross.length) y = Math.max(t, y + REST) + REST; g.end = y;
      if (i === list.length) return;
      const o = cells[list[i]], mine = ends.get(o); let low = 0; o.y = y;
      ['l', 'r'].forEach(side => {
        const named = mine.filter(([l, w]) => l['e' + w].name && l['s' + w] === side); let at = y + Math.max(6, o.lift + 18 - (named.length - 1) * TRACK) - TRACK;
        named.forEach(([l, w]) => { l['y' + w] = at = free(at + TRACK, c + (side === 'r')); low = Math.max(low, at - y); });
      });
      raise(o, Math.max(0, low - o.lift - 18));
      mine.forEach(([l, w]) => { if (!l['e' + w].name) { l['e' + w] = exit(o, l[w + 'n'], l['s' + w]); l['y' + w] = pin(o, l['v' + w], l['e' + w]); } });
      y += o.h;
    });
  });
  // Tracks: in a corridor, lanes that run beside each other take different ones.
  const rows = across.V.map(() => []), runs = [];
  lanes.forEach(l => { const ys = [l.ya, ...l.hops.map(h => h.y), l.yb]; let v = l.va; l.down = []; for (let i = 0; i < ys.length - 1; i++) { runs.push({ l, i, v, lo: Math.min(ys[i], ys[i + 1]), hi: Math.max(ys[i], ys[i + 1]) }); v += Math.sign(l.vb - l.va); } });
  runs.sort((a, b) => a.lo - b.lo).forEach(r => { const on = rows[r.v]; let i = on.findIndex(end => end < r.lo - 12); if (i < 0) i = on.push(0) - 1; on[i] = r.hi; r.l.down[r.i] = i; });
  across = line(rows.map(c => EDGE * 2 + Math.max(0, c.length - 1) * TRACK));
  lanes.forEach(l => {
    let v = l.va, y = l.ya; l.points = l.ea.turn ? [[l.a.x + l.ea.x, l.ea.turn.y], [l.a.x + l.ea.turn.x, l.ea.turn.y], [l.a.x + l.ea.turn.x, y]] : [[l.a.x + l.ea.x, y]];
    l.down.forEach((t, i) => { const x = across.V[v] + EDGE + t * TRACK; l.points.push([x, y]); y = i < l.hops.length ? l.hops[i].y : l.yb; l.points.push([x, y]); v += Math.sign(l.vb - l.va); });
    if (l.eb.turn) l.points.push([l.b.x + l.eb.turn.x, y], [l.b.x + l.eb.turn.x, l.eb.turn.y], [l.b.x + l.eb.x, l.eb.turn.y]); else l.points.push([l.b.x + l.eb.x, y]);
  });
  return { cells, by, lanes, w: across.w, h: Math.max(...gaps.map(g => g[g.length - 1].end)) };
}
// Straight runs with square turns, each rounded off at most 10 points back.
function course(points) {
  let d = `M${points[0]}`;
  for (let i = 1; i < points.length; i++) {
    const [p, q, n] = [points[i - 1], points[i], points[i + 1]];
    if (!n) { d += `L${q}`; break; }
    const back = (a, b) => { const len = Math.hypot(a[0] - b[0], a[1] - b[1]) || 1, r = Math.min(10, len / 2); return [b[0] + (a[0] - b[0]) / len * r, b[1] + (a[1] - b[1]) / len * r]; };
    d += `L${back(p, q)}Q${q} ${back(n, q)}`;
  }
  return d;
}
