const $ = (id) => document.getElementById(id);
const ROOM = 'rehearsal';
const FIELDS = [
  ['weight', '重量'], ['size', '尺寸'], ['battery', '电池能量'], ['detach', '电池拆装'],
  ['charging', '充电时间'], ['range', '续航'], ['load', '承重'], ['warranty', '保修'], ['price', '价格'],
];
const QUICK = [
  '这个电池能拆下来吗？', 'A09 多重', 'A11 多重', 'A12 多重', 'A12 电池多少Wh',
  'A12 能骑多远', 'A12 能带上飞机吗', '多少钱', '今天天气怎么样',
];
let authed = false;
let latest = null;
let catalog = null;
let stageUrl = '';
let dmInit = false;

function esc(v) {
  return String(v ?? '—').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function show(obj) {
  $('result').textContent = typeof obj === 'string' ? obj : JSON.stringify(obj, null, 2);
}
function pill(id, text, cls) {
  const el = $(id);
  el.textContent = text;
  el.className = 'pill ' + (cls || '');
}
function badge(text, cls) {
  return `<span class="badge ${cls || ''}">${esc(text)}</span>`;
}
function showLogin(msg) {
  authed = false;
  $('login').style.display = 'grid';
  $('login-msg').textContent = msg || '';
}
function hideLogin() {
  authed = true;
  $('login').style.display = 'none';
}

async function api(path, body, method) {
  const opts = { headers: { 'Content-Type': 'application/json' }, cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) { opts.method = method || 'POST'; opts.body = JSON.stringify(body); }
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { showLogin('登录已失效，请重新输入口令。'); throw new Error(data.error || '未登录'); }
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

async function upload(path, formData) {
  const r = await fetch(path, { method: 'POST', body: formData, credentials: 'same-origin', cache: 'no-store' });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { showLogin('登录已失效，请重新输入口令。'); throw new Error(data.error || '未登录'); }
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
}

async function act(fn) {
  try { show(await fn()); } catch (e) { show('操作失败：' + e.message); }
  refresh();
}

const STATE_LABEL = {
  preparing: '准备中', awaiting_confirmation: '等待回执', uncertain: '待对账',
  failed: '失败', reconciled: '已对账', committed: '已提交', cancelled: '已取消',
  live: '在线', stopped: '已停止', recovering: '恢复中',
};
function stateBadge(s) {
  const bad = ['failed', 'uncertain'].includes(s);
  const ok = ['committed', 'reconciled', 'live'].includes(s);
  return badge(STATE_LABEL[s] || s, bad ? 'bad' : ok ? 'ok' : 'warn');
}

async function refresh() {
  if (!authed) return;
  try {
    const [state, health, cat, caps, utts, audit, inbox, dm] = await Promise.all([
      api('/v1/state'), api('/health'), api('/v1/catalog'),
      api('/v1/card-capabilities'), api('/v1/utterances'), api('/v1/audit'), api('/v1/inbox'),
      api('/v1/danmaku').catch(() => null),
    ]);
    latest = state;
    catalog = cat;
    renderStatus(state, health);
    renderLive(state, health);
    renderSwitches(state, caps);
    renderCatalog(cat, state);
    renderStudio(cat);
    renderQueue(state);
    renderUtterances(utts);
    renderAudit(audit);
    renderInbox(inbox);
    renderDanmaku(dm);
    renderModels(state);
    renderSystem(state, health, caps);
  } catch (e) {
    show('刷新失败：' + e.message);
  }
}

function renderStatus(s, h) {
  pill('p-engine', h.engine_reachable ? '引擎：可达' : '引擎：不可达', h.engine_reachable ? 'ok' : 'bad');
  const st = s.stage || {};
  pill('p-stage', st.sessionid ? `舞台：${String(st.sessionid).slice(0, 8)}…` : '舞台：无', st.sessionid ? 'ok' : 'warn');
  const card = s.card || {};
  const confirmed = card.platform_state === 'confirmed';
  pill('p-card', confirmed ? `商品卡：${card.sku}（${card.confirmation_kind || '已确认'}）` : '商品卡：未确认', confirmed ? 'ok' : 'bad');
  const p = s.playout || {};
  const run = s.run || {};
  pill('p-playout', p.estop ? '排播：急停' : (run.safe_hold || p.safe_hold) ? '排播：安全保持'
    : p.paused ? '排播：已暂停' : p.loop ? '排播：循环中' : '排播：运行',
    p.estop ? 'bad' : (run.safe_hold || p.safe_hold) ? 'bad' : p.paused ? 'warn' : 'ok');
  pill('p-run', `运行：${run.estop ? '急停' : run.safe_hold ? '保持' : '正常'}`, run.estop || run.safe_hold ? 'bad' : 'ok');
  pill('p-catalog', `资料：v${s.stats?.catalog_version ?? '—'}`, 'ok');
}

function renderLive(s, h) {
  const st = s.stage || {};
  const p = s.playout || {};
  const run = s.run || {};
  $('stage-table').innerHTML = [
    ['会话 ID', st.sessionid || '—'], ['状态', STATE_LABEL[st.state] || st.state || '—'],
    ['会话代际', st.session_epoch ?? '—'], ['心跳', s.lease_age == null ? '—' : `${s.lease_age}s 前`],
    ['形象', st.avatar_id || '—'], ['更新时间', st.updated_at || '—'],
  ].map(([k, v]) => `<tr><th style="width:38%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');
  $('run-table').innerHTML = [
    ['运行代际', run.run_epoch], ['急停', run.estop ? '是' : '否'], ['安全保持', run.safe_hold ? '是' : '否'],
    ['保持原因', run.hold_reason || '—'], ['暂停', p.paused ? '是' : '否'], ['循环', p.loop ? '开' : '关'],
    ['待播队列', (s.queue || []).length], ['当前句', p.current ? p.current.text : '—'], ['最近错误', p.last_error || '—'],
  ].map(([k, v]) => `<tr><th style="width:38%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');

  const banner = $('hold-banner');
  const uncertain = (s.switches || []).some((x) => ['uncertain', 'failed'].includes(x.state));
  if (p.estop || run.safe_hold) {
    banner.style.display = 'block';
    banner.textContent = p.estop ? '急停已触发：不再派发和合成。确认现场后点“继续 / 解除保持”恢复。'
      : `安全保持（${p.hold_reason || run.hold_reason || '播报异常'}）：已停止派发、清空队列并静音。人工核对后点“继续 / 解除保持”恢复。`;
  } else if (uncertain) {
    banner.style.display = 'block';
    banner.textContent = '有未完成切品（待对账/失败）。请到“切品事务”核对实际商品卡；处理前不会按旧卡继续播出。';
  } else {
    banner.style.display = 'none';
  }

  const card = s.card || {};
  $('card-current').innerHTML = `当前卡：<b>${esc(card.sku || '—')}</b> · 状态 ${esc(card.platform_state || '—')} · 代际 ${esc(card.card_epoch)} · 确认方式 ${esc(card.confirmation_kind || '—')}`;
  $('stage-link').value = stageUrl;
}

function cardButtons(products) {
  const box = $('card-buttons');
  const sig = products.map((p) => p.sku).join(',');
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = products.map((p) => `<button data-card="${esc(p.sku)}">设为演练卡 ${esc(p.sku)}</button>`).join('');
}

function renderSwitches(s, caps) {
  const box = $('switch-to');
  const current = s.card?.sku;
  const sig = (catalog?.products || []).map((p) => p.sku).join(',') + '|' + current;
  if (box.dataset.sig !== sig) {
    box.dataset.sig = sig;
    const keep = box.value;
    box.innerHTML = (catalog?.products || []).filter((p) => p.sku !== current)
      .map((p) => `<option value="${esc(p.sku)}">${esc(current || '?')} → ${esc(p.sku)}</option>`).join('');
    if ([...box.options].some((o) => o.value === keep)) box.value = keep;
  }
  $('switch-caps').textContent = `模式 ${caps.mode} · 可发起 ${caps.can_request ? '是' : '否'} · 可核验回执 ${caps.can_verify ? '是' : '否'} · 当前卡 ${caps.sku}（epoch ${caps.card_epoch}）`;

  const rows = s.switches || [];
  $('switch-body').innerHTML = rows.length ? rows.map((x) => {
    const actions = [];
    if (x.state === 'awaiting_confirmation') {
      actions.push(`<button data-switch="${esc(x.id)}" data-act="confirm">模拟回执</button>`);
      actions.push(`<button data-switch="${esc(x.id)}" data-act="fail">标记失败</button>`);
    }
    if (['uncertain', 'failed'].includes(x.state)) {
      actions.push(`<button data-switch="${esc(x.id)}" data-act="reconcile">人工对账</button>`);
    }
    return `<tr><td>${esc((x.created_at || '').slice(11, 19))}</td>
      <td>${esc(x.from_sku || '?')} → ${esc(x.to_sku)}</td>
      <td>${stateBadge(x.state)}<br><span class="hint">${esc(x.desired_sku || '')}</span></td>
      <td>${esc(x.confirmed_sku || '—')}<br><span class="hint">${esc(x.platform_state || '')}</span></td>
      <td>${esc(x.evidence || '—')}<br><span class="hint">截止 ${esc(x.deadline_at || '—')}</span></td>
      <td>${actions.join('') || '—'}</td></tr>`;
  }).join('') : '<tr><td colspan="6">暂无切品事务</td></tr>';
}

function renderCatalog(cat, s) {
  $('catalog-version').textContent = cat.version;
  const skuSel = $('fact-sku');
  const skus = cat.products.map((p) => p.sku);
  const sig = skus.join(',');
  if (skuSel.dataset.sig !== sig) {
    skuSel.dataset.sig = sig;
    const keep = skuSel.value;
    skuSel.innerHTML = cat.products.map((p) => `<option value="${esc(p.sku)}">${esc(p.sku)} · ${esc(p.name)}</option>`).join('');
    if (skus.includes(keep)) skuSel.value = keep;
  }
  cardButtons(cat.products);
  renderFacts();
  const p = $('fact-field');
  if (!p.options.length) {
    p.innerHTML = FIELDS.map(([v, label]) => `<option value="${v}">${label}（${v}）</option>`).join('');
  }
  const products = cat.products.map((x) => `${x.sku} ${x.name}`).join('；');
  $('system-table').dataset.products = products;
}

function currentFacts() {
  if (!catalog) return [];
  const sku = $('fact-sku').value;
  return (catalog.products.find((p) => p.sku === sku) || {}).facts || [];
}

function renderFacts() {
  const rows = currentFacts();
  $('facts-body').innerHTML = rows.length ? rows.map((f) => `<tr>
    <td>${esc(FIELDS.find((x) => x[0] === f.field)?.[1] || f.field)}<br><span class="hint">${esc(f.field)}</span></td>
    <td>${esc(f.value)}</td><td>${esc(f.unit || '—')}</td><td>${esc(f.condition || '—')}</td>
    <td>${esc(f.source_quote || '—')}</td>
    <td>${badge(f.is_test ? '测试' : '已核验', f.is_test ? 'warn' : 'ok')}</td>
    <td>${esc(f.valid_from || '—')} ~ ${esc(f.valid_to || '—')}</td>
    <td><button data-fact="${esc(f.field)}">编辑</button></td></tr>`).join('')
    : '<tr><td colspan="8">该 SKU 还没有已发布资料</td></tr>';
}

function renderQueue(s) {
  const q = s.queue || [];
  $('queue-body').innerHTML = q.length
    ? q.map((u) => `<tr><td>${esc(u.kind)}</td><td>${esc(u.sku)}</td><td>${esc(u.text)}</td>
        <td>${badge(u.state, u.state === 'dispatching' ? 'ok' : 'warn')}</td><td>${esc(u.reason || '—')}</td></tr>`).join('')
    : '<tr><td colspan="5">空</td></tr>';
}

function renderInbox(data) {
  const rows = (data.inbox || []).slice(0, 20);
  $('inbox-body').innerHTML = rows.length ? rows.map((x) => `<tr>
    <td>${esc((x.created_at || '').slice(11, 19))}</td><td>${esc(x.source)}</td>
    <td class="mono">${esc(String(x.event_id || '').slice(0, 10))}…</td><td>${esc(x.text)}</td>
    <td>${badge(x.state, x.state === 'answered' ? 'ok' : x.state === 'expired' || x.state === 'rejected' ? 'bad' : 'warn')}</td>
    <td>${esc(x.reason || '—')}${x.sku ? ' · ' + esc(x.sku) : ''}${x.field ? ' / ' + esc(x.field) : ''}</td></tr>`).join('')
    : '<tr><td colspan="6">暂无收件</td></tr>';
}

function renderStudio(cat) {
  const products = cat.products || [];
  $('products-body').innerHTML = products.length ? products.map((p) => `<tr>
    <td><b>${esc(p.sku)}</b></td><td>${esc(p.name)}</td><td>${badge(p.status || 'draft', p.status === 'active' ? 'ok' : 'warn')}</td>
    <td>${esc((p.aliases || []).join(' / ') || '—')}</td><td>${esc((p.facts || []).length)} 条</td></tr>`).join('')
    : '<tr><td colspan="5">暂无商品</td></tr>';

  const sel = $('script-sku');
  const sig = products.map((p) => p.sku).join(',');
  if (sel.dataset.sig !== sig) {
    sel.dataset.sig = sig;
    const keep = sel.value;
    sel.innerHTML = products.map((p) => `<option value="${esc(p.sku)}">${esc(p.sku)} · ${esc(p.name)}</option>`).join('');
    if (products.some((p) => p.sku === keep)) sel.value = keep;
  }
  if (!sel.value && products.length) sel.value = products[0].sku;
  if (!sel.dataset.loaded) { sel.dataset.loaded = '1'; renderScriptEditor(true); }
}

function scriptTexts(sku) {
  return (catalog?.scripts || []).filter((x) => x.sku === sku).map((x) => x.text);
}

function renderScriptEditor(force) {
  const sku = $('script-sku').value;
  const texts = scriptTexts(sku);
  const box = $('script-editor');
  const sig = sku + '|' + texts.length + '|' + texts.join('\n').length;
  if (!force && box.dataset.sig === sig) return;
  if (!force && box.contains(document.activeElement)) return;
  box.dataset.sig = sig;
  box.innerHTML = texts.length ? texts.map((t, i) => `<label>第 ${i + 1} 段</label>
    <textarea data-script="${i}" rows="3">${esc(t)}</textarea>`).join('')
    : '<p class="hint">该 SKU 还没有循环脚本，可在下方新增商品后保存脚本。</p>';
}

function renderUtterances(data) {
  const rows = (data.utterances || []).slice(0, 15);
  $('utt-body').innerHTML = rows.length ? rows.map((u) =>
    `<tr><td>${esc((u.created_at || '').slice(11, 19))}</td><td>${esc(u.kind)}</td><td>${esc(u.text)}</td>
     <td>${esc(u.state + (u.reason ? ' · ' + u.reason : ''))}</td></tr>`).join('')
    : '<tr><td colspan="4">暂无播报</td></tr>';
}

function renderAudit(data) {
  const rows = (data.audit || []).slice(0, 25);
  $('audit-body').innerHTML = rows.length ? rows.map((a) =>
    `<tr><td>${esc((a.at || '').slice(11, 19))}</td><td>${esc(a.action)}</td><td>${esc(a.actor)}</td><td>${esc(a.detail)}</td></tr>`).join('')
    : '<tr><td colspan="4">暂无记录</td></tr>';
}

function renderSystem(s, h, caps) {
  $('caps-table').innerHTML = [
    ['运行模式 mode', s.mode || '—'], ['商品卡模式 card_mode', s.card_mode || '—'],
    ['可发起切品', caps?.can_request ? '是' : '否'], ['可核验回执', caps?.can_verify ? '是' : '否'],
    ['平台卡状态', `${caps?.platform_state || '—'} · epoch ${caps?.card_epoch ?? '—'}`],
    ['引擎正在说话', h.engine_speaking ? '是' : '否'],
    ['控制器绑定', '仅 127.0.0.1'],
    ['舞台鉴权', '一次性 ticket + 租约（45 秒心跳）'],
  ].map(([k, v]) => `<tr><th style="width:42%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');
  $('system-table').innerHTML = [
    ['引擎地址', h.engine || '—'], ['引擎可达', h.engine_reachable ? '是' : '否'],
    ['运行模式', s.mode || '—'], ['商品卡模式', s.card_mode || '—'],
    ['实时音色', s.config?.voice_id || '—'], ['数字人形象', s.config?.avatar_id || '—'], ['房间', s.room || ROOM],
    ['资料版本', `v${s.stats?.catalog_version ?? '—'}`], ['收件箱', JSON.stringify(s.stats?.inbox || {})],
    ['控制器', location.origin], ['舞台链接', stageUrl || '（未生成）'],
  ].map(([k, v]) => `<tr><th style="width:34%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');
}

/* ---- 数字人形象 / 声音 / 大模型 ---- */
let modelsLoaded = false;
function setVal(id, v) {
  const el = $(id);
  if (el && document.activeElement !== el) el.value = v ?? '';
}
function renderAvatarGrid(list, current) {
  const box = $('avatar-grid');
  if (!box) return;
  const avs = list || [];
  $('avatar-current').textContent = '当前：' + (current || '未选择');
  if (!avs.length) { box.innerHTML = '<p class="hint">没有找到形象目录。检查引擎 data/avatars 是否存在。</p>'; return; }
  box.innerHTML = avs.map((a) => `
    <div class="avatar-card ${a.current ? 'current' : ''}">
      <div class="thumb">${a.thumb ? `<img src="${esc(a.thumb)}" alt="${esc(a.id)}" loading="lazy">` : '无缩略图'}</div>
      <div class="name">${esc(a.name)}</div>
      <div class="meta">帧数 ${esc(a.frames)} · ${a.has_coords ? '已训练' : '缺少 coords.pkl'}${a.current ? ' · 当前选中' : ''}</div>
      <button data-avatar="${esc(a.id)}" class="${a.current ? '' : 'primary'}">${a.current ? '当前形象' : '选择此形象'}</button>
    </div>`).join('');
}
function renderDanmaku(dm) {
  if (!dm || !dm.receiver) return;
  const r = dm.receiver;
  $('dm-state').textContent = r.running ? `运行中（${r.uptime}s）` : '未启动';
  $('dm-state').className = r.running ? 'ok-text' : '';
  $('dm-url').textContent = r.url || '—';
  $('dm-counts').textContent =
    `收到 ${r.received || 0} · 回答 ${r.answered || 0} · 忽略 ${r.ignored || 0} · 重复 ${r.duplicates || 0} · 错误 ${r.errors || 0}`;
  if (r.last_error) {
    $('dm-error').style.display = '';
    $('dm-error').textContent = '最近错误：' + r.last_error;
  } else {
    $('dm-error').style.display = 'none';
  }
  if (!dmInit && dm.config) {
    $('dm-host').value = dm.config.host || '127.0.0.1';
    $('dm-port').value = dm.config.port || 8040;
    $('dm-room').value = dm.config.room || ROOM;
    dmInit = true;
  }
  const rows = r.recent || [];
  $('dm-recent').innerHTML = rows.length ? rows.slice().reverse().map((e) =>
    `<tr><td>${esc(e.at)}</td><td>${esc(e.type)}</td><td>${esc(e.nickname)}</td><td>${esc(e.content)}</td>` +
    `<td>${esc(e.state)}</td><td>${esc(e.detail || '—')}</td></tr>`).join('')
    : '<tr><td colspan="6">暂无事件</td></tr>';
}

function renderModels(s) {
  const c = (s && s.config) || {};
  if (!c.llm || !c.tts) return;
  const llm = c.llm, ttsc = c.tts;
  if (!modelsLoaded && !document.activeElement.closest('#sec-models')) {
    $('llm-enabled').checked = !!llm.enabled;
    setVal('llm-mode', llm.mode || 'assist');
    setVal('llm-base', llm.base_url || '');
    setVal('llm-model', llm.model || '');
    setVal('llm-temp', llm.temperature ?? 0.4);
    setVal('llm-prompt', llm.system_prompt || '');
    $('tts-enabled').checked = !!ttsc.enabled;
    setVal('tts-base', ttsc.base_url || '');
    setVal('tts-model', ttsc.model || '');
    setVal('tts-voice', ttsc.voice || '');
    setVal('tts-format', ttsc.format || 'wav');
    $('break-in-enabled').checked = !!(c.break_in && c.break_in.enabled);
    $('break-in-soft').checked = !(c.break_in && c.break_in.soft === false);
    modelsLoaded = true;
  }
  $('llm-key').placeholder = llm.api_key_set ? '已保存（留空不修改）' : '输入 API Key（本地服务可留空）';
  $('tts-key').placeholder = ttsc.api_key_set ? '已保存（留空不修改）' : '输入 API Key（本地服务可留空）';
  const sel = $('voice-select');
  const voices = c.voices || [];
  if (sel.options.length !== voices.length || sel.dataset.build !== voices.map((v) => v.voice_id).join(',')) {
    sel.innerHTML = voices.map((v) => `<option value="${esc(v.voice_id)}">${esc(v.label)}</option>`).join('');
    sel.dataset.build = voices.map((v) => v.voice_id).join(',');
  }
  if (!document.activeElement.isSameNode(sel)) sel.value = c.voice_id || (voices[0] && voices[0].voice_id) || '';
  renderAvatarGrid(c.avatars, c.avatar_id);
}
async function loadAvatarTasks() {
  try {
    const r = await api('/v1/avatars/tasks');
    const tasks = r.tasks || r.data || (Array.isArray(r) ? r : []);
    $('avatar-tasks-body').innerHTML = (tasks || []).length ? tasks.map((t) => `<tr>
      <td>${esc(t.task_id || t.id || '—')}</td><td>${esc(t.avatar_id || '—')}</td><td>${esc(t.model_type || t.model || '—')}</td>
      <td>${esc(t.progress ?? t.percent ?? '—')}</td><td>${esc(t.status || '—')}</td><td>${esc(t.error_msg || t.message || t.error || '')}</td>
    </tr>`).join('') : '<tr><td colspan="6" class="hint">暂无生成任务</td></tr>';
  } catch (e) { /* 引擎未起时静默 */ }
}

async function waitStageReleased(maxMs) {
  const started = Date.now();
  while (Date.now() - started < maxMs) {
    await new Promise((r) => setTimeout(r, 1000));
    try {
      const s = await api('/v1/state');
      latest = s;
      if (!s.stage?.sessionid) return true;
    } catch (e) { /* 轮询失败时继续等 */ }
  }
  return false;
}

async function openStage(copyOnly) {
  if (!copyOnly) {
    const st = await api('/v1/state');
    latest = st;
    if (st.stage?.state === 'live') {
      const go = confirm('舞台已在另一个窗口连接。\n\n引擎同时只允许 1 个舞台会话，旧窗口没关时新窗口一定连不上。\n\n请先关闭旧舞台窗口（不是控制台），关闭后点“确定”，我会等旧会话释放后再打开。');
      if (!go) return '已取消：请先关闭旧舞台窗口，再点“打开舞台”。';
      const freed = await waitStageReleased(50000);
      if (!freed) throw new Error('旧舞台仍未释放（可能窗口还在后台）。请关闭旧舞台标签/窗口，或点“强制释放舞台会话”后再试。');
    }
  }
  const t = await api('/v1/stage/ticket', {});
  const av = latest?.config?.avatar_id || '';
  stageUrl = location.origin + '/stage?ticket=' + encodeURIComponent(t.ticket)
    + (av ? '&avatar=' + encodeURIComponent(av) : '');
  $('stage-link').value = stageUrl;
  if (copyOnly) {
    try { await navigator.clipboard.writeText(stageUrl); } catch (e) {
      $('stage-link').select(); document.execCommand('copy');
    }
    return { copied: true, url: stageUrl, note: '链接 15 分钟内有效；打开舞台后不要再刷新旧页面。' };
  }
  window.open(stageUrl, '_blank');
  return { opened: true, url: stageUrl, ticket_ttl_seconds: 900 };
}

/* ---- auth ---- */
$('btn-login').onclick = async () => {
  const pwd = $('login-pwd').value;
  try {
    const r = await fetch('/v1/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin', body: JSON.stringify({ password: pwd }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
    $('login-pwd').value = '';
    hideLogin();
    refresh();
    loadAvatarTasks();
  } catch (e) {
    $('login-msg').textContent = '登录失败：' + e.message;
  }
};
$('login-pwd').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') $('btn-login').click(); });
$('btn-logout').onclick = async () => { try { await fetch('/v1/logout', { method: 'POST', credentials: 'same-origin' }); } catch (e) {} location.reload(); };

/* ---- live ---- */
$('btn-open-stage').onclick = () => act(() => openStage(false));
$('btn-copy-stage').onclick = () => act(() => openStage(true));
$('btn-refresh').onclick = () => refresh();
$('btn-release-stage').onclick = () => act(async () => {
  if (!confirm('强制释放舞台登记会断开当前页面与引擎的会话关系；OBS 里的画面会停。确定吗？')) return '已取消';
  return api('/v1/stage/release', {});
});
$('btn-pause').onclick = () => act(() => api('/v1/playout/actions', { action: 'pause' }));
$('btn-resume').onclick = () => act(() => api('/v1/playout/actions', { action: 'resume' }));
$('btn-loop-on').onclick = () => act(() => api('/v1/playout/actions', { action: 'loop_on' }));
$('btn-loop-off').onclick = () => act(() => api('/v1/playout/actions', { action: 'loop_off' }));
$('btn-skip').onclick = () => act(() => api('/v1/playout/actions', { action: 'skip' }));
$('btn-estop').onclick = () => act(async () => {
  if (!confirm('急停会立即停止派发、清空队列并静音。确定吗？')) return '已取消';
  return api('/v1/playout/actions', { action: 'estop' });
});

$('card-buttons').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-card]');
  if (!b) return;
  const sku = b.dataset.card;
  act(() => api('/v1/catalog/rooms/set-card', { sku, card_id: `mock-${sku}` }));
});

/* ---- switches ---- */
$('btn-switch').onclick = () => act(async () => {
  const to = $('switch-to').value;
  if (!to) return '没有可切的目标 SKU';
  return api('/v1/catalog/switches', {
    room_id: ROOM, to_sku: to,
    expected_card_epoch: latest?.card?.card_epoch ?? null,
    request_id: crypto.randomUUID(),
  });
});

$('switch-body').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-switch]');
  if (!b) return;
  const id = b.dataset.switch;
  const action = b.dataset.act;
  const sw = (latest?.switches || []).find((x) => x.id === id);
  if (!sw) { show('找不到该切品事务，请刷新'); return; }
  if (action === 'fail') {
    act(() => api(`/v1/catalog/switches/${id}/fail`, { reason: 'operator_cancel' }));
    return;
  }
  if (action === 'confirm') {
    act(async () => {
      const caps = await api('/v1/card-capabilities');
      if (!caps.can_verify) return '当前模式没有可核验的回执，不能确认；请人工对账或走平台回执';
      return api(`/v1/catalog/switches/${id}/confirmations`, {
        kind: caps.mode === 'mock' ? 'mock' : 'manual',
        observed_card_id: `mock-${sw.to_sku}`,
        room_id: ROOM,
        expected_card_epoch: latest?.card?.card_epoch,
        evidence: '本地模拟回执',
      });
    });
    return;
  }
  if (action === 'reconcile') {
    const actual = window.prompt(`核对平台中控：实际看到的是哪个 SKU？（${sw.from_sku} / ${sw.to_sku}）`, sw.to_sku);
    if (!actual) return;
    const sku = actual.trim().toUpperCase();
    if (![sw.from_sku, sw.to_sku].includes(sku)) { show('只能填本次事务的旧 SKU 或目标 SKU'); return; }
    act(() => api(`/v1/catalog/switches/${id}/reconcile`, {
      room_id: ROOM, kind: 'mock', observed_card_id: `mock-${sku}`,
      expected_card_epoch: latest?.card?.card_epoch, evidence: '人工目视核对平台中控',
    }));
  }
});

