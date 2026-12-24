/* Weekly Limit: usage/latest in the page's store holds how much of the plan's weekly limit is used and routines' part of it,
   in limit_week. The Usage Refresh job on the Pi writes it every three hours. In the Claude app on the Mac, Refresh, or a
   figure older than three hours, has the prompt-rewrite server read the limit again and the page keeps what it returns;
   elsewhere Refresh reads the store again. */
(async () => {
  const STALE = 3 * 3600 * 1000, FIELDS = ['day', 'total', 'routines_total', 'share', 'counted_at', 'metered_at', 'limit_week'];
  const btn = $('m-refresh'), when = $('m-at'), missing = () => { $('usage').textContent = 'The weekly limit could not be read.'; $('m-bar').setAttribute('aria-label', 'Not known'); };
  const db = await dbReady;
  if (!db) { missing(); return; }
  let mcp = await mcpReady, cur = null, busy = false;
  btn.hidden = false;
  const pct = n => Math.max(0, Math.min(100, Math.round(n)));
  const at = v => Math.max(Date.parse(v.counted_at) || 0, Date.parse(v.metered_at) || 0);
  const read = async () => {
    let snap = null;
    try { snap = await Promise.race([db.doc('usage/latest').get(), late(10000)]); } catch (e) { snap = null; }
    const v = snap && snap.exists ? snap.data() || {} : null, w = v && v.limit_week;
    return w && typeof w.routines === 'number' && typeof w.used === 'number' && w.resets ? v : null;
  };
  const draw = v => {
    cur = v;
    const w = v.limit_week, [r, o] = $('m-bar').children, mine = Math.min(w.routines, w.used);
    const resets = new Date(w.resets).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
    $('usage').textContent = `Routines used ${pct(w.routines)}% of this week's usage limit. ${pct(w.used)}% is used in all, and it resets ${resets}.`;
    $('m-used').textContent = pct(w.used) + '%';
    when.textContent = at(v) ? 'Updated ' + new Date(at(v)).toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : '';
    $('m-bar').setAttribute('aria-label', pct(w.routines) + '% by routines, ' + pct(w.used) + '% in all');
    r.style.width = pct(mine) + '%'; o.style.width = pct(w.used - mine) + '%';
  };
  const refresh = async () => {
    if (busy) return;
    busy = true; btn.disabled = true; btn.classList.add('busy');
    let failed = false;
    if (mcp) {
      try {
        const res = await mcp.callTool('host:prompt-rewrite', 'refresh_usage', {}), v = res && res.payload;
        if (v && !v.error && v.limit_week) {
          const body = {};
          FIELDS.forEach(k => { if (v[k] !== undefined && v[k] !== null) body[k] = v[k]; });
          await db.doc('usage/latest').set(body);
        } else failed = true;
      } catch (e) {
        failed = true;
        if (e && (e.code === 'server_not_connected' || e.code === 'bad_request' || e.code === 'not_granted')) mcp = null;
      }
    }
    const v = await read();
    if (v) draw(v); else if (!cur) missing();
    if (failed) when.textContent = 'The Pi did not answer. ' + when.textContent.replace('The Pi did not answer. ', '');
    busy = false; btn.disabled = false; btn.classList.remove('busy');
  };
  btn.addEventListener('click', refresh);
  const v = await read(), stale = () => !cur || Date.now() - at(cur) > STALE;
  if (v) draw(v); else missing();
  if (mcp && stale()) refresh();
  // While the page stays open it looks again every ten minutes, and reads the limit afresh once it is three hours old.
  setInterval(async () => {
    if (busy) return;
    if (mcp && stale()) return refresh();
    const n = await read();
    if (n) draw(n);
  }, 10 * 60 * 1000);
})();
