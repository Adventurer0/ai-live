const $ = (id) => document.getElementById(id);
function roomId() {
  if (!latest?.room) throw new Error('尚未取得直播间信息，请稍后再试');
  return latest.room;
}
const FIELDS = [
  ['weight', '重量'], ['size', '尺寸'], ['battery', '电池能量'], ['detach', '电池拆装'],
  ['charging', '充电时间'], ['range', '续航'], ['load', '承重'], ['warranty', '保修'], ['price', '价格'],
  ['capacity', '箱内容量'], ['material', '框体材质'], ['handle', '拉杆'], ['tires', '轮胎'],
  ['motor', '电机'], ['brake', '刹车'], ['lighting', '车灯'], ['speed', '速度'], ['lock', '箱锁'],
  ['operation', '骑行操作'], ['places', '使用场地'], ['pack', '随箱配件'], ['cable', '充电线'],
  ['options', '套餐选择'], ['brand', '品牌和产地'], ['cert', '认证说明'], ['returns', '退换条件'], ['repair', '人为损坏维修'],
];
const QUICK = [
  '这个电池能拆下来吗？', 'A09 多重', 'A11 多重', 'A12 多重', 'A12 电池多少Wh',
  'A12 能骑多远', 'A12 能带上飞机吗', '多少钱', '今天天气怎么样',
];
let authed = false;
let latest = null;
let catalog = null;
let jumpToScript = '';
// 只记录操作员这一次主动提交的去向。后台轮询不改变页面或输入焦点。
let correction = null;
function clearFieldIssue(){
  if($('field-error') && $('toast')?.classList.contains('failure') &&
     $('toast').textContent.endsWith($('field-error').textContent)) $('toast').hidden=true;
  document.querySelectorAll('.needs-input').forEach(node=>{
    node.classList.remove('needs-input');
    node.removeAttribute('aria-invalid');
    node.removeAttribute('aria-errormessage');
  });
  $('field-error')?.remove();
}
function pointAt(field, message='', context=field){
  clearFieldIssue();
  if(!field)return;
  if(message){
    const hint=document.createElement('small');
    hint.id='field-error';hint.className='field-error';hint.setAttribute('role','alert');
    hint.textContent=message;
    const owner=field.closest('.review-date-row,label,.sh-line')||field;
    owner.after(hint);
    field.classList.add('needs-input');
    field.setAttribute('aria-invalid','true');
    field.setAttribute('aria-errormessage',hint.id);
  }
  requestAnimationFrame(()=>{
    if(field.isConnected && field.getClientRects().length){
      field.focus({preventScroll:true});
      context.scrollIntoView({block:'center',inline:'nearest'});
    }
  });
}
document.addEventListener('input',e=>{
  if(e.target.classList.contains('needs-input'))clearFieldIssue();
});
function openCorrection(kind,sku,fromShop=true){
  correction={kind,sku,fromShop,pending:true};
  if(kind==='script')jumpToScript=sku;
  const hash=kind==='script'?'#sec-studio':'#sec-catalog';
  if(location.hash===hash)navigate();else location.hash=hash;
}
let stageUrl = '';
let dmInit = false;

function esc(v) {
  return String(v ?? '—').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
function show(obj) {
  $('result').textContent = feedbackText(obj);
}
function badge(text, cls) {
  return `<span class="badge ${cls || ''}">${esc(text)}</span>`;
}
function showLogin(msg) {
  authed = false;
  correction=null;jumpToScript='';
  Replies.reset();
  AvatarJobs.reset();
  clearTimeout(timer);
  document.body.classList.add('locked');
  $('help-modal').hidden = true;
  $('toast').hidden = true;
  $('login').style.display = 'grid';
  $('login-msg').textContent = msg || '';
}
function hideLogin() {
  authed = true;
  document.body.classList.remove('locked');
  $('login').style.display = 'none';
}

async function api(path, body, method) {
  const opts = { headers: { 'Content-Type': 'application/json' }, cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) { opts.method = method || 'POST'; opts.body = JSON.stringify(body); }
  if (path === '/v1/dashboard') opts.signal = AbortSignal.timeout(6000);
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401) { const msg = authed ? '登录已失效，请重新输入口令。' : ''; showLogin(msg); throw new Error(msg || '未登录'); }
  if (!r.ok) throw Object.assign(new Error(data.error || `HTTP ${r.status}`),{issues:data.issues});
  return data;
}

let page = 'sec-live';
let lastSample = null;
let polling = false;
let queued = false;
let timer, toastTimer;
const loading = new Map();

function feedback(message, error = false) {
  const box = $('toast');
  clearTimeout(toastTimer);
  box.textContent = message;
  box.hidden = false;
  box.classList.toggle('failure', error);
  toastTimer = setTimeout(() => { box.hidden = true; }, error ? 6200 : 3000);
}

function feedbackText(result) {
  if (typeof result === 'string') return result;
  if (result?.break_in?.enabled != null) {
    if (!result.break_in.enabled) return '弹幕优先已关闭';
    if (!result.break_in.soft && result.break_in.wait_ready) return '已保存，回答备好再打断讲解';
    return result.break_in.soft ? '已保存，等当前讲解结束后回答' : '已保存，立即打断讲解并优先回答';
  }
  if (result?.answer) {
    const via = {preset:'预设',llm_cached:'模型回答复用',simple:'简单互动',llm:'大模型',llm_blocked:'模型内容未核实，已用规则',llm_timeout:'模型等待超时，转本机处理',llm_fallback:'模型失败，转规则',rules:'规则'}[result.answer_provider];
    return (via ? via + ' · ' : '') + result.answer;
  }
  if (result?.spoken) return '预览 · ' + result.spoken;
  if (result?.state === 'error') return '处理失败 · ' + (result.error || '未知错误');
  if (result?.state === 'silent' || result?.action === 'silent') return '本次不回应 · ' + (Studio.reason(result) || '未命中商品问题');
  return result?.note || '操作已完成';
}

async function act(fn) {
  const button = document.activeElement?.closest('button');
  if (button?.dataset.busy) return;
  if (button) button.dataset.busy = '1';
  try {
    const result = await fn();
    if (page === 'sec-comments') show(result);
    feedback(feedbackText(result));
    loadDetails();
  } catch (e) {
    feedback('操作失败 · ' + e.message, true);
    if (page === 'sec-comments') show(e.message);
  } finally {
    if (button) delete button.dataset.busy;
    refresh();
  }
}

function navigate() {
  const target = location.hash === '#sec-utter' ? '#sec-queue' : location.hash;
  const links = [...document.querySelectorAll('nav a')];
  const link = links.find(a => a.hash === target) || links[0];
  page = link.hash.slice(1);
  if (page!=='sec-avatar') TrialPanel.closeVideo();
  clearFieldIssue();
  if(correction && page!==(correction.kind==='script'?'sec-studio':'sec-catalog')){
    correction=null;jumpToScript='';
    $('price-guide').hidden=true;
    $('review-back').hidden=true;
    if(catalog)updateReview();
  }
  links.forEach(a => {
    if (a === link) a.setAttribute('aria-current','page');
    else a.removeAttribute('aria-current');
  });
  $('page-title').textContent = link.textContent;
  document.querySelectorAll('main > section').forEach(s => {
    s.hidden = s.id !== page && !(page === 'sec-queue' && s.id === 'sec-utter');
  });
  if (authed && lastSample) {
    draw(lastSample);
    loadDetails();
  }
  window.scrollTo(0,0);
  if (location.hash === '#sec-utter') $('sec-utter').scrollIntoView();
}

function draw(sample) {
  const {state:s, health:h, caps, dm, inbox} = sample;
  // 与排播门禁一致。其他商品的冲突仅在货架提示，不阻止当前商品。
  s.card.shelf_warning = sample.shop?.script_warnings?.[s.card.sku] || '';
  // 演练允许使用普通稿，但已绑定的点播商品仍须核对正式稿。
  const currentProduct=s.card.shelf_warning && catalog?.version===s.stats.catalog_version &&
    catalog?.products?.find(p=>p.sku===s.card.sku);
  s.card.needs_review=!!s.card.sku && (s.card.script_ready===false ||
    (currentProduct?.status==='active' && !currentProduct.script_review?.valid));
  latest = s;
  const expiry=$('fact-expiry-alert'), notice=s.card.script_fact_notice;
  expiry.hidden=!notice;
  if(notice){
    expiry.textContent='「'+(s.card.name||s.card.sku)+'」'+notice+'。长期有效的讲稿仍按原文循环，请核对稿内的相关说法。 查看商品资料 ›';
    expiry.onclick=()=>openCorrection('facts',s.card.sku,false);
  }
  Studio.render(s,h,inbox,dm,sample.desktop);
  DigiDesktop.draw(sample);
  LiveTools.draw(sample);
  Showcase.draw(sample);
  if (page === 'sec-models') drawVoice(s.playout);
  if (page === 'sec-system') {
    renderLive(s,h);
    renderSystem(s,h,caps);
  } else if (page === 'sec-switch') {
    renderLive(s,h);
    renderSwitches(s,caps);
  } else if (page === 'sec-comments') {
    renderInbox(inbox);
    if (!$('break-in-enabled').dataset.edited) {
      $('break-in-enabled').checked = !!s.config.break_in.enabled;
      $('break-in-soft').checked = s.config.break_in.soft !== false;
      $('break-in-ready').checked = s.config.break_in.wait_ready === true;
      $('break-in-ready').disabled = $('break-in-soft').checked;
    }
  } else if (page === 'sec-danmaku') renderDanmaku(dm);
  else if (page === 'sec-queue') renderQueue(s);
}

// 慢速资源与直播状态独立。不同视图按需读取，同一资源最多一个在途请求。
function resource(key, fn, force=false) {
  const previous = loading.get(key);
  if (previous) {
    if (force) previous.again = true;
    return;
  }
  const job = {};
  loading.set(key,job);
  Promise.resolve().then(fn).catch(e => {
    if (authed) feedback('加载失败 · ' + e.message,true);
  }).finally(() => {
    loading.delete(key);
    if (job.again && authed) loadDetails();
  });
}

function loadDetails(force=true) {
  if (!authed || !latest) return;
  if (page === 'sec-switch' && (force || $('sh').hidden)) Showcase.load();
  if (page === 'sec-replies') Replies.load();
  if (page === 'sec-audit') resource('audit',async () => renderAudit(await api('/v1/audit')),force);
  if (page === 'sec-queue') resource('history',async () => renderUtterances(await api('/v1/utterances')),force);
  if (page === 'sec-avatar') AvatarJobs.poll(force);
  if ((page === 'sec-models' || page === 'sec-avatar') && force) {
    resource('models',async () => {
      const c = await api('/v1/config');
      if (page === 'sec-avatar') {renderAvatarGrid(c.avatars,c.avatar_id);AvatarJobs.models(c.avatar_limits)}
      if (page === 'sec-models') renderModels({config:c});
    },true);
  }
  if ((['sec-switch','sec-catalog','sec-studio'].includes(page) ||
       (page==='sec-live' && latest.card.shelf_warning)) &&
      (force || !catalog || catalog.version !== latest.stats.catalog_version)) {
    resource('catalog',async () => {
      const next = await api('/v1/catalog');
      if (!authed || (catalog && next.version < catalog.version)) return;
      catalog = next;
      renderCatalog(catalog,latest);
      renderStudio(catalog);
      if (page === 'sec-switch') renderSwitches(latest,lastSample.caps);
    },force);
  }
}

