// Arquitetura tab: one box per file (or folder in a large repo), grouped by folder, layered top
// (callers) to bottom (callees). Data comes from /api/architecture, built without any LLM.
(() => {
'use strict';
const EMBEDDED_ARCH = /*__ARCH__*/null;

const A = { MW: 172, MH: 42, GX: 12, GY: 16, PAD: 12, HEAD: 34, COLS: 4, GGAP: 40, BGAP: 80, MARGIN: 30, MAXW: 3600 };
const TYPE_LABEL = { CALLS: 'chamadas', IMPORTS: 'imports', INHERITS: 'herança', IMPLEMENTS: 'implementação',
  REFERENCES: 'chaves estrangeiras', QUERIES: 'consultas SQL', CELL_USES: 'notebook' };
const CLASS_LABEL = { code: 'código', sql: 'uso de tabela SQL', inferred: 'deduzida só pelo nome' };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const push = (map, k, v) => { if (!map.has(k)) map.set(k, []); map.get(k).push(v); };
const trunc = (s, px, cw = 6.9) => { const max = Math.floor(px / cw); return s.length > max ? s.slice(0, max - 1) + '…' : s; };
const svg = $('arch'), vp = $('a-vp'), tip = $('tooltip');

const AS = {
  cache: {}, data: null, lay: null, edges: [], cam: { x: 0, y: 0, k: 1 }, hover: null, selected: null,
  tests: false, sql: true, inf: false, minW: 1, level: 'group', gedges: [], tab: 'graph', graphSeen: true, fitted: false,
  role: null,
};
// Short tags for the automatic roles (ADR-060); `core` has none, it is the default.
const ROLE_TAG = { ui: 'UI', cli: 'CLI', api: 'API', data: 'dados', util: 'util', config: 'config', test: 'teste' };

// ---------- data ----------
async function load() {
  const key = AS.tests ? 'tests' : 'plain';
  if (!AS.cache[key]) {
    AS.cache[key] = EMBEDDED_ARCH ? EMBEDDED_ARCH[key]
      : await (await fetch('/api/architecture?tests=' + (AS.tests ? 1 : 0), { cache: 'no-store' })).json();
  }
  AS.data = AS.cache[key];
}
const showEdge = (e) => e.weight >= AS.minW && (e.class === 'code' || (e.class === 'sql' && AS.sql) || (e.class === 'inferred' && AS.inf));
const hue = (path) => { let h = 0; for (const c of path) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };

// ---------- layout ----------
function layout(D) {
  const mods = new Map(D.modules.map((m) => [m.id, { ...m }]));
  const byGroup = new Map();
  for (const m of mods.values()) push(byGroup, m.group, m);
  const groups = D.groups.map((g) => ({ ...g, mods: byGroup.get(g.id) || [] })).filter((g) => g.mods.length);
  for (const g of groups) {
    const rows = new Map();
    for (const m of g.mods) push(rows, m.rank, m);
    g.lines = [];
    for (const r of [...rows.keys()].sort((a, b) => a - b)) {
      const row = rows.get(r).sort((a, b) => a.order - b.order);
      for (let i = 0; i < row.length; i += A.COLS) g.lines.push(row.slice(i, i + A.COLS));
    }
    const cols = Math.max(...g.lines.map((l) => l.length));
    g.w = Math.max(cols * (A.MW + A.GX) - A.GX + 2 * A.PAD, (g.label.length + 8) * 7.6 + 60);
    g.h = A.HEAD + g.lines.length * (A.MH + A.GY) - A.GY + A.PAD;
  }
  // Bands by rank; a band wider than MAXW wraps onto another line of the same layer.
  const bands = new Map();
  for (const g of groups) push(bands, g.rank, g);
  const lines = [];
  for (const r of [...bands.keys()].sort((a, b) => a - b)) {
    let cur = [], w = 0;
    for (const g of bands.get(r).sort((a, b) => a.order - b.order)) {
      if (cur.length && w + g.w > A.MAXW) { lines.push(cur); cur = []; w = 0; }
      cur.push(g); w += g.w + A.GGAP;
    }
    if (cur.length) lines.push(cur);
  }
  const widths = lines.map((row) => row.reduce((s, g) => s + g.w, 0) + A.GGAP * (row.length - 1));
  const W = Math.max(0, ...widths);
  let y = A.MARGIN;
  lines.forEach((row, i) => {
    let x = A.MARGIN + (W - widths[i]) / 2;
    for (const g of row) {
      g.x = x; g.y = y; x += g.w + A.GGAP;
      g.lines.forEach((line, li) => {
        const lw = line.length * (A.MW + A.GX) - A.GX;
        let mx = g.x + (g.w - lw) / 2;
        const my = g.y + A.HEAD + li * (A.MH + A.GY);
        for (const m of line) { m.x = mx; m.y = my; mx += A.MW + A.GX; }
      });
    }
    y += Math.max(...row.map((g) => g.h)) + A.BGAP;
  });
  return { groups, mods, width: W + 2 * A.MARGIN, height: y - A.BGAP + A.MARGIN };
}

// Each edge leaves from the bottom (going down) or the top (going up / same line) of its box;
// ports on one side are spread along the box in the order of the other end, to avoid knots.
function route(edges, boxOf) {
  const plans = edges.map((e) => {
    const a = boxOf(e.src), b = boxOf(e.dst);
    let sa = 't', sb = 't';
    if (b.y >= a.y + a.h) { sa = 'b'; sb = 't'; } else if (b.y + b.h <= a.y) { sa = 't'; sb = 'b'; }
    return { e, a, b, sa, sb };
  });
  const ports = new Map();
  for (const p of plans) {
    push(ports, p.a.id + '|' + p.sa, { p, end: 'a', box: p.a, ox: p.b.x + p.b.w / 2 });
    push(ports, p.b.id + '|' + p.sb, { p, end: 'b', box: p.b, ox: p.a.x + p.a.w / 2 });
  }
  for (const [key, list] of ports) {
    const side = key.slice(-1);
    list.sort((u, v) => u.ox - v.ox);
    list.forEach((q, i) => {
      q.p[q.end + 'x'] = q.box.x + ((i + 1) * q.box.w) / (list.length + 1);
      q.p[q.end + 'y'] = side === 't' ? q.box.y : q.box.y + q.box.h;
    });
  }
  for (const p of plans) {
    const { ax, ay, bx, by } = p;
    if (p.sa === 'b') { const d = Math.max(30, (by - ay) / 2); p.d = `M${ax},${ay} C${ax},${ay + d} ${bx},${by - d} ${bx},${by - 2}`; }
    else if (p.sb === 'b') { const d = Math.max(30, (ay - by) / 2); p.d = `M${ax},${ay} C${ax},${ay - d} ${bx},${by + d} ${bx},${by + 2}`; }
    else { const h = Math.min(A.BGAP * 0.7, 22 + Math.abs(bx - ax) * 0.06); p.d = `M${ax},${ay} C${ax},${ay - h} ${bx},${by - h} ${bx},${by - 2}`; }
  }
  return plans;
}

// Folder-to-folder edges: the file edges between two boxes summed into one line.
function groupEdges(fileEdges, mods) {
  const agg = new Map();
  for (const e of fileEdges) {
    const ga = mods.get(e.src).group, gb = mods.get(e.dst).group;
    if (ga === gb) continue;
    const key = ga + '\n' + gb;
    if (!agg.has(key)) agg.set(key, { src: ga, dst: gb, weight: 0, pairs: [], cycle: false, viol: false, classes: new Set() });
    const g = agg.get(key);
    g.weight += e.weight; g.pairs.push(e); g.classes.add(e.class); g.cycle ||= e.cycle; g.viol ||= e.layer_violation;
  }
  for (const g of agg.values()) {
    g.class = g.classes.has('code') ? 'code' : g.classes.has('sql') ? 'sql' : 'inferred';
    g.mutual = agg.has(g.dst + '\n' + g.src);
  }
  return [...agg.values()];
}

// ---------- rendering ----------
const edgeLook = (e) => e.cycle ? 'cycle' : (e.layer_violation || e.viol) ? 'viol' : e.class;
function edgeClass(e) { return `ae ${e.class} ${edgeLook(e)}${e.upward ? ' cut' : ''}`; }
function render() {
  const D = AS.data;
  AS.lay = layout(D);
  const { groups, mods } = AS.lay;
  const modBox = (id) => ({ ...mods.get(id), w: A.MW, h: A.MH });
  const groupById = new Map(groups.map((g) => [g.id, g]));
  const fileEdges = D.edges.filter(showEdge);
  AS.edges = route(fileEdges, modBox);
  AS.gedges = route(groupEdges(fileEdges, mods), (id) => groupById.get(id));
  let gs = '', ms = '', es = '', hs = '';
  for (const g of groups) {
    const h = hue(g.path);
    const title = g.label + (g.part > 1 ? ' (cont.)' : '');
    gs += `<g class="ag" data-group="${esc(g.id)}"><title>${esc(g.path)}${g.summary ? ' — ' + esc(g.summary) : ''}</title>` +
      `<rect x="${g.x}" y="${g.y}" width="${g.w}" height="${g.h}" rx="12" style="fill:hsla(${h},var(--g-sat),var(--g-light),.08);stroke:hsla(${h},var(--g-sat),var(--g-light),.55)"/>` +
      `<text class="ag-title" x="${g.x + 12}" y="${g.y + 21}">${esc(trunc(title, g.w - 70, 7.6))}</text>` +
      `<text class="ag-sub" x="${g.x + g.w - 12}" y="${g.y + 21}" text-anchor="end">${g.mods.length} ${D.level === 'file' ? 'arq' : 'pastas'}</text></g>`;
  }
  const inCycle = new Set();
  for (const e of D.edges) if (e.cycle) { inCycle.add(e.src); inCycle.add(e.dst); }
  for (const m of mods.values()) {
    const h = hue(D.groups.find((g) => g.id === m.group)?.path || '');
    ms += `<g class="am${AS.selected === m.id ? ' sel' : ''}" data-mod="${esc(m.id)}" transform="translate(${m.x},${m.y})">` +
      `<rect class="am-box" width="${A.MW}" height="${A.MH}" rx="6" style="stroke:hsla(${h},var(--g-sat),var(--g-light),.8)"/>` +
      (m.entry ? `<rect class="am-entry" width="4" height="${A.MH}" rx="2"/>` : '') +
      (inCycle.has(m.id) ? `<rect class="am-cyc" x="${A.MW - 4}" width="4" height="${A.MH}" rx="2"/>` : '') +
      (ROLE_TAG[m.role] ? `<text class="am-role" x="${A.MW - 8}" y="16" text-anchor="end">${ROLE_TAG[m.role]}</text>` : '') +
      `<text class="am-title" x="10" y="17">${esc(trunc(m.label, A.MW - (ROLE_TAG[m.role] ? 58 : 18), 7.2))}</text>` +
      `<text class="am-sub" x="10" y="33">${m.symbols} símb · usa ${m.fan_out} · usado ${m.fan_in}</text></g>`;
  }
  const byFile = AS.level === 'file';
  AS.edges.forEach((p, i) => {
    const sw = Math.min(6, 1 + Math.log2(p.e.weight) * 0.9).toFixed(2);
    const mk = edgeLook(p.e);
    es += `<path class="${edgeClass(p.e)} mod" d="${p.d}" stroke-width="${sw}" marker-end="url(#am-${mk})"/>`;
    if (byFile) hs += `<path class="ah" data-edge="${i}" d="${p.d}"/>`;
  });
  AS.gedges.forEach((p, i) => {
    const sw = Math.min(9, 1.2 + Math.log2(p.e.weight) * 1.1).toFixed(2);
    const mk = edgeLook(p.e);
    es += `<path class="ae grp ${p.e.class} ${mk}" d="${p.d}" stroke-width="${sw}" marker-end="url(#am-${mk})"/>`;
    if (!byFile) hs += `<path class="ah" data-gedge="${i}" d="${p.d}"/>`;
  });
  svg.classList.toggle('lvl-group', !byFile); svg.classList.toggle('lvl-file', byFile);
  $('a-groups').innerHTML = gs; $('a-mods').innerHTML = ms; $('a-edges').innerHTML = es; $('a-hits').innerHTML = hs;
  AS.modEdgeEls = [...$('a-edges').querySelectorAll('.mod')];
  AS.grpEdgeEls = [...$('a-edges').querySelectorAll('.grp')];
  AS.modEls = new Map([...$('a-mods').children].map((el) => [el.dataset.mod, el]));
  focus();
  applyRole();
  renderSidebar();
}
function applyRole() {
  svg.classList.toggle('searching-arch', !!AS.role);
  for (const [id, el] of AS.modEls) el.classList.toggle('match', !!AS.role && modOf(id)?.role === AS.role);
}

// ---------- focus, tooltip, details ----------
function focus() {
  const key = AS.hover || (AS.selected ? { mod: AS.selected } : null);
  for (const el of svg.querySelectorAll('.hl')) el.classList.remove('hl');
  for (const el of $('a-mods').querySelectorAll('.sel')) el.classList.remove('sel');
  if (AS.selected) AS.modEls.get(AS.selected)?.classList.add('sel');
  svg.classList.toggle('afocus', !!key);
  if (!key) return;
  const mark = (id) => AS.modEls.get(id)?.classList.add('hl');
  const markGroup = (gid) => { for (const m of AS.lay.mods.values()) if (m.group === gid) mark(m.id); };
  if (key.mod) {
    mark(key.mod);
    AS.edges.forEach((p, i) => { if (p.e.src === key.mod || p.e.dst === key.mod) { AS.modEdgeEls[i].classList.add('hl'); mark(p.e.src); mark(p.e.dst); } });
  } else if (key.edge !== undefined) {
    const p = AS.edges[key.edge];
    AS.modEdgeEls[key.edge].classList.add('hl'); mark(p.e.src); mark(p.e.dst);
  } else if (key.gedge !== undefined) {
    const p = AS.gedges[key.gedge];
    AS.grpEdgeEls[key.gedge].classList.add('hl');
    for (const e of p.e.pairs) { mark(e.src); mark(e.dst); }
  } else if (key.group) {
    markGroup(key.group);
    AS.gedges.forEach((p, i) => { if (p.e.src === key.group || p.e.dst === key.group) { AS.grpEdgeEls[i].classList.add('hl'); markGroup(p.e.src); markGroup(p.e.dst); } });
  }
}

const modOf = (id) => AS.lay.mods.get(id);
function relations(id) {
  const uses = [], usedBy = [];
  for (const e of AS.data.edges) {
    if (!showEdge(e)) continue;
    if (e.src === id) uses.push(e);
    if (e.dst === id) usedBy.push(e);
  }
  return { uses, usedBy };
}
const typesText = (e) => Object.entries(e.types).sort((a, b) => b[1] - a[1]).map(([t, n]) => `${n} ${TYPE_LABEL[t] || t}`).join(', ');

function describeModule(id, full) {
  const m = modOf(id); const { uses, usedBy } = relations(id);
  const kind = m.kind === 'file' ? 'Arquivo' : 'Pasta';
  let h = `<div class="tt-title"${full ? ' style="font-size:16px"' : ''}>${esc(m.label)}</div>`;
  h += `<div class="tt-loc">${kind} · ${esc(m.path)} · ${m.symbols} símbolos${m.kind === 'folder' ? ` em ${m.files} arquivos` : ''}</div>`;
  if (m.summary) h += `<div class="tt-sig">${esc(m.summary)}</div>`;
  if (m.instability !== null && m.instability !== undefined) {
    const word = m.instability <= 0.3 ? 'estável: muitos dependem dele, mude com cuidado'
      : m.instability >= 0.7 ? 'instável: depende de muitos, pouco usado; fácil de mudar' : 'intermediário';
    h += `<div class="tt-rel"><b>Instabilidade ${m.instability.toFixed(2)}:</b> <span>${word}</span></div>`;
  }
  if (m.role) h += `<div class="tt-rel"><b>Papel:</b> <span>${esc(AS.data.roles?.[m.role] || m.role)} (deduzido do caminho)</span></div>`;
  if (m.layer !== null && m.layer !== undefined) h += `<div class="tt-rel"><b>Camada:</b> <span>${m.layer + 1}ª do config.toml</span></div>`;
  const list = (title, edges, other) => {
    if (!edges.length) return '';
    edges = [...edges].sort((a, b) => b.weight - a.weight);
    if (!full) {
      const shown = edges.slice(0, 4).map((e) => `${esc(modOf(e[other]).label)} (${e.weight})`).join(', ');
      return `<div class="tt-rel"><b>${title} ${edges.length}:</b> <span>${shown}${edges.length > 4 ? ` +${edges.length - 4}` : ''}</span></div>`;
    }
    return `<h4>${title} (${edges.length})</h4>` + edges.map((e) =>
      `<div class="link" data-arch-goto="${esc(e[other])}"><span>${esc(modOf(e[other]).label)}</span><small>${e.weight} · ${esc(typesText(e))}</small></div>` +
      (e.top.length ? `<div class="note" style="margin:0 0 4px 8px">${esc(e.top.join(', '))}</div>` : '')).join('');
  };
  h += list('Usa', uses, 'dst') + list('Usado por', usedBy, 'src');
  const cyc = [...new Set(AS.data.edges.filter((e) => e.cycle && e.src === id).map((e) => modOf(e.dst).label))];
  if (cyc.length) h += `<div class="tt-alert">⚠ Ciclo com ${esc(cyc.join(', '))}: um depende do outro, então não dá para mudar ou testar um sem o outro</div>`;
  for (const e of AS.data.edges) {
    if (e.upward && e.src === id) h += `<div class="tt-warn">✂ Melhor ponto para cortar o ciclo: a ligação para ${esc(modOf(e.dst).label)} (${e.weight})</div>`;
  }
  for (const e of AS.data.edges) {
    if (e.layer_violation && e.src === id) h += `<div class="tt-warn">⤒ Usa ${esc(modOf(e.dst).label)}, de uma camada acima (${e.weight})</div>`;
  }
  if (m.entry) h += '<div class="tt-rel"><b>Ponto de entrada:</b> <span>nada no projeto usa este código; é chamado de fora (CLI, servidor, testes)</span></div>';
  if (full) {
    h += `<div class="btn-row"><button class="btn" data-arch-open="${esc(m.path)}" data-arch-kind="${m.kind}">Abrir no grafo</button></div>`;
  }
  return h;
}
function describeEdge(p) {
  const e = p.e;
  let h = `<div class="tt-title">${esc(modOf(e.src).label)} → ${esc(modOf(e.dst).label)}</div>`;
  h += `<div class="tt-loc">${e.weight} ligações · ${esc(CLASS_LABEL[e.class])}</div>`;
  h += `<div class="tt-rel"><span>${esc(typesText(e))}</span></div>`;
  if (e.top.length) h += `<div class="tt-rel"><b>Mais usados:</b> <span>${esc(e.top.join(', '))}</span></div>`;
  if (e.cycle) h += '<div class="tt-alert">⚠ Faz parte de um ciclo entre arquivos</div>';
  if (e.upward) h += '<div class="tt-warn">✂ A ligação mais fraca do ciclo: removê-la desfaz o ciclo</div>';
  if (e.layer_violation) h += `<div class="tt-warn">⤒ Contra as camadas: a ${modOf(e.src).layer + 1}ª camada usando a ${modOf(e.dst).layer + 1}ª</div>`;
  return h;
}

const groupOf = (id) => AS.lay.groups.find((g) => g.id === id);
const groupTitle = (g) => g.label + (g.part > 1 ? ' (cont.)' : '');
function describeGroupEdge(p) {
  const e = p.e, unit = AS.data.level === 'file' ? 'arquivos' : 'pastas';
  let h = `<div class="tt-title">${esc(groupTitle(groupOf(e.src)))} → ${esc(groupTitle(groupOf(e.dst)))}</div>`;
  h += `<div class="tt-loc">${e.weight} ligações entre ${e.pairs.length} pares de ${unit}</div>`;
  for (const f of [...e.pairs].sort((a, b) => b.weight - a.weight).slice(0, 6)) {
    h += `<div class="tt-rel"><b>${esc(modOf(f.src).label)} → ${esc(modOf(f.dst).label)}</b> <span>${f.weight}${f.top.length ? ' · ' + esc(f.top.join(', ')) : ''}</span></div>`;
  }
  if (e.pairs.length > 6) h += `<div class="tt-rel"><span>+${e.pairs.length - 6} pares</span></div>`;
  if (e.cycle) h += '<div class="tt-alert">⚠ Inclui um ciclo entre arquivos</div>';
  else if (e.viol) h += '<div class="tt-warn">⤒ Inclui ligações contra as camadas do config.toml</div>';
  else if (e.mutual) h += '<div class="tt-warn">⇄ As duas pastas usam uma à outra: a divisão entre elas pode não estar clara</div>';
  return h;
}
function describeGroup(gid) {
  const g = groupOf(gid);
  const outs = AS.gedges.filter((p) => p.e.src === gid), ins = AS.gedges.filter((p) => p.e.dst === gid);
  const names = (list, end) => list.sort((a, b) => b.e.weight - a.e.weight).slice(0, 5).map((p) => `${esc(groupTitle(groupOf(p.e[end])))} (${p.e.weight})`).join(', ');
  let h = `<div class="tt-title">${esc(groupTitle(g))}</div><div class="tt-loc">Pasta · ${esc(g.path)} · ${g.mods.length} ${AS.data.level === 'file' ? 'arquivos' : 'pastas'}</div>`;
  if (g.summary) h += `<div class="tt-sig">${esc(g.summary)}</div>`;
  if (outs.length) h += `<div class="tt-rel"><b>Usa:</b> <span>${names(outs, 'dst')}</span></div>`;
  if (ins.length) h += `<div class="tt-rel"><b>Usada por:</b> <span>${names(ins, 'src')}</span></div>`;
  return h;
}

function showTip(html, ev) { tip.innerHTML = html; tip.hidden = false; moveTip(ev); }
function moveTip(ev) {
  const r = $('stage').getBoundingClientRect();
  let x = ev.clientX - r.left + 16, y = ev.clientY - r.top + 16;
  if (x + tip.offsetWidth > r.width - 8) x = ev.clientX - r.left - tip.offsetWidth - 16;
  if (y + tip.offsetHeight > r.height - 8) y = Math.max(8, r.height - tip.offsetHeight - 8);
  tip.style.left = x + 'px'; tip.style.top = y + 'px';
}

function select(id) {
  AS.selected = id; focus();
  if (!id) { $('details').hidden = true; return; }
  $('d-body').innerHTML = describeModule(id, true);
  $('details').hidden = false;
}
function goToModule(id) {
  const m = modOf(id); if (!m) return;
  const b = svg.getBoundingClientRect(), k = Math.max(AS.cam.k, 0.9);
  AS.cam = { k, x: b.width / 2 - (m.x + A.MW / 2) * k, y: b.height / 2 - (m.y + A.MH / 2) * k };
  applyCam(); select(id);
}

// ---------- sidebar ----------
function renderSidebar() {
  const D = AS.data, T = D.totals;
  $('a-unit').textContent = D.level === 'file' ? 'arquivo' : 'pasta (projeto grande)';
  const shown = AS.level === 'file' ? `<b>${AS.edges.length}</b> de ${T.edges} ligações entre arquivos`
    : `<b>${AS.gedges.length}</b> ligações entre pastas (resumo de ${AS.edges.length} entre arquivos)`;
  $('a-note').innerHTML = `<b>${T.modules}</b> ${D.level === 'file' ? 'arquivos' : 'pastas'} com código · ${shown}` +
    (T.hidden_modules ? `<br>${T.hidden_modules} sem símbolos (ex.: <code>__init__.py</code> vazio) ficam de fora.` : '') +
    (D.level === 'folder' ? '<br>Muitos arquivos: cada caixa é uma pasta.' : '');
  const maxW = Math.max(1, ...D.edges.map((e) => e.weight));
  $('a-minw').max = String(Math.min(maxW, 20));

  const count = {};
  for (const m of D.modules) count[m.role] = (count[m.role] || 0) + 1;
  $('a-roles').innerHTML = Object.entries(D.roles || {}).map(([r, label]) =>
    `<button class="btn${AS.role === r ? ' on' : ''}" data-role="${esc(r)}">${esc(label)} <b>${count[r] || 0}</b></button>`).join('');

  // Problems come from the server (`diagnostics`), computed on the whole project.
  const G = D.diagnostics, lab = (x) => esc(modOf(x)?.label || x), unit = D.level === 'file' ? 'arquivos' : 'pastas';
  const item = (cls, goto, title, text) => `<div class="h-item${cls}" data-arch-goto="${esc(goto)}"><b>${title}</b><small>${text}</small></div>`;
  let h = '';
  for (const c of G.cycles) {
    h += item(' high', c.modules[0], `Ciclo: ${c.modules.map(lab).join(' ⇄ ')}`,
      c.cut.map((e) => `cortar ${lab(e.src)} → ${lab(e.dst)} (${e.weight} ligações)`).join('; ') || 'um depende do outro');
  }
  for (const v of G.layer_violations) {
    h += item('', v.src, `Contra as camadas: ${lab(v.src)} → ${lab(v.dst)}`,
      `a ${v.src_layer + 1}ª camada usa a ${v.dst_layer + 1}ª (${v.weight} ligações); o certo é de cima para baixo`);
  }
  for (const u of G.unstable_dependencies) {
    h += item('', u.src, `Estável depende de instável: ${lab(u.src)} → ${lab(u.dst)}`,
      `instabilidade ${u.src_instability} → ${u.dst_instability}: mudanças em ${lab(u.dst)} chegam a quem depende de ${lab(u.src)}`);
  }
  for (const m of G.large_modules) {
    h += item('', m.module, `Grande e central: ${lab(m.module)}`,
      `${m.symbols} símbolos, usado por ${m.fan_in} e usa ${m.fan_out} ${unit}: candidato a dividir por assunto`);
  }
  for (const m of G.most_used.slice(0, 3)) h += item('', m.module, `Muito usado: ${lab(m.module)}`, `${m.count} ${unit} dependem dele: mudanças aqui têm grande alcance`);
  for (const m of G.most_dependent.slice(0, 3)) h += item('', m.module, `Depende de muitos: ${lab(m.module)}`, `usa ${m.count} ${unit}: candidato a dividir, se não for um ponto de entrada`);
  if (!D.layers.length) h += '<p class="note">Para conferir camadas, liste-as de cima para baixo em <code>.cognoia/config.toml</code>, por exemplo <code>layers = [["src/app/cli.py"], ["src/app/services/"], ["src/app/storage/"]]</code>.</p>';
  else if (G.unlayered.length) h += `<p class="note">Fora das camadas configuradas: ${G.unlayered.slice(0, 5).map(lab).join(', ')}${G.unlayered.length > 5 ? '…' : ''}</p>`;
  $('a-issues').innerHTML = h || '<div class="note">Nenhum problema encontrado.</div>';
}

// ---------- camera ----------
function applyCam() { vp.setAttribute('transform', `translate(${AS.cam.x},${AS.cam.y}) scale(${AS.cam.k})`); }
function fit() {
  const b = svg.getBoundingClientRect(), lay = AS.lay;
  if (!lay || !b.width) return;
  const k = clamp(Math.min(b.width / lay.width, b.height / lay.height), 0.08, 1.2);
  AS.cam = { k, x: (b.width - lay.width * k) / 2, y: Math.max(0, (b.height - lay.height * k) / 2) };
  applyCam();
}
function zoomAt(mx, my, f) {
  const k2 = clamp(AS.cam.k * f, 0.08, 3);
  AS.cam.x = mx - (mx - AS.cam.x) * (k2 / AS.cam.k); AS.cam.y = my - (my - AS.cam.y) * (k2 / AS.cam.k); AS.cam.k = k2; applyCam();
}

// ---------- tabs ----------
async function setTab(tab) {
  AS.tab = tab;
  for (const b of $('tabs').children) b.classList.toggle('on', b.dataset.tab === tab);
  const arch = tab === 'arch', data = tab === 'data', graph = tab === 'graph', map = tab === 'map';
  $('view-map').hidden = !map; $('side-map').hidden = !map;
  $('view-arch').hidden = !arch; $('side-arch').hidden = !arch;
  $('view-data').hidden = !data; $('side-data').hidden = !data;
  $('view-graph').hidden = !graph; $('side-graph').hidden = !graph;
  tip.hidden = true;
  window.CognoiaViewer?.select(null); AS.selected = null;
  history.replaceState(null, '', arch ? '#arquitetura' : data ? '#dados' : map ? '#mapa' : location.pathname + location.search);
  if (map) { window.CognoiaMap?.show(); return; }
  if (graph) {
    if (!AS.graphSeen) { AS.graphSeen = true; window.CognoiaViewer?.fit(); }
    return;
  }
  if (data) { window.CognoiaData?.show(); return; }
  if (!AS.data) {
    $('a-note').textContent = 'Carregando…';
    try { await load(); } catch (err) { $('a-note').textContent = 'Não foi possível carregar a arquitetura: ' + err; return; }
    render();
  }
  if (!AS.fitted) { AS.fitted = true; fit(); }
}
// The data tab (data.js) switches tabs through this; `start` is for a page opened on another tab.
window.CognoiaTabs = { setTab, start: (tab) => { AS.graphSeen = false; setTab(tab); } };

// ---------- events ----------
$('tabs').addEventListener('click', (e) => { const t = e.target.dataset.tab; if (t && t !== AS.tab) setTab(t); });
let drag = null;
svg.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, y: e.clientY, cx: AS.cam.x, cy: AS.cam.y, moved: false }; });
window.addEventListener('pointermove', (e) => {
  if (!drag) return;
  const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
  if (!drag.moved && Math.hypot(dx, dy) > 4) { drag.moved = true; svg.classList.add('panning'); tip.hidden = true; }
  if (drag.moved) { AS.cam.x = drag.cx + dx; AS.cam.y = drag.cy + dy; applyCam(); }
});
window.addEventListener('pointerup', (e) => {
  if (drag && !drag.moved && svg.contains(e.target)) {
    const mod = e.target.closest('[data-mod]'), edge = e.target.closest('[data-edge]');
    if (mod) select(AS.selected === mod.dataset.mod ? null : mod.dataset.mod);
    else if (edge) select(AS.edges[+edge.dataset.edge].e.src);
    else if (!e.target.closest('[data-gedge]')) select(null);
  }
  drag = null; svg.classList.remove('panning');
});
svg.addEventListener('mouseover', (e) => {
  if (drag?.moved) return;
  const t = e.target;
  const mod = t.closest('[data-mod]'), edge = t.closest('[data-edge]'), gedge = t.closest('[data-gedge]'), group = t.closest('[data-group]');
  const key = mod ? { mod: mod.dataset.mod } : edge ? { edge: +edge.dataset.edge } : gedge ? { gedge: +gedge.dataset.gedge }
    : group ? { group: group.dataset.group } : null;
  if (JSON.stringify(key) === JSON.stringify(AS.hover)) return;
  AS.hover = key; focus();
  if (!key) { tip.hidden = true; return; }
  const html = key.mod ? describeModule(key.mod, false) : key.edge !== undefined ? describeEdge(AS.edges[key.edge])
    : key.gedge !== undefined ? describeGroupEdge(AS.gedges[key.gedge]) : describeGroup(key.group);
  showTip(html + (key.mod || key.edge !== undefined ? '<div class="tt-foot">Clique para detalhes</div>' : ''), e);
});
svg.addEventListener('mousemove', (e) => { if (!tip.hidden && !drag?.moved) moveTip(e); });
svg.addEventListener('mouseleave', () => { AS.hover = null; tip.hidden = true; focus(); });
svg.addEventListener('wheel', (e) => {
  e.preventDefault(); const b = svg.getBoundingClientRect();
  zoomAt(e.clientX - b.left, e.clientY - b.top, Math.exp(-e.deltaY * 0.0015));
}, { passive: false });
const zoomCenter = (f) => { const b = svg.getBoundingClientRect(); zoomAt(b.width / 2, b.height / 2, f); };
$('az-in').onclick = () => zoomCenter(1.25); $('az-out').onclick = () => zoomCenter(0.8); $('az-fit').onclick = fit;
document.addEventListener('click', (e) => {
  const g = e.target.closest('[data-arch-goto]');
  if (g) { goToModule(g.dataset.archGoto); return; }
  const o = e.target.closest('[data-arch-open]');
  if (o) {
    const path = o.dataset.archOpen, kind = o.dataset.archKind;
    setTab('graph');
    if (kind === 'file') window.CognoiaViewer?.openPath(path);
    else window.CognoiaViewer?.searchFor(path === '.' ? '' : path + '/');
  }
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && AS.tab === 'arch') select(null); });
$('d-close').addEventListener('click', () => { AS.selected = null; focus(); });
const reRender = () => { if (AS.data) { tip.hidden = true; render(); } };
$('a-level').addEventListener('click', (e) => {
  const lv = e.target.dataset.level; if (!lv || lv === AS.level) return;
  AS.level = lv; for (const b of $('a-level').children) b.classList.toggle('on', b.dataset.level === lv);
  reRender();
});
$('a-roles').addEventListener('click', (e) => {
  const b = e.target.closest('[data-role]'); if (!b) return;
  AS.role = AS.role === b.dataset.role ? null : b.dataset.role;
  for (const x of $('a-roles').children) x.classList.toggle('on', x.dataset.role === AS.role);
  applyRole();
});
$('a-sql').addEventListener('change', (e) => { AS.sql = e.target.checked; reRender(); });
$('a-inf').addEventListener('change', (e) => { AS.inf = e.target.checked; reRender(); });
$('a-minw').addEventListener('input', (e) => { AS.minW = +e.target.value; $('a-minw-v').textContent = AS.minW; reRender(); });
$('a-tests').addEventListener('change', async (e) => {
  AS.tests = e.target.checked; AS.selected = null; $('details').hidden = true;
  await load(); render(); fit();
});
window.addEventListener('resize', () => { if (AS.tab === 'arch' && AS.cam.k <= 0.08) fit(); });

$('a-defs').innerHTML = ['code', 'sql', 'inferred', 'cycle', 'viol'].map((c) =>
  `<marker id="am-${c}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="9" markerHeight="9" markerUnits="userSpaceOnUse" orient="auto"><path class="am-arrow ${c}" d="M0,1 L10,5 L0,9 z"/></marker>`).join('');

if (location.hash === '#arquitetura') window.CognoiaTabs.start('arch');
})();
