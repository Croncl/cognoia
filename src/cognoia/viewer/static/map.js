// Mapa tab: the repository folder by folder (ADR-055). Each level is a treemap of the children of
// one folder (area ~ symbols) with the code links between them; click a folder to go down, open
// any box in the graph tab. Data comes from /api/map, a sum over a per-file index, so a level of
// a 1M-symbol repository costs the same as one of a small project.
(() => {
'use strict';
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = (n) => (n ?? 0).toLocaleString('pt-BR');
const svg = $('map'), tip = $('tooltip');
if (!svg) return;

const MS = { level: null, cache: new Map(), details: new Map(), rects: new Map(), path: '', selected: null, hover: null, main: true, shown: false };

// ---------- data ----------
async function getJSON(url) {
  const r = await fetch(url, { cache: 'no-store' });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
async function level(path) {
  if (!MS.cache.has(path)) MS.cache.set(path, await getJSON('/api/map?path=' + encodeURIComponent(path)));
  return MS.cache.get(path);
}
async function detail(path) {
  if (!MS.details.has(path)) MS.details.set(path, await getJSON('/api/map/detail?path=' + encodeURIComponent(path)));
  return MS.details.get(path);
}

// ---------- treemap (squarified) ----------
function worst(row, side) {
  const s = row.reduce((a, r) => a + r.a, 0), t = s / side;
  let m = 0;
  for (const r of row) { const l = r.a / t; m = Math.max(m, t / l, l / t); }
  return m;
}
function squarify(items, x, y, w, h) {
  const total = items.reduce((s, i) => s + i.v, 0) || 1, k = (w * h) / total, out = [];
  let rest = items.map((i) => ({ ...i, a: i.v * k }));
  while (rest.length) {
    const side = Math.min(w, h);
    let row = [], best = Infinity;
    for (const it of rest) {
      const cand = [...row, it], wr = worst(cand, side);
      if (row.length && wr > best) break;
      row = cand; best = wr;
    }
    rest = rest.slice(row.length);
    const sum = row.reduce((s, r) => s + r.a, 0);
    if (w >= h) {
      const cw = sum / h; let cy = y;
      for (const r of row) { const rh = r.a / cw; out.push({ ...r, x, y: cy, w: cw, h: rh }); cy += rh; }
      x += cw; w -= cw;
    } else {
      const ch = sum / w; let cx = x;
      for (const r of row) { const rw = r.a / ch; out.push({ ...r, x: cx, y, w: rw, h: ch }); cx += rw; }
      y += ch; h -= ch;
    }
  }
  return out;
}

// ---------- render ----------
const hue = (s) => { let h = 0; for (const c of s) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const dominant = (kinds) => Object.entries(kinds || {}).sort((a, b) => b[1] - a[1])[0]?.[0] || 'code';
const fit = (s, px) => { const n = Math.floor(px / 7); return s.length > n ? (n > 2 ? s.slice(0, n - 1) + '…' : '') : s; };
const width = (w) => 1 + 2.2 * Math.log10(1 + w);

function render() {
  const L = MS.level; if (!L) return;
  const b = svg.getBoundingClientRect(), W = Math.max(320, b.width), H = Math.max(240, b.height - 34);
  svg.setAttribute('viewBox', `0 0 ${W} ${H + 34}`);
  // area ~ symbols^0.8, so a folder with 10 files does not vanish next to one with 50k symbols
  const items = L.children.map((c) => ({ c, v: Math.pow(c.symbols + 1, 0.8) + 1 }));
  const rects = squarify(items, 8, 8, W - 16, H - 8);
  MS.rects = new Map(rects.map((r) => [r.c.path, r]));
  let boxes = '';
  for (const r of rects) {
    const c = r.c, x = r.x + 2, y = r.y + 2, w = Math.max(0, r.w - 4), h = Math.max(0, r.h - 4);
    const kind = c.type === 'other' ? 'other' : dominant(c.kinds) === 'code' ? 'code' : 'plain';
    const style = kind === 'code' ? ` style="--h:${hue(c.name)}"` : '';
    const label = (c.type === 'dir' ? '▸ ' : '') + c.name;
    const big = w > 70 && h > 34;
    boxes += `<g class="m-box ${c.type} ${kind}" data-mpath="${esc(c.path)}"${style}>`
      + `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="4"/>`
      + (w > 28 && h > 16 ? `<text x="${x + 7}" y="${y + 16}" class="m-name">${esc(fit(label, w - 12))}</text>` : '')
      + (big ? `<text x="${x + 7}" y="${y + 31}" class="m-sub">${esc(fit(`${fmt(c.symbols)} símb. · ${fmt(c.files)} arq.`, w - 12))}</text>` : '')
      + (c.memories && w > 24 ? `<circle cx="${x + w - 9}" cy="${y + 9}" r="4" class="mk-mem"/>` : '')
      + '</g>';
  }
  $('m-boxes').innerHTML = boxes;
  $('m-crumbs').innerHTML = crumbs(L.path);
  $('m-note').innerHTML = `<b>${fmt(L.symbols)}</b> símbolos em <b>${fmt(L.files)}</b> arquivos`
    + (L.path ? '' : ` · projeto com ${fmt(L.total_symbols)} símbolos`)
    + (L.links_total > L.links.length ? `<br>${fmt(L.links.length)} de ${fmt(L.links_total)} ligações entre caixas (as mais fortes)` : '');
  drawLinks();
}

function drawLinks() {
  const L = MS.level; if (!L) return;
  const focus = MS.hover || MS.selected;
  let out = '';
  const pos = (p) => { const r = MS.rects.get(p); return r && { x: r.x + r.w / 2, y: r.y + r.h / 2 }; };
  L.links.forEach((e, i) => {
    const on = focus && (e.src === focus || e.dst === focus);
    if (!on && !(MS.main && !focus && i < 30)) return;
    const a = pos(e.src), d = pos(e.dst); if (!a || !d) return;
    const mx = (a.x + d.x) / 2 + (d.y - a.y) * 0.15, my = (a.y + d.y) / 2 - (d.x - a.x) * 0.15;
    const cls = on ? (e.src === focus ? 'out' : 'in') : 'faint';
    out += `<path class="m-link ${cls}" data-mlink="${i}" d="M${a.x},${a.y} Q${mx},${my} ${d.x},${d.y}" stroke-width="${width(e.weight)}" marker-end="url(#mm-${cls})"/>`;
  });
  $('m-links').innerHTML = out;
  for (const g of $('m-boxes').children) {
    const p = g.dataset.mpath;
    g.classList.toggle('sel', p === MS.selected);
    g.classList.toggle('dim', !!focus && p !== focus && !L.links.some((e) => (e.src === focus && e.dst === p) || (e.dst === focus && e.src === p)));
  }
}

function crumbs(path) {
  const parts = path ? path.split('/') : [];
  let acc = '', h = `<a data-mgo="">projeto</a>`;
  for (const p of parts) { acc = acc ? acc + '/' + p : p; h += ` / <a data-mgo="${esc(acc)}">${esc(p)}</a>`; }
  return h;
}

// ---------- side panel ----------
async function showDetail(path) {
  const box = $('m-detail'), c = MS.level?.children.find((x) => x.path === path);
  const title = path ? path : 'projeto inteiro';
  if (c?.type === 'other') {
    box.innerHTML = `<h3>${esc(c.name)}</h3><p class="note">${fmt(c.members)} itens pequenos somados numa caixa para o nível continuar legível: ${fmt(c.symbols)} símbolos em ${fmt(c.files)} arquivos. Use a busca do grafo ou do agente para chegar a eles.</p>`;
    return;
  }
  box.innerHTML = `<h3>${esc(title)}</h3><p class="note">Carregando…</p>`;
  let D;
  try { D = await detail(path); } catch (err) { box.innerHTML = `<h3>${esc(title)}</h3><p class="note">Falhou: ${esc(err.message)}</p>`; return; }
  if ((MS.selected || MS.path) !== path) return;
  const list = (rows, empty) => rows.length
    ? rows.map((r) => `<div class="res" data-mgo-folder="${esc(r.path)}">${esc(r.path)}<small>${fmt(r.links)}</small></div>`).join('')
    : `<p class="note">${empty}</p>`;
  const hubs = D.hubs.map((h) => `<div class="res" data-mopen="${esc(h.file)}" data-mnode="${esc(h.id)}" title="${esc(h.file)}:${esc(h.lines)}"><span class="badge k-fn">${esc((h.kind || '?')[0])}</span>${esc(h.name)}<small>${fmt(h.used_by)}</small></div>`).join('');
  const isDir = !c || c.type === 'dir';
  box.innerHTML = `<h3>${esc(title)}</h3>`
    + `<p class="note">${fmt(D.symbols)} símbolos em ${fmt(D.files)} arquivos</p>`
    + '<div class="btn-row">'
    + (c && c.type === 'dir' ? `<button class="btn" data-mgo="${esc(path)}">Entrar na pasta</button>` : '')
    + `<button class="btn" data-mopen="${esc(path)}">Abrir no grafo</button></div>`
    + (D.symbols > (MS.level?.graph_limit || 3000) ? `<p class="note">O grafo mostra os ${fmt(MS.level?.graph_limit || 3000)} símbolos mais conectados ${isDir ? 'desta pasta' : 'deste arquivo'}.</p>` : '')
    + `<h4>Mais usados <small>(usado por)</small></h4>${hubs || '<p class="note">Sem símbolos.</p>'}`
    + `<h4>Usa <small>(ligações)</small> <span class="qm" data-help="mapuses"></span></h4>${list(D.uses, 'Não usa nada fora daqui.')}`
    + `<h4>Usado por <small>(ligações)</small></h4>${list(D.used_by, 'Nada de fora usa isto.')}`;
}

// ---------- navigation ----------
async function go(path) {
  $('m-note').textContent = 'Carregando…';
  try { MS.level = await level(path); } catch (err) { $('m-note').textContent = 'Não foi possível carregar o mapa: ' + err.message; return; }
  MS.path = MS.level.path; MS.selected = null; MS.hover = null; tip.hidden = true;
  history.replaceState(null, '', location.pathname + location.search + '#mapa' + (MS.path ? ':' + encodeURIComponent(MS.path) : ''));
  render(); showDetail(MS.path);
}
function select(path) {
  MS.selected = path; drawLinks(); showDetail(path ?? MS.path);
}
const openGraph = (path, node) => {
  location.href = '/?path=' + encodeURIComponent(path || '') + (node ? '&node=' + encodeURIComponent(node) : '');
};
function goFolder(path) {
  // a neighbour in "uses"/"used by" is a folder; "(raiz)" stands for files at the top
  go(path === '(raiz)' ? '' : path);
}

// ---------- tooltip ----------
function boxTip(c) {
  const kind = c.type === 'dir' ? 'pasta' : c.type === 'file' ? 'arquivo' : 'itens menores somados';
  return `<b>${esc(c.name)}</b> <small>${kind}</small><br>${fmt(c.symbols)} símbolos · ${fmt(c.files)} arquivos`
    + (c.memories ? ` · ${fmt(c.memories)} memórias` : '')
    + `<br>neste nível: usa ${fmt(c.links_out)}, usado por ${fmt(c.links_in)}`
    + `<br>fora desta pasta: usa ${fmt(c.ext_out)}, usado por ${fmt(c.ext_in)}`
    + (c.type === 'other' ? '' : `<div class="tt-foot">${c.type === 'dir' ? 'Clique para entrar' : 'Clique para detalhes · duplo clique abre no grafo'}</div>`);
}
function linkTip(e) {
  return `<b>${esc(e.src.split('/').pop())}</b> → <b>${esc(e.dst.split('/').pop())}</b><br>${fmt(e.weight)} ligações`
    + (e.inferred ? `, ${fmt(e.inferred)} deduzidas só pelo nome` : '');
}
function placeTip(ev) {
  const r = $('stage').getBoundingClientRect();
  let x = ev.clientX - r.left + 16, y = ev.clientY - r.top + 16;
  if (x + tip.offsetWidth > r.width - 8) x = ev.clientX - r.left - tip.offsetWidth - 16;
  if (y + tip.offsetHeight > r.height - 8) y = Math.max(8, r.height - tip.offsetHeight - 8);
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}

// ---------- events ----------
svg.addEventListener('mouseover', (e) => {
  const g = e.target.closest('[data-mpath]'), l = e.target.closest('[data-mlink]');
  if (l) { tip.innerHTML = linkTip(MS.level.links[+l.dataset.mlink]); tip.hidden = false; placeTip(e); return; }
  const p = g?.dataset.mpath ?? null;
  if (p !== MS.hover) { MS.hover = p; drawLinks(); }
  if (!p) { tip.hidden = true; return; }
  tip.innerHTML = boxTip(MS.level.children.find((c) => c.path === p)); tip.hidden = false; placeTip(e);
});
svg.addEventListener('mousemove', (e) => { if (!tip.hidden) placeTip(e); });
svg.addEventListener('mouseleave', () => { MS.hover = null; tip.hidden = true; drawLinks(); });
svg.addEventListener('click', (e) => {
  const g = e.target.closest('[data-mpath]');
  if (!g) { select(null); return; }
  const c = MS.level.children.find((x) => x.path === g.dataset.mpath);
  if (c.type === 'dir') go(c.path); else select(c.path);
});
svg.addEventListener('dblclick', (e) => {
  const g = e.target.closest('[data-mpath]');
  const c = g && MS.level.children.find((x) => x.path === g.dataset.mpath);
  if (c && c.type !== 'other') openGraph(c.path);
});
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-to-map]')) { e.preventDefault(); window.CognoiaTabs?.setTab('map'); return; }
  if (!MS.shown) return;
  const t = e.target.closest('[data-mgo],[data-mgo-folder],[data-mopen]');
  if (!t || !(t.closest('#side-map') || t.closest('#view-map'))) return;
  if (t.dataset.mopen !== undefined) openGraph(t.dataset.mopen, t.dataset.mnode);
  else if (t.dataset.mgoFolder !== undefined) goFolder(t.dataset.mgoFolder);
  else go(t.dataset.mgo);
});
document.addEventListener('keydown', (e) => {
  if (!MS.shown || $('view-map').hidden || e.target.closest?.('input,textarea')) return;
  if (e.key === 'Escape') select(null);
  if (e.key === 'Backspace' && MS.level && MS.level.parent !== null) { e.preventDefault(); go(MS.level.parent); }
});
$('m-main').addEventListener('change', (e) => { MS.main = e.target.checked; drawLinks(); });
window.addEventListener('resize', () => { if (MS.shown && !$('view-map').hidden) render(); });
$('m-defs').innerHTML = ['out', 'in', 'faint'].map((c) =>
  `<marker id="mm-${c}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path class="mm-arrow ${c}" d="M0,1 L10,5 L0,9 z"/></marker>`).join('');

// ---------- tab ----------
window.CognoiaMap = {
  show() {
    MS.shown = true;
    if (!MS.level) go(MS.startPath || '');
    else { render(); showDetail(MS.selected ?? MS.path); }
  },
};

// The map needs the server: a static export (cognoia view --export) has no tab for it.
(async () => {
  const hash = decodeURIComponent(location.hash);
  MS.startPath = hash.startsWith('#mapa:') ? hash.slice(6) : '';
  let root;
  try { root = await level(''); } catch { return; }
  $('tab-map').hidden = false;
  const params = new URLSearchParams(location.search);
  const big = root.total_symbols > root.graph_limit;
  if (hash.startsWith('#mapa') || (big && !hash && !params.has('path'))) window.CognoiaTabs?.start('map');
})();
})();
