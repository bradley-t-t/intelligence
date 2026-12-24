/* Full screen: a stage the reader drags and zooms. It holds one chart, or the canvas: every system's chart at once, with a
   lane from each box that stands for another system to that system's chart. */
const zoom = $('zoom'), stage = $('stage'), jump = $('zoom-go');
let world = null, back = null, stepped = false;
const cam = { x: 0, y: 0, k: 1 }, FAR = 0.2, DEEP = 4;
let least = 0.05, flight = 0, drawing = 0;
function grower(plate) { const b = button('grow', 'Full Screen', 'maximize-2'); b.addEventListener('click', () => enlarge(plate, b)); return b; }
all('.tools').forEach(t => { const p = t.parentElement.querySelector('.plate'); if (p && p.querySelector('.canvas')) t.append(player(), grower(p)); });
{ const b = player(); b.classList.add('btn'); $('zoom-out').before(b); }
pause(paused);

/* The camera. */
function see() {
  if (!world) return;
  world.el.style.transform = `translate(${cam.x}px,${cam.y}px) scale(${cam.k})`;
  // Only the lanes and the names take their size from the zoom, so the charts are never styled again.
  if (world.all) world.sized.forEach(e => e.style.setProperty('--k', cam.k));
  if (!drawing) drawing = requestAnimationFrame(() => { drawing = 0; cull(); });
}
function move(x, y, k, now) {
  cancelAnimationFrame(flight);
  if (now || calm.matches) { Object.assign(cam, { x, y, k }); see(); return; }
  const from = { ...cam }, t0 = performance.now(), cx = stage.clientWidth / 2, cy = stage.clientHeight / 2;
  // The middle of the screen travels in a straight line while the scale changes evenly.
  const mid = c => [(cx - c.x) / c.k, (cy - c.y) / c.k], a = mid(from), z = mid({ x, y, k });
  const frame = now => {
    const t = Math.min(1, Math.max(0, (now - t0) / 500)), e = ease(t), s = from.k * (k / from.k) ** e;
    const w = Math.abs(k - from.k) < 1e-6 ? e : (1 / s - 1 / from.k) / (1 / k - 1 / from.k);
    Object.assign(cam, { k: s, x: cx - (a[0] + (z[0] - a[0]) * w) * s, y: cy - (a[1] + (z[1] - a[1]) * w) * s }); see();
    if (t < 1) flight = requestAnimationFrame(frame);
  };
  flight = requestAnimationFrame(frame);
}
function scale(by, px = stage.clientWidth / 2, py = stage.clientHeight / 2, now = true) {
  const k = Math.min(DEEP, Math.max(least, cam.k * by)), f = k / cam.k;
  move(px - (px - cam.x) * f, py - (py - cam.y) * f, k, now);
}
function frameIn(b, now, most = 1.2) {
  const pad = 24, k = Math.min(most, (stage.clientWidth - pad * 2) / b.w, (stage.clientHeight - pad * 2) / b.h);
  move((stage.clientWidth - b.w * k) / 2 - b.x * k, (stage.clientHeight - b.h * k) / 2 - b.y * k, k, now);
}
// The zoom follows how far the reader scrolls. One wheel step, or one jump of a trackpad, moves it by an eighth at most.
stage.addEventListener('wheel', e => {
  e.preventDefault();
  const unit = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? 400 : 1, dx = e.deltaX * unit, dy = e.deltaY * unit, held = (n, m) => Math.max(-m, Math.min(m, n));
  if (!e.ctrlKey && Math.abs(dx) > Math.abs(dy)) { move(cam.x - dx, cam.y, cam.k, true); return; }
  const at = stage.getBoundingClientRect();
  scale(Math.exp(-(e.ctrlKey ? held(dy, 12) * 0.01 : held(dy, 100) * 0.0012)), e.clientX - at.left, e.clientY - at.top);
}, { passive: false });
const held = new Map(); let grip = null;
const span = () => { const [a, b] = [...held.values()], at = stage.getBoundingClientRect(); return b ? { x: (a.x + b.x) / 2 - at.left, y: (a.y + b.y) / 2 - at.top, d: Math.hypot(a.x - b.x, a.y - b.y) || 1 } : { x: a.x - at.left, y: a.y - at.top, d: 0 }; };
stage.addEventListener('pointerdown', e => {
  if (e.button || e.target.closest('button')) return;
  cancelAnimationFrame(flight); held.set(e.pointerId, { x: e.clientX, y: e.clientY });
  grip = { ...span(), far: held.size > 1 ? 99 : 0, on: e.target };
  try { stage.setPointerCapture(e.pointerId); } catch (x) { /* The drag ends at the edge. */ }
});
stage.addEventListener('pointermove', e => {
  if (!grip || !held.has(e.pointerId)) return;
  held.set(e.pointerId, { x: e.clientX, y: e.clientY });
  const s = span(), f = s.d && grip.d ? Math.min(DEEP, Math.max(least, cam.k * s.d / grip.d)) / cam.k : 1;
  grip.far += Math.hypot(s.x - grip.x, s.y - grip.y);
  if (grip.far < 5) return;
  stage.classList.add('drag');
  move(s.x - (grip.x - cam.x) * f, s.y - (grip.y - cam.y) * f, cam.k * f, true);
  Object.assign(grip, s);
});
function drop(e) {
  if (!held.delete(e.pointerId)) return;
  if (held.size) { Object.assign(grip, span()); return; }
  const g = grip; grip = null; stage.classList.remove('drag');
  if (e.type === 'pointerup' && g && g.far < 5) press(g.on);
}
stage.addEventListener('pointerup', drop); stage.addEventListener('pointercancel', drop);
stage.addEventListener('keydown', e => {
  if (e.target !== stage || e.metaKey || e.ctrlKey || e.altKey) return;
  const pan = { ArrowLeft: [80, 0], ArrowRight: [-80, 0], ArrowUp: [0, 80], ArrowDown: [0, -80] }[e.key];
  if (pan) move(cam.x + pan[0], cam.y + pan[1], cam.k, true);
  else if (e.key === '+' || e.key === '=') scale(1.25); else if (e.key === '-') scale(0.8); else if (e.key === '0') fit(); else return;
  e.preventDefault(); e.stopPropagation();
});
$('zoom-in').addEventListener('click', () => scale(1.3, undefined, undefined, false));
$('zoom-out').addEventListener('click', () => scale(1 / 1.3, undefined, undefined, false));