/* ---- comments ---- */
$('btn-send').onclick = () => act(() => api('/v1/events/comments', {
  source: 'manual', room_id: ROOM, text: $('comment-text').value,
  event_id: crypto.randomUUID(), occurred_at: new Date().toISOString(),
}));
$('btn-preview').onclick = () => act(() => api('/v1/qa/preview', { text: $('comment-text').value, room_id: ROOM }));
$('quick-comments').innerHTML = QUICK.map((t) => `<button data-quick="${esc(t)}">${esc(t)}</button>`).join('');
$('quick-comments').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-quick]');
  if (!b) return;
  $('comment-text').value = b.dataset.quick;
});

/* ---- 视频号弹幕接收器 ---- */
$('btn-dm-start').onclick = () => act(async () => {
  const r = await api('/v1/danmaku', {
    action: 'start', host: $('dm-host').value.trim(), port: Number($('dm-port').value),
    room: $('dm-room').value.trim(),
  });
  dmInit = true;
  $('dm-result').textContent = `已启动：${r.receiver.url}`;
  return r;
});
$('btn-dm-stop').onclick = () => act(async () => {
  const r = await api('/v1/danmaku', { action: 'stop' });
  $('dm-result').textContent = '接收器已停止';
  return r;
});
$('btn-dm-refresh').onclick = () => refresh();
$('btn-dm-copy').onclick = async () => {
  const url = $('dm-url').textContent;
  if (!url || url === '—') return;
  try { await navigator.clipboard.writeText(url); $('dm-result').textContent = '已复制：' + url; }
  catch (e) { $('dm-result').textContent = '复制失败，请手动选择地址'; }
};
$('btn-dm-test').onclick = async () => {
  try {
    const r = await api('/v1/danmaku', {
      action: 'test', text: $('dm-text').value, nickname: $('dm-nickname').value || '模拟观众',
    });
    $('dm-result').textContent = JSON.stringify(r.result || r, null, 2);
    refresh();
  } catch (e) {
    $('dm-result').textContent = '模拟失败：' + e.message;
  }
};

