// Questboard tab (ADR-077): quests in columns by status, in rows by area (from their target
// files), with who holds each one and with which model; the agents at work and the history.
// Data comes from /api/quests and is refreshed every few seconds while the tab is open.
(() => {
'use strict';
const REFRESH_MS = 10000;
const COLS = ['open', 'claimed', 'review', 'blocked', 'done', 'cancelled'];
const EVENT_LABEL = { post: 'postou', claim: 'pegou', note: 'nota', submit: 'entregou', approve: 'aprovou', reject: 'devolveu',
  release: 'liberou', block: 'bloqueou', reopen: 'reabriu', cancel: 'cancelou' };

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const QS = { data: null, byArea: true, cancelled: false, selected: null, timer: null, on: false };

// One hue per area by its place in the API's fixed order (golden angle apart), so a colour
// means the same area on every load and neighbours never look alike.
const hue = (a) => Math.round((Math.max(0, Object.keys(QS.data?.area_labels || {}).indexOf(a)) * 137.5 + 210) % 360);
const areaStyle = (a) => `--qa: hsl(${hue(a)} calc(var(--g-sat) + 15%) var(--g-light))`;

const KIND_SHORT = { runner: 'executor', chat: 'chat' };

// Hover balloon of an agent: what it is, how it runs and how to hand it a quest.
function agentTip(a) {
  const D = QS.data;
  const rows = [];
  const row = (k, v) => { if (v) rows.push(`<dt>${k}</dt><dd>${v}</dd>`); };
  row('Produto', esc(a.product));
  if (a.kinds.includes('runner')) row('Executor', 'sem interface: <code>cognoia quest run --to ' + esc(a.name) + ' --watch</code>');
  if (a.kinds.includes('chat')) row('Chat (MCP)', `configurado por <code>cognoia setup ${esc(a.setup)}</code>; peça no chat: “pegue a próxima missão”`);
  if (!a.kinds.length) row('Origem', 'já pegou missão, mas não está na config nem num setup');
  row('Programa', esc(a.program));
  row('Comando', a.cmd ? `<code>${esc(a.cmd)}</code>` : '');
  row('Modelo', esc(a.model || a.models.join(', ')));
  row('Janela', a.context_tokens ? `${a.context_tokens.toLocaleString('pt-BR')} tokens` : '');
  row('Papel', esc(a.role));
  row('Exclusivo', a.exclusive ? `grupo <code>${esc(a.exclusive)}</code>: espera os outros executores do grupo nesta máquina` : '');
  row('Delegar', `<code>cognoia quest post "..." --to ${esc(a.name)}</code>`);
  row('Missões', `${a.working.length} em execução · ${a.review} em revisão · ${a.done} feitas · ${a.queue} na fila`);
  row('Última ação', a.last_at ? `${esc(ago(a.last_at, D.now))} (${esc(when(a.last_at))})` : 'nenhuma ainda');
  return `<b>${esc(a.name)}</b><dl>${rows.join('')}</dl>`;
}

function ago(iso, now) {
  if (!iso) return '';
  const s = Math.max(0, (Date.parse(now) - Date.parse(iso)) / 1000);
  if (s < 90) return 'agora';
  if (s < 5400) return `há ${Math.round(s / 60)} min`;
  if (s < 129600) return `há ${Math.round(s / 3600)} h`;
  return `há ${Math.round(s / 86400)} d`;
}
const when = (iso) => iso ? new Date(iso).toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' }) : '';

function who(q) {
  if (!q.holder) return q.to ? `<span class="q-to" title="Postada para">→ ${esc(q.to)}</span>` : '';
  const model = q.model ? `<span class="q-model${q.model_guess ? ' guess' : ''}" title="${q.model_guess ? 'Modelo do config atual deste agente (a missão é anterior ao registro do modelo)' : 'Modelo registrado pelo runner'}">${esc(q.model)}</span>` : '';
  const prog = q.agent && q.agent !== q.holder ? ` <small>(${esc(q.agent)})</small>` : '';
  return `<span class="q-holder">${esc(q.holder)}${prog}</span>${model}`;
}

function card(q, now) {
  const running = q.status === 'claimed';
  const time = running ? `em execução ${ago(q.started_at || q.updated_at, now)}`
    : q.status === 'done' || q.status === 'cancelled' ? when(q.updated_at) : ago(q.updated_at, now);
  return `<div class="q-card${running ? ' running' : ''}${QS.selected === q.id ? ' sel' : ''}" data-q="${esc(q.id)}" style="${areaStyle(q.area)}">
    <div class="q-top"><b>${esc(q.id)}</b><span class="q-area">${esc(QS.data.area_labels[q.area] || q.area)}</span>${q.p < 2 ? `<span class="q-p" title="Prioridade">P${q.p}</span>` : ''}</div>
    <div class="q-title">${esc(q.title)}</div>
    <div class="q-who">${running ? '<span class="pulse"></span>' : ''}${who(q)}</div>
    <div class="q-time">${esc(time)}${q.attempts > 1 ? ` · ${q.attempts}ª tentativa` : ''}${q.lease === 'expired' ? ' · <span class="q-warn">prazo vencido</span>' : ''}</div>
  </div>`;
}

function renderBoard() {
  const D = QS.data, board = $('q-board');
  if (!D.exists) {
    board.innerHTML = '<p class="q-empty">Nenhuma missão ainda. Poste uma com <code>cognoia quest post "..." --accept "..."</code>.</p>';
    return;
  }
  const cols = COLS.filter((c) => c !== 'cancelled' || QS.cancelled);
  const quests = D.quests.filter((q) => cols.includes(q.status));
  const areas = QS.byArea ? Object.keys(D.area_labels).filter((a) => quests.some((q) => q.area === a)) : [null];
  const head = cols.map((c) => {
    const n = quests.filter((q) => q.status === c).length;
    return `<div class="q-col-head s-${c}">${esc(D.status_labels[c])} <span>${n}</span></div>`;
  }).join('');
  const rows = areas.map((a) => {
    const label = a ? `<div class="q-lane" style="${areaStyle(a)}">${esc(D.area_labels[a])}</div>` : '';
    const cells = cols.map((c) => {
      // done and cancelled newest first; live columns by priority, then age (the API order)
      let list = quests.filter((q) => q.status === c && (a === null || q.area === a));
      if (c === 'done' || c === 'cancelled') list = [...list].sort((x, y) => y.updated_at.localeCompare(x.updated_at));
      return `<div class="q-cell s-${c}">${list.map((q) => card(q, D.now)).join('')}</div>`;
    }).join('');
    return label + cells;
  }).join('');
  board.style.setProperty('--q-cols', cols.length);
  board.classList.toggle('lanes', QS.byArea);
  board.innerHTML = `${QS.byArea ? '<div></div>' : ''}${head}${rows}`;
}

function renderSide() {
  const D = QS.data;
  const counts = Object.fromEntries(COLS.map((c) => [c, D.quests.filter((q) => q.status === c).length]));
  $('q-note').textContent = D.exists
    ? `${D.quests.length} missões: ${counts.claimed} em execução, ${counts.review} em revisão, ${counts.open} abertas, ${counts.done} concluídas. Atualiza sozinho a cada ${REFRESH_MS / 1000} s.`
    : 'O questboard ainda não existe neste projeto.';
  $('q-agents').innerHTML = D.agents.length ? D.agents.map((a) => `<div class="q-agent${a.kinds.length ? '' : ' seen'}" data-agent="${esc(a.name)}">
      <div><b>${esc(a.name)}</b>${a.working.length ? ' <span class="pulse"></span>' : ''}${a.kinds.map((k) => `<span class="q-kind">${KIND_SHORT[k]}</span>`).join('')}<span class="n">${a.done} feitas${a.queue ? ` · ${a.queue} na fila` : ''}</span></div>
      ${a.models.length ? `<div class="q-models">${a.models.map(esc).join(', ')}</div>` : ''}
      ${a.working.map((id) => { const q = D.quests.find((x) => x.id === id); return `<div class="q-now" data-q="${esc(id)}">▶ ${esc(id)} ${esc(q?.title || '')}</div>`; }).join('')}
    </div>`).join('') : '<p class="note">Nenhum agente configurado: <code>cognoia setup &lt;agente&gt;</code> ou <code>[quest_agents]</code> no config.toml.</p>';
  const areaCount = {};
  for (const q of D.quests) areaCount[q.area] = (areaCount[q.area] || 0) + 1;
  $('q-areas').innerHTML = `<dl>${Object.keys(D.area_labels).filter((a) => areaCount[a]).map((a) =>
    `<dt><span class="q-swatch" style="${areaStyle(a)}"></span></dt><dd>${esc(D.area_labels[a])} <span class="n">${areaCount[a]}</span></dd>`).join('')}</dl>`;
  $('q-history').innerHTML = D.history.map((e) => `<div class="q-ev" data-q="${esc(e.quest)}" title="${esc(e.note)}">
      <span class="q-ev-at">${esc(ago(e.at, D.now))}</span>
      <b>${esc(e.actor)}</b> ${esc(EVENT_LABEL[e.event] || e.event)} <span class="q-ev-q">${esc(e.quest)}</span>
      <div class="q-ev-t">${esc(e.title)}</div></div>`).join('');
}

function renderDetails() {
  const q = QS.data?.quests.find((x) => x.id === QS.selected);
  if (!q) { if (QS.selected) { QS.selected = null; $('details').hidden = true; } return; }
  const D = QS.data, field = (t, v, cls = 'body') => v ? `<h4>${t}</h4><div class="${cls}">${esc(v)}</div>` : '';
  $('d-body').innerHTML = `<h2>${esc(q.id)} · ${esc(q.title)}</h2>
    <p class="note"><span class="q-status s-${q.status}">${esc(D.status_labels[q.status])}</span> · ${esc(D.area_labels[q.area] || q.area)} · P${q.p}
      · postada por <b>${esc(q.created_by)}</b>${q.to ? ` para <b>${esc(q.to)}</b>` : ''}</p>
    ${q.holder ? `<h4>Com quem</h4><div class="q-who">${q.status === 'claimed' ? '<span class="pulse"></span>' : ''}${who(q)}</div>` : ''}
    ${field('Missão', q.body)}${field('Pronto quando', q.accept)}
    ${q.targets ? `<h4>Alvos</h4>${q.targets.map((t) => `<div><code>${esc(t)}</code></div>`).join('')}` : ''}
    ${q.branch ? `<h4>Branch</h4><code>${esc(q.branch)}</code>` : ''}
    ${field('Resultado', q.result, 'body q-result mono')}
    <h4>Histórico</h4>${q.events.map((e) => `<div class="q-ev"><span class="q-ev-at">${esc(when(e.at))}</span>
      <b>${esc(e.actor)}</b> ${esc(EVENT_LABEL[e.event] || e.event)}${e.note ? `<div class="q-ev-t">${esc(e.note)}</div>` : ''}</div>`).join('')}`;
  $('details').hidden = false;
}

async function refresh() {
  try {
    QS.data = await (await fetch('/api/quests', { cache: 'no-store' })).json();
  } catch (err) {
    $('q-note').textContent = 'O questboard só aparece com `cognoia view` rodando (não no HTML exportado).';
    return;
  }
  if (!QS.on) return;
  renderBoard(); renderSide(); renderDetails();
}

function active(on) {
  QS.on = on;
  clearInterval(QS.timer); QS.timer = null;
  if (!on) return;
  refresh();
  QS.timer = setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
}

document.addEventListener('click', (e) => {
  if (!QS.on) return;
  const el = e.target.closest('[data-q]');
  if (el && (el.closest('#view-quests') || el.closest('#side-quests'))) { QS.selected = el.dataset.q; renderBoard(); renderDetails(); }
});
document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && QS.on) { QS.selected = null; $('details').hidden = true; renderBoard(); } });
$('d-close').addEventListener('click', () => { if (QS.on) { QS.selected = null; renderBoard(); } });
$('q-refresh').addEventListener('click', refresh);
const tip = document.createElement('div');
tip.id = 'q-tip';
tip.hidden = true;
document.body.appendChild(tip);
$('q-agents').addEventListener('mouseover', (e) => {
  const el = e.target.closest('[data-agent]');
  const a = el && QS.data?.agents.find((x) => x.name === el.dataset.agent);
  if (!a) return;
  tip.innerHTML = agentTip(a);
  tip.hidden = false;
  const r = el.getBoundingClientRect();
  const left = Math.min(r.right + 8, window.innerWidth - tip.offsetWidth - 8);
  tip.style.left = `${Math.max(8, left)}px`;
  tip.style.top = `${Math.max(8, Math.min(r.top, window.innerHeight - tip.offsetHeight - 8))}px`;
});
$('q-agents').addEventListener('mouseleave', () => { tip.hidden = true; });
$('q-agents').addEventListener('mouseout', (e) => { if (!e.relatedTarget?.closest?.('[data-agent]')) tip.hidden = true; });
$('q-byarea').addEventListener('change', (e) => { QS.byArea = e.target.checked; if (QS.data) renderBoard(); });
$('q-cancelled').addEventListener('change', (e) => { QS.cancelled = e.target.checked; if (QS.data) renderBoard(); });

window.CognoiaQuests = { active };
if (location.hash === '#questboard') window.CognoiaTabs?.start('quests');
})();
