/* Alerts: alerts/<ticket number> is a problem no route could fix, and stalls/latest lists the ones whose routes are still being
   tried. A check on the Pi every minute rewrites both when they change, and the Usage Refresh job carries each answer given
   here to its ticket every three hours. Every routine that is not working now (health/latest) is listed with them. A question or a fix in the reader's own words starts a session
   on the Mac mini through the prompt-rewrite server, and is kept as `session` on the alert, or at fixes/<routine>. A fix
   session takes a problem off the waiting list for a day, or for a routine until the next recap still names it. Where that
   server is out of reach, as in a browser or on a phone, Ask opens Claude Code on the web with the question filled in and the
   Mac mini picked (links/mini holds its environment), and the words can go to the ticket as an answer instead. */
const ROUTES = { 'another-machine': 'Another Computer', 'another-sign-in': 'Another Tool or Sign-In', 'hand-off': 'The Claude App on the Mac Mini', 'different-fix': 'A Different Fix', 'smaller-goal': 'A Different Goal' };
const HELD_FOR = 24 * 60 * 60 * 1000, inSession = v => !!v.session && v.session.kind === 'fix' && Date.now() - new Date(v.session.at) < HELD_FOR;
// The codes a call to the local server gives where the page has no way to reach one, which no second try changes.
const NO_SERVER = new Set(['server_not_connected', 'not_granted', 'not_in_manifest', 'bad_request', 'blocked_by_policy', 'capability_disabled', 'capability_removed', 'held_export']);
const waits = d => { const v = d.data() || {}; return !v.answer && !inSession(v); };
(async () => {
  const list = $('alertlist'), badge = $('alertn');
  const fail = (text, short) => { list.replaceChildren(blank('cloud-off', text)); need('alerts', 'off', '–', short || text); icons(); };
  const db = await dbReady;
  if (!db) { fail('This view cannot reach the store, so alerts cannot be shown here.', 'The store cannot be reached.'); return; }
  let mcp = null, mini = '';
  const system = slug => cards.find(c => c.dataset.open === slug), today = () => new Date().toLocaleDateString('en-CA');
  const day = at => at.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }), short = d => day(new Date(d + 'T12:00:00'));
  const clock = at => at.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
  // What the reader has open, typed and just answered, kept when the list is drawn again under them.
  const written = new Map(), reading = new Set(), settled = new Set(), busy = new Set(), wrongs = new Map();
  let shown = '';
  const save = (d, what) => d.routine ? db.doc('fixes/' + d.routine).set(what) : db.doc('alerts/' + d.id).update(what);
  const FIX = 'Find out why it is not working, fix the cause, and prove it with a clean run.';
  function about(v) {
    const c = system(v.system), at = new Date(v.asked), bits = [];
    if (c) bits.push(c.dataset.name);
    if (!isNaN(at)) bits.push('Since ' + day(at));
    return bits.join(' · ');
  }
  // Runs one change to an alert with its controls off, and says so under the box when it fails.
  async function change(d, what, failed) {
    if (busy.has(d.id)) return;
    busy.add(d.id); wrongs.delete(d.id); draw();
    try { await what(); } catch (e) { wrongs.set(d.id, typeof failed === 'function' ? failed(e || {}) : failed); }
    busy.delete(d.id); draw();
  }
  const answer = (d, word) => change(d, async () => {
    settled.add(d.id);
    try { await save(d, { answer: word, words: (written.get(d.id) || '').trim().slice(0, 1000), answered: today() }); written.delete(d.id); }
    catch (e) { settled.delete(d.id); throw e; }
  }, 'The answer was not saved. Try again.');
  const undo = d => change(d, async () => {
    const words = String((d.data() || {}).words || '');
    await save(d, { answer: '', words: '', answered: '' }); settled.delete(d.id); written.set(d.id, words);
  }, 'The answer was not taken back. Try again.');
  // Says what stopped a session from starting. Where the page has no local server, the buttons become links from here on.
  function unstarted(e) {
    if (NO_SERVER.has(e.code)) { mcp = null; return 'A session cannot start from inside this page here. Press Ask to open it in Claude Code instead.'; }
    if (e.code === 'cancelled') return 'The session was not approved, so it did not start.';
    if (e.code === 'tool_error') return 'The session did not start. ' + String(e.message || '').slice(0, 300);
    return 'The session may not have started. Check the Claude app before you try again.';
  }
  // The same request as a link: a new session on the Mac mini, with the words already in its box.
  function ahead(d, kind, text) {
    const v = d.data() || {}, about = d.routine ? 'the routine ' + d.routine + ', listed as not working' : 'alert ' + d.id;
    const read = d.routine ? "Read its latest runs first, in ~/routine-logs on Sunday (ssh sunday), and any open ticket that names it (ssh sunday '~/bin/tickets issue list --state open')."
      : "Read the ticket first: ssh sunday '~/bin/tickets issue view " + d.id + " --comments'.";
    const then = kind === 'fix' ? 'Fix the cause and prove it with a clean run.' : 'This is a question, so change nothing until I say otherwise in this session.';
    const ask = { prompt: (kind === 'fix' ? 'Fix ' : 'I have a question about ') + about + ' on the Systems Index, "' + String(v.problem || '') + '".\n\n' + text.slice(0, 3000) + '\n\n' + read + ' ' + then };
    if (mini) ask.environment = mini;
    return 'https://claude.ai/code?' + new URLSearchParams(ask).toString().replace(/\+/g, '%20');
  }
  function begin(d, kind) {
    const v = d.data() || {}, text = (written.get(d.id) || '').trim() || (d.routine && kind === 'fix' ? FIX : '');
    if (!text) return;
    let started = null;
    change(d, async () => {
      const res = await mcp.callTool(RWS, 'start_session', { system: String(v.system || ''), prompt: text, alert: { number: d.routine ? '' : d.id, routine: d.routine || '', kind, problem: String(v.problem || '') } });
      started = res && res.payload;
      if (!started || !started.name) throw new Error('not started');
      written.delete(d.id);
      await save(d, { session: { kind, words: text, at: new Date().toISOString(), name: String(started.name), url: String(started.url || '') } });
    }, e => { if (NO_SERVER.has(e.code)) shown = d.id; return unstarted(e); }).then(() => {
      if (started && started.name && wrongs.has(d.id)) { wrongs.set(d.id, 'The session started, but this page could not note it. It is in the Claude app as ' + started.name + '.'); draw(); }
    });
  }
  function session(d, v) {
    const at = new Date(v.session.at), box = say('div', 'al-s'), fix = v.session.kind === 'fix';
    box.append(say('p', '', (fix ? 'Fix started ' : 'Question asked ') + day(at) + ', ' + clock(at) + ', in ' + v.session.name + ' on the Mac mini.'));
    if (/^https:\/\/claude\.ai\/code\/[\w-]+$/.test(v.session.url || '')) { const a = say('a', 'btn', 'Open Session'); a.href = v.session.url; a.target = '_blank'; a.rel = 'noopener'; a.prepend(icon('external-link')); box.append(a); }
    if (inSession(v)) { const b = button('btn', 'Back to Waiting', 'undo-2'); b.disabled = busy.has(d.id); b.addEventListener('click', () => change(d, () => save(d, { session: null }), 'The change was not saved. Try again.')); box.append(b); }
    if (v.session.words) box.append(say('p', 'asked', 'Your words: ' + v.session.words));
    return box;
  }
  function facts(v, apart) {
    const box = say('div', 'facts-a');
    [['What It Needs From You', v.needs]].forEach(([label, text]) => { const at = apart ? say('div') : box; at.append(say('h3', '', label), say('p', '', String(text || 'Not given.'))); if (apart) box.append(at); });
    return box;
  }
  function answers(d, v) {
    const box = say('div', 'ans'), ul = say('ul', 'picks'), given = Array.isArray(v.choices) ? v.choices : [];
    [...given, { label: 'Do Nothing', does: 'The ticket is closed and nothing more is tried.' }].forEach((c, i) => {
      const li = say('li'), b = button('pick', ''); b.disabled = busy.has(d.id);
      b.append(say('b', '', String(c.label))); if (!i && given.length > 1) b.append(say('span', 'tag', 'Recommended'));
      b.append(say('span', '', String(c.does || ''))); b.addEventListener('click', () => answer(d, String(c.label))); b.append(icon('chevron-right')); li.append(b); ul.append(li);
    });
    box.append(say('h3', '', 'Pick an Answer, and Work Starts Within Three Hours'), ul); return box;
  }
  function own(d) {
    const box = say('div', 'say'), foot = say('div', 'say-f'), words = say('textarea'), label = say('label', 'sr', 'Your Question or What to Do');
    // Starts the session through the local server, or is a link to it where there is none.
    const starter = (cls, text, mark, kind) => {
      if (mcp) { const b = button(cls, text, mark); b.addEventListener('click', () => begin(d, kind)); return b; }
      const a = say('a', cls, text); a.target = '_blank'; a.rel = 'noopener'; a.prepend(icon(mark)); return a;
    };
    const on = busy.has(d.id), ask = starter('btn', 'Ask', 'message-circle-question', 'ask');
    const fix = mcp || d.routine ? starter('btn main', 'Fix It', 'wrench', 'fix') : button('btn main', 'Send Answer', 'send');
    const hint = mcp ? 'Ask and Fix It each start a session on the Mac mini.' : d.routine ? 'Ask and Fix It each open Claude Code with your words filled in.' : 'Ask opens Claude Code with your question filled in. Send Answer goes to the ticket.';
    const note = say('p', wrongs.has(d.id) ? 'wrong' : '', on ? 'Working on it.' : wrongs.get(d.id) || hint);
    note.setAttribute('role', 'status');
    words.id = label.htmlFor = 'own-' + d.id; words.rows = 2; words.maxLength = mcp ? 4000 : 1000; words.value = written.get(d.id) || '';
    words.placeholder = d.routine ? 'Ask a question, or say how to fix it (optional)' : 'Ask a question, or say how to fix it';
    const all = [ask, fix], sync = () => all.forEach(b => {
      const text = words.value.trim() || (d.routine && b === fix ? FIX : ''), off = on || !text;
      if (b.tagName !== 'A') { b.disabled = off; return; }
      b.setAttribute('aria-disabled', String(off));
      if (off) b.removeAttribute('href'); else b.href = ahead(d, b === fix ? 'fix' : 'ask', text);
    });
    words.addEventListener('input', () => { written.set(d.id, words.value); sync(); });
    if (!mcp && !d.routine) fix.addEventListener('click', () => answer(d, 'In My Own Words'));
    sync(); foot.append(note, ...all); box.append(label, words, foot); return box;
  }
  function tried(d, v) {
    const all = Array.isArray(v.tried) ? v.tried : [], box = say('details', 'tried'), head = say('summary'), ul = say('ul');
    head.append(icon('chevron-right'), 'What Was Tried (' + all.length + ')');
    all.forEach(t => { const li = say('li'); li.append(say('b', '', ROUTES[t.route] || String(t.route)), say('p', '', String(t.tried)), say('p', 'said', String(t.got))); ul.append(li); });
    box.open = reading.has(d.id); box.addEventListener('toggle', () => { if (box.open) reading.add(d.id); else reading.delete(d.id); });
    box.append(head, ul); return box;
  }
  function body(d, v) {
    const box = say('div', 'al-b'), grid = say('div', 'al-g'), end = say('div', 'al-e'), c = system(v.system); box.id = 'al-' + d.id;
    if (v.answer) {
      const p = say('p', '', 'Your answer: ' + v.answer + (v.words ? '. ' + v.words : '')), line = say('div', 'al-s'); line.append(p);
      if (settled.has(d.id)) { const b = button('btn', 'Undo', 'undo-2'); b.disabled = busy.has(d.id); b.addEventListener('click', () => undo(d)); line.append(b); }
      if (wrongs.has(d.id)) { const w = say('p', 'none', wrongs.get(d.id)); w.setAttribute('role', 'status'); line.append(w); }
      grid.append(facts(v, true)); box.append(line, grid);
    } else {
      if (v.session) box.append(session(d, v));
      if (d.routine) { box.append(saidOf(d.n)); if (!inSession(v)) box.append(own(d)); }
      else { grid.append(facts(v, inSession(v))); if (!inSession(v)) grid.append(answers(d, v), own(d)); box.append(grid); }
      if (inSession(v) && wrongs.has(d.id)) box.append(say('p', 'none', wrongs.get(d.id)));
    }
    if (Array.isArray(v.tried) && v.tried.length) end.append(tried(d, v));
    if (c) { const p = say('p', 'said'), a = say('a', '', 'See ' + c.dataset.name); a.href = '#' + v.system; a.dataset.open = v.system; p.append(a); end.append(p); }
    box.append(end);
    return box;
  }
  // One problem on a line: what it is, the nights a routine failed, the answers most likely wanted, and the rest under it.
  function row(d) {
    const v = d.data() || {}, box = say('article', 'ln'), head = say('div', 'ln-h'), text = say('div', 'ln-t'), acts = say('div', 'ln-a');
    const open = shown === d.id, on = busy.has(d.id), held = inSession(v), c = system(v.system);
    text.append(say('b', '', String(v.problem || 'Ticket ' + d.id)), say('span', '', String(v.harm || '')));
    if (wrongs.has(d.id) && !open) { const w = say('span', 'none', wrongs.get(d.id)); w.setAttribute('role', 'status'); text.append(w); }
    head.append(badgeOf(d.routine || v.system, v.answer || held ? '' : d.routine ? 'bad' : 'ask'), text);
    const press = (cls, words, does) => { const b = button(cls, words); b.disabled = on; b.addEventListener('click', does); acts.append(b); };
    if (v.answer) {
      head.append(say('span', 'ln-m', String(v.answer) + (isDay(v.answered) ? ' \u00b7 ' + short(v.answered) : '')));
      if (settled.has(d.id)) press('btn', 'Undo', () => undo(d));
    } else if (held) head.append(say('span', 'ln-m', 'Fix started ' + day(new Date(v.session.at)) + ', ' + clock(new Date(v.session.at))));
    else if (d.routine) { head.append(strip(d.n)); if (mcp) press('btn main', on ? 'Starting' : 'Fix It', () => begin(d, 'fix')); }
    else (Array.isArray(v.choices) ? v.choices : []).slice(0, 2).forEach((a, i) => press(i ? 'btn' : 'btn main', String(a.label), () => answer(d, String(a.label))));
    const more = button('btn more', '', 'ellipsis'); more.id = 'more-' + d.id; more.setAttribute('aria-label', 'More on ' + String(v.problem || (c && c.dataset.name) || d.id)); more.setAttribute('aria-expanded', String(open));
    if (open) more.setAttribute('aria-controls', 'al-' + d.id);
    more.addEventListener('click', () => { shown = open ? '' : d.id; draw(); });
    acts.append(more); head.append(acts); box.append(head); if (open) box.append(body(d, v)); return box;
  }
  function stall(v) {
    const box = say('article', 'ln'), head = say('div', 'ln-h'), text = say('div', 'ln-t'), c = system(v.system || v.routine), bits = [];
    if (c) bits.push(c.dataset.name);
    if (isDay(v.since)) bits.push('Since ' + short(v.since));
    if (v.checks) bits.push('Checked ' + v.checks + plural(v.checks, ' time', ' times'));
    if (v.state === 'handed-off') bits.push('Changes at 12:30\u00a0PM');
    text.append(say('b', '', String(v.title)), say('span', '', bits.join(' \u00b7 '))); head.append(badgeOf(v.system || v.routine, ''), text); box.append(head); return box;
  }
  // A broken routine in the shape of an alert, so both are drawn, asked about and fixed by the same code.
  const routine = n => {
    const id = n.id || key(n.name), kept = fixes.get(id), made = recaps[0] && recaps[0].made, over = kept && kept.kind === 'fix' && String(made || '') > String(kept.at);
    return { id: 'r-' + id, routine: id, n, data: () => ({ problem: n.title || n.name, harm: n.issue, system: id, session: over ? null : kept }) };
  };
  function onCards() {
    const count = {}, live = new Set(alerts.filter(waits).map(d => d.data().system));
    [...stalls.map(v => v.system || v.routine), ...alerts.filter(d => !(d.data() || {}).answer).map(d => (d.data() || {}).system)].forEach(slug => { if (slug) count[slug] = (count[slug] || 0) + 1; });
    cards.forEach(c => {
      const row = c.querySelector('.card-f'), old = row.querySelector('.f-stall'), n = count[c.dataset.open];
      if (old) old.remove();
      if (n) { const f = say('span', 'fact f-stall' + (live.has(c.dataset.open) ? ' live' : ''), n + plural(n, ' Stall', ' Stalls')); f.prepend(icon('octagon-pause')); row.append(f); }
    });
  }
  function draw() {
    const by = key => (a, b) => String((a.data() || {})[key] || '').localeCompare(String((b.data() || {})[key] || ''));
    const open = alerts.filter(waits).sort(by('asked')), n = open.length;
    const doing = alerts.filter(d => !(d.data() || {}).answer && inSession(d.data() || {})).sort(by('asked'));
    const past = alerts.filter(d => (d.data() || {}).answer).sort(by('answered')).reverse().slice(0, 20);
    const down = (broken || []).map(routine), hurt = down.filter(waits), total = n + hurt.length;
    badge.textContent = total; badge.hidden = !total;
    need('alerts', total ? 'live' : 'calm', total, [n && n + plural(n, ' needs an answer', ' need an answer'), hurt.length && hurt.length + plural(hurt.length, ' routine is not working', ' routines are not working')].filter(Boolean).join(', ') + (total ? '.' : 'Nothing needs you.'));
    const parts = [tally([n, 't-ask', plural(n, 'Needs an Answer', 'Need an Answer')], [broken && hurt.length, 't-bad', 'Not Working'], [fine, 't-ok', 'Running Fine'])];
    const group = (title, rows) => { if (!rows.length) return; const box = say('section', 'set'); box.append(say('h2', '', title), ...rows); parts.push(box); };
    if (!total) parts.push(blank('circle-check', 'Nothing needs you.'));
    group('Need an Answer', open.map(row)); group('Not Working', hurt.map(row)); group('Being Fixed', [...doing, ...down.filter(d => !waits(d))].map(row)); group('Still Being Tried', stalls.map(stall)); group('Answered', past.map(row));
    const at = document.activeElement, id = at && list.contains(at) ? at.id : '', caret = id.startsWith('own-') ? [at.selectionStart, at.selectionEnd] : null;
    list.replaceChildren(...parts); onCards(); icons();
    if (id && $(id)) { $(id).focus({ preventScroll: true }); if (caret) $(id).setSelectionRange(...caret); }
  }
  let loaded = false;
  drawAlerts = () => { if (loaded) draw(); };
  mcpReady.then(m => { mcp = m; if (loaded) draw(); });
  const timer = setTimeout(() => fail('The alerts did not load. Open this page again later.'), 10000);
  const wrong = () => { clearTimeout(timer); fail('The alerts could not be read.'); };
  try {
    db.doc('links/mini').get().then(snap => { mini = String((snap.exists && (snap.data() || {}).environment) || ''); drawAlerts(); }, () => { /* The link then leaves the computer to be picked. */ });
    db.collection('alerts').onSnapshot(snap => { clearTimeout(timer); alerts = snap.docs || []; loaded = true; draw(); }, wrong);
    db.doc('stalls/latest').onSnapshot(snap => { const v = snap.exists ? snap.data() : null; stalls = v && Array.isArray(v.items) ? v.items : []; if (loaded) draw(); }, () => { /* The alerts stand without this list. */ });
    db.collection('fixes').onSnapshot(snap => { fixes.clear(); (snap.docs || []).forEach(d => { const v = d.data() || {}; if (v.session) fixes.set(d.id, v.session); }); drawAlerts(); }, () => { /* A routine then shows no session. */ });
  } catch (e) { wrong(); }
})();