/* ---- catalog ---- */
$('btn-facts-refresh').onclick = () => refresh();
$('fact-sku').onchange = () => renderFacts();
$('facts-body').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-fact]');
  if (!b) return;
  const f = currentFacts().find((x) => x.field === b.dataset.fact);
  if (!f) return;
  $('fact-field').value = f.field;
  $('fact-value').value = f.value || '';
  $('fact-unit').value = f.unit || '';
  $('fact-condition').value = f.condition || '';
  $('fact-quote').value = f.source_quote || '';
  $('fact-from').value = f.valid_from || '';
  $('fact-to').value = f.valid_to || '';
  $('fact-speakable').checked = !!f.speakable;
  $('fact-value').focus();
  show({ editing: f.field, sku: $('fact-sku').value, note: '修改后点保存会生成新资料版本' });
});
$('btn-fact').onclick = () => act(() => api('/v1/catalog/facts', {
  sku: $('fact-sku').value, field: $('fact-field').value, value: $('fact-value').value,
  unit: $('fact-unit').value, condition: $('fact-condition').value,
  source_quote: $('fact-quote').value, valid_from: $('fact-from').value,
  valid_to: $('fact-to').value, speakable: $('fact-speakable').checked,
}));

/* ---- studio ---- */
$('script-sku').onchange = () => renderScriptEditor(true);
$('btn-script-load').onclick = () => renderScriptEditor(true);
$('btn-script-save').onclick = () => act(async () => {
  const texts = [...document.querySelectorAll('#script-editor textarea')].map((t) => t.value.trim()).filter(Boolean);
  if (!texts.length) return '至少保留一段脚本';
  const r = await api('/v1/catalog/scripts', { sku: $('script-sku').value, texts });
  if (catalog) catalog.scripts = r.scripts;
  renderScriptEditor(true);
  return r;
});
$('btn-product').onclick = () => act(async () => {
  const r = await api('/v1/catalog/products', {
    sku: $('product-sku').value, name: $('product-name').value,
    aliases: $('product-aliases').value, status: $('product-status').value,
  });
  $('product-sku').value = ''; $('product-name').value = ''; $('product-aliases').value = '';
  return r;
});
$('btn-clear-queue').onclick = () => act(async () => {
  if (!confirm('只取消尚未开播的句子，不会打断正在说的这一句。确定吗？')) return '已取消';
  return api('/v1/playout/actions', { action: 'clear_queue' });
});

