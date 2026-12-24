/* Moving between views. The address ends in the view's name, so a view can be linked to and the back button works. */
const left = new Map();  // Where the reader was in each view when they left it.
let lastY = scrollY;    // The browser moves the page before it says the address changed, so the place is kept as it scrolls.
addEventListener('scroll', () => { lastY = scrollY; }, { passive: true });
const here = () => location.hash.slice(1);
function mind() {
  if (!shown) return;
  const t = shown.querySelector('.tab[aria-selected="true"]');
  left.set(shown, { y: lastY, tab: t ? t.dataset.tab : '' });
}
// A reload keeps these places for this tab of the browser. A fresh visit starts without them.
const PLACES = 'systems-index-places';
try { const n = performance.getEntriesByType('navigation')[0]; if (n && n.type !== 'navigate') JSON.parse(sessionStorage.getItem(PLACES) || '[]').forEach(([v, at]) => { if (views.has(v)) left.set(views.get(v), at); }); } catch (e) { /* Every view starts at its top. */ }
addEventListener('pagehide', () => { mind(); try { sessionStorage.setItem(PLACES, JSON.stringify([...left].map(([v, at]) => [v.dataset.view, at]))); } catch (e) { /* Places last until a reload. */ } });
function show(name, focus) {
  const view = views.get(name) || views.get('systems');
  if (view === shown) return;
  const first = views.get('systems'), from = shown && isSystem(shown) ? shown.querySelector('.tab[aria-selected="true"]') : null;
  mind();
  // Back and Forward return to that place; a link to a system starts at its top, on the tab the last system was open on.
  const was = !focus || view === first ? left.get(view) : null;
  first.classList.add('shown');
  views.forEach(v => v.classList.toggle('on', v === view));
  shown = view;
  const tab = isSystem(view) ? 'systems' : view.dataset.view;
  all('.tabs a').forEach(a => { if (a.dataset.tab === tab) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  document.title = view === first ? 'Systems Index' : view.querySelector('h1').textContent + ' · Systems Index';
  if (isSystem(view)) {
    const tab = (was && was.tab) || (from && from.dataset.tab); tabTo(view, view.querySelector(`[data-tab="${tab}"]`) ? tab : 'chart'); all('.spot', view).forEach(s => s.classList.remove('spot')); saw(view);
  } else looked = null;
  beside(view);
  scrollTo(0, was ? was.y : 0); lastY = scrollY;
  if (focus) view.querySelector('h1').focus({ preventScroll: true });
  cue();
}
function go(name) {
  if (name === 'systems' && shown === views.get('systems')) { scrollTo({ top: 0, behavior: calm.matches ? 'auto' : 'smooth' }); return; }
  try { if (here() !== name) location.hash = name; } catch (e) { /* The address is only a convenience. */ }
  show(name, true);
}
addEventListener('hashchange', () => show(here()));
function act(e) {
  if (!e.target.closest) return;
  const t = e.target.closest('[data-pick], [data-open]');
  if (!t) { if (e.type === 'click' && e.target.closest('#net')) rest(); return; }
  if (e.type === 'click' && (e.metaKey || e.ctrlKey || e.shiftKey)) return;
  if (e.type === 'keydown') { if (t.matches('button, a') || (e.key !== 'Enter' && e.key !== ' ')) return; }
  e.preventDefault();
  if (t.dataset.open) return go(t.dataset.open);
  if (t.classList.contains('self')) return rest();
  if (!t.closest('.net')) go('network');
  pick(t.dataset.pick);
}
document.addEventListener('click', act);
document.addEventListener('keydown', act);