async function refresh() {
  if (!authed) return;
  if (polling) { queued = true; return; }
  clearTimeout(timer);
  polling = true;
  try {
    const sample = await api('/v1/dashboard');
    if (!authed) return;
    const first = !lastSample;
    lastSample = sample;
    draw(sample);
    loadDetails(first);
    $('sync').textContent = '已同步 ' + new Date().toTimeString().slice(0,8);
    $('sync-error').hidden = true;
  } catch (e) {
    if (authed) {
      $('sync').textContent = '同步中断';
      $('sync-error').textContent = '状态未更新，当前显示上次数据。正在重试 · ' + e.message;
      $('sync-error').hidden = false;
    }
  } finally {
    polling = false;
    const delay = queued ? 0 : 2000;
    queued = false;
    if (authed && !document.hidden) timer = setTimeout(refresh,delay);
  }
}

const STATE_LABEL = {
  preparing: '准备中', awaiting_confirmation: '等待回执', uncertain: '待对账',
  aborted: '已转人工', failed: '失败', reconciled: '已对账', committed: '已提交', cancelled: '已取消',
  live: '在线', stopped: '已停止', recovering: '恢复中',
};
function stateBadge(s) {
  const bad = ['failed', 'uncertain'].includes(s);
  const ok = ['committed', 'reconciled', 'live'].includes(s);
  return badge(STATE_LABEL[s] || s, bad ? 'bad' : ok ? 'ok' : 'warn');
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

  const card = s.card || {};
  const mock = s.card_mode === 'mock', manual = s.card_mode === 'manual';
  const simulated = card.confirmation_kind === 'mock' || (mock && !card.confirmation_kind);
  const useManual = manual && (card.confirmation_kind !== 'manual' || card.platform_state !== 'confirmed');
  $('card-current').textContent = (card.name || card.sku || '未选择') + ' · ' +
    (useManual || card.platform_state !== 'confirmed' ? '待核对' : '已确认') +
    (simulated ? ' · 本机演练卡' : card.card_id ? ' · 卡 ID ' + card.card_id : '');
  $('card-note').textContent = mock ? (s.mode === 'live' ? '直播模式不能使用演练卡，请改用人工核卡模式。' :
    '演练卡仅在本机生效，不会切换视频号商品卡。') : manual ?
    '请在伴侣中核实实际商品和卡 ID。直播模式只允许已启用的商品。' : '请在平台中控核对商品卡。';
  $('card-buttons').hidden = (!mock && !useManual) || (mock && s.mode === 'live');
  if ($('stage-link').value !== stageUrl) $('stage-link').value = stageUrl;
}

function cardButtons(products, s, caps, pending) {
  const box = $('card-buttons');
  const manual = s.card_mode === 'manual';
  const disabled = caps.can_set === false || pending;
  const sig = JSON.stringify([manual, disabled, products.map(p => [p.sku, p.name, p.status])]);
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = products.map((p) => '<button data-card="' + esc(p.sku) + '"' + (disabled ? ' disabled' : '') +
    '>' + (manual ? '核对当前商品 ' : '设为演练卡 ') + esc(p.status === 'active' && p.name ? p.name + ' · ' + p.sku : p.sku) + '</button>').join('') ||
    '<span class="hint">请先在商品与脚本中启用已核实的商品</span>';
}

