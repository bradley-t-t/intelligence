/* A system's tabs, and a loop that shows its box on the chart. */
function tabTo(view, name, focus) {
  const tab = all('.tab', view).find(t => t.dataset.tab === name); if (!tab) return;
  all('.tab', view).forEach(t => { const on = t === tab; t.setAttribute('aria-selected', String(on)); t.tabIndex = on ? 0 : -1; });
  all('.panel', view).forEach(p => p.classList.toggle('on', p.dataset.panel === name));
  if (name === 'changed') compared(view);
  cue();
  if (focus) tab.focus();
}
document.addEventListener('click', e => { const t = e.target.closest('.tab'); if (t) tabTo(t.closest('.view'), t.dataset.tab); });
document.addEventListener('keydown', e => {
  const t = e.target.closest && e.target.closest('.tab'); if (!t) return;
  const row = all('.tab', t.parentElement), at = row.indexOf(t);
  const to = { ArrowRight: (at + 1) % row.length, ArrowLeft: (at + row.length - 1) % row.length, Home: 0, End: row.length - 1 }[e.key];
  if (to === undefined) return;
  e.preventDefault(); e.stopImmediatePropagation(); tabTo(t.closest('.view'), row[to].dataset.tab, true);
});
all('.sys').forEach(v => {
  tabTo(v, 'chart');
  all('.loop', v).forEach(l => l.append(button('to-box', 'Show on the Chart')));
  const change = v.querySelector('.change');
  if (change && v.querySelector('[data-tab="changed"]')) { const b = button('see', 'Compare Before and Now'); b.addEventListener('click', () => { tabTo(v, 'changed', true); v.querySelector('.tabset').scrollIntoView({ block: 'center' }); }); change.append(b); }
});
document.addEventListener('click', e => {
  const l = e.target.closest('.loop'); if (!l) return;
  const view = l.closest('.view'), box = all('.panel[data-panel="chart"] [data-n]', view).find(g => g.dataset.n === l.dataset.box);
  const kind = l.classList.contains('r-miss') ? 'miss' : 'check';
  if (box && box.classList.contains('gone') && off.has(kind)) { off.delete(kind); switched(); }
  all('.spot', view).forEach(s => s.classList.remove('spot'));
  tabTo(view, 'chart', true);
  if (box) { box.classList.add('spot'); box.scrollIntoView({ block: 'center', inline: 'center', behavior: calm.matches ? 'auto' : 'smooth' }); }
});
