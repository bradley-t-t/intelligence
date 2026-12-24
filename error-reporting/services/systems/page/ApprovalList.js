/* Approvals: each request is a document in the page's store, approvals/<ticket number>, which Routine Watch writes from the
   tickets labelled needs-approval and reads back each day. A button here only records the answer; Routine Watch acts on it. */
let requests = [], recaps = [];
const isDay = d => /^\d{4}-\d{2}-\d{2}$/.test(d), dayName = d => new Date(d + 'T12:00:00').toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' });
(async () => {
  const list = $('asklist'), badge = $('asks');
  const fail = (text, short) => { list.replaceChildren(blank('cloud-off', text)); need('approvals', 'off', '–', short || text); icons(); };
  const db = await dbReady;
  if (!db) { fail('This view cannot reach the store, so requests cannot be shown here.', 'The store cannot be reached.'); return; }
  const answered = v => v.decision === 'approved' || v.decision === 'declined';
  function facts(v) {
    const dl = say('dl'), add = (label, text) => { const d = say('div'); d.append(say('dt', '', label), say('dd', '', String(text || 'Not given.'))); dl.append(d); };
    if (v.system) add('System', v.system);
    add('Who It Would Contact, and How', v.contacts);
    if (v.why) add('Why', v.why);
    if (v.asked) add('Asked', isDay(v.asked) ? dayName(v.asked) : v.asked);
    return dl;
  }
  function ticket(v) {
    if (typeof v.url !== 'string' || !v.url.startsWith('https://')) return [];
    const a = say('a', '', 'Open the Ticket'); a.href = v.url; a.target = '_blank'; a.rel = 'noopener'; a.append(icon('external-link')); return [a];
  }
  const title = d => String((d.data() || {}).title || 'Ticket ' + d.id);
  function waiting(d) {
    const v = d.data() || {}, box = say('article', 'sheet ask'), acts = say('div', 'acts');
    const yes = button('btn main', 'Approve', 'check'), no = button('btn', 'Decline', 'x'), wrong = say('span', 'none');
    const answer = async word => {
      yes.disabled = no.disabled = true; wrong.textContent = '';
      try { await db.doc('approvals/' + d.id).update({ decision: word, decided: new Date().toISOString().slice(0, 10) }); }
      catch (e) { yes.disabled = no.disabled = false; wrong.textContent = 'The answer was not saved. Try again.'; }
    };
    yes.addEventListener('click', () => answer('approved'));
    no.addEventListener('click', () => answer('declined'));
    acts.append(yes, no, wrong, ...ticket(v)); box.append(say('h2', '', title(d)), facts(v), acts);
    return box;
  }
  function done(d) {
    const v = d.data() || {}, box = say('details', 'fold ask'), head = say('summary'), body = say('div', 'fold-b');
    head.append(say('span', '', title(d)), say('span', 'said', (v.decision === 'approved' ? 'Approved' : 'Declined') + (v.decided ? ' on ' + (isDay(v.decided) ? new Date(v.decided + 'T12:00:00').toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : v.decided) : '')));
    const carried = say('p', 'said', v.carried ? 'Routine Watch has carried it back.' : 'Routine Watch carries it back at 12:30 PM.');
    body.append(carried, facts(v), ...ticket(v)); box.append(head, body);
    return box;
  }
  function draw(docs) {
    requests = docs;
    const open = docs.filter(d => !answered(d.data() || {})), n = open.length;
    const past = docs.filter(d => !open.includes(d)).sort((a, b) => String((b.data() || {}).decided || '').localeCompare(String((a.data() || {}).decided || ''))).slice(0, 20);
    badge.textContent = n; badge.hidden = !n;
    need('approvals', n ? 'live' : 'calm', n, n ? plural(n, 'A request waits', 'Requests wait') + ' for your answer.' : 'Nothing waits for your approval.');
    const parts = n ? [say('h2', '', n + plural(n, ' request waits for you', ' requests wait for you')), ...open.map(waiting)] : [blank('inbox', 'Nothing waits for your approval.')];
    if (past.length) { const rows = say('div', 'rows'); rows.append(...past.map(done)); parts.push(say('h2', '', 'Answered'), rows); }
    list.replaceChildren(...parts); icons();
  }
  const timer = setTimeout(() => fail('The requests did not load. Open this page again later.'), 10000);
  const wrong = () => { clearTimeout(timer); fail('The requests could not be read.'); };
  try { db.collection('approvals').onSnapshot(snap => { clearTimeout(timer); draw(snap.docs || []); }, wrong); } catch (e) { wrong(); }
})();