function renderSwitches(s, caps) {
  const box = $('switch-to');
  const current = s.card?.sku;
  const rows = (s.switches || []).filter(x => !x.room_id || x.room_id === s.room);
  const pending = rows.some(x => ['preparing','awaiting_confirmation','uncertain','failed'].includes(x.state));
  const products = (catalog?.products || []).filter(p => s.mode !== 'live' || p.status === 'active');
  cardButtons(products, s, caps, pending);
  const sig = products.map(p => p.sku).join(',') + '|' + current;
  if (box.dataset.sig !== sig) {
    box.dataset.sig = sig;
    const keep = box.value;
    box.innerHTML = products.filter((p) => p.sku !== current)
      .map((p) => `<option value="${esc(p.sku)}">${esc(current || '?')} → ${esc(p.sku)}</option>`).join('');
    if ([...box.options].some((o) => o.value === keep)) box.value = keep;
  }
  const method = {manual:'人工核对',mock:'本机演练',local:'平台中控'}[caps.mode] || '未知模式';
  $('switch-caps').textContent = method + ' · 当前卡 ' + (caps.sku || '未登记') +
    (pending ? ' · 等待核对' : !caps.can_request ? ' · 暂不可切品' : ' · 可以发起切品');
  $('btn-switch').disabled = pending || !caps.can_request || !current || !box.value;
  if (!$('verify-card').hidden && (caps.can_set === false || Number($('verify-card').dataset.epoch) !== caps.card_epoch)) {
    $('verify-card').hidden = true;
  }
  $('switch-body').innerHTML = rows.length ? rows.map((x) => {
    const actions = [];
    if (caps.can_set !== false && x.state === 'awaiting_confirmation') {
      if (caps.mode === 'manual') actions.push('<button data-switch="' + esc(x.id) + '" data-act="confirm">核对实际卡</button>');
      else if (caps.can_verify) actions.push(`<button data-switch="${esc(x.id)}" data-act="confirm">模拟回执</button>`);
      actions.push(`<button data-switch="${esc(x.id)}" data-act="fail">标记失败</button>`);
    }
    if (caps.can_set !== false && caps.mode !== 'local' && ['uncertain', 'failed'].includes(x.state)) {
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
  const oldSku = skuSel.value;
  const skus = cat.products.map((p) => p.sku);
  const sig = JSON.stringify(cat.products.map(p => [p.sku,p.name]));
  if (skuSel.dataset.sig !== sig) {
    skuSel.dataset.sig = sig;
    const keep = skuSel.value;
    skuSel.innerHTML = cat.products.map((p) => `<option value="${esc(p.sku)}">${esc(p.sku)} · ${esc(p.name)}</option>`).join('');
    if (skus.includes(keep)) skuSel.value = keep;
    else if (skus.includes(s?.card?.sku)) skuSel.value = s.card.sku;
  }
  DigiDrafts.rememberSelection('fact',skuSel);
  renderFacts();
  const p = $('fact-field');
  if (!p.options.length) {
    p.innerHTML = FIELDS.map(([v, label]) => `<option value="${v}">${label}（${v}）</option>`).join('');
  }
  if (oldSku && oldSku !== skuSel.value) skuSel.onchange();
  else DigiDrafts.restore('fact',skuSel.value);
  if(page==='sec-catalog' && correction?.kind==='facts' && correction.pending){
    correction.pending=false;
    if(skus.includes(correction.sku)){
      skuSel.value=correction.sku;skuSel.onchange();
      pointAt(skuSel);
    }
  }
  if(page==='sec-catalog' && correction?.kind==='price' && correction.pending){
    correction.pending=false;
    const product=cat.products.find(p=>p.sku===correction.sku);
    if(product){
      skuSel.value=product.sku;
      skuSel.onchange();
      const existing=DigiDrafts.get('fact',product.sku);
      $('price-guide').hidden=false;
      $('price-guide-title').textContent='「'+product.name+'」缺少可用于口播的有效报价';
      $('price-guide-note').textContent=existing?'已保留这款商品的资料草稿。请先处理草稿，再核对价格、出处和有效期。':
        '请填写价格、出处原文和失效日期，勾选「可被口播」。每个套餐写一个金额，保存后重新核对正式稿。';
      if(!existing){
        const price=currentFacts().find(f=>f.field==='price');
        $('fact-field').value='price';
        if(price)fillFact(price);
      }
      pointAt($(existing?'fact-field':'fact-value'),'', $('price-guide'));
    }else feedback('该商品已不在列表中，请返回商品切换重新选择。',true);
  }
  const products = cat.products.map((x) => `${x.sku} ${x.name}`).join('；');
  $('system-table').dataset.products = products;
}

function currentFacts() {
  if (!catalog) return [];
  const sku = $('fact-sku').value;
  const product=catalog.products.find(p=>p.sku===sku);
  return [...(product?.expired_facts||[]), ...(product?.facts||[])];
}

function renderFacts() {
  const rows = currentFacts();
  $('facts-body').innerHTML = rows.length ? rows.map((f) => `<tr>
    <td>${esc(FIELDS.find((x) => x[0] === f.field)?.[1] || f.field)}<br><span class="hint">${esc(f.field)}</span></td>
    <td>${esc(f.value)}</td><td>${esc(f.unit || '—')}</td><td>${esc(f.condition || '—')}</td>
    <td>${esc(f.source_quote || '—')}</td>
    <td>${f.valid_to && f.valid_to<catalog.today ? badge('已过期','warn') :
      badge(f.is_test ? '测试' : '已核验', f.is_test ? 'warn' : 'ok')}</td>
    <td>${esc(f.valid_from || '—')} ~ ${esc(f.valid_to || '—')}</td>
    <td><button data-fact="${esc(f.field)}">编辑</button></td></tr>`).join('')
    : '<tr><td colspan="8">该 SKU 还没有已发布资料</td></tr>';
}

function renderQueue(s) {
  const q = s.queue || [];
  $('queue-body').innerHTML = q.length
    ? q.map((u) => `<tr><td>${esc(Studio.types[u.kind] || u.kind)}</td><td>${esc(u.sku)}</td><td>${esc(u.text)}</td>
        <td>${badge(Studio.states[u.state] || u.state, u.state === 'dispatching' ? 'ok' : 'warn')}</td><td>${esc(u.reason || '—')}</td></tr>`).join('')
    : '<tr><td colspan="5">空</td></tr>';
}

function renderInbox(data) {
  const rows = (data.inbox || []).slice(0, 20);
  $('inbox-body').innerHTML = rows.length ? rows.map((x) => `<tr>
    <td>${esc((x.created_at || '').slice(11, 19))}</td><td>${esc(Studio.messageSource(x))}</td>
    <td class="mono">${esc(String(x.event_id || '').replace(/^channels:/,'').slice(0, 10))}…</td><td>${esc(x.text)}${Studio.replyText(x)}</td>
    <td>${Studio.outcome(x)}</td>
    <td>${esc(Studio.reason(x) || '—')}${x.sku ? ' · ' + esc(x.sku) : ''}${x.field ? ' / ' + esc(x.field) : ''}</td></tr>`).join('')
    : '<tr><td colspan="6">暂无收件</td></tr>';
}

function renderStudio(cat) {
  ScriptImporter.sync(cat);
  const products = cat.products || [];
  const canDelete = Array.isArray(cat.trash);
  $('trash-toggle').hidden = !canDelete;
  $('trash-upgrade').hidden = canDelete;
  $('trash-toggle').textContent = '回收站 (' + (cat.trash || []).length + ')';
  $('trash-list').innerHTML = cat.trash?.length ? cat.trash.map(p=>
    `<div class="trash-row"><div>${esc(p.name)}<small>${esc(p.sku)} · ${esc((p.deleted_at || '').slice(0,16).replace('T',' '))}</small></div>
    <button data-restore-sku="${esc(p.sku)}" aria-label="恢复 ${esc(p.name)}">恢复</button></div>`
  ).join('') : '<p class="hint">回收站是空的</p>';
  if (!DigiDrafts.get('product') && cat.trash?.some(p=>p.sku === $('product-sku').value)) {
    for (const id of ['product-sku','product-name','product-aliases']) $(id).value = '';
    $('product-status').value = 'draft';
  }
  $('products-body').innerHTML = products.length ? products.map((p) => `<tr>
    <td><b>${esc(p.sku)}</b></td><td>${esc(p.name)}
      <button type="button" data-reply-sku="${esc(p.sku)}" aria-label="编辑规则回答 ${esc(p.name)}">规则回答 ›</button>
      ${p.status==='active'?`<button type="button" data-review-sku="${esc(p.sku)}" aria-label="核对正式稿 ${esc(p.name)}"
        class="${p.script_review?.valid && p.script_review.until!==cat.today?'':'due'}">核对正式稿 ›</button>`:''}</td>
    <td>${badge(({active:'已启用',test:'演练',draft:'草稿'})[p.status] || '草稿', p.status === 'active' ? 'ok' : 'warn')}</td>
    <td>${esc((p.aliases || []).join(' / ') || '—')}</td><td>${esc((p.facts || []).length)} 条</td>
    <td><div class="product-actions"><button data-edit-sku="${esc(p.sku)}">编辑</button>
      ${canDelete ? `<button data-delete-sku="${esc(p.sku)}" aria-label="删除 ${esc(p.name)}">删除</button>` : ''}
    </div></td></tr>`).join('')
    : '<tr><td colspan="6">暂无商品</td></tr>';

  const sel = $('script-sku');
  const sig = JSON.stringify(products.map(p => [p.sku,p.name]));
  if (sel.dataset.sig !== sig) {
    sel.dataset.sig = sig;
    const keep = sel.value;
    sel.innerHTML = products.map((p) => `<option value="${esc(p.sku)}">${esc(p.sku)} · ${esc(p.name)}</option>`).join('');
    if (products.some((p) => p.sku === keep)) sel.value = keep;
    else if (products.some((p) => p.sku === latest?.card?.sku)) sel.value = latest.card.sku;
  }
  if (!sel.value && products.length) sel.value = products[0].sku;
  DigiDrafts.rememberSelection('script',sel);
  const directed=page==='sec-studio' && correction?.kind==='script' && correction.pending;
  if (jumpToScript && page === 'sec-studio') {
    if (products.some(p=>p.sku === jumpToScript)) sel.value = jumpToScript;
    jumpToScript = '';
    if(!directed)requestAnimationFrame(()=>sel.scrollIntoView({block:'center'}));
  }
  DigiDrafts.restore('product');
  const box = $('script-editor');
  if (box.dataset.sku !== sel.value) renderScriptEditor(true);
  else if (!box.dataset.edited) renderScriptEditor(false);
  else DigiDrafts.scriptNote(sel.value);
  if(directed){
    correction.pending=false;
    if(sel.value!==correction.sku){
      correction=null;
      feedback('该商品已不在列表中，请返回商品切换重新选择。',true);
      return;
    }
    updateReview();
    if(!hasScriptText())pointAt(box.querySelector('textarea'),'请先在这里填写至少一段讲稿，再核对正式稿。');
    else pointAt($($('script-approved').checked?($('script-permanent').checked?'script-permanent':'script-until'):'script-approved'),'', $('script-review'));
  }
}

function scriptTexts(sku) {
  return (catalog?.scripts || []).filter((x) => x.sku === sku).map((x) => x.text);
}

function hasScriptText(){
  return [...$('script-editor').querySelectorAll('textarea')].some(t=>t.value.trim());
}
function inReview(sku){
  return correction?.kind==='script' && correction.sku===sku && correction.fromShop;
}
function updateReview(){
  const sku=$('script-sku').value, product=catalog?.products.find(p=>p.sku===sku);
  const panel=$('script-review'),review=product?.script_review;
  const date=$('script-until'), today=catalog?.today||'';
  const limit=(product?.facts||[]).filter(f=>f.speakable && !f.is_test && f.valid_to && f.valid_to>=today)
    .map(f=>f.valid_to).sort()[0]||'';
  const routed=inReview(sku),changed=!!DigiDrafts.get('script',sku);
  const expired=review && !review.valid;
  const needs=changed||!review?.valid||!hasScriptText();
  panel.hidden=!sku;
  panel.classList.toggle('needs-review',needs||review?.until===today);
  $('script-review-title').textContent='正式稿核对 · '+(product?.name||sku||'请选择商品');
  $('review-back').hidden=!routed;
  $('script-review-status').textContent=!hasScriptText()?'尚无讲稿，请先填写正文。':
    changed?'本机草稿有修改，保存时将使用下方编辑的内容。':
    expired?'上次核对有效至 '+review.until+'，已过期。':
    !review?'当前版本尚未核对，正式直播和商品点播需要先确认。':
    review.permanent?'已核对 · 循环讲稿长期有效':'已核对至 '+review.until+(review.until===today?'，今天到期。':'（含当天）');
  $('script-review-help').textContent=needs||routed?
    '请核对下方讲稿的商品参数、报价和售后承诺。确认无误后勾选，选择长期有效或指定日期，再保存。':
    '修改商品资料或讲稿后需要重新核对。';
  if(latest?.card.sku===sku && latest.playout.loop && !latest.playout.paused)
    $('script-review-help').textContent+=' 当前循环已开启，核对通过后可能自动续讲。如需静音，请先暂停排播。';
  const approved=$('script-approved').checked, unlimited=$('script-permanent');
  $('script-permanent-wrap').hidden=!catalog?.supports_permanent;
  unlimited.disabled=!approved;
  const permanent=approved && unlimited.checked && !!catalog?.supports_permanent;
  $('script-dated').hidden=permanent;
  date.min=today;date.max=limit;
  date.disabled=!approved||permanent;
  const due=Object.entries(review?.fact_dates||{}).filter(([,end])=>end<=today)
    .map(([key,date])=>(FIELDS.find(v=>v[0]===key)?.[1]||key)+(date<today?'已过期':'今天到期'));
  $('script-date-range').textContent=permanent?
    (due.length?due.join('、')+'。':limit?'部分商品资料最早于 '+limit+' 到期。':'')+
    '资料到期时提醒，循环继续播原文。弹幕报价和商品点播仍核对资料期限。':
    (today?'最早 '+today+'。':'')+
    (limit?'按商品资料，最晚 '+limit+'。':'请按实际核对期限填写。');
  $('script-use-limit').hidden=!limit;
  $('script-use-limit').disabled=date.disabled;
  $('script-use-limit').textContent='填入 '+limit;
  $('btn-script-save').textContent=routed?'保存核对并返回商品切换':
    approved?'保存正式稿':product?.status==='active'?'保存为未核对稿':'保存当前讲稿';
  $('script-read').textContent='查看讲稿（'+[...$('script-editor').querySelectorAll('textarea')].filter(t=>t.value.trim()).length+' 段）';
}

function renderScriptEditor(force) {
  const sku = $('script-sku').value;
  ScriptImporter.archive(sku);
  const texts = scriptTexts(sku);
  const box = $('script-editor');
  const review = catalog?.products?.find(p => p.sku === sku)?.script_review;
  const sig = JSON.stringify([sku,texts,review,catalog?.version]);
  if (!force && box.dataset.sig === sig) return;
  if (!force && box.contains(document.activeElement)) return;
  box.dataset.sig = sig;
  box.dataset.version = String(catalog?.version ?? '');
  $('script-approved').checked = !!review?.valid;
  $('script-permanent').checked = !!review?.permanent;
  $('script-until').value = review?.valid ? review.until : '';
  delete box.dataset.edited;
  box.dataset.sku = sku;
  box.dataset.original = JSON.stringify(texts);
  const draft = DigiDrafts.get('script',sku);
  const shown = draft?.value ?? texts;
  box.innerHTML = sku ? (shown.length ? shown : ['']).map((t, i) => `<label>第 ${i + 1} 段</label>
    <textarea data-script="${i}" rows="3">${esc(t)}</textarea>`).join('')
    : '<p class="hint">请先新增商品。</p>';
  if (draft) markScriptDraft();
  DigiDrafts.scriptNote(sku);
  updateReview();
}

function renderUtterances(data) {
  const rows = (data.utterances || []).slice(0, 15);
  $('utt-body').innerHTML = rows.length ? rows.map((u) =>
    `<tr><td>${esc((u.created_at || '').slice(11, 19))}</td><td>${esc(Studio.types[u.kind] || u.kind)}</td><td>${esc(u.text)}</td>
     <td>${esc((Studio.states[u.state] || u.state) + (u.reason ? ' · ' + u.reason : ''))}</td></tr>`).join('')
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
    ['引擎正在说话', h.engine_speaking == null ? '未知' : h.engine_speaking ? '是' : '否'],
    ['控制器绑定', '仅 127.0.0.1'],
    ['舞台鉴权', '一次性 ticket + 租约（45 秒心跳）'],
  ].map(([k, v]) => `<tr><th style="width:42%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');
  $('system-table').innerHTML = [
    ['引擎地址', h.engine || '—'], ['引擎可达', h.engine_reachable == null ? '检测中' : h.engine_reachable ? '是' : '否'],
    ['运行模式', s.mode || '—'], ['商品卡模式', s.card_mode || '—'],
    ['实时音色', s.config?.voice_id || '—'], ['数字人形象', s.config?.avatar_id || '—'], ['房间', s.room || roomId()],
    ['资料版本', `v${s.stats?.catalog_version ?? '—'}`], ['收件箱', JSON.stringify(s.stats?.inbox || {})],
    ['控制器', location.origin], ['舞台链接', stageUrl || '（未生成）'],
  ].map(([k, v]) => `<tr><th style="width:34%">${esc(k)}</th><td>${esc(v)}</td></tr>`).join('');
}

/* ---- 数字人形象 / 声音 / 大模型 ---- */
const modelDrafts = new Set();
function updateModelOptions() {
  const mode=$('llm-thinking').value;
  const fast=/(?:^|\/)deepseek-v4\.1-flash(?:-\d{4})?$/i.test($('llm-model').value.trim());
  $('llm-thinking-hint').textContent=mode==='enabled'?'请求接口开启思考，直播回答可能超时。请先保存并测试接口是否支持。':
    mode==='disabled'?'明确请求关闭思考。接口拒绝此参数时，测试将提示错误。':
    mode==='auto'&&fast?'当前模型会优先请求关闭思考。接口明确不支持时改用接口默认值。':
    '当前设置不发送思考参数，由接口决定是否思考。';
  $('tts-rate-wrap').hidden=$('tts-format').value!=='pcm';
  for(const group of ['llm','tts']){
    $(group+'-key').disabled=$(group+'-clear').checked;
    $(group+'-clear').disabled=!!$(group+'-key').value.trim();
  }
}
function requireSavedModel(group){
  if(DigiDrafts.get(group) || DigiDrafts.hasPendingSettings(group)){
    const msg='当前修改尚未保存。请先保存配置，避免测试到上一次的接口。';
    $(group+'-msg').textContent=msg;
    throw Error(msg);
  }
}
$('sec-models').addEventListener('input', e => {
  const id = e.target.id;
  if (!id || id === 'voice-preview-text') return;
  const group = id.split('-')[0];
  modelDrafts.add(group);
  if(group==='llm'||group==='tts')updateModelOptions();
  if (group === 'voice') {
    if (id === 'voice-select') $('voice-custom').value = '';
    drawVoice(latest?.playout);
  }
});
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
      <button data-avatar="${esc(a.id)}" ${a.has_coords && a.frames ? '' : 'disabled'} class="${a.current ? '' : 'primary'}">${a.current ? '当前形象' : '选择此形象'}</button>
    </div>`).join('');
}
function replyScope() {
  return document.querySelector('input[name="dm-scope"]:checked')?.value || 'product';
}
function privacyText() {
  $('reply-privacy').textContent = replyScope() === 'all'
    ? '保存后，普通问题也会交给已配置的模型。普通问题不附商品资料。昵称和联系方式会被过滤。'
    : '仅将去掉昵称的商品问题与相关商品资料交给已配置的模型。简单互动在本机处理。';
}
function replyEdited() {
  $('reply-options').dataset.edited = '1';
  privacyText();
  $('dm-saved').textContent = '回答范围或自启选项尚未生效，请保存设置。';
}
$('reply-options').onchange = replyEdited;
$('channel-startup').onchange = replyEdited;
function renderReplySettings() {
  const cfg = latest.config.interaction || {}, box = $('dm-presets');
  const sku = cfg.sku || '', version = String(cfg.revision || 0);
  const group = $('reply-options'), draft = DigiDrafts.get('preset',sku);
  if (!group.dataset.edited) {
    for (const radio of group.querySelectorAll('input')) radio.checked = radio.value === (cfg.scope || 'product');
    $('channel-startup').checked = !!cfg.auto_start;
    group.dataset.revision = version;
    privacyText();
  }
  const name = latest.card?.sku === sku ? latest.card?.name : '';
  $('dm-sku').textContent = sku ? ' · ' + (name || sku) : ' · 请先确认商品卡';
  box.disabled = !sku;
  if (box.dataset.sku !== sku || box.dataset.original !== (cfg.presets || '')) {
    box.dataset.sku = sku;
    box.dataset.original = cfg.presets || '';
    box.value = box.dataset.original;
    DigiDrafts.restore('preset',sku,true);
  }
  const changed = group.dataset.edited || draft;
  $('dm-saved').textContent = group.dataset.edited && group.dataset.revision !== version
    ? '设置已在其他窗口修改，请刷新并重新核对。'
    : draft && draft.base !== box.dataset.original ? '原预设已更新，请核对当前草稿后再保存。'
    : changed ? (draft ? '预设已存为本机草稿，保存设置后生效。' : '修改尚未生效，请保存设置。') :
      '当前设置已生效 · ' + (cfg.auto_start ? '下次启动自动接收' : '手动开启接收');
}
$('btn-reply-save').onclick = () => act(async () => {
  const cfg = latest.config.interaction || {}, box = $('dm-presets'), group = $('reply-options');
  const sku = box.dataset.sku || '', snapshot = DigiDrafts.snapshot('preset',sku);
  const draft = DigiDrafts.get('preset',sku);
  const body = {scope:replyScope(),auto_start:$('channel-startup').checked,revision:Number(group.dataset.revision)};
  if (body.scope === 'all' && cfg.scope !== 'all' &&
      !confirm('普通问题也会发送到已配置的模型服务。确认开启这项回答范围吗？')) return '未更改回答范围';
  if (sku) {
    if (draft && draft.base !== box.dataset.original &&
        !confirm('已保存的预设有变化，确定用当前草稿覆盖这款商品的预设吗？')) return '当前草稿已保留';
    Object.assign(body,{sku,presets:box.value});
  }
  const result = await api('/v1/interaction', body);
  snapshot();
  if (body.scope === replyScope() && body.auto_start === $('channel-startup').checked) delete group.dataset.edited;
  group.dataset.revision = String(result.interaction.revision);
  return '回答设置已保存';
});
function openChannel() {
  return act(async () => {
    const show = lastSample.dm.receiver.running;
    await api('/v1/danmaku', {action:show ? 'show' : 'auto'});
    return show ? '已打开视频号助手' : '正在接入，请在助手中核对登录与直播状态。';
  });
}
$('btn-channel-quick').onclick = $('btn-channel-auto').onclick = openChannel;
function renderChannel(dm) {
  const r = dm.receiver, model = dm.model || {};
  const via = r.source === 'channels' && r.running;
  const mode = {primary:'大模型主答',auto:'商品资料优先，未命中再问模型',assist:'模型辅助'}[model.mode];
  const br = latest.config.break_in;
  const timing = !br?.enabled ? '弹幕优先已关闭' : br.soft !== false ? '等当前讲解结束再答' :
    br.wait_ready ? '语音备好再打断' : '立即打断';
  $('dm-path').textContent = (model.enabled ? (model.name || '模型') + ' · ' + mode : '仅本机回答') + ' · ' + timing;
  $('btn-dm-model').disabled = !model.enabled || model.mode === 'auto';
  const ready = br?.enabled && br.soft === false && br.wait_ready === true;
  $('btn-dm-ready').disabled = !!ready;
  $('btn-dm-ready').textContent = ready ? '已开启备音插播' : '开启备好语音后插播';
  $('dm-state').textContent = Studio.channelState(r);
  $('dm-state').className = r.phase === 'online' || (!via && r.running && r.forwarded) ? 'ok-text' : '';
  $('btn-channel-auto').textContent = via ? '打开视频号助手' : '开启自动回答';
  $('btn-channel-auto').disabled = !dm.desktop || (r.running && !via);
  $('btn-dm-stop').disabled = !r.running;
  $('btn-dm-start').disabled = !!r.running;
  $('btn-dm-copy').disabled = !r.forward_url;
  const hints = {online:'仅处理新评论。可以关闭助手窗口或隐藏到托盘，后台会继续接收。',
    login:'请在助手中用本场直播的账号扫码，登录后进入直播管理。',
    loading:'正在加载视频号助手…',opening:'正在打开视频号助手…',
    stale:'已超过 30 秒没有收到直播数据，正在尝试重新连接。',
    network:'消息中断，工作台会自动重连。请检查网络或打开助手核实。',
    format:'助手返回的数据没有可用的评论列表，请检查直播管理页面。',
    error:'助手未就绪，请停止接收后重新开启。'};
  $('channel-note').textContent = via ? hints[r.phase] || '请在助手里确认登录并进入本场直播管理。收到第一批数据后，状态会自动更新。'
    : r.running ? '当前通过其他程序转发。切回内置助手前请先停止本次接收。'
    : dm.desktop ? '首次或登录失效时需扫码。接入后，数字人会用已生效的设置回答观众。'
    : '内置助手需要桌面版。请从「DigiLive 直播控制台」启动，或使用下方转发接收。';
  $('dm-last-packet').textContent = r.last_packet || '—';
  for(const key of ['received','pending','answered']) $('dm-'+key).textContent = r[key] || 0;
  const state = Studio.describe(latest, lastSample.health, lastSample.desktop);
  const message = state.alert || (state.paused ? '排播已暂停，请到直播总控继续排播。' :
    !state.valid || !lastSample.health.engine_reachable ? '输出或引擎尚未就绪，请检查「输出与系统」。' :
    !state.hasCard ? '请到「商品切换」核对当前商品。' :
    r.running && r.room && r.room !== latest.room ? '接收器房间与工作台不一致，请停止并核对。' :
    !br?.enabled ? '未开启弹幕优先，问答可能排在长段讲解之后。' : '');
  $('dm-readiness').textContent = message;
  $('dm-readiness').hidden = !message;
  const recent = (lastSample.inbox?.inbox || []).find(x => x.source !== 'manual' && x.source !== 'douyin' &&
    !String(x.event_id || '').startsWith('sim-') && (!x.room_id || x.room_id === latest.room) &&
    r.running && (!r.started_at || Date.parse(x.created_at) >= r.started_at*1000 - 1000));
  $('dm-latest').innerHTML = recent ? '最近收件 · ' + esc((recent.created_at || '').slice(11,19)) +
    ' · ' + esc(Studio.sources[recent.source] || recent.source) + ' · ' + Studio.outcome(recent) +
    '<br>' + esc(recent.text) + Studio.replyText(recent) : '本次接入还没有收到新问题。';
  renderReplySettings();
}
$('btn-dm-ready').onclick = () => act(async () => {
  const r = await api('/v1/break-in', {enabled:true,soft:false,wait_ready:true});
  delete $('break-in-enabled').dataset.edited;
  return r;
});
$('btn-dm-model').onclick = () => act(async () => {
  await api('/v1/models/llm/save', {mode:'auto'});
  return '已设为优先使用预设和商品资料';
});



function renderDanmaku(dm) {
  if (!dm || !dm.receiver) return;
  renderChannel(dm);
  $('btn-dm-test').disabled = latest.mode === 'live' || trialBusy;
  $('dm-test-note').textContent = '无声试答按已保存的回答设置处理，不播放、不入队。请用虚构问题，未命中时可能调用已配置的模型服务。' +
    (latest.mode === 'live' ? '直播模式已关闭模拟播报。' : '发送模拟弹幕会实际发声。');
  const r = dm.receiver;
  $('dm-url').textContent = r.forward_url || r.url || '—';
  const breakdown = r.source === 'channels' ? '其中模型回答 ' + (r.model_answers||0) +
    ' · 追问或提示 ' + (r.notices||0) + ' · 模型超时 ' + (r.model_timeouts||0) + ' · ' : '';
  $('dm-counts').textContent = breakdown + '忽略 ' + (r.ignored||0) + ' · 重复 ' + (r.duplicates||0) + ' · 历史 ' +
    (r.history||0) + ' · 错误 ' + (r.errors||0) + (r.last_comment ? ' · 最近评论 ' + r.last_comment : '');
  $('dm-error').hidden = !r.last_error;
  $('dm-error').textContent = r.last_error || '';
  if (!dmInit && dm.config) {
    $('dm-host').value = dm.config.host || '127.0.0.1';
    $('dm-port').value = dm.config.port || 8040;
    $('dm-room').value = r.running ? r.room : (dm.config.enabled && dm.config.room || roomId());
    dmInit = true;
    DigiDrafts.restore('dm');
  }
  const rows = r.recent || [];
  $('dm-recent').innerHTML = rows.length ? rows.slice().reverse().map((e) =>
    `<tr><td>${esc(e.at)}</td><td>${esc(e.type)}</td><td>${esc(e.nickname)}</td><td>${esc(e.content)}</td>` +
    `<td>${esc(Studio.states[e.state] || e.state)}</td><td>${esc(Studio.reason({reason:e.detail}) || '—')}</td></tr>`).join('')
    : '<tr><td colspan="6">暂无事件</td></tr>';
}

function renderModels(s) {
  const c = (s && s.config) || {};
  if (!c.llm || !c.tts) return;
  const llm = c.llm, ttsc = c.tts;
  DigiDrafts.applied('llm',llm);
  DigiDrafts.applied('tts',ttsc);
  if (!modelDrafts.has('llm')) {
    $('llm-enabled').checked = !!llm.enabled;
    setVal('llm-mode', llm.mode || 'assist');
    setVal('llm-base', llm.base_url || '');
    setVal('llm-model', llm.model || '');
    setVal('llm-temp', llm.temperature ?? 0.4);
    setVal('llm-thinking',llm.thinking||'auto');
    setVal('llm-prompt', llm.system_prompt || '');
  }
  if (!modelDrafts.has('tts')) {
    $('tts-enabled').checked = !!ttsc.enabled;
    setVal('tts-base', ttsc.base_url || '');
    setVal('tts-model', ttsc.model || '');
    setVal('tts-voice', ttsc.voice || '');
    setVal('tts-format', ttsc.format || 'wav');
    setVal('tts-rate',ttsc.pcm_rate||24000);
  }
  for(const group of ['llm','tts']){
    $(group+'-clear-wrap').hidden=!c[group].api_key_set;
    if(!c[group].api_key_set)$(group+'-clear').checked=false;
  }
  $('llm-key').placeholder = llm.api_key_set ? '已保存（留空不修改）' : '输入 API Key（本地服务可留空）';
  $('tts-key').placeholder = ttsc.api_key_set ? '已保存（留空不修改）' : '输入 API Key（本地服务可留空）';
  const sel = $('voice-select');
  if (!modelDrafts.has('voice')) {
    $('voice-locked').checked = c.voice_locked !== false;
    setVal('voice-custom', c.voices?.some(v=>v.voice_id===c.voice_id) ? '' : c.voice_id || '');
  }
  $('voice-guard-tip').textContent = c.tts?.enabled ?
    '当前试听使用外部音色 '+c.tts.voice+'。开启锁定并应用后，讲稿和弹幕均使用此外部音色。' :
    '点击「应用音色」保存。讲解和回答跟随试听，网络慢时也不会换成 Windows 系统音。';
  $('voice-prepare').dataset.external = c.tts?.enabled ? '1':'0';
  const voices = c.voices || [];
  if (sel.options.length !== voices.length || sel.dataset.build !== voices.map((v) => v.voice_id).join(',')) {
    sel.innerHTML = voices.map((v) => `<option value="${esc(v.voice_id)}">${esc(v.label)}</option>`).join('');
    sel.dataset.build = voices.map((v) => v.voice_id).join(',');
  }
  if (!modelDrafts.has('voice') && document.activeElement !== sel) sel.value = c.voice_id || (voices[0] && voices[0].voice_id) || '';
  for (const group of ['voice','llm','tts']) DigiDrafts.restore(group);
  updateModelOptions();
  drawVoice(latest?.playout);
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
  if (lastSample?.health.transport === 'virtualcam') throw new Error('虚拟摄像头已接管输出，无需打开舞台');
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
    lastSample = null;
    refresh();
  } catch (e) {
    $('login-msg').textContent = '登录失败：' + e.message;
  }
};
$('login-pwd').addEventListener('keydown', (ev) => { if (ev.key === 'Enter') $('btn-login').click(); });
$('btn-logout').onclick = async () => { try { await fetch('/v1/logout', { method: 'POST', credentials: 'same-origin' }); } catch (e) {} location.reload(); };

/* ---- live ---- */
$('btn-open-stage').onclick = () => act(() => openStage(false));
$('btn-copy-stage').onclick = () => act(() => openStage(true));
$('btn-refresh').onclick = () => { loadDetails(); refresh(); };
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

function verifyCard(title, skus, endpoint) {
  const form = $('verify-card');
  form.reset();
  form.dataset.epoch = latest.card.card_epoch;
  form.dataset.endpoint = endpoint;
  form.dataset.room = roomId();
  $('verify-title').textContent = title;
  $('verify-sku').innerHTML = (skus.length > 1 ? '<option value="">请选择核对结果</option>' : '') +
    skus.map(sku => '<option value="' + esc(sku) + '">' + esc(sku) + '</option>').join('');
  form.hidden = false;
  (skus.length > 1 ? $('verify-sku') : $('verify-id')).focus();
}
$('verify-cancel').onclick = () => { $('verify-card').hidden = true; };
$('verify-card').onsubmit = ev => {
  ev.preventDefault();
  const form = ev.currentTarget;
  const cardId = $('verify-id').value.trim(), evidence = $('verify-note').value.trim();
  const sku = $('verify-sku').value;
  const {room,epoch,endpoint} = form.dataset;
  if (!sku || !cardId || !evidence || /^mock-/i.test(cardId)) {
    feedback('请填写实际商品、平台卡 ID 及核对依据',true);
    return;
  }
  act(async () => {
    const data = await api(endpoint, {kind:'manual',room_id:room,expected_card_epoch:Number(epoch),
      sku,card_id:cardId,observed_sku:sku,observed_card_id:cardId,evidence});
    form.hidden = true;
    return data;
  });
};

$('card-buttons').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-card]');
  if (!b) return;
  const sku = b.dataset.card;
  if (latest.card_mode === 'manual') {
    verifyCard('核对当前商品 ' + sku, [sku], '/v1/catalog/rooms/set-card');
  } else if (latest.card_mode === 'mock') {
    act(() => api('/v1/catalog/rooms/set-card', {sku, card_id:'mock-' + sku, expected_card_epoch:latest.card.card_epoch}));
  }
});

