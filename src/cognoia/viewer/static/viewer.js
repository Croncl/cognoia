(() => {
'use strict';
const EMBEDDED_DATA = /*__DATA__*/null;
const EMBEDDED_DIAG = /*__DIAG__*/null;

// ---------- constants ----------
const L = { W: 270, ROW: 20, HEAD: 18, TITLE: 46, PAD: 8, GAP_X: 70, GAP_Y: 40, MARGIN: 30, INDENT: 14, MIN_COMMUNITY: 4 };
const KIND = {
  function: ['f', 'Função', 'k-fn'], method: ['m', 'Método', 'k-fn'], class: ['C', 'Classe', 'k-class'],
  interface: ['I', 'Interface', 'k-class'], enum: ['E', 'Enum', 'k-class'], constant: ['K', 'Constante', 'k-const'],
  table: ['T', 'Tabela SQL', 'k-table'], doc_section: ['§', 'Seção de documentação', 'k-doc'],
  notebook_cell: ['N', 'Célula de notebook', 'k-doc'], file: ['', 'Arquivo', 'k-file'],
};
const MEM_KIND = { decision: ['D', 'Decisão'], bugfix: ['B', 'Correção de bug'], gotcha: ['!', 'Armadilha'],
  constraint: ['R', 'Restrição'], notebook_finding: ['N', 'Descoberta em notebook'], session_summary: ['S', 'Handoff de sessão'] };
const MEM_STATUS = { active: 'ativa', stale: 'desatualizada (assinatura mudou)', needs_review: 'revisar (corpo mudou)', superseded: 'substituída' };
// For markup built at run time ("?" help bubbles; the static ones get these attributes when the page loads).
const QM = (k) => `<span class="qm" data-help="${k}" tabindex="0" role="button" aria-label="O que é isso?">?</span>`;
const EDGE = {
  CALLS: ['Chama', 'É chamado por', 'e-calls', 'Chamadas'],
  IMPORTS: ['Importa', 'É importado por', 'e-imports', 'Imports'],
  QUERIES: ['Consulta', 'É consultada por', 'e-queries', 'Consultas SQL'],
  REFERENCES: ['Referencia', 'É referenciada por', 'e-queries', 'Chaves estrangeiras'],
  DOCUMENTS: ['Documenta', 'É documentado por', 'e-docs', 'Documentação'],
  INHERITS: ['Herda de', 'É herdado por', 'e-inherits', 'Herança'],
  IMPLEMENTS: ['Implementa', 'É implementado por', 'e-inherits', 'Implementação'],
  CELL_USES: ['Usa', 'É usado por', 'e-calls', 'Notebook'],
  MEMORY: ['Memória sobre', 'Tem memória', 'e-mem', 'Memórias'],
  SUPERSEDES: ['Substitui', 'Substituída por', 'e-mem', 'Histórico'],
};
const edgeKey = (t) => (EDGE[t] ? t : (t === 'SUPERSEDES' ? t : 'MEMORY'));

// ---------- state ----------
const S = {
  data: null, diag: null, nodes: new Map(), out: new Map(), inn: new Map(), alerts: new Map(),
  layout: null, rowEls: new Map(), hover: null, selected: null, cam: { x: 0, y: 0, k: 1 },
  mode: 'community', edgeMode: 'hover', edgeTypes: new Set(), query: '', impact: null,
};
const $ = (id) => document.getElementById(id);
const svg = $('graph'), viewport = $('viewport');
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const base = (p) => String(p || '').split('/').pop();
const dirOf = (p) => { const a = String(p || '').split('/'); a.pop(); return a.join('/') || '(raiz)'; };
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

function fileCategory(path) {
  const p = String(path || '').toLowerCase(), name = base(p);
  if (p.startsWith('tests/') || p.includes('/tests/') || name.startsWith('test_') || name.endsWith('_test.py')) return 'test';
  if (/\.(md|rst|txt|pdf|adoc)$/.test(name)) return 'doc';
  return 'code';
}
const isPrivate = (n) => n.kind !== 'doc_section' && /^_/.test(n.name) && !/^__.*__$/.test(n.name);

// ---------- indexing ----------
function buildIndex() {
  const D = S.data;
  for (const n of D.nodes) S.nodes.set(n.id, { ...n, layer: 'code', cat: fileCategory(n.file_path) });
  for (const m of D.memories) S.nodes.set(m.id, { ...m, name: m.title, layer: 'memory' });
  const add = (map, k, v) => { if (!map.has(k)) map.set(k, []); map.get(k).push(v); };
  const all = D.edges.map((e) => ({ src: e.src_id, dst: e.dst_id, type: e.edge_type, conf: e.confidence }))
    .concat((D.memory_edges || []).map((e) => ({ src: e.src_id, dst: e.dst_id, type: edgeKey(e.edge_type), conf: 'EXTRACTED' })));
  for (const e of all) { add(S.out, e.src, e); add(S.inn, e.dst, e); S.edgeTypes.add(edgeKey(e.type)); }
  S.allEdges = all;

  const G = S.diag || {};
  const flag = (id, level, text) => add(S.alerts, id, { level, text });
  for (const c of G.circular_dependencies || []) for (const id of new Set(c.cycle || [])) flag(id, 'high', 'Faz parte de um ciclo de dependência');
  for (const c of (G.chokepoints || []).slice(0, 5)) flag(c.id, 'high', 'Ponto crítico: muitos caminhos do código passam por aqui');
  for (const c of (G.coupling_hubs?.high_fan_in || []).slice(0, 5)) flag(c.id, 'med', `Muito usado (${c.in_degree} dependentes): mudanças aqui têm grande impacto`);
  for (const c of (G.coupling_hubs?.high_fan_out || []).slice(0, 5)) flag(c.id, 'med', `Depende de ${c.out_degree} outros símbolos`);
  for (const c of G.unused_symbols || []) flag(c.id, 'med', 'Parece não ser usado no projeto (confira antes de remover)');
}
const usedBy = (id) => (S.inn.get(id) || []).filter((e) => e.type !== 'DOCUMENTS' && !S.nodes.get(e.src)?.layer?.startsWith('memory')).length;
const hasMemory = (id) => (S.inn.get(id) || []).some((e) => S.nodes.get(e.src)?.layer === 'memory');

// ---------- layout ----------
function visibleNodes() {
  const f = { docs: $('f-docs').checked, tests: $('f-tests').checked, priv: $('f-priv').checked };
  const out = [];
  for (const n of S.nodes.values()) {
    if (n.layer !== 'code' || n.kind === 'file') continue;
    if ((n.cat === 'doc' && !f.docs) || (n.cat === 'test' && !f.tests) || (!f.priv && isPrivate(n))) continue;
    out.push(n);
  }
  return out;
}

function makeGroups(nodes) {
  const groups = new Map();
  const put = (key, n) => { if (!groups.has(key)) groups.set(key, []); groups.get(key).push(n); };
  if (S.mode === 'folder') {
    for (const n of nodes) put('d:' + dirOf(n.file_path), n);
  } else {
    const byC = new Map();
    for (const n of nodes) {
      // No community yet (index interrupted or still running): folder bucket, never one fake community.
      if (n.community_id == null) { put('m:' + dirOf(n.file_path), n); continue; }
      const c = n.community_id; if (!byC.has(c)) byC.set(c, []); byC.get(c).push(n);
    }
    for (const [c, members] of byC) {
      if (members.length >= L.MIN_COMMUNITY) for (const n of members) put('c:' + c, n);
      else for (const n of members) put('m:' + dirOf(n.file_path), n); // tiny communities -> folder bucket
    }
  }
  const list = [];
  for (const [key, members] of groups) {
    members.sort((a, b) => a.file_path.localeCompare(b.file_path) || (a.start_line || 0) - (b.start_line || 0));
    const dirs = new Map(), files = new Set();
    for (const n of members) { dirs.set(dirOf(n.file_path), (dirs.get(dirOf(n.file_path)) || 0) + 1); files.add(n.file_path); }
    const topDir = [...dirs].sort((a, b) => b[1] - a[1])[0][0];
    const hub = members.reduce((a, b) => (usedBy(b.id) > usedBy(a.id) ? b : a));
    let title, sub;
    if (key.startsWith('c:')) { title = `${hub.name}`; sub = `comunidade · ${topDir}`; }
    else if (key.startsWith('m:')) { title = topDir; sub = 'símbolos pouco conectados'; }
    else { title = topDir; sub = 'pasta'; }
    sub += ` · ${files.size} arq · ${members.length} símbolos`;
    list.push({ key, title, sub, members, cat: members[0].cat });
  }
  const catRank = { code: 0, test: 1, doc: 2 };
  list.sort((a, b) => catRank[a.cat] - catRank[b.cat] || (S.mode === 'folder' ? a.title.localeCompare(b.title) : b.members.length - a.members.length));
  return list;
}

function memoryGroup() {
  const showMem = $('f-mem').checked, showHist = $('f-hist').checked;
  const members = S.data.memories.filter((m) => (m.status === 'superseded' ? showHist : showMem)).map((m) => S.nodes.get(m.id));
  return members.length ? { key: 'mem', title: 'Memórias do projeto', sub: `${members.length} registros`, members, memory: true } : null;
}

function computeLayout() {
  const groups = makeGroups(visibleNodes());
  const mg = memoryGroup(); if (mg) groups.unshift(mg);
  // rows inside each group (file header whenever the file changes)
  for (const g of groups) {
    g.rows = []; let lastFile = null; const depthOf = new Map();
    for (const n of g.members) {
      if (!g.memory && n.file_path !== lastFile) {
        lastFile = n.file_path;
        const fid = `${S.data.branch}:${n.file_path}::<file>`;
        g.rows.push({ id: S.nodes.has(fid) ? fid : 'file:' + n.file_path, file: true, label: n.file_path, h: L.HEAD });
      }
      let depth = 0;
      const sym = n.id.split('::').slice(1).join('::');
      if (sym.includes('.')) { const pid = n.id.slice(0, n.id.length - sym.length) + sym.slice(0, sym.lastIndexOf('.')); if (depthOf.has(pid)) depth = depthOf.get(pid) + 1; }
      depthOf.set(n.id, depth);
      g.rows.push({ id: n.id, node: n, depth, h: L.ROW });
    }
    g.h = L.TITLE + g.rows.reduce((s, r) => s + r.h, 0) + L.PAD;
  }
  // masonry packing: K columns targeting a ~16:10 canvas, each group goes to the shortest column
  const total = groups.reduce((s, g) => s + g.h + L.GAP_Y, 0);
  const K = clamp(Math.round(Math.sqrt((1.6 * total) / (L.W + L.GAP_X))), 1, Math.max(1, groups.length));
  const colH = new Array(K).fill(L.MARGIN);
  const rowById = new Map();
  for (const g of groups) {
    const c = colH.indexOf(Math.min(...colH));
    g.x = L.MARGIN + c * (L.W + L.GAP_X); g.y = colH[c];
    let y = g.y + L.TITLE;
    for (const r of g.rows) { r.x = g.x; r.y = y; y += r.h; rowById.set(r.id, r); }
    colH[c] += g.h + L.GAP_Y;
  }
  return { groups, rowById, width: L.MARGIN * 2 + K * L.W + (K - 1) * L.GAP_X, height: Math.max(...colH) + L.MARGIN };
}

// ---------- rendering ----------
function trunc(s, px) { const max = Math.floor(px / 6.7); return s.length > max ? s.slice(0, max - 1) + '…' : s; }

function rowSVG(r) {
  const id = esc(r.id);
  if (r.file) {
    return `<g class="row file" data-id="${id}" transform="translate(${r.x},${r.y})"><rect class="row-bg" width="${L.W}" height="${r.h}"/>` +
      `<text class="row-label" x="8" y="13">${esc(trunc(r.label, L.W - 16))}</text>` +
      (S.alerts.has(r.id) ? `<rect class="alert-bar" width="3" height="${r.h}"/>` : '') + '</g>';
  }
  const n = r.node, mem = n.layer === 'memory';
  const [letter, , kcls] = mem ? [(MEM_KIND[n.kind] || ['?'])[0], '', 'k-mem'] : (KIND[n.kind] || ['?', n.kind, 'k-fn']);
  const bx = 8 + r.depth * L.INDENT, lx = bx + 22, count = mem ? 0 : usedBy(n.id);
  return `<g class="row ${kcls}${mem ? ' st-' + esc(n.status) : ''}" data-id="${id}" transform="translate(${r.x},${r.y})">` +
    `<rect class="row-bg" width="${L.W}" height="${r.h}"/>` +
    `<rect class="b-rect" x="${bx}" y="4" width="16" height="12" rx="3"/><text class="b-text" x="${bx + 8}" y="13.5" text-anchor="middle">${esc(letter)}</text>` +
    `<text class="row-label" x="${lx}" y="14">${esc(trunc(n.name, L.W - lx - 40))}</text>` +
    (count ? `<text class="row-count" x="${L.W - 8}" y="14" text-anchor="end">${count}</text>` : '') +
    (!mem && hasMemory(n.id) ? `<circle class="mem-dot" cx="${L.W - 32}" cy="10" r="3.5"/>` : '') +
    (S.alerts.has(n.id) ? `<rect class="alert-bar" width="3" height="${r.h}"/>` : '') + '</g>';
}

function render() {
  S.layout = computeLayout();
  let boxes = '', rows = '';
  for (const g of S.layout.groups) {
    boxes += `<rect class="box" x="${g.x - 1}" y="${g.y}" width="${L.W + 2}" height="${g.h}" rx="10"/>` +
      `<text class="box-title" x="${g.x + 12}" y="${g.y + 20}">${esc(trunc(g.title, L.W - 24))}</text>` +
      `<text class="box-sub" x="${g.x + 12}" y="${g.y + 36}">${esc(trunc(g.sub, L.W - 24))}</text>`;
    for (const r of g.rows) rows += rowSVG(r);
  }
  $('l-boxes').innerHTML = boxes; $('l-rows').innerHTML = rows;
  S.rowEls = new Map(); for (const el of $('l-rows').children) S.rowEls.set(el.dataset.id, el);
  drawAllEdges(); applyFocus(); applySearch(); applyImpact();
  const nc = S.layout.groups.filter((g) => g.key.startsWith('c:')).length;
  const noComm = S.layout.groups.reduce((t, g) => t + (g.memory ? 0 : g.members.filter((n) => n.community_id == null).length), 0);
  const note = $('group-note');
  note.className = S.mode === 'community' && noComm ? 'note trunc' : 'note';
  note.textContent = S.mode !== 'community'
    ? 'Um bloco por pasta, arquivos em ordem alfabética.'
    : noComm
      ? `${noComm} símbolos ainda sem comunidade: a última indexação não terminou ou ainda está rodando. Eles aparecem reunidos por pasta; rode "cognoia index" e recarregue.`
      : `${nc} comunidades exibidas. Comunidades com menos de ${L.MIN_COMMUNITY} símbolos são reunidas por pasta.`;
}

function edgePath(a, b) {
  const ya = a.y + a.h / 2, yb = b.y + b.h / 2;
  if (Math.abs(a.x - b.x) < 1) {
    const xr = a.x + L.W, off = 16 + Math.min(L.GAP_X - 20, Math.abs(yb - ya) * 0.1);
    return `M${xr},${ya} C${xr + off},${ya} ${xr + off},${yb} ${xr + 4},${yb}`;
  }
  const dir = b.x > a.x ? 1 : -1;
  const x1 = dir > 0 ? a.x + L.W : a.x, x2 = dir > 0 ? b.x - 4 : b.x + L.W + 4, c = Math.max(40, Math.abs(x2 - x1) * 0.45);
  return `M${x1},${ya} C${x1 + c * dir},${ya} ${x2 - c * dir},${yb} ${x2},${yb}`;
}
function edgeSVG(e, cls) {
  const a = S.layout.rowById.get(e.src), b = S.layout.rowById.get(e.dst);
  if (!a || !b || a === b || !S.edgeTypes.has(edgeKey(e.type))) return '';
  const ec = EDGE[edgeKey(e.type)][2];
  return `<path class="edge ${ec} ${cls}" d="${edgePath(a, b)}" marker-end="url(#ar-${ec})"/>`;
}
function drawAllEdges() {
  $('l-edges-all').innerHTML = S.edgeMode === 'all' ? S.allEdges.map((e) => edgeSVG(e, '')).join('') : '';
}

// ---------- focus / hover ----------
function applyFocus() {
  const id = S.hover || S.selected;
  for (const el of $('l-rows').querySelectorAll('.hl')) el.classList.remove('hl', 'hl-main');
  for (const el of $('l-rows').querySelectorAll('.sel')) el.classList.remove('sel');
  if (S.selected) S.rowEls.get(S.selected)?.classList.add('sel');
  const layer = $('l-edges-hl');
  if (!id || !S.layout.rowById.has(id)) { layer.innerHTML = ''; svg.classList.remove('focus'); return; }
  svg.classList.add('focus');
  let html = '';
  const mark = (x) => S.rowEls.get(x)?.classList.add('hl');
  mark(id); S.rowEls.get(id)?.classList.add('hl-main');
  for (const e of S.out.get(id) || []) { const p = edgeSVG(e, 'out'); if (p) { html += p; mark(e.dst); } }
  for (const e of S.inn.get(id) || []) { const p = edgeSVG(e, 'in'); if (p) { html += p; mark(e.src); } }
  layer.innerHTML = html;
}

function neighborsByType(id, dir) {
  const map = new Map();
  for (const e of (dir === 'out' ? S.out : S.inn).get(id) || []) {
    const k = edgeKey(e.type); const other = dir === 'out' ? e.dst : e.src;
    if (!map.has(k)) map.set(k, []); map.get(k).push(other);
  }
  return map;
}
const nodeName = (id) => { const n = S.nodes.get(id); return n ? n.name : (id.startsWith('file:') ? base(id.slice(5)) : id.split('::').pop()); };

function describe(id, full) {
  const n = S.nodes.get(id);
  const fileOnly = !n || n.kind === 'file';
  let h = '';
  if (n && n.layer === 'memory') {
    const [, kl] = MEM_KIND[n.kind] || ['', n.kind];
    h += `<div class="tt-title"><span class="badge k-mem">${esc((MEM_KIND[n.kind] || ['?'])[0])}</span>${esc(n.title)}</div>`;
    h += `<div class="tt-loc">${esc(kl)} · ${esc(MEM_STATUS[n.status] || n.status)} · v${n.version} · ${esc((n.created_at || '').slice(0, 10))}${n.topic_key ? ` · tópico <code>${esc(n.topic_key)}</code>` : ''}</div>`;
    h += `<div class="${full ? 'body' : 'tt-sig'}">${esc(full ? n.body : n.body.slice(0, 260))}</div>`;
    const anchors = n.links || [];
    if (anchors.length) {
      h += full ? '<h4>Ancorada em</h4>' : '<div class="tt-rel"><b>Ancorada em:</b></div>';
      for (const l of anchors) {
        const ok = S.nodes.has(l.target_id);
        h += `<div class="${full && ok ? 'link' : 'tt-rel'}" ${ok ? `data-goto="${esc(l.target_id)}"` : ''}>${esc(nodeName(l.target_id))} <span>${ok ? '' : '⚠ não encontrada no grafo atual (outra branch?)'}</span></div>`;
      }
    }
    return h;
  }
  const path = n ? n.file_path : id.slice(5);
  const [letter, kl, kc] = fileOnly ? ['', 'Arquivo', 'k-file'] : (KIND[n.kind] || ['?', n.kind, 'k-fn']);
  h += `<div class="tt-title">${letter ? `<span class="badge ${kc}">${esc(letter)}</span>` : ''}${esc(fileOnly ? path : n.name)}</div>`;
  h += `<div class="tt-loc">${esc(kl)} · ${esc(path)}${!fileOnly && n.start_line ? `:${n.start_line}–${n.end_line}` : ''}${!fileOnly && n.community_id != null ? ` · comunidade ${n.community_id}` : ''}</div>`;
  if (!fileOnly && n.signature && n.signature !== n.name) h += `<div class="tt-sig mono">${esc(full ? n.signature : n.signature.slice(0, 220))}</div>`;
  for (const [dir, idx] of [['out', 0], ['in', 1]]) {
    for (const [type, ids] of neighborsByType(id, dir)) {
      const label = EDGE[type][idx];
      if (full) {
        h += `<h4>${esc(label)} (${ids.length})</h4>` + ids.map((x) => `<div class="link" data-goto="${esc(x)}"><span>${esc(nodeName(x))}</span><small>${esc(base(S.nodes.get(x)?.file_path || ''))}</small></div>`).join('');
      } else {
        const shown = ids.slice(0, 4).map(nodeName).map(esc).join(', ');
        h += `<div class="tt-rel"><b>${esc(label)} ${ids.length}:</b> <span>${shown}${ids.length > 4 ? ` +${ids.length - 4}` : ''}</span></div>`;
      }
    }
  }
  for (const a of S.alerts.get(id) || []) h += `<div class="tt-alert">⚠ ${esc(a.text)}</div>`;
  for (const e of S.inn.get(id) || []) {
    const m = S.nodes.get(e.src);
    if (m?.layer === 'memory') h += full ? `<h4>Memória (${esc(MEM_STATUS[m.status] || m.status)})</h4><div class="link" data-goto="${esc(m.id)}">${esc(m.title)}</div><div class="body">${esc(m.body)}</div>` : `<div class="tt-mem">● Memória: ${esc(m.title)}</div>`;
  }
  return h;
}

const tip = $('tooltip');
function showTip(id, ev) {
  tip.innerHTML = describe(id, false) + '<div class="tt-foot">Clique para fixar e ver tudo</div>';
  tip.hidden = false; moveTip(ev);
}
function moveTip(ev) {
  const r = $('stage').getBoundingClientRect();
  let x = ev.clientX - r.left + 16, y = ev.clientY - r.top + 16;
  if (x + tip.offsetWidth > r.width - 8) x = ev.clientX - r.left - tip.offsetWidth - 16;
  if (y + tip.offsetHeight > r.height - 8) y = Math.max(8, r.height - tip.offsetHeight - 8);
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}

function select(id) {
  S.selected = id; applyFocus();
  if (!id) { $('details').hidden = true; return; }
  $('d-body').innerHTML = describe(id, true).replace('class="tt-title"', 'class="tt-title" style="font-size:16px"');
  $('details').hidden = false;
}
function goTo(id) {
  const n = S.nodes.get(id);
  if (n && n.layer === 'code') {
    if (n.cat === 'doc') $('f-docs').checked = true;
    if (n.cat === 'test') $('f-tests').checked = true;
    if (isPrivate(n)) $('f-priv').checked = true;
  } else if (n && n.layer === 'memory') { $(n.status === 'superseded' ? 'f-hist' : 'f-mem').checked = true; }
  if (!S.layout.rowById.has(id)) render();
  const r = S.layout.rowById.get(id);
  if (!r) return;
  const box = svg.getBoundingClientRect(); const k = Math.max(S.cam.k, 1);
  S.cam = { k, x: box.width / 2 - (r.x + L.W / 2) * k, y: box.height / 2 - (r.y + r.h / 2) * k };
  applyCam(); select(id);
}

// ---------- camera ----------
function applyCam() { viewport.setAttribute('transform', `translate(${S.cam.x},${S.cam.y}) scale(${S.cam.k})`); }
function fit() {
  const b = svg.getBoundingClientRect(), lay = S.layout;
  const k = clamp(Math.min(b.width / lay.width, b.height / lay.height), 0.08, 1.2);
  S.cam = { k, x: (b.width - lay.width * k) / 2, y: Math.max(0, (b.height - lay.height * k) / 2) };
  applyCam();
}
function zoomAt(mx, my, factor) {
  const k2 = clamp(S.cam.k * factor, 0.08, 3);
  S.cam.x = mx - (mx - S.cam.x) * (k2 / S.cam.k); S.cam.y = my - (my - S.cam.y) * (k2 / S.cam.k); S.cam.k = k2; applyCam();
}

// ---------- search ----------
// Fuzzy search (ADR-062): every word of the query must match somewhere (AND); names rank above
// paths and bodies. A word matches a name exactly, by prefix, at a word start (camelCase, snake_case,
// dots), inside it, by initials ("ggc" → get_git_context) or as a compact subsequence ("idxrepo").
function searchKey(n) {
  if (n._sk) return n._sk;
  const name = String(n.name || '');
  const words = name.replace(/([a-z0-9])([A-Z])/g, '$1 $2').toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  return (n._sk = { name: name.toLowerCase(), words, initials: words.map((w) => w[0]).join(''),
    path: String(n.file_path || '').toLowerCase(), body: String(n.body || '').toLowerCase() });
}
function subseqSpan(t, s) {  // length of the shortest-from-left span of s holding t in order, or 0
  let i = 0, start = -1;
  for (let j = 0; j < s.length && i < t.length; j++) if (s[j] === t[i]) { if (start < 0) start = j; i++; if (i === t.length) return j - start + 1; }
  return 0;
}
function tokenScore(t, k) {
  if (k.name === t) return 100;
  if (k.name.startsWith(t)) return 85;
  if (k.words.some((w) => w.startsWith(t))) return 70;
  if (k.name.includes(t)) return 55;
  if (t.length >= 2 && k.initials.startsWith(t)) return 50;
  if (t.length >= 3) { const span = subseqSpan(t, k.name); if (span && span <= t.length * 2.5) return 40 - Math.min(20, span - t.length); }
  if (k.path.includes(t)) return 20;
  if (k.body.includes(t)) return 8;
  return 0;
}
function fuzzyScore(tokens, n) {
  const k = searchKey(n);
  let total = 0;
  for (const t of tokens) { const s = tokenScore(t, k); if (!s) return 0; total += s; }
  return total;
}
function applySearch() {
  const q = S.query.trim();
  for (const el of $('l-rows').querySelectorAll('.match')) el.classList.remove('match');
  svg.classList.toggle('searching', !!q);
  const res = $('search-results');
  if (!q) { res.innerHTML = ''; return; }
  const tokens = q.split(/\s+/);
  const hits = [];
  for (const n of S.nodes.values()) {
    if (n.kind === 'file') continue;
    const sc = fuzzyScore(tokens, n);
    if (sc) hits.push([sc, n]);
  }
  hits.sort((a, b) => b[0] - a[0] || a[1].name.length - b[1].name.length || (a[1].name < b[1].name ? -1 : 1));
  for (const [, n] of hits) S.rowEls.get(n.id)?.classList.add('match');
  res.innerHTML = hits.slice(0, 40).map(([, n]) => {
    const [l, , c] = n.layer === 'memory' ? [(MEM_KIND[n.kind] || ['?'])[0], '', 'k-mem'] : (KIND[n.kind] || ['?', '', 'k-fn']);
    return `<div class="res" data-goto="${esc(n.id)}"><span class="badge ${c}">${esc(l)}</span>${esc(n.name)}<small>${esc(base(n.file_path || ''))}</small></div>`;
  }).join('') + (hits.length > 40 ? `<div class="note">+${hits.length - 40} resultados</div>` : '') + (hits.length ? '' : '<div class="note">Nada encontrado.</div>');
  S.firstHit = hits[0]?.[1].id;
}

// ---------- diff impact (ADR-059) ----------
function applyImpact() {
  for (const el of $('l-rows').querySelectorAll('[data-imp]')) el.removeAttribute('data-imp');
  svg.classList.toggle('impact', !!S.impact);
  if (S.impact) for (const [id, d] of S.impact) S.rowEls.get(id)?.setAttribute('data-imp', d);
}
function impactItem(x) {
  const via = x.via ? ` · ${x.edge_type === 'CALLS' ? 'chama' : x.edge_type === 'IMPORTS' ? 'importa' : x.edge_type.toLowerCase()} ${esc(nodeName(x.via))}` : '';
  const off = S.nodes.has(x.id) ? '' : ' title="fora do recorte exibido"';
  return `<div class="h-item d${x.depth}" data-goto="${esc(x.id)}"${off}><b>${esc(x.name)}</b><small>${esc(x.kind)} · ${esc(base(x.file_path))}:${x.start_line ?? ''}${via}${x.test ? ' · teste' : ''}</small></div>`;
}
async function runImpact() {
  const ref = $('impact-base').value.trim() || 'HEAD';
  $('impact').innerHTML = '<div class="note">Calculando…</div>';
  let r;
  try { r = await (await fetch('/api/impact?base=' + encodeURIComponent(ref))).json(); } catch { r = { available: false, reason: 'o servidor não respondeu' }; }
  $('impact-clear').hidden = false;
  if (!r.available) { S.impact = null; applyImpact(); $('impact').innerHTML = `<div class="note">Sem resultado: ${esc(r.reason)}.</div>`; return; }
  S.impact = new Map([...r.changed, ...r.impacted].map((x) => [x.id, x.depth]));
  applyImpact();
  const c = r.counts, more = (n, shown) => (n > shown ? `<div class="note">+${n - shown} não listados</div>` : '');
  let h = `<div class="note">Contra <b>${esc(r.base)}</b>: ${c.files} arquivos mudados, ${c.changed} símbolos alterados, ${c.impacted} afetados (${c.tests} em testes).</div>`;
  if (r.unindexed_files.length) h += `<div class="note trunc">Fora do grafo (rode <code>cognoia index</code>): ${r.unindexed_files.slice(0, 5).map(esc).join(', ')}</div>`;
  const code = (xs) => xs.filter((x) => x.kind !== 'file' && x.kind !== 'doc_section');
  const changed = code(r.changed);
  if (changed.length) h += `<div class="imp-head">Alterados (${changed.length})</div>` + changed.slice(0, 25).map(impactItem).join('') + more(changed.length, 25);
  for (const d of [1, 2, 3, 4, 5, 6]) {
    const xs = r.impacted.filter((x) => x.depth === d);
    if (!xs.length) continue;
    h += `<div class="imp-head">${d === 1 ? 'Usam diretamente' : `A ${d} passos`} (${xs.length})</div>` + xs.slice(0, 25).map(impactItem).join('') + more(xs.length, 25);
  }
  if (!changed.length && !r.impacted.length) h += '<div class="note">Nenhum símbolo de código alterado.</div>';
  $('impact').innerHTML = h;
}
$('impact-run').onclick = runImpact;
$('impact-base').addEventListener('keydown', (e) => { if (e.key === 'Enter') runImpact(); });
$('impact-clear').onclick = () => { S.impact = null; applyImpact(); $('impact').innerHTML = ''; $('impact-clear').hidden = true; };
if (EMBEDDED_DATA) $('impact-sec').hidden = true;

// ---------- guided tour (ADR-061) ----------
const TOUR = { steps: [], i: -1 };
function showTourStep(i) {
  const n = TOUR.steps.length; if (!n) return;
  TOUR.i = clamp(i, 0, n - 1);
  const st = TOUR.steps[TOUR.i];
  const why = { entry: 'Ponto de entrada', community: 'Centro de grupo', hub: 'Muito usado', table: 'Tabela' }[st.why] || '';
  $('tour').innerHTML = `<div class="tour-card"><div class="t-step">Passo ${TOUR.i + 1} de ${n} · ${esc(why)} · ${esc(st.role_label)}</div>` +
    `<div class="t-name">${esc(st.name)}</div><div class="t-loc">${esc(st.file_path)}:${st.start_line ?? ''}</div>` +
    `<p>${esc(st.reason)}</p>` + (st.file_summary ? `<p class="note">Arquivo: ${esc(st.file_summary)}</p>` : '') + '</div>' +
    '<div class="tour-list">' + TOUR.steps.map((x, k) =>
      `<div class="res${k === TOUR.i ? ' on' : ''}" data-tour="${k}"><span class="lg-num">${k + 1}</span>${esc(x.name)}<small>${esc(base(x.file_path))}</small></div>`).join('') + '</div>';
  $('tour-prev').disabled = TOUR.i === 0; $('tour-next').disabled = TOUR.i === n - 1;
  openNode(st.id, st.file_path);
}
async function startTour() {
  $('tour').innerHTML = '<div class="note">Montando o tour…</div>';
  try { TOUR.steps = (await (await fetch('/api/tour')).json()).steps || []; } catch { TOUR.steps = []; }
  if (!TOUR.steps.length) { $('tour').innerHTML = '<div class="note">Sem símbolos para o tour: rode <code>cognoia index</code>.</div>'; return; }
  $('tour-start').hidden = true; $('tour-prev').hidden = false; $('tour-next').hidden = false;
  showTourStep(0);
}
$('tour-start').onclick = startTour;
$('tour-prev').onclick = () => showTourStep(TOUR.i - 1);
$('tour-next').onclick = () => showTourStep(TOUR.i + 1);
$('tour').addEventListener('click', (e) => { const r = e.target.closest('[data-tour]'); if (r) showTourStep(+r.dataset.tour); });
if (EMBEDDED_DATA) $('tour-sec').hidden = true;

// ---------- sidebar ----------
function renderSidebar() {
  const D = S.data, st = D.stats || {};
  $('branch').textContent = 'branch ' + D.branch;
  const T = D.truncated, N = D.needs_scope, fmtN = (v) => v.toLocaleString('pt-BR');
  const toMap = ' <a href="#mapa" data-to-map>Escolha uma parte no Mapa</a>.';
  let note = '';
  if (N) note = `Projeto grande demais para desenhar de uma vez (${fmtN(N.total_symbols)} símbolos).` + toMap;
  else if (D.scope) note = `Mostrando só <b>${esc(D.scope)}</b>` + (T ? `: ${fmtN(T.shown_symbols)} de ${fmtN(T.total_symbols)} símbolos (os com memórias e os mais conectados).` : '.')
    + ` <a href="/#mapa:${encodeURIComponent(D.scope)}">Voltar ao mapa</a> · <a href="/">projeto inteiro</a>`;
  else if (T) note = `Projeto grande: mostrando ${fmtN(T.shown_symbols)} de ${fmtN(T.total_symbols)} símbolos (os com memórias e os mais conectados). Para o resto, use a busca do agente (/cg) ou o Mapa.`;
  $('trunc-note').hidden = !note;
  $('trunc-note').innerHTML = note;
  const alerts = [...S.alerts.values()].filter((a) => a.some((x) => x.level === 'high')).length;
  $('chips').innerHTML = [[st.files, 'arquivos'], [st.nodes, 'símbolos'], [st.edges, 'conexões'], [st.memories_active, 'memórias'], [alerts, 'alertas']]
    .map(([v, l]) => `<span><b>${v ?? 0}</b>${l}${l === 'símbolos' ? QM('symbol') : ''}</span>`).join('');
  const cnt = (cat) => D.nodes.filter((n) => n.kind !== 'file' && fileCategory(n.file_path) === cat).length;
  $('n-docs').textContent = cnt('doc'); $('n-tests').textContent = cnt('test');
  $('n-mem').textContent = D.memories.filter((m) => m.status !== 'superseded').length;
  $('n-hist').textContent = D.memories.filter((m) => m.status === 'superseded').length;
  $('f-docs').checked = cnt('doc') <= 30; // many doc sections clutter the map; opt-in

  const used = [...S.edgeTypes].filter((t) => EDGE[t]);
  $('edge-types').innerHTML = used.map((t) => `<label class="etype"><input type="checkbox" data-etype="${t}" checked /><span class="swatch" style="background:var(--${EDGE[t][2]})"></span>${esc(EDGE[t][3])}</label>`).join('');
  $('defs').innerHTML = ['e-calls', 'e-imports', 'e-queries', 'e-docs', 'e-inherits', 'e-mem'].map((c) =>
    `<marker id="ar-${c}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path class="arrow ${c}" d="M0,1 L10,5 L0,9 z"/></marker>`).join('');

  const G = S.diag || {}; let h = '';
  for (const c of G.circular_dependencies || []) {
    const names = (c.nodes || []).map((x) => x.name);
    h += `<div class="h-item high" data-goto="${esc(c.cycle[0])}"><b>Ciclo de ${c.kind === 'import_cycle' ? 'imports' : 'dependência'}</b><small>${esc(names.join(' → '))}</small></div>`;
  }
  for (const c of (G.chokepoints || []).slice(0, 3)) h += `<div class="h-item high" data-goto="${esc(c.id)}"><b>Ponto crítico: ${esc(c.name)}</b><small>usado por ${c.in_degree}, usa ${c.out_degree} · ${esc(base(c.file_path))}</small></div>`;
  for (const c of (G.coupling_hubs?.high_fan_in || []).slice(0, 3)) h += `<div class="h-item" data-goto="${esc(c.id)}"><b>Muito usado: ${esc(c.name)}</b><small>${c.in_degree} dependentes · ${esc(base(c.file_path))}</small></div>`;
  for (const c of (G.coupling_hubs?.high_fan_out || []).slice(0, 3)) h += `<div class="h-item" data-goto="${esc(c.id)}"><b>Depende de muitos: ${esc(c.name)}</b><small>usa ${c.out_degree} símbolos · ${esc(base(c.file_path))}</small></div>`;
  const unused = G.unused_symbols || [];
  if (unused.length) {
    h += `<div class="h-item"><b>Possivelmente sem uso: ${unused.length}</b><small>funções/classes que nada no projeto parece usar</small></div>`;
    for (const c of unused.slice(0, 8)) h += `<div class="h-item" data-goto="${esc(c.id)}"><b>${esc(c.name)}</b><small>${esc(c.kind)} · ${esc(base(c.file_path))}:${c.start_line}</small></div>`;
  }
  $('health').innerHTML = h || '<div class="note">Nenhum alerta estrutural.</div>';

  const t = D.telemetry || {};
  $('telemetry').innerHTML = `${t.events || 0} eventos · ${t.tokens_delivered || 0} tokens injetados · ~${t.estimated_tokens_saved || 0} economizados (${t.estimated_savings_pct || 0}%)<br>recalls descartados por baixa confiança: ${t.gated_skips || 0} · redirecionamentos do guard: ${t.guard_redirects || 0}`;
  if (EMBEDDED_DATA) $('btn-svg').hidden = true;
}

// ---------- events ----------
let drag = null;
svg.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, cx: S.cam.x, cy: S.cam.y, moved: false }; });
window.addEventListener('pointermove', (e) => {
  if (drag) {
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (!drag.moved && Math.hypot(dx, dy) > 4) { drag.moved = true; svg.classList.add('panning'); tip.hidden = true; }
    if (drag.moved) { S.cam.x = drag.cx + dx; S.cam.y = drag.cy + dy; applyCam(); return; }
  }
  if (!tip.hidden) moveTip(e);
});
window.addEventListener('pointerup', (e) => {
  if (drag && !drag.moved && e.target.closest && svg.contains(e.target)) {
    const row = e.target.closest('.row');
    select(row ? (S.selected === row.dataset.id ? null : row.dataset.id) : null);
  }
  drag = null; svg.classList.remove('panning');
});
svg.addEventListener('mouseover', (e) => {
  if (drag?.moved) return;
  const row = e.target.closest('.row'); const id = row ? row.dataset.id : null;
  if (id === S.hover) return;
  S.hover = id; applyFocus();
  if (id) showTip(id, e); else tip.hidden = true;
});
svg.addEventListener('mouseleave', () => { S.hover = null; tip.hidden = true; applyFocus(); });
svg.addEventListener('wheel', (e) => {
  e.preventDefault(); const b = svg.getBoundingClientRect();
  zoomAt(e.clientX - b.left, e.clientY - b.top, Math.exp(-e.deltaY * 0.0015));
}, { passive: false });
const zoomCenter = (f) => { const b = svg.getBoundingClientRect(); zoomAt(b.width / 2, b.height / 2, f); };
$('z-in').onclick = () => zoomCenter(1.25); $('z-out').onclick = () => zoomCenter(0.8); $('z-fit').onclick = fit;
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') { select(null); $('search').value = ''; S.query = ''; applySearch(); } });
document.addEventListener('click', (e) => { const g = e.target.closest('[data-goto]'); if (g) goTo(g.dataset.goto); });
$('d-close').onclick = () => select(null);
$('search').addEventListener('input', (e) => { S.query = e.target.value.trim().toLowerCase(); applySearch(); });
$('search').addEventListener('keydown', (e) => { if (e.key === 'Enter' && S.firstHit) goTo(S.firstHit); });
for (const id of ['f-docs', 'f-tests', 'f-priv', 'f-mem', 'f-hist']) $(id).addEventListener('change', () => { render(); fit(); });
for (const r of document.querySelectorAll('input[name="emode"]')) r.addEventListener('change', (e) => { S.edgeMode = e.target.value; drawAllEdges(); });
$('edge-types').addEventListener('change', (e) => {
  const t = e.target.dataset.etype; if (!t) return;
  e.target.checked ? S.edgeTypes.add(t) : S.edgeTypes.delete(t); drawAllEdges(); applyFocus();
});
$('group-mode').addEventListener('click', (e) => {
  const m = e.target.dataset.mode; if (!m || m === S.mode) return;
  S.mode = m; for (const b of $('group-mode').children) b.classList.toggle('on', b.dataset.mode === m);
  render(); fit();
});
window.addEventListener('resize', () => {});