/* ---- avatar ---- */
$('avatar-grid').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-avatar]');
  if (!b) return;
  if (b.textContent.includes('当前形象')) return;
  act(async () => {
    const r = await api('/v1/avatars/select', { avatar_id: b.dataset.avatar });
    modelsLoaded = false;
    return r;
  });
});
$('btn-engine-restart').onclick = () => {
  if (!confirm('重启引擎会断开当前舞台并清空 WebRTC 会话。\n\n确定重启以应用新形象吗？重启后需要重新打开舞台。')) return;
  act(async () => {
    $('avatar-task-msg').textContent = '正在重启引擎（最多 60 秒）…';
    const r = await api('/v1/engine/restart', {});
    $('avatar-task-msg').textContent = r.note || '引擎已重启';
    $('stage-link').value = '';
    return r;
  });
};
$('avatar-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const file = $('avatar-video').files[0];
  if (!file) { $('avatar-task-msg').textContent = '请选择一段正脸说话视频'; return; }
  let aid = $('avatar-id').value.trim();
  if (!aid) { aid = 'wav2lip256_' + Date.now().toString(36); $('avatar-id').value = aid; }
  const fd = new FormData();
  fd.append('model', $('avatar-model').value);
  fd.append('avatar_id', aid);
  fd.append('video_file', file);
  fd.append('img_size', $('avatar-size').value || '256');
  fd.append('bbox_shift', $('avatar-bbox').value || '0');
  fd.append('pads', $('avatar-pads').value || '0 10 0 0');
  fd.append('face_det_batch_size', $('avatar-facedet').value || '4');
  try {
    $('avatar-task-msg').textContent = '正在上传并提交生成任务…';
    const r = await upload('/v1/avatars/generate', fd);
    $('avatar-task-msg').textContent = '任务已提交：' + JSON.stringify(r).slice(0, 180);
    loadAvatarTasks();
  } catch (e) {
    $('avatar-task-msg').textContent = '提交失败：' + e.message;
  }
});
$('btn-avatar-refresh').onclick = () => { modelsLoaded = false; refresh(); loadAvatarTasks(); };

