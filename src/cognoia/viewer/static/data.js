// Dados e IA tab: AI models and libraries (left), the code files that use them (middle),
// tables and text/vector indexes (right). Data comes from /api/data, found in the code text.
(() => {
'use strict';
const EMBEDDED_DATAVIEW = /*__DATAVIEW__*/null;

const D = { COLX: [30, 400, 790], COLW: [260, 300, 260], H: 40, GAP: 8, HEAD: 30, SGAP: 22, TOP: 46, MARGIN: 30 };
const OP_LABEL = { write: 'grava', read: 'lê', create: 'cria', use: 'usa' };
const CAT_LABEL = { vector: 'Vetores', text_index: 'Busca textual', relational: 'Tabelas' };
const KIND_LABEL = { chat: 'chat', embedding: 'embedding', rerank: 'rerank' };
const LIB_LABEL = { llm: 'API de modelo', framework: 'framework de IA', local_model: 'modelo local', vector: 'banco vetorial', database: 'banco de dados' };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const trunc = (s, px, cw = 6.9) => { const max = Math.floor(px / cw); return s.length > max ? s.slice(0, max - 1) + '…' : s; };
const base = (p) => p.split('/').pop();
const svg = $('dview'), vp = $('d-vp'), tip = $('tooltip');

const DS = { cache: {}, view: null, items: new Map(), links: [], cam: { x: 0, y: 0, k: 1 }, hover: null, selected: null,
  tests: false, tables: true, dblibs: false, create: false, fitted: false };

async function load() {
  const key = DS.tests ? 'tests' : 'plain';
  if (!DS.cache[key]) {
    DS.cache[key] = EMBEDDED_DATAVIEW ? EMBEDDED_DATAVIEW[key]
      : await (await fetch('/api/data?tests=' + (DS.tests ? 1 : 0), { cache: 'no-store' })).json();
  }
  DS.view = DS.cache[key];
}

// ---------- model: which boxes and links are shown ----------
function build() {
  const V = DS.view;
  const stores = V.stores.filter((s) => DS.tables || s.category !== 'relational');
  const libs = V.libraries.filter((l) => DS.dblibs || (l.category !== 'database' && l.category !== 'vector'));
  const storeSet = new Set(stores.map((s) => s.name)), modelSet = new Set(V.models.map((m) => m.name)), libSet = new Set(libs.map((l) => l.name));
  const files = V.files.map((f) => {
    const st = Object.entries(f.stores).filter(([n, ops]) => storeSet.has(n) && (DS.create || ops.some((o) => o !== 'create')));
    return { ...f, st, ai: [...f.models.filter((m) => modelSet.has(m)), ...f.libraries.filter((l) => libSet.has(l))] };
  }).filter((f) => f.st.length || f.ai.length);
  const links = [];
  for (const f of files) {
    for (const a of f.ai) links.push({ a: (modelSet.has(a) ? 'model:' : 'lib:') + a, b: 'file:' + f.path, op: 'use' });
    for (const [n, ops] of f.st) {
      for (const op of ['write', 'read', 'create']) {
        if (ops.includes(op) && (op !== 'create' || DS.create)) links.push({ a: 'file:' + f.path, b: 'store:' + n, op });
      }
    }
  }
  return { stores, libs, files, links };
}

function layout(M) {
  const items = new Map(), heads = [];
  const col = (c, sections) => {
    let y = D.TOP;
    for (const [title, list] of sections) {
      if (!list.length) continue;
      heads.push({ x: D.COLX[c], y, title, n: list.length });
      y += D.HEAD;
      for (const it of list) { items.set(it.key, { ...it, x: D.COLX[c], y, w: D.COLW[c], h: D.H, col: c }); y += D.H + D.GAP; }
      y += D.SGAP;
    }
    return y;
  };
  const V = DS.view;
  const left = col(0, [
    ['Modelos', V.models.map((m) => ({ key: 'model:' + m.name, kind: 'model', obj: m, label: m.name,
      sub: [KIND_LABEL[m.kind] || m.kind, m.provider, m.dim ? m.dim + 'd' : ''].filter(Boolean).join(' · ') }))],
    ['Bibliotecas', M.libs.map((l) => ({ key: 'lib:' + l.name, kind: 'lib', obj: l, label: l.name, sub: LIB_LABEL[l.category] || l.category }))],
  ]);
  const right = col(2, ['vector', 'text_index', 'relational'].map((c) => [CAT_LABEL[c],
    M.stores.filter((s) => s.category === c).map((s) => ({ key: 'store:' + s.name, kind: 'store', obj: s, label: s.name,
      sub: [s.engine, s.dim ? s.dim + 'd' : '', s.external ? 'criada fora do repo' : `grava ${s.writers.length} · lê ${s.readers.length}`].filter(Boolean).join(' · ') }))]));
  // Files in the middle, ordered by the height of what they connect to (fewer crossings).
  const yOf = (k) => items.get(k)?.y;
  const fileList = M.files.map((f) => {
    const ys = [...f.ai.map((a) => yOf('model:' + a) ?? yOf('lib:' + a)), ...f.st.map(([n]) => yOf('store:' + n))].filter((y) => y !== undefined);
    return { f, c: ys.length ? ys.reduce((s, y) => s + y, 0) / ys.length : 0 };
  }).sort((a, b) => a.c - b.c || a.f.path.localeCompare(b.f.path));
  const mid = col(1, [['Arquivos', fileList.map(({ f }) => ({ key: 'file:' + f.path, kind: 'file', obj: f, label: base(f.path),
    sub: f.path.split('/').slice(0, -1).join('/') || '.' }))]]);
  const height = Math.max(left, mid, right) + D.MARGIN;
  return { items, heads, width: D.COLX[2] + D.COLW[2] + D.MARGIN, height };
}

function render() {
  const M = build(), L = layout(M);
  DS.items = L.items; DS.size = L;
  DS.links = M.links.filter((l) => L.items.has(l.a) && L.items.has(l.b)).map((l) => {
    const a = L.items.get(l.a), b = L.items.get(l.b);
    const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, dx = (x2 - x1) / 2;
    return { ...l, d: `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}` };
  });
  $('d-heads').innerHTML = L.heads.map((h) => `<text class="dv-head" x="${h.x}" y="${h.y + 18}">${esc(h.title)} <tspan class="dv-n">${h.n}</tspan></text>`).join('') +
    ['Modelos e bibliotecas de IA', 'Código', 'Armazenamento'].map((t, i) => `<text class="dv-col" x="${D.COLX[i]}" y="22">${t}</text>`).join('');
  $('d-links').innerHTML = DS.links.map((l, i) => `<path class="dl dv-${l.op}" data-link="${i}" d="${l.d}"/>`).join('');
  let h = '';
  for (const it of L.items.values()) {
    const cat = it.kind === 'store' ? ' c-' + it.obj.category : it.kind === 'model' ? ' c-' + it.obj.kind : it.kind === 'lib' ? ' c-lib' : '';
    h += `<g class="di ${it.kind}${cat}" data-item="${esc(it.key)}" transform="translate(${it.x},${it.y})">` +
      `<rect class="di-box" width="${it.w}" height="${it.h}" rx="${it.kind === 'store' ? 10 : 6}"/><rect class="di-mark" width="4" height="${it.h}" rx="2"/>` +
      `<text class="di-title" x="12" y="16">${esc(trunc(it.label, it.w - 20, 7.2))}</text>` +
      `<text class="di-sub" x="12" y="31">${esc(trunc(it.sub, it.w - 20, 6.2))}</text><title>${esc(it.label)}</title></g>`;
  }
  $('d-items').innerHTML = h;
  DS.itemEls = new Map([...$('d-items').children].map((el) => [el.dataset.item, el]));
  DS.linkEls = [...$('d-links').children];
  focus(); sidebar();
}

// ---------- focus and details ----------
function neighbours(key) {
  const keys = new Set([key]), links = new Set();
  // Two steps through a file: a model shows its files and the stores they touch, and back.
  const step = (k, dir) => DS.links.forEach((l, i) => {
    if ((dir >= 0 && l.a === k) || (dir <= 0 && l.b === k)) {
      links.add(i); const o = l.a === k ? l.b : l.a; keys.add(o);
      if (k === key && o.startsWith('file:')) step(o, l.a === k ? 1 : -1);
    }
  });
  step(key, 0);
  return { keys, links };
}
function focus() {
  const key = DS.hover || DS.selected;
  svg.classList.toggle('dfocus', !!key);
  for (const el of svg.querySelectorAll('.hl')) el.classList.remove('hl');
  for (const el of svg.querySelectorAll('.sel')) el.classList.remove('sel');
  if (DS.selected) DS.itemEls.get(DS.selected)?.classList.add('sel');
  if (!key) return;
  const { keys, links } = neighbours(key);
  for (const k of keys) DS.itemEls.get(k)?.classList.add('hl');
  for (const i of links) DS.linkEls[i]?.classList.add('hl');
}

const where = (r) => `${esc(base(r.file))}${r.line ? ':' + r.line : ''}`;
const refLink = (r) => `<div class="link" data-open-node="${esc(r.node)}" data-open-path="${esc(r.file)}" title="${esc(r.file)} · abrir no grafo">` +
  `<span>${esc(r.symbol)}</span><small>${where(r)}${r.count > 1 ? ` · ${r.count}×` : ''}</small></div>`;
const refList = (title, refs, full) => {
  if (!refs.length) return '';
  if (!full) return `<div class="tt-rel"><b>${title} ${refs.length}:</b> <span>${refs.slice(0, 4).map((r) => esc(r.symbol)).join(', ')}${refs.length > 4 ? ` +${refs.length - 4}` : ''}</span></div>`;
  return `<h4>${title} (${refs.length})</h4>` + refs.map((r) => refLink(r)).join('');
};
const flowsOf = (key) => DS.view.flows.filter((f) => key === 'store:' + f.store || (key.startsWith('model:') || key.startsWith('lib:')) && f.source.includes(key.split(':').slice(1).join(':')));
const flowText = (f) => `${esc(f.source)} → ${f.via.map((v) => esc(v.symbol)).join(', ')} → ${esc(f.store)} <small>(${OP_LABEL[f.op]})</small>`;

function describe(key, full) {
  const it = DS.items.get(key); if (!it) return '';
  const o = it.obj;
  let h = `<div class="tt-title"${full ? ' style="font-size:16px"' : ''}>${esc(it.label)}</div>`;
  if (it.kind === 'store') {
    const kind = o.category === 'vector' ? 'Índice de vetores' : o.category === 'text_index' ? 'Índice de busca textual' : o.engine === 'view' ? 'View SQL' : 'Tabela';
    h += `<div class="tt-loc">${kind} · ${esc(o.engine)}${o.dim ? ` · ${o.dim} dimensões` : ''}</div>`;
    if (o.external) h += '<div class="tt-warn">Não é criada neste repositório (só lida ou gravada): pode vir de outro sistema, ou o nome é montado em tempo de execução</div>';
    h += refList('Criada em', o.defined_in, full) + refList('Grava', o.writers, full) + refList('Lê', o.readers, full);
  } else if (it.kind === 'model') {
    h += `<div class="tt-loc">Modelo de ${esc(KIND_LABEL[o.kind] || o.kind)}${o.provider ? ' · ' + esc(o.provider) : ''}${o.dim ? ` · ${o.dim} dimensões` : ''}</div>`;
    h += refList('Citado em', o.refs, full);
  } else if (it.kind === 'lib') {
    h += `<div class="tt-loc">${esc(LIB_LABEL[o.category] || o.category)} · ${o.modules.map(esc).join(', ')}</div>`;
    h += refList('Importada em', o.refs, full);
  } else {
    h += `<div class="tt-loc">${esc(o.path)}</div>`;
    const ops = it.obj.st.map(([n, ops]) => `${esc(n)} <small>(${ops.map((x) => OP_LABEL[x]).join(', ')})</small>`);
    if (ops.length) h += `<div class="tt-rel"><b>Tabelas e índices:</b> <span>${ops.join(', ')}</span></div>`;
    if (it.obj.ai.length) h += `<div class="tt-rel"><b>IA:</b> <span>${it.obj.ai.map(esc).join(', ')}</span></div>`;
  }
  const flows = it.kind === 'file' ? DS.view.flows.filter((f) => f.via.some((v) => v.file === o.path)) : flowsOf(key);
  if (flows.length) {
    h += full ? `<h4>Caminho dos dados (${flows.length})</h4>` + flows.map((f) => `<div class="note dv-flow">${flowText(f)}</div>`).join('')
      : `<div class="tt-rel"><b>Caminhos:</b> <span>${flows.length}</span></div>`;
  }
  if (full) {
    const open = it.kind === 'file' ? o.path : it.kind === 'store' ? (o.defined_in[0]?.file || '') : (o.refs[0]?.file || '');
    const node = it.kind === 'store' ? (o.defined_in[0] ? `${DS.view.branch}:${o.defined_in[0].file}::${o.name}` : '') : '';
    if (open) h += `<div class="btn-row"><button class="btn" data-open-node="${esc(node)}" data-open-path="${esc(open)}">Abrir no grafo</button></div>`;
    if (it.kind !== 'file') h += '<p class="note">Clique num item da lista para abrir o símbolo no grafo.</p>';
  }
  return h;
}

function select(key) {
  DS.selected = key; focus();
  if (!key) { $('details').hidden = true; return; }
  $('d-body').innerHTML = describe(key, true);
  $('details').hidden = false;
}
function goToItem(key) {
  const it = DS.items.get(key); if (!it) return;
  const b = svg.getBoundingClientRect(), k = Math.max(DS.cam.k, 0.9);
  DS.cam = { k, x: b.width / 2 - (it.x + it.w / 2) * k, y: b.height / 2 - (it.y + it.h / 2) * k };
  applyCam(); select(key);
}

function sidebar() {
  const T = DS.view.totals;
  const parts = [`<b>${T.vector}</b> índices de vetores`, `<b>${T.text_index}</b> de busca textual`, `<b>${T.relational}</b> tabelas`,
    `<b>${T.models}</b> modelos de IA`, `<b>${T.libraries}</b> bibliotecas`, `em <b>${T.files}</b> arquivos`];
  $('d-note').innerHTML = parts.join(' · ') + (T.stores + T.models + T.libraries === 0
    ? '<br>Nada encontrado. Se o projeto acabou de ser atualizado, rode <code>cognoia index</code>.' : '');
  const F = DS.view.flows;
  $('d-flows').innerHTML = F.length ? F.map((f) => `<div class="h-item dv-fl" data-flow-store="${esc(f.store)}"><b>${flowText(f)}</b>` +
    `<small>${f.via.map((v) => esc(base(v.file)) + ':' + (v.line || '')).join(', ')}</small></div>`).join('')
    : '<div class="note">Nenhum caminho de um modelo até um índice de vetores ou de texto.</div>';
}

// ---------- camera ----------
function applyCam() { vp.setAttribute('transform', `translate(${DS.cam.x},${DS.cam.y}) scale(${DS.cam.k})`); }
function fit() {
  const b = svg.getBoundingClientRect(), L = DS.size;
  if (!L || !b.width) return;
  const k = clamp(Math.min(b.width / L.width, b.height / L.height), 0.15, 1.15);
  DS.cam = { k, x: (b.width - L.width * k) / 2, y: 8 };
  applyCam();
}
function zoomAt(mx, my, f) {
  const k2 = clamp(DS.cam.k * f, 0.1, 3);
  DS.cam.x = mx - (mx - DS.cam.x) * (k2 / DS.cam.k); DS.cam.y = my - (my - DS.cam.y) * (k2 / DS.cam.k); DS.cam.k = k2; applyCam();
}

async function show() {
  if (!DS.view) {
    $('d-note').textContent = 'Carregando…';
    try { await load(); } catch (err) { $('d-note').textContent = 'Não foi possível carregar: ' + err; return; }
    render();
  }
  if (!DS.fitted) { DS.fitted = true; fit(); }
}
const active = () => !$('view-data').hidden;

// ---------- events ----------
let drag = null;
svg.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, cx: DS.cam.x, cy: DS.cam.y, moved: false }; });
window.addEventListener('pointermove', (e) => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) > 4) { drag.moved = true; svg.classList.add('panning'); tip.hidden = true; }
  if (drag.moved) { DS.cam.x = drag.cx + dx; DS.cam.y = drag.cy + dy; applyCam(); }
});
window.addEventListener('pointerup', (e) => {
  if (drag && !drag.moved && svg.contains(e.target)) {
    const it = e.target.closest('[data-item]');
    select(it && DS.selected !== it.dataset.item ? it.dataset.item : null);
  }
  drag = null; svg.classList.remove('panning');
});
svg.addEventListener('mouseover', (e) => {
  if (drag?.moved) return;
  const it = e.target.closest('[data-item]'), key = it ? it.dataset.item : null;
  if (key === DS.hover) return;
  DS.hover = key; focus();
  if (!key) { tip.hidden = true; return; }
  tip.innerHTML = describe(key, false) + '<div class="tt-foot">Clique para detalhes</div>';
  tip.hidden = false; moveTip(e);
});
function moveTip(ev) {
  const r = $('stage').getBoundingClientRect();
  let x = ev.clientX - r.left + 16, y = ev.clientY - r.top + 16;
  if (x + tip.offsetWidth > r.width - 8) x = ev.clientX - r.left - tip.offsetWidth - 16;
  if (y + tip.offsetHeight > r.height - 8) y = Math.max(8, r.height - tip.offsetHeight - 8);
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}
svg.addEventListener('mousemove', (e) => { if (!tip.hidden && !drag?.moved) moveTip(e); });
svg.addEventListener('mouseleave', () => { DS.hover = null; tip.hidden = true; focus(); });
svg.addEventListener('wheel', (e) => {
  e.preventDefault(); const b = svg.getBoundingClientRect();
  zoomAt(e.clientX - b.left, e.clientY - b.top, Math.exp(-e.deltaY * 0.0015));
}, { passive: false });
const zoomCenter = (f) => { const b = svg.getBoundingClientRect(); zoomAt(b.width / 2, b.height / 2, f); };
$('dz-in').onclick = () => zoomCenter(1.25); $('dz-out').onclick = () => zoomCenter(0.8); $('dz-fit').onclick = fit;
document.addEventListener('click', (e) => {
  if (!active()) return;
  const o = e.target.closest('[data-open-path]');
  if (o) {
    const node = o.dataset.openNode, path = o.dataset.openPath;
    window.CognoiaTabs?.setTab('graph');
    if (node) window.CognoiaViewer?.openNode(node, path); else window.CognoiaViewer?.openPath(path);
    return;
  }
  const fl = e.target.closest('[data-flow-store]');
  if (fl) goToItem('store:' + fl.dataset.flowStore);
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && active()) select(null); });
$('d-close').addEventListener('click', () => { DS.selected = null; if (DS.itemEls) focus(); });
const reRender = () => { if (DS.view) { tip.hidden = true; DS.selected = null; $('details').hidden = true; render(); } };
$('d-tables').addEventListener('change', (e) => { DS.tables = e.target.checked; reRender(); fit(); });
$('d-dblibs').addEventListener('change', (e) => { DS.dblibs = e.target.checked; reRender(); });
$('d-create').addEventListener('change', (e) => { DS.create = e.target.checked; reRender(); });
$('d-tests').addEventListener('change', async (e) => {
  DS.tests = e.target.checked; await load(); reRender(); fit();
});

window.CognoiaData = { show };
if (location.hash === '#dados') window.CognoiaTabs?.start('data');
})();