// ---------- API for the architecture tab (arch.js) ----------
function searchFor(q) { $('search').value = q; S.query = q.toLowerCase(); applySearch(); }
function openPath(path) {
  if (!S.layout) return;
  const fid = `${S.data.branch}:${path}::<file>`;
  if (S.nodes.has(fid)) { goTo(fid); if (S.layout.rowById.has(fid)) return; }
  const first = [...S.nodes.values()]
    .filter((n) => n.layer === 'code' && n.kind !== 'file' && n.file_path === path)
    .sort((a, b) => (a.start_line || 0) - (b.start_line || 0))[0];
  if (first) { goTo(first.id); if (S.layout.rowById.has(first.id)) return; }
  searchFor(path); // not in the shown subset (large repo): leave it in the search box
}
function openNode(id, path) {
  if (!S.layout) return;
  if (S.nodes.has(id)) { goTo(id); if (S.layout.rowById.has(id)) return; }
  openPath(path);
}
window.CognoiaViewer = { openPath, openNode, searchFor, fit: () => S.layout && fit(), select };

// ---------- presence: lets `cognoia view` stop when the last tab closes ----------
if (!EMBEDDED_DATA) {
  const tab = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const ping = () => fetch('/api/ping?tab=' + tab, { cache: 'no-store' }).catch(() => {});
  ping();
  setInterval(ping, 3000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) ping(); });
  window.addEventListener('pagehide', () => navigator.sendBeacon('/api/bye?tab=' + tab));
}