/* ---- switches ---- */
$('btn-switch').onclick = () => act(async () => {
  const to = $('switch-to').value;
  if (!to) return '没有可切的目标 SKU';
  return api('/v1/catalog/switches', {
    room_id: roomId(), to_sku: to,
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
  if (!sw) { feedback('找不到该切品事务，请刷新',true); return; }
  if (action === 'fail') {
    act(() => api(`/v1/catalog/switches/${id}/fail`, { reason: 'operator_cancel' }));
    return;
  }
  if (latest.card_mode === 'manual' && (action === 'confirm' || action === 'reconcile')) {
    const confirm = action === 'confirm';
    verifyCard(confirm ? '核对切换后的商品' : '根据实际商品对账',
      confirm ? [sw.to_sku] : [sw.from_sku,sw.to_sku],
      '/v1/catalog/switches/' + id + (confirm ? '/confirmations' : '/reconcile'));
    return;
  }
  if (action === 'confirm') {
    act(async () => {
      const caps = await api('/v1/card-capabilities');
      if (!caps.can_verify) return '当前模式没有可核验的回执，不能确认；请人工对账或走平台回执';
      return api(`/v1/catalog/switches/${id}/confirmations`, {
        kind: 'mock',
        observed_card_id: `mock-${sw.to_sku}`,
        room_id: roomId(),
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
    if (![sw.from_sku, sw.to_sku].includes(sku)) { feedback('只能填本次事务的旧 SKU 或目标 SKU',true); return; }
    act(() => api(`/v1/catalog/switches/${id}/reconcile`, {
      room_id: roomId(), kind:'mock', observed_card_id:'mock-' + sku,
      expected_card_epoch: latest?.card?.card_epoch, evidence: '人工目视核对平台中控',
    }));
  }
});

/* ---- comments ---- */
$('btn-send').onclick = () => act(() => api('/v1/events/comments', {
  source: 'manual', room_id: roomId(), text: $('comment-text').value,
  event_id: crypto.randomUUID(), occurred_at: new Date().toISOString(),
}));
$('btn-preview').onclick = () => act(() => api('/v1/qa/preview', { text: $('comment-text').value, room_id: roomId() }));
$('quick-comments').innerHTML = QUICK.map((t) => `<button data-quick="${esc(t)}">${esc(t)}</button>`).join('');
$('quick-comments').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-quick]');
  if (!b) return;
  $('comment-text').value = b.dataset.quick;
});

/* ---- 视频号弹幕接收器 ---- */
$('btn-dm-start').onclick = () => act(async () => {
  const submitted = DigiDrafts.snapshot('dm');
  const r = await api('/v1/danmaku', {
    action: 'start', host: $('dm-host').value.trim(), port: Number($('dm-port').value),
    room: $('dm-room').value.trim(),
  });
  submitted();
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
let trialBusy = false;
async function testComment(silent) {
  if (trialBusy || (!silent && latest.mode === 'live')) return;
  const body = {text:$('dm-text').value.trim(), nickname:$('dm-nickname').value.trim() || '模拟观众'};
  const output = $('dm-result');
  if (!body.text) { output.textContent = '请先输入虚构问题。'; return; }
  trialBusy = true;
  $('btn-dm-test').disabled = $('btn-dm-trial').disabled = true;
  output.textContent = silent ? '正在试答，不会发声…' : '正在准备模拟播报…';
  try {
    const response = silent ? await api('/v1/qa/trial', body) :
      await api('/v1/danmaku', {action:'test', ...body});
    const r = response.result || response;
    const ms = r.model_ms == null ? '' : ' · 模型用时 ' + (r.model_ms/1000).toFixed(1) + ' 秒';
    const label = r.state === 'handoff' || r.state === 'asked' ? ' · 仅提示或追问' : '';
    output.textContent = (silent ? '无声试答' : '模拟弹幕') + label + ms + '\n' + feedbackText(r);
  } catch (e) {
    output.textContent = (silent ? '试答失败 · ' : '模拟失败 · ') + e.message;
  } finally {
    trialBusy = false;
    $('btn-dm-trial').disabled = false;
    $('btn-dm-test').disabled = latest.mode === 'live';
    refresh();
  }
}
$('btn-dm-trial').onclick = () => testComment(true);
$('btn-dm-test').onclick = () => testComment(false);

/* ---- catalog ---- */
$('btn-facts-refresh').onclick = () => loadDetails();
$('fact-sku').onchange = () => {
  $('price-guide').hidden=true;
  for (const id of ['fact-value','fact-unit','fact-condition','fact-quote','fact-from','fact-to']) $(id).value = '';
  $('fact-speakable').checked = true;
  $('fact-field').selectedIndex = 0;
  DigiDrafts.restore('fact',$('fact-sku').value,true);
  renderFacts();
};
$('facts-body').addEventListener('click', (ev) => {
  const b = ev.target.closest('button[data-fact]');
  if (!b) return;
  const f = currentFacts().find((x) => x.field === b.dataset.fact);
  if (!f) return;
  const sku = $('fact-sku').value;
  if (DigiDrafts.get('fact',sku)) {
    if (!confirm('载入这条资料会丢弃当前商品未提交的资料草稿。继续吗？')) return;
    DigiDrafts.saved('fact',sku);
  }
  fillFact(f);
  $('fact-value').focus();
  feedback('正在编辑 ' + $('fact-sku').value + ' 的商品资料');
});
function fillFact(f) {
  $('fact-field').value = f.field;
  $('fact-value').value = f.value || '';
  $('fact-unit').value = f.unit || '';
  $('fact-condition').value = f.condition || '';
  $('fact-quote').value = f.source_quote || '';
  $('fact-from').value = f.valid_from || '';
  $('fact-to').value = f.valid_to || '';
  $('fact-speakable').checked = !!f.speakable;
}
$('btn-fact').onclick = () => act(async () => {
  const sku = $('fact-sku').value, submitted = DigiDrafts.snapshot('fact',sku);
  const pricing=correction?.kind==='price' && correction.sku===sku && $('fact-field').value==='price';
  if(pricing){
    for(const [field,message] of [['value','请填入套餐名称和价格，例如「单电池款1280元」。'],
      ['quote','请填写可以回查的价格出处原文。'],['to','请填写有效的失效日期，格式为 YYYY-MM-DD。']]){
      const input=$('fact-'+field);
      if(!input.value.trim() || (field==='to' && input.value.trim()<catalog.today)){
        pointAt(input,message);throw Error(message);
      }
    }
    if(!$('fact-speakable').checked){
      const msg='点播报价需要可被口播的价格资料，请核对后勾选。';
      pointAt($('fact-speakable'),msg);throw Error(msg);
    }
  }
  const r = await api('/v1/catalog/facts', {
    sku, field: $('fact-field').value, value: $('fact-value').value,
    unit: $('fact-unit').value, condition: $('fact-condition').value,
    source_quote: $('fact-quote').value, valid_from: $('fact-from').value,
    valid_to: $('fact-to').value, speakable: $('fact-speakable').checked,
  });
  if(submitted() && pricing && page==='sec-catalog' && $('fact-sku').value===sku)openCorrection('script',sku);
  return r;
});

/* ---- studio ---- */
function markScriptDraft() {
  $('script-editor').dataset.edited = '1';
  $('script-approved').checked = false;
  updateReview();
  $('script-review-status').textContent = '稿件已修改，正式使用前请重新核对。';
}
$('script-editor').oninput = markScriptDraft;
$('script-approved').onchange = () => {
  $('script-editor').dataset.edited = '1';
  updateReview();
};
$('script-permanent').onchange=()=>{clearFieldIssue();$('script-editor').dataset.edited='1';updateReview()};
$('script-until').oninput = () => { $('script-editor').dataset.edited = '1'; };
$('script-sku').onchange = () => {clearFieldIssue();renderScriptEditor(true)};
$('script-use-limit').onclick=()=>{
  const date=$('script-until');
  if(!date.max||date.disabled)return;
  date.value=date.max;
  date.dispatchEvent(new Event('input',{bubbles:true}));
  pointAt(date);
};
$('script-read').onclick=()=>pointAt($('script-editor').querySelector('textarea'));
$('script-return').onclick=()=>pointAt($('script-approved'),'', $('script-review'));
$('btn-script-add').onclick = () => {
  const editor = $('script-editor');
  if (!$('script-sku').value) return feedback('请先选择商品');
  const n = editor.querySelectorAll('textarea').length;
  const label = document.createElement('label'), area = document.createElement('textarea');
  label.textContent = '第 ' + (n + 1) + ' 段';
  area.rows = 3;
  area.dataset.script = String(n);
  markScriptDraft();
  editor.append(label,area);
  DigiDrafts.writeScript();
  area.focus();
};
$('btn-script-load').onclick = () => {
  const sku = $('script-sku').value;
  if (DigiDrafts.get('script',sku) && !confirm('重新载入原稿会丢弃这份本机草稿。继续吗？')) return;
  DigiDrafts.saved('script',sku);
  renderScriptEditor(true);
  loadDetails();
};
$('btn-script-save').onclick = () => act(async () => {
  const texts = [...document.querySelectorAll('#script-editor textarea')].map((t) => t.value.trim()).filter(Boolean);
  if (!texts.length) {
    pointAt($('script-editor').querySelector('textarea'),'讲稿不能为空，请先填写至少一段正文。');
    throw Error('请填写至少一段讲稿');
  }
  const sku = $('script-sku').value;
  const box = $('script-editor');
  if (!sku || sku !== box.dataset.sku) throw new Error('请重新选择商品');
  const conflict = DigiDrafts.scriptNote(sku);
  if (conflict && !confirm('原稿已经更新。确定用这份草稿覆盖最新讲稿吗？')) return '已保留草稿';
  const submitted = DigiDrafts.snapshot('script',sku);
  const approved = $('script-approved').checked;
  if(inReview(sku) && !approved){
    const msg='请核对当前讲稿的参数、价格和服务承诺，确认无误后勾选此项。';
    pointAt($('script-approved'),msg,$('script-review'));
    throw Error(msg);
  }
  const product=catalog.products.find(p=>p.sku===sku);
  if(!approved && product?.status==='active' && product.script_review?.valid &&
     !confirm('「'+product.name+'」正式稿目前'+(product.script_review.permanent?'长期有效':'有效至 '+product.script_review.until)+'。保存未核对稿会替换正式稿，正式循环和商品点播将等待重新核对。确定继续吗？')){
    pointAt($('script-approved'),'要保留正式播报，请核对修改内容、勾选此项并确认有效期。',$('script-review'));
    return '已取消保存，原正式稿仍然有效。';
  }
  if (approved && Number(box.dataset.version) !== Number(catalog.version)) {
    markScriptDraft();
    box.dataset.version = String(catalog.version);
    const msg='商品资料已更新，请重新核对后再勾选正式讲稿。';
    pointAt($('script-approved'),msg,$('script-review'));
    throw new Error(msg);
  }
  const permanent=approved && $('script-permanent').checked && !!catalog.supports_permanent;
  const until = approved && !permanent ? $('script-until').value : '';
  const date=$('script-until');
  const invalid=!until?'请填写核对有效至哪一天。':date.min&&until<date.min?'该日期已过期，请选择 '+date.min+' 或以后的日期。':
    date.max&&until>date.max?'超出商品资料有效期，最晚可填 '+date.max+'。':'';
  if(approved && !permanent && invalid){
    pointAt(date,invalid,$('script-review'));
    throw Error(invalid);
  }
  const r = await api('/v1/catalog/scripts', {sku,texts,approved_until:until, ...(permanent?{approved_permanent:true}:{}),
    expected_version:Number(catalog.version)});
  if (catalog) {
    catalog.scripts = r.scripts;
    catalog.version = r.version;
    const updated = catalog.products.find(p => p.sku === sku);
    if (updated) updated.script_review = r.review;
  }
  const saved = submitted();
  if (!saved) DigiDrafts.rebase(sku,texts);
  if ($('script-sku').value === sku) {
    if (saved) renderScriptEditor(true);
    else {
      box.dataset.version = String(r.version);
      box.dataset.original = JSON.stringify(texts);
      DigiDrafts.scriptNote(sku);
    }
    if(saved && page==='sec-studio' && inReview(sku) && r.review?.valid){
      Showcase.reviewed(sku,r.review.until);
      location.hash='#sec-switch';
    }
  }
  return r.review?.permanent?'正式稿已保存，长期有效。':r.review?.valid?'正式稿已保存，有效至 '+r.review.until+'（含当天）。':'已保存未核对稿，正式使用前请完成核对。';
});
function editProduct(product) {
  if (DigiDrafts.get('product') && !confirm('当前表单有未提交的草稿。确定丢弃草稿并切换表单吗？')) return;
  DigiDrafts.saved('product');
  $('product-sku').value = product?.sku || '';
  $('product-name').value = product?.name || '';
  $('product-aliases').value = (product?.aliases || []).join(', ');
  $('product-status').value = product?.status === 'active' ? 'active' : 'draft';
  if (product) {
    $('script-sku').value = product.sku;
    renderScriptEditor(true);
    if (product.status === 'test') feedback('这是演练商品，保存修改时将按所选状态更新。');
  }
  $(product ? 'product-name' : 'product-sku').focus();
}
const recycleDialog = $('recycle-dialog');
let recycleTarget = null;
function openRecycle(sku, restore) {
  const product = (restore ? catalog.trash : catalog.products).find(p=>p.sku === sku);
  if (!product || recycleDialog.open) return;
  const numbers = catalog.product_links?.[sku] || [];
  const blocked = latest.card.sku === sku ? '这是当前商品，请先在「商品切换」切换到其他商品。'
    : numbers.length ? '请先在「商品切换」解除 '+numbers.join('、')+' 号链接的绑定并保存。'
    : lastSample?.shop?.armed ? '自动切卡已启用，请先转人工再管理回收站。' : '';
  recycleTarget = {sku,restore,version:catalog.version};
  $('recycle-title').textContent = blocked ? '商品正在使用' : restore ? '恢复本地商品？' : '删除本地商品？';
  $('recycle-name').textContent = product.name + ' · ' + sku;
  $('recycle-description').textContent = blocked || (restore ?
    '商品和原讲稿将回到列表，核对日期保持不变。恢复后不会自动切卡。' :
    '移入回收站后，商品将退出本地讲解、问答和切换列表。资料、讲稿、原编号和别名会保留，可随时恢复。不会下架微信小店商品或删除视频文件。');
  $('recycle-error').hidden = true;
  $('recycle-cancel').textContent = blocked ? '知道了' : '取消';
  $('recycle-confirm').hidden = !!blocked;
  $('recycle-confirm').textContent = restore ? '确认恢复' : '移入回收站';
  $('recycle-confirm').className = restore ? 'primary' : 'danger';
  recycleDialog.showModal();
}
$('trash-toggle').onclick = () => {
  const box = $('product-trash');
  box.hidden = !box.hidden;
  $('trash-toggle').setAttribute('aria-expanded',String(!box.hidden));
};
$('trash-list').onclick = e => {
  const button = e.target.closest('[data-restore-sku]');
  if (button) openRecycle(button.dataset.restoreSku,true);
};
$('recycle-cancel').onclick = () => recycleDialog.close();
recycleDialog.oncancel = e => { if ($('recycle-confirm').disabled) e.preventDefault(); };
$('recycle-confirm').onclick = async () => {
  const btn = $('recycle-confirm');
  if (!recycleDialog.open || btn.hidden || btn.disabled || !recycleTarget) return;
  const {sku,restore,version} = recycleTarget;
  btn.disabled = $('recycle-cancel').disabled = true;
  btn.dataset.busy = '1';
  try {
    const res = await api('/v1/catalog/products/'+(restore?'restore':'delete'),
      {sku,expected_version:version,confirmed:true});
    recycleDialog.close();
    feedback(res.note);
    loadDetails();
    refresh();
  } catch (err) {
    if (!authed) recycleDialog.close();
    $('recycle-error').textContent = err.message;
    $('recycle-error').hidden = false;
    btn.hidden = true;
    $('recycle-cancel').textContent = '返回列表';
    loadDetails();
  } finally {
    delete btn.dataset.busy;
    btn.disabled = $('recycle-cancel').disabled = false;
  }
};
$('products-body').addEventListener('click',e=>{
  const review=e.target.closest('[data-review-sku]');
  if(review)return openCorrection('script',review.dataset.reviewSku,inReview(review.dataset.reviewSku));
  const remove = e.target.closest('[data-delete-sku]');
  if (remove) return openRecycle(remove.dataset.deleteSku,false);
  const button = e.target.closest('[data-edit-sku]');
  if (!button) return;
  const product = catalog?.products.find(p=>p.sku===button.dataset.editSku);
  if (product) editProduct(product);
});
$('clear-product').onclick = () => editProduct(null);
$('answer-mode').onclick = () => requestAnimationFrame(()=>requestAnimationFrame(()=>{
  if (page === 'sec-models') $('answer-config').scrollIntoView({block:'start'});
}));
$('btn-product').onclick = () => act(async () => {
  const submitted = DigiDrafts.snapshot('product');
  const r = await api('/v1/catalog/products', {
    sku: $('product-sku').value, name: $('product-name').value,
    aliases: $('product-aliases').value, status: $('product-status').value,
  });
  if (submitted()) {
    $('product-sku').value = ''; $('product-name').value = ''; $('product-aliases').value = '';
    $('product-status').value = 'draft';
  }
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
    return r;
  });
});
$('btn-engine-restart').onclick = () => {
  if (!confirm('重启引擎会断开当前舞台并清空 WebRTC 会话。\n\n确定重启以应用新形象吗？重启后等待虚拟摄像头恢复，或重新打开 WebRTC 舞台。')) return;
  act(async () => {
    $('avatar-task-msg').textContent = '正在重启引擎（最多 60 秒）…';
    const r = await api('/v1/engine/restart', {});
    $('avatar-task-msg').textContent = r.note || '引擎已重启';
    stageUrl = '';
    $('stage-link').value = '';
    return r;
  });
};
$('btn-avatar-refresh').onclick = () => loadDetails();

/* ---- voices / llm / tts ---- */
function drawVoice(p) {
  if (!p || !$('voice-prepare')) return;
  const a=p.last_voice||{}, job=p.cache_job||{};
  const via={engine:'试听通道',cache:'同音色缓存',edge:'在线合成',external:'外部合成',windows:'Windows 备用音色'};
  $('voice-route').textContent=(p.voice_locked===false?'允许使用备用音色':'已锁定试听音色')+
    (a.source?' · 上次提交 '+(via[a.source]||a.source)+' / '+(a.voice||''):' · 等待首次播报');
  $('voice-route').classList.toggle('using-backup',a.source==='windows');
  const button=$('voice-prepare'), blocked=p.voice_locked!==false && button.dataset.external==='1';
  button.textContent=job.running?'停止准备':'提前准备本商品讲稿';
  button.disabled=!job.running && (blocked||p.estop||p.safe_hold||modelDrafts.has('voice'));
  $('voice-cache-tip').textContent=job.total?
    job.sku+' · '+job.status+' '+job.ready+' / '+job.total+' 段'+(job.failed?'，失败 '+job.failed+' 段':''):
    blocked?'当前锁定外部服务，不发送给其他服务。':modelDrafts.has('voice')?'应用音色后再准备讲稿。':'按已应用音色逐段在线准备，仅缓存不播放。';
}
$('voice-prepare').onclick=()=>act(async()=>{
  const cancel=!!latest?.playout?.cache_job?.running;
  if(!cancel && !confirm('将把当前商品的讲稿逐段发送至 Edge 在线语音服务，并把同音色音频缓存在本机。不会播放、开播或切卡。确认继续？'))
    return {note:'已取消准备'};
  await api('/v1/voices/cache',{action:cancel?'cancel':'prepare'});
  return {note:cancel?'已停止准备，已完成的缓存仍可使用。':'后台准备中，不会播放。'};
});

$('btn-voice-select').onclick = () => act(async () => {
  const submitted = DigiDrafts.snapshot('voice');
  const custom = $('voice-custom').value.trim();
  const vid = custom || $('voice-select').value;
  const r = await api('/v1/voices/select', { voice_id: vid, custom: !!custom, voice_locked: $('voice-locked').checked });
  if (submitted()) {
    modelDrafts.delete('voice');
    $('voice-custom').value = custom;
    if (!custom) $('voice-select').value = vid;
    drawVoice(latest?.playout);
  }
  $('voice-msg').textContent = `已应用 ${r.voice_id} · ${r.voice_locked?'已锁定试听音色':'允许备用音色'}，下一句起生效`;
  return r;
});
$('btn-voice-preview').onclick = () => act(async () => {
  $('voice-msg').textContent = '正在合成试听…';
  const vid = $('voice-custom').value.trim() || $('voice-select').value;
  const r = await api('/v1/voices/preview', { text: $('voice-preview-text').value, voice_id:vid });
  $('voice-msg').textContent = (r.note || '试听完成') + (modelDrafts.has('voice')?'。新音色需点「应用音色」才能用于讲解。':'');
  return r;
});
$('btn-llm-save').onclick = () => act(async () => {
  const submitted = DigiDrafts.snapshot('llm');
  if(!$('llm-temp').checkValidity())throw Error('回复随机性应为 0 到 1 之间的数字');
  const p = {
    enabled: $('llm-enabled').checked, mode: $('llm-mode').value,
    base_url: $('llm-base').value.trim(), model: $('llm-model').value.trim(),
    temperature: parseFloat($('llm-temp').value || '0.4'),
    thinking:$('llm-thinking').value,clear_api_key:$('llm-clear').checked,
    system_prompt: $('llm-prompt').value,
  };
  const key = $('llm-key').value.trim();
  if (key) p.api_key = key;
  const r = await api('/v1/models/llm/save', p);
  if(p.clear_api_key)$('llm-clear').checked=false;
  if ($('llm-key').value.trim() === key) $('llm-key').value = '';
  $('llm-msg').textContent = '已保存';
  DigiDrafts.applied('llm',p);
  if (submitted() && !DigiDrafts.hasPendingSettings('llm')) modelDrafts.delete('llm');
  updateModelOptions();
  return r;
});
$('break-in-ready').onchange = () => { $('break-in-enabled').dataset.edited = '1'; };
$('break-in-soft').addEventListener('change', () => {
  $('break-in-ready').disabled = $('break-in-soft').checked;
});
$('btn-break-in').onclick = () => act(async () => {
  const r = await api('/v1/break-in', {
    enabled: $('break-in-enabled').checked,
    soft: $('break-in-soft').checked,
    wait_ready: $('break-in-ready').checked,
  });
  delete $('break-in-enabled').dataset.edited;
  return r;
});

$('btn-llm-test').onclick = () => act(async () => {
  requireSavedModel('llm');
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
  const submitted = DigiDrafts.snapshot('tts');
  const p = {
    enabled: $('tts-enabled').checked, base_url: $('tts-base').value.trim(),
    model: $('tts-model').value.trim(), voice: $('tts-voice').value.trim(),
    format: $('tts-format').value,
    pcm_rate:Number($('tts-rate').value),clear_api_key:$('tts-clear').checked,
  };
  const key = $('tts-key').value.trim();
  if (key) p.api_key = key;
  const r = await api('/v1/models/tts/save', p);
  if(p.clear_api_key)$('tts-clear').checked=false;
  if ($('tts-key').value.trim() === key) $('tts-key').value = '';
  $('tts-msg').textContent = '已保存';
  DigiDrafts.applied('tts',p);
  if (submitted() && !DigiDrafts.hasPendingSettings('tts')) modelDrafts.delete('tts');
  updateModelOptions();
  return r;
});
$('btn-tts-test').onclick = () => act(async () => {
  requireSavedModel('tts');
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

/* ---- 总控台 ---- */
$('mobile-logout').onclick = $('btn-logout').onclick;
$('btn-help').onclick = () => { $('help-modal').hidden = false; $('btn-help-close').focus(); };
$('btn-help-close').onclick = () => { $('help-modal').hidden = true; $('btn-help').focus(); };
$('help-modal').addEventListener('click', ev => { if (ev.target === $('help-modal')) $('btn-help-close').click(); });
document.addEventListener('keydown', ev => {
  if (!$('help-modal').hidden && ev.key === 'Escape') $('btn-help-close').click();
});
for (const id of ['break-in-enabled','break-in-soft']) {
  $(id).onchange = () => { $('break-in-enabled').dataset.edited = '1'; };
}
$('quick-send').onsubmit = async ev => {
  ev.preventDefault();
  const input = $('quick-text'), status = $('quick-status'), button = $('quick-send').querySelector('button');
  const text = input.value.trim();
  if (!text || button.disabled) return;
  button.disabled = true;
  status.hidden = false;
  status.textContent = '正在处理…';
  try {
    const result = await api('/v1/events/comments', {
      source:'manual',room_id:roomId(),text,event_id:crypto.randomUUID(),occurred_at:new Date().toISOString(),
    });
    status.textContent = result.answer || feedbackText(result);
    if (input.value.trim() === text) input.value = '';
    refresh();
  } catch (e) { status.textContent = '发送失败 · ' + e.message; }
  finally { button.disabled = false; }
};

const LiveTools = (() => {
  const say = $('say-text'), line = $('line-text'), picker = $('line-select'), approved = $('line-approved');
  let scope, sku, view, status, sending = false, editing = false, loading = false, saving = false;
  let sheet, token = 0, receipt, checking = false, lineMessage = '';
  function note(id, text, cls='') {
    const el = $(id);
    if (el.textContent !== text) el.textContent = text;
    el.className = 'live-tip ' + cls;
  }
  function sayControls() {
    const p = latest.playout;
    const issue = view.paused ? '请先检查状态并继续排播。'
      : !view.valid || !view.reachable ? '请先连接数字人和舞台。'
      : !view.hasCard || view.pending || p.spotlight ? '请先确认当前商品，等待切换或商品点播结束。'
      : view.shelfIssue;
    const disabled = sending || !!issue || !say.value.trim();
    $('say-now').disabled = $('say-after').disabled = disabled;
    say.disabled = !sku;
    $('say-count').textContent = say.value.length + ' / 300';
    if (sending) note('say-note','正在准备语音，原讲解继续…');
    else if (status && !issue) note('say-note',status.text,status.cls);
    else note('say-note',issue || '立即插播会打断循环讲解，接着播会等当前段结束。Ctrl + Enter 可立即插播。',issue ? 'issue' : '');
  }
  function report(text, cls='success') {
    status = {text,cls};
    sayControls();
  }
  async function checkReceipt(s) {
    const id = receipt;
    if (!id || checking) return;
    if (s.playout.current?.id === id) return report('正在临时播报');
    if (s.queue.some(q=>q.id === id)) return;
    checking = true;
    try {
      const data = await api('/v1/utterances');
      if (receipt !== id) return;
      const row = data.utterances.find(u=>u.id === id);
      if (['queued','dispatching','playing'].includes(row?.state)) return;
      receipt = null;
      if (row?.state === 'played') report('临时播报已完成');
      else if (row?.state === 'canceled') report('临时播报已取消，请到播报记录查看原因。','issue');
      else report('未能确认播报结果，请先查看播报记录。','issue');
    } catch { /* 下次同步重新核对，绝不自动重发 */ }
    finally { checking = false; }
  }
  async function send(timing) {
    if (sending || $('say-now').disabled) return;
    const text = say.value.trim(), s = latest, owner = scope;
    const submitted = DigiDrafts.snapshot('direct',sku);
    sending = true;
    $('say-box').dataset.busy = '1';
    receipt = status = null;
    sayControls();
    try {
      const result = await api('/v1/playout/say',{text,timing,room_id:s.room,sku,
        card_epoch:s.card.card_epoch,catalog_version:s.stats.catalog_version,
        session_epoch:s.stage.session_epoch,run_epoch:s.run.run_epoch});
      if (owner !== scope) return;
      const cleared = submitted();
      if (cleared) say.value = '';
      receipt = result.id;
      if (cleared) report(result.wait ? '已排队，等当前内容结束后播报。' : '临时播报已加入队列。');
      else receipt = null;
      refresh();
    } catch (e) {
      if (owner === scope) report(e.message + ' · 重试前请查看待播队列。','issue');
    } finally { sending = false; delete $('say-box').dataset.busy; sayControls(); }
  }
  say.oninput = () => {
    status = receipt = null;
    if (say.value.trim()) DigiDrafts.update('direct',sku,{text:say.value});
    else DigiDrafts.saved('direct',sku);
    sayControls();
  };
  say.onkeydown = e => {
    if (e.ctrlKey && e.key === 'Enter' && !e.isComposing && !e.repeat) {
      e.preventDefault();
      send('now');
    }
  };
  $('say-now').onclick = () => send('now');
  $('say-after').onclick = () => send('after');

  function position() {
    const tools = latest.live_tools;
    if (!sheet?.lines.length) return 0;
    return tools.paragraph ?? (latest.playout.continuous ? 0 : tools.cursor % sheet.lines.length);
  }
  function lineControls() {
    const ready = !!sheet?.lines.length, busy = saving || loading;
    const stale = ready && (sheet.sku !== sku || latest.card.card_epoch !== sheet.epoch ||
      sheet.version !== latest.stats.catalog_version || sheet.conflict);
    const formal = !!(sheet?.until||sheet?.permanent);
    const reason = stale ? '原稿或商品已变化，草稿保留在本机。请先复制要保留的文字，再点重载。'
      : !sku ? '请先选择商品。'
      : !ready ? lineMessage || '暂无循环稿，请到完整讲稿添加。'
      : latest.mode === 'live' && !formal ? '请先在完整讲稿核对正式稿有效期。'
      : view.pending || latest.playout.spotlight ? '商品正在切换或点播，请稍后再保存。'
      : view.shelfIssue ? view.shelfIssue
      : DigiDrafts.get('script',sku) ? '完整讲稿还有草稿，请先处理该草稿再改本段。' : '';
    picker.disabled = $('line-locate').disabled = !ready || busy || !!stale;
    $('line-reload').disabled = busy || !sku;
    line.readOnly = !ready || busy || !!stale;
    $('line-review').hidden = !formal;
    approved.disabled = !!reason || busy;
    $('line-save').disabled = !!reason || busy || !line.value.trim() || (formal && !approved.checked)
      || line.value.trim() === sheet?.lines[sheet.index];
    const where = latest.live_tools.paragraph == null && latest.playout.continuous
      ? '短稿整组播出，下一轮生效。' : '排播位置在第 ' + (position()+1) + ' 段。已开口的段落下轮生效。';
    note('line-note', busy ? (saving ? '正在保存…' : '正在读取讲稿…') : reason || lineMessage || where,
      !busy && reason ? 'issue' : '');
  }
  function select(index, draft) {
    sheet.index = index;
    picker.value = String(index);
    approved.checked = false;
    line.value = draft?.value.text ?? sheet.lines[index] ?? '';
    lineMessage = draft ? '已恢复本机草稿，尚未用于播报。' : '';
    lineControls();
  }
  function choose(index) {
    if (index === sheet.index) return;
    if (DigiDrafts.get('line',sku) && !confirm('切换段落会丢弃当前段的未保存修改，继续吗？')) {
      picker.value = String(sheet.index);
      return;
    }
    DigiDrafts.saved('line',sku);
    select(index);
  }
  async function load() {
    const id = ++token, epoch = latest.card.card_epoch;
    sheet = null;
    picker.replaceChildren();
    lineMessage = line.value = '';
    loading = !!sku;
    lineControls();
    if (!sku) return;
    try {
      const cat = await api('/v1/catalog');
      if (token !== id) return;
      const lines = cat.scripts.filter(s=>s.sku===sku).map(s=>s.text);
      const review = cat.products.find(p=>p.sku===sku)?.script_review;
      const draft = DigiDrafts.get('line',sku);
      const conflict = draft && (draft.base !== cat.version || lines[draft.value.index] == null);
      sheet = {sku,epoch,version:cat.version,lines,conflict,until:review?.valid ? review.until : '',permanent:!!review?.permanent};
      $('line-until').textContent = '已核对本段及报价，'+(sheet.permanent?'讲稿长期有效':'有效至 '+sheet.until);
      lines.forEach((text,i)=>picker.add(new Option('第 '+(i+1)+' 段 · '+text.slice(0,36),String(i))));
      select(draft?.value.index ?? position(),draft);
    } catch (e) { if (token === id) lineMessage = e.message; }
    finally { if (token === id) { loading = false; lineControls(); } }
  }
  picker.onchange = () => choose(Number(picker.value));
  $('line-locate').onclick = () => choose(position());
  $('line-reload').onclick = () => {
    if (DigiDrafts.get('line',sku) && !confirm('丢弃本段草稿，重新读取最新讲稿？')) return;
    DigiDrafts.saved('line',sku);
    load();
  };
  approved.onchange = lineControls;
  line.oninput = () => {
    approved.checked = false;
    lineMessage = '';
    if (line.value !== sheet.lines[sheet.index])
      DigiDrafts.update('line',sku,{text:line.value,index:sheet.index},sheet.version);
    else DigiDrafts.saved('line',sku);
    lineControls();
  };
  $('line-save').onclick = async () => {
    if ($('line-save').disabled) return;
    const current = sheet, submitted = DigiDrafts.snapshot('line',sku);
    saving = true;
    $('line-box').dataset.busy = '1';
    lineControls();
    try {
      const r = await api('/v1/catalog/scripts/line',{sku,index:current.index,text:line.value.trim(),
        approved_until:current.until,...(current.permanent?{approved_permanent:true}:{}),expected_version:current.version,card_epoch:current.epoch});
      if (sheet !== current) return;
      submitted();
      sheet.lines[r.index] = r.text;
      sheet.version = r.version;
      picker.options[r.index].text = '第 '+(r.index+1)+' 段 · '+r.text.slice(0,36);
      approved.checked = false;
      line.value = r.text;
      lineMessage = '第 '+(r.index+1)+' 段已保存，下次讲到这里就用新稿。';
      feedback(lineMessage);
      await refresh();
    } catch (e) {
      if (sheet === current) { lineMessage = e.message; feedback(e.message,true); }
    } finally { saving = false; delete $('line-box').dataset.busy; lineControls(); }
  };
  function open(group) {
    editing = group === 'line';
    $('mode-edit').setAttribute('aria-pressed',String(editing));
    $('mode-say').setAttribute('aria-pressed',String(!editing));
    $('say-box').hidden = editing;
    $('line-box').hidden = !editing;
    if (editing && !loading && !saving && (!sheet || !DigiDrafts.get('line',sku))) load();
    if (!editing) say.focus();
  }
  $('mode-edit').onclick = () => open('line');
  $('mode-say').onclick = () => open('direct');
  $('all-lines').onclick = () => { jumpToScript = sku; };
  function draw(sample) {
    const s = sample.state;
    $('live-tools').hidden = !s.live_tools;
    $('tools-upgrade').hidden = !!s.live_tools;
    if (!s.live_tools) return;
    view = {...Studio.describe(s,sample.health,sample.desktop),reachable:sample.health.engine_reachable === true};
    const key = JSON.stringify([sample.draft_scope,s.mode,s.room,s.card.sku]);
    if (key !== scope) {
      scope = key;
      sku = s.card.sku;
      ++token;
      loading = false;
      status = receipt = sheet = null;
      say.value = DigiDrafts.get('direct',sku)?.value.text || '';
      if (editing) load();
    }
    sayControls();
    if (editing) lineControls();
    checkReceipt(s);
  }
  function discard(item) {
    if (item.sku !== sku) return;
    if (item.group === 'direct') { say.value = ''; sayControls(); }
    else if (editing) load();
    else sheet = null;
  }
  return {draw,open,discard};
})();

Studio.mount();
DigiDrafts.mount();
ScriptImporter.mount();
Showcase.mount();
AvatarJobs.mount();
Replies.mount();
DigiDesktop.mount();
document.querySelectorAll('section table').forEach(table => {
  const wrap = document.createElement('div');
  wrap.className = 'table-wrap';
  table.before(wrap);
  wrap.append(table);
});
navigate();
window.addEventListener('hashchange',navigate);
document.addEventListener('visibilitychange', () => {
  clearTimeout(timer);
  if (!document.hidden && authed) refresh();
});
api('/v1/dashboard').then(sample => {
  lastSample = sample;
  hideLogin();
  draw(sample);
  loadDetails();
  $('sync').textContent = '已同步 ' + new Date().toTimeString().slice(0,8);
  timer = setTimeout(refresh,2000);
}).catch(e => showLogin(e.message === '未登录' ? '' : e.message));