/* ---- voices / llm / tts ---- */
$('btn-voice-select').onclick = () => act(async () => {
  const custom = $('voice-custom').value.trim();
  const vid = custom || $('voice-select').value;
  const r = await api('/v1/voices/select', { voice_id: vid, custom: !!custom });
  $('voice-custom').value = '';
  $('voice-msg').textContent = `已应用 ${r.voice_id}（下一句起生效）`;
  return r;
});
$('btn-voice-preview').onclick = () => act(async () => {
  $('voice-msg').textContent = '正在合成试听…';
  const r = await api('/v1/voices/preview', { text: $('voice-preview-text').value });
  $('voice-msg').textContent = r.note || '试听完成';
  return r;
});
$('btn-llm-save').onclick = () => act(async () => {
  const p = {
    enabled: $('llm-enabled').checked, mode: $('llm-mode').value,
    base_url: $('llm-base').value.trim(), model: $('llm-model').value.trim(),
    temperature: parseFloat($('llm-temp').value || '0.4'),
    system_prompt: $('llm-prompt').value,
  };
  const key = $('llm-key').value.trim();
  if (key) p.api_key = key;
  const r = await api('/v1/models/llm/save', p);
  $('llm-key').value = '';
  $('llm-msg').textContent = '已保存';
  modelsLoaded = false;
  return r;
});
$('btn-break-in').onclick = () => act(async () => {
  const r = await api('/v1/break-in', {
    enabled: $('break-in-enabled').checked,
    soft: $('break-in-soft').checked,
  });
  const b = r.break_in || {};
  $('result').textContent = '弹幕优先：' + (b.enabled ? '已开启' : '已关闭')
    + '（' + (b.soft ? '等当前这句说完再答，不掐断话术' : '立刻打断当前句') + '；答完自动恢复讲解）';
  modelsLoaded = false;
  return r;
});

