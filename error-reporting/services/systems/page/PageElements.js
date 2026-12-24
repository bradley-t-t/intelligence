const $ = id => document.getElementById(id), all = (s, root = document) => [...root.querySelectorAll(s)];
const items = all('.item'), views = new Map(all('.view').map(v => [v.dataset.view, v]));
const calm = matchMedia('(prefers-reduced-motion: reduce)'), stacked = matchMedia('(max-width: 1100px)');
const say = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };
const icon = name => { const i = document.createElement('i'); i.dataset.lucide = name; return i; };
const button = (cls, text, mark) => { const b = say('button', cls, text); b.type = 'button'; if (mark) b.prepend(icon(mark)); return b; };
// The two libraries are a finish: icons are drawn whenever Lucide arrives, and every control carries its words.
const icons = () => { try { if (window.lucide) lucide.createIcons({ attrs: { 'aria-hidden': 'true' } }); } catch (e) { /* Text carries every label. */ } };
$('lib-lucide').addEventListener('load', icons);
const isSystem = v => v.classList.contains('sys');
const blank = (name, text) => { const box = say('div', 'blank'); box.append(icon(name), say('span', '', text)); return box; };
const plural = (n, one, many) => n === 1 ? one : many;

/* The store and the servers, reached once for the whole page. Each step gives up after ten seconds. */
const late = ms => new Promise(done => setTimeout(() => done(null), ms));
const reach = async name => { try { const use = window.claude && window.claude.use; return use ? await Promise.race([use(name), late(10000)]) || null : null; } catch (e) { return null; } };
const dbReady = reach('db'), mcpReady = reach('mcp');

let shown = null;  // The view on screen.

/* Home: the cards for what needs the reader. */
function need(id, state, n, text) {
  const card = $('need-' + id);
  card.dataset.state = state; card.querySelector('.need-n').textContent = n; card.querySelector('.need-s').textContent = text;
}
