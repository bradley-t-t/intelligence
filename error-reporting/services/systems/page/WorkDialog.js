/* Work on This System: the prompt names the system and goes through /systems. In the Claude app on the Mac the prompt-rewrite
   server rewrites it with the local model and opens the new Code session itself, in the repository that holds every system's
   entry, since this frame cannot follow a claude:// link. Elsewhere the button is that link. */
const RWS = 'host:prompt-rewrite';
all('.sys').forEach(v => {
  const head = v.querySelector('.sys-t'), b = button('work', 'Work on This System', 'square-terminal');
  b.dataset.slug = v.dataset.view; b.dataset.name = head.querySelector('h1').textContent; head.append(b);
});
const work = $('work'), wtext = $('work-text'), wgo = $('work-go'), wcopy = $('work-copy'), wrw = $('work-rw'), wrwt = $('work-rw-t'), wst = $('work-st');
let wfor = null, wbusy = false, rwmcp = null, rwgot = '', rwfor = '', rwseq = 0, rwtimer = 0, rwabort = null, rwjob = null, wrun = 0;
const wprompt = (body = wtext.value.trim()) => wfor ? `/systems ${wfor.slug} (${wfor.name}): ${body}` : '';
const wstat = (text, busy) => { wst.textContent = text; wst.className = busy ? 'st busy' : 'st'; };
function wsync() {
  const mine = wtext.value.trim();
  wrw.classList.toggle('stale', !!rwgot && rwfor !== mine);
  wgo.setAttribute('aria-disabled', String(!mine || wbusy));
  wgo.href = mine && !rwmcp ? 'claude://code/new?' + new URLSearchParams({ q: wprompt(mine) }).toString() : '#';
}
mcpReady.then(m => { rwmcp = m; if (m) { work.classList.add('can-rw'); wsync(); } });
// The rewrite is asked for a moment after typing stops, and again on Start Session when none is up to date. A newer
// keystroke drops the answer to an older one. Where the server is out of reach the panel stays hidden.
function rwrun(mine) {
  const n = ++rwseq;
  if (rwabort) rwabort.abort();
  rwabort = new AbortController();
  wstat('Rewriting', true);
  const p = rwmcp.callTool(RWS, 'rewrite_prompt', { system: wfor.slug, text: mine }, { signal: rwabort.signal }).then(res => {
    const out = res && res.payload && typeof res.payload.prompt === 'string' ? res.payload.prompt.trim() : '';
    if (n === rwseq) { rwgot = out; rwfor = mine; wrwt.textContent = out; wstat(out ? 'Up to date' : 'No rewrite'); wsync(); }
    return out;
  }, e => {
    if (n === rwseq) {
      if (e && (e.code === 'server_not_connected' || e.code === 'bad_request' || e.code === 'not_granted')) { work.classList.remove('can-rw'); rwmcp = null; }
      wstat('The local model did not answer'); wsync();
    }
    return '';
  });
  rwjob = { for: mine, p };
  return p;
}
function wask() {
  clearTimeout(rwtimer);
  if (!rwmcp) return;
  const mine = wtext.value.trim();
  if (!mine) { rwseq++; rwgot = ''; rwfor = ''; rwjob = null; wrwt.textContent = ''; wstat(''); wsync(); return; }
  if (mine !== rwfor) wstat('');
  rwtimer = setTimeout(() => rwrun(mine), 650);
}
// Start Session sends the rewrite of what is in the box, waited for when it is still coming, or the words as typed when the
// local model gives none. Closing the dialog first calls it off.
async function wstart() {
  const mine = wtext.value.trim();
  if (!mine || wbusy || !rwmcp) return;
  const to = wfor, run = ++wrun;
  wbusy = true; wsync();
  let body = rwgot && rwfor === mine ? rwgot : '';
  if (!body) { clearTimeout(rwtimer); body = await (rwjob && rwjob.for === mine ? rwjob.p : rwrun(mine)); }
  if (run !== wrun) return;
  body = body || mine;
  wstat('Opening the session', true);
  try {
    if (!rwmcp) throw new Error('unreachable');
    const res = await rwmcp.callTool(RWS, 'start_session', { system: to.slug, prompt: body });
    if (run !== wrun) return;
    if (!(res && res.payload && res.payload.opened)) throw new Error('not opened');
    wstat(''); work.close();
  } catch (e) { if (run !== wrun) return; wstat('The session did not open'); }
  wbusy = false; wsync();
}
work.addEventListener('close', () => { wrun++; wbusy = false; });
document.addEventListener('click', e => {
  const b = e.target.closest('.work'); if (!b) return;
  wfor = { slug: b.dataset.slug, name: b.dataset.name };
  $('work-name').textContent = 'Work on ' + wfor.name;
  clearTimeout(rwtimer); wtext.value = ''; rwgot = ''; rwfor = ''; rwjob = null; rwseq++; wrwt.textContent = ''; wstat(''); wsync(); wcopy.querySelector('span').textContent = 'Copy Prompt';
  work.showModal(); wtext.focus();
});
wtext.addEventListener('input', () => { wsync(); wask(); });
wtext.addEventListener('keydown', e => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && wtext.value.trim()) { e.preventDefault(); if (wgo.getAttribute('aria-disabled') !== 'true') wgo.click(); } });
wgo.addEventListener('click', e => {
  if (wgo.getAttribute('aria-disabled') === 'true') { e.preventDefault(); return; }
  if (rwmcp) { e.preventDefault(); wstart(); return; }
  setTimeout(() => work.close(), 150);
});
$('work-rw-copy').addEventListener('click', async () => { if (rwgot) try { await navigator.clipboard.writeText(wprompt(rwgot)); wst.textContent = 'Copied'; } catch (e) { wst.textContent = 'Copy failed'; } });
wcopy.addEventListener('click', async () => {
  const t = wcopy.querySelector('span');
  try { await navigator.clipboard.writeText(wprompt() || `/systems ${wfor ? wfor.slug : ''}`); t.textContent = 'Copied'; } catch (e) { t.textContent = 'Copy Failed'; }
});
work.addEventListener('click', e => { if (e.target === work) work.close(); });