$('btn-llm-test').onclick = () => act(async () => {
  $('llm-msg').textContent = '正在调用模型…';
  try {
    const r = await api('/v1/models/llm/test', {});
    $('llm-msg').textContent = `连接成功：${r.reply || ''}（${r.latency_ms} ms）`;
    return r;
  } catch (e) {
    $('llm-msg').textContent = '连接失败：' + e.message;
    throw e;
  }
});
$('btn-tts-save').onclick = () => act(async () => {
  const p = {
    enabled: $('tts-enabled').checked, base_url: $('tts-base').value.trim(),
    model: $('tts-model').value.trim(), voice: $('tts-voice').value.trim(),
    format: $('tts-format').value,
  };
  const key = $('tts-key').value.trim();
  if (key) p.api_key = key;
  const r = await api('/v1/models/tts/save', p);
  $('tts-key').value = '';
  $('tts-msg').textContent = '已保存';
  modelsLoaded = false;
  return r;
});
$('btn-tts-test').onclick = () => act(async () => {
  $('tts-msg').textContent = '正在合成测试音频…';
  try {
    const r = await api('/v1/models/tts/test', {});
    $('tts-msg').textContent = `合成成功：${r.bytes} 字节 / ${r.latency_ms} ms`;
    return r;
  } catch (e) {
    $('tts-msg').textContent = '合成失败：' + e.message;
    throw e;
  }
});

/* ---- help ---- */
$('btn-help').onclick = () => { $('help-modal').hidden = false; };
$('btn-help-close').onclick = () => { $('help-modal').hidden = true; };
$('help-modal').addEventListener('click', (ev) => { if (ev.target === $('help-modal')) $('help-modal').hidden = true; });

/* ---- boot ---- */
api('/v1/state').then(() => { hideLogin(); refresh(); loadAvatarTasks(); })
  .catch(() => showLogin('请输入操作口令。'));
setInterval(() => { if (authed) refresh(); }, 2000);
setInterval(() => { if (authed) loadAvatarTasks(); }, 8000);