// ---------- boot ----------
(async () => {
  const params = new URLSearchParams(location.search), scope = params.get('path') || '';
  S.data = EMBEDDED_DATA || await (await fetch('/api/graph' + (scope ? '?path=' + encodeURIComponent(scope) : ''))).json();
  // a huge repository sends no symbols (needs_scope): the diagnostics would scan all of them
  try { S.diag = EMBEDDED_DIAG || (S.data.needs_scope ? {} : await (await fetch('/api/diagnostics')).json()); } catch { S.diag = {}; }
  buildIndex(); renderSidebar(); render(); fit();
  if (params.get('node')) openNode(params.get('node'), scope);
})();
})();

// ---------- theme: auto (system) -> light -> dark ----------
(function () {
  const btn = document.getElementById('btn-theme');
  if (!btn) return;
  const LABEL = { auto: '◐ Auto', light: '☀ Claro', dark: '☾ Escuro' };
  const NEXT = { auto: 'light', light: 'dark', dark: 'auto' };
  const media = matchMedia('(prefers-color-scheme: dark)');
  let choice = 'auto';
  try { choice = localStorage.getItem('cognoia-theme') || 'auto'; } catch (e) { /* storage blocked */ }
  if (!LABEL[choice]) choice = 'auto';
  const apply = () => {
    const dark = choice === 'dark' || (choice === 'auto' && media.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
    btn.textContent = LABEL[choice];
  };
  btn.addEventListener('click', () => {
    choice = NEXT[choice];
    try { localStorage.setItem('cognoia-theme', choice); } catch (e) { /* storage blocked */ }
    apply();
  });
  media.addEventListener('change', () => { if (choice === 'auto') apply(); });
  apply();
})();

// ---------- "?" help bubbles ----------
// Short explanations of the less obvious terms. Markup: <span class="qm" data-help="key"></span>.
const HELP = {
  impact: 'Mostra o que as suas mudanças ainda não commitadas podem afetar. O Cognoia compara o código atual (arquivos novos incluídos) com o commit indicado, normalmente <code>HEAD</code>, e marca:' +
    '<ul><li><b>Em vermelho</b>: símbolos cujas linhas mudaram.</li>' +
    '<li><b>Em âmbar</b>: quem depende deles, por chamada, import, herança ou leitura de tabela, até 3 passos. Quanto mais fraco, mais longe.</li></ul>' +
    'Use antes de um commit para saber o que testar, ou com <code>main</code> para revisar uma branch inteira. As ligações deduzidas pelo nome também contam, então a lista pode ter alguns falsos positivos. Mesma coisa no terminal: <code>cognoia impact</code>.',
  map: '<b>Mapa</b> mostra o projeto por pastas, para repositórios grandes demais para o grafo inteiro. Cada caixa é uma pasta ou arquivo; <b>a área cresce com o número de símbolos</b> e a cor indica o tipo de conteúdo que predomina.' +
    '<ul><li><b>Clique numa pasta</b> para entrar nela; o caminho no topo (ou Backspace) volta.</li>' +
    '<li><b>Passe o mouse ou clique</b> numa caixa para ver as ligações dela com as outras: a espessura é o número de chamadas, imports e heranças entre as duas.</li>' +
    '<li><b>Ligações principais</b> mostra, apagadas, as 30 mais fortes do nível.</li>' +
    '<li><b>Abrir no grafo</b> carrega só aquela pasta no grafo detalhado, rápido mesmo num projeto enorme.</li></ul>' +
    'Pastas pequenas demais para caber são reunidas em “(outros)”. O mapa abre sozinho quando o projeto passa de alguns milhares de símbolos; em projetos pequenos o grafo continua sendo a primeira aba.',
  mapuses: '<b>Usa</b>: para onde esta pasta ou arquivo aponta (chamadas, imports e heranças que saem daqui). <b>Usado por</b>: quem aponta para cá. O número é a quantidade de ligações entre os dois.' +
    ' Muitas ligações saindo indicam dependência; muitas chegando indicam uma peça central, que quebra muita coisa se mudar.',
  symbol: '<b>Símbolo</b> é um nome definido no código. Em programação, a palavra costuma valer para qualquer nome: classe, função, método, variável, constante. <b>No Cognoia, entra no grafo só o que é definição de algo que se usa</b>:' +
    '<ul><li>função e método (inclusive arrow functions em JS/TS)</li><li>classe (e struct, object), interface (trait) e enum</li>' +
    '<li>tabela SQL, seção de documentação (§) e célula de notebook</li></ul>' +
    '<b>Variáveis, constantes e parâmetros ficam de fora</b>: são muitos, mudam o tempo todo e raramente são o que se procura. Quem usa uma delas aparece pela função ou classe onde ela está.',
  community: '<b>Comunidade</b> é um grupo de símbolos que se chamam, importam ou herdam mais entre si do que com o resto do projeto. O algoritmo de Louvain encontra os grupos olhando só as ligações, sem considerar as pastas, e o resultado é recalculado a cada <code>cognoia index</code>.' +
    '<ul><li><b>Na prática</b>: é o “módulo de verdade”. Quem mexe num símbolo costuma ter que olhar a comunidade dele, e uma mudança tende a ficar dentro dela.</li>' +
    '<li><b>Ligações entre comunidades</b> são o acoplamento do projeto: quanto menos, mais fácil mudar uma parte sem quebrar a outra.</li>' +
    '<li><b>Sinal de alerta</b>: uma comunidade espalhada por várias pastas, ou uma pasta partida em várias comunidades, mostra que as pastas não acompanham como o código se usa.</li></ul>' +
    'O título do bloco é o símbolo mais usado da comunidade. Comunidades com menos de 4 símbolos são reunidas por pasta.',
  private: 'Nomes que começam com <code>_</code> são internos ao arquivo por convenção. Escondê-los deixa só a parte pública, que o resto do código deve usar. Mudar um privado costuma ter efeito só dentro do próprio arquivo.',
  superseded: 'Versões antigas de uma memória que foram trocadas por uma nova (<code>--supersedes</code>). Ficam como histórico: o agente não as recebe nas buscas, mas dá para ver o que mudou e por quê.',
  edges: 'Ligações <b>extraídas</b> vêm direto do código: chamada, import ou herança que o parser reconheceu.' +
    ' As <b>deduzidas</b> (INFERRED) são um palpite pelo nome, por exemplo <code>obj.salvar()</code> ligado a uma função <code>salvar</code> quando o tipo de <code>obj</code> não é conhecido. Elas podem estar erradas.' +
    ' <b>Consultas SQL</b> ligam o código às tabelas que ele lê ou grava.',
  markers: '<ul><li><b>Número</b>: quantos símbolos usam este (fan-in). Quanto maior, mais código pode quebrar se ele mudar, e mais vale ter testes nele.</li>' +
    '<li><b>Barra de alerta</b>: faz parte de um ciclo ou é um ponto crítico (veja “Saúde do código”).</li>' +
    '<li><b>Bolinha de memória</b>: existe uma decisão ou causa de bug registrada sobre ele; leia antes de mudar.</li></ul>',
  health: '<ul><li><b>Ciclo</b>: A usa B, que usa A. Um não pode ser entendido, testado ou trocado sem o outro.</li>' +
    '<li><b>Ponto crítico</b>: muitos dos caminhos entre outras partes do código passam por ele (centralidade de intermediação). Uma falha ou mudança aqui se espalha para longe.</li>' +
    '<li><b>Muito usado</b>: muitos dependentes diretos. Mude a assinatura com cuidado.</li>' +
    '<li><b>Depende de muitos</b>: usa muitos outros símbolos. É difícil de testar isolado e é candidato a dividir.</li>' +
    '<li><b>Sem uso</b>: nada no projeto aponta para ele. Pode ser código morto, ou ser chamado de fora (CLI, framework, testes, reflexão), então confira antes de apagar.</li></ul>',
  tokens: 'Estimativa de quanto o agente deixou de ler porque respondeu pelo grafo e pelas memórias, em vez de abrir arquivos inteiros.' +
    '<ul><li><b>Recalls descartados</b>: notas que o hook não injetou no prompt por terem baixa confiança.</li>' +
    '<li><b>Redirecionamentos do guard</b>: vezes em que o agente tentou grep ou cat e foi orientado a usar o grafo.</li></ul>',
  inferred: 'Ligações deduzidas só pelo nome: chamadas como <code>obj.metodo()</code> em que o tipo de <code>obj</code> não é conhecido, ligadas a algum <code>metodo</code> do projeto. Ajudam a ver o desenho geral, mas podem criar ciclos ou dependências que não existem.',
  entry: 'Nada dentro do projeto usa este código: ele é chamado de fora, pela linha de comando, por um servidor, por testes ou por um framework. Mudar a interface dele afeta quem usa o programa, não o resto do código.',
  cut: 'Entre as ligações que formam o ciclo, esta é a que vai contra a ordem das camadas e tem menos chamadas. Mover ou inverter essas poucas chamadas costuma bastar para desfazer o ciclo.',
  tour: 'Um roteiro de leitura para quem chega ao projeto: até 12 símbolos, em ordem, cada um com o motivo da escolha. Sai só do grafo, sem IA, e é sempre o mesmo para o mesmo código.' +
    '<ul><li><b>Pontos de entrada</b>: nada no projeto os chama, e eles alcançam muito código (main, comandos, rotas).</li>' +
    '<li><b>Centro de grupo</b>: o símbolo que mais liga cada grande comunidade.</li>' +
    '<li><b>Muito usado</b> e <b>tabelas</b>: o que o resto do código mais usa e os dados que ele guarda.</li></ul>' +
    'A ordem vai dos pontos de entrada para dentro, seguindo as chamadas. Exemplos, benchmarks, testes e código de terceiros (<code>vendor/</code>, <code>deps/</code>) ficam de fora. No terminal: <code>cognoia tour</code>.',
  roles: 'Cada arquivo ganha um <b>papel</b>, deduzido só do caminho, sem IA: o nome do arquivo, depois as pastas, depois a extensão.' +
    '<ul><li><b>Interface</b>: componentes, telas, páginas, <code>.tsx</code>, <code>.vue</code>, HTML e CSS.</li>' +
    '<li><b>Linha de comando</b>: <code>cli</code>, <code>main</code>, <code>cmd/</code>, <code>bin/</code>.</li>' +
    '<li><b>API / rotas</b>: rotas, controllers, handlers, servidores.</li>' +
    '<li><b>Dados</b>: modelos, schema, banco, storage, migrations, SQL.</li>' +
    '<li><b>Utilitário</b> e <b>configuração</b>: <code>utils</code>, <code>helpers</code>, <code>common</code>; <code>config</code>, <code>settings</code>.</li>' +
    '<li><b>Núcleo</b>: o resto, a lógica do projeto (sem selo na caixa).</li></ul>' +
    'Clique num papel para destacar os arquivos dele. É uma pista para se orientar e pode errar num nome ambíguo. Para regras de dependência entre camadas, use <code>layers</code> no <code>config.toml</code>.',
  layers: 'Em <code>.cognoia/config.toml</code> você lista as camadas de cima para baixo (por exemplo CLI → serviços → banco). Quem está em cima pode usar quem está embaixo, nunca o contrário. Uma seta para cima indica que a camada de baixo passou a depender da de cima, o que gera ciclos e dificulta trocar uma parte.',
  issues: '<ul><li><b>Ciclo</b>: pastas ou arquivos que dependem um do outro; a sugestão de corte é a ligação mais fraca.</li>' +
    '<li><b>Estável depende de instável</b>: instabilidade = usa ÷ (usa + é usado). Um módulo de que muitos dependem (estável) não deveria depender de um que muda muito (instável), senão as mudanças deste chegam a todos.</li>' +
    '<li><b>Grande e central</b>: muitos símbolos e muitas ligações nos dois sentidos. É candidato a dividir por assunto.</li></ul>',
  flows: 'Cada linha segue o dado de ponta a ponta: um modelo de IA ou biblioteca é usado num arquivo, que grava o resultado numa tabela ou índice. Por exemplo, um modelo de embeddings gera vetores que vão para o índice de vetores. Mostra o que é afetado se você trocar o modelo ou mudar o formato de uma tabela.',
  stores: '<ul><li><b>Tabela</b>: dados em linhas e colunas (SQL).</li>' +
    '<li><b>Busca textual</b> (FTS): índice de palavras, que acha termos exatos rapidamente.</li>' +
    '<li><b>Vetores</b>: guardam embeddings, números que representam o significado de um texto. A busca acha textos parecidos mesmo sem palavras em comum.</li></ul>' +
    'Trocar o modelo de embeddings invalida os vetores já gravados: eles precisam ser recalculados.',
};
(function () {
  const pop = document.createElement('div');
  pop.id = 'helptip'; pop.setAttribute('role', 'tooltip'); pop.hidden = true;
  document.body.appendChild(pop);
  let cur = null;
  for (const q of document.querySelectorAll('.qm[data-help]')) {
    q.textContent = '?'; q.tabIndex = 0; q.setAttribute('role', 'button');
    q.setAttribute('aria-label', 'O que é isso?');
  }
  function show(q) {
    const html = HELP[q.dataset.help]; if (!html) return;
    cur = q; pop.innerHTML = html; pop.hidden = false;
    const r = q.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    let x = r.right + 8, y = r.top - 6;
    if (x + w > innerWidth - 8) x = Math.max(8, r.left - w - 8);
    if (y + h > innerHeight - 8) y = Math.max(8, innerHeight - h - 8);
    pop.style.left = x + 'px'; pop.style.top = y + 'px';
  }
  const hide = () => { cur = null; pop.hidden = true; };
  const qOf = (e) => e.target.closest?.('.qm[data-help]');
  document.addEventListener('mouseover', (e) => { const q = qOf(e); if (q && q !== cur) show(q); });
  document.addEventListener('mouseout', (e) => { if (qOf(e) && !pop.contains(e.relatedTarget)) hide(); });
  pop.addEventListener('mouseleave', hide);
  document.addEventListener('focusin', (e) => { const q = qOf(e); if (q) show(q); });
  document.addEventListener('focusout', (e) => { if (qOf(e)) hide(); });
  // Inside a <label> or <summary> a click would toggle the control: the "?" only opens the help.
  document.addEventListener('click', (e) => { const q = qOf(e); if (q) { e.preventDefault(); e.stopPropagation(); cur === q ? hide() : show(q); } }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') hide(); });
  addEventListener('scroll', hide, true);
})();
