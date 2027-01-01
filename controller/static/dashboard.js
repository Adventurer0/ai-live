// 总控台只读状态。状态文案不推断平台开播或观众端收音。
const Studio = (() => {
  const paths = {
    spark:'M10 3l2.2 6.8L19 12l-6.8 2.2L10 21l-2.2-6.8L1 12l6.8-2.2L10 3ZM19 2v6m-3-3h6M20 16v5m-2.5-2.5h5',
    wave: 'M3 10v4m4-9v14m5-17v20m5-16v12m4-9v6',
    radio: 'M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7 7a7 7 0 0 0 0 10M17 7a7 7 0 0 1 0 10M4 4a11 11 0 0 0 0 16M20 4a11 11 0 0 1 0 16',
    bubble: 'M6 4h12a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3H9l-6 3V7a3 3 0 0 1 3-3ZM7 10h10M7 14h6',
    queue: 'M4 5h16M4 11h10M4 17h8M16 14l5 3-5 3Z',
    swap: 'M3 8h17l-4-4M21 16H4l4 4',
    box: 'M12 2 3 7v10l9 5 9-5V7zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5',
    book: 'M12 6C8 3 5 4 2 4v15q6-1 10 1 4-2 10-1V4c-3 0-6-1-10 2Zm0 0v14',
    user: 'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a6 6 0 0 1 6-5h4a6 6 0 0 1 6 5v2',
    mic: 'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0ZM5 10v2a7 7 0 0 0 14 0v-2M12 19v3',
    plug: 'M7 7h10v5a5 5 0 0 1-10 0ZM9 3v4m6-4v4M12 17v4M5 7h14',
    settings:'M3 6h9m4 0h5M3 12h4m4 0h10M3 18h9m4 0h5M12 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M7 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M12 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0',
    history:'M3 12a9 9 0 1 0 2-6L3 8M3 3v5h5m4 0v5l3 2',
    logout:'M10 4H4v16h6M9 12h12l-4-4m4 4-4 4',
    refresh:'M20 10a8 8 0 0 0-14-4L4 8m0-5v5h5m-5 6a8 8 0 0 0 14 4l2-2m0 5v-5h-5',
    help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 5 2c-1 1-2 1-2 3m0 3h.01',
    stop:'M6 6h12v12H6z', play:'M6 4v16l13-8Z', pause:'M8 5v14M16 5v14',
    skip:'M5 5v14l11-7ZM19 5v14', repeat:'M3 11V8a2 2 0 0 1 2-2h15l-3-3M21 13v3a2 2 0 0 1-2 2H4l3 3',
    cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3m-6 14v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
    camera:'M3 5h12v14H3zM15 10l6-3v10l-6-3',
    tray:'M4 15H2v5h20v-5h-2M12 3v11m-5-5 5 5 5-5',
    power:'M12 2v10M6.2 5a9 9 0 1 0 11.6 0',
    cloud:'M6 18a5 5 0 0 1-1-10 7 7 0 0 1 13.5 1.5A4.3 4.3 0 0 1 19 18M8 15l3 3 6-7',
    x:'M6 6l12 12M6 18 18 6',
    chevron:'M9 6l6 6-6 6', send:'M21 3 3 10l8 3 3 8ZM11 13 21 3',
  };
  function icon(key) {
    return '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="' + paths[key] + '"/></svg>';
  }
  function mount() {
    document.querySelectorAll('[data-icon]').forEach(el => el.insertAdjacentHTML('afterbegin', icon(el.dataset.icon)));
    const bars = [4,9,16,8,20,26,13,19,9,5,12,18,22,10,17,9,4];
    $('levels').innerHTML = bars.map(h => '<i style="height:' + h + 'px"></i>').join('');
    $('current-avatar').onerror = () => { $('current-avatar').hidden = true; };
    $('current-avatar').onload = () => { $('current-avatar').hidden = false; };
  }

  function describe(s, h, desktop) {
    const p = s.playout, run = s.run, st = s.stage;
    const stopped = p.estop || run.estop, held = run.safe_hold || p.safe_hold;
    const paused = stopped || held || p.paused;
    const valid = st.state === 'live' && st.sessionid != null && st.leased &&
      s.lease_age != null && s.lease_age <= 45;
    const virtual = h.transport === 'virtualcam';
    const pending = s.switches.some(x => ['preparing','awaiting_confirmation','uncertain','failed'].includes(x.state));
    const hasCard = s.card.ready ?? (s.card.platform_state === 'confirmed' && !!s.card.sku);
    const speaking = h.engine_speaking === true;
    const current = p.current;
    const preparing = p.preparing_answers > 0;
    const answering = ['answer','handoff'].includes(current?.kind);
    const onBreak = !!p.resume_after_answer;
    const shelfIssue = s.card.shelf_warning || '';
    let title, note, alert = '';
    if (stopped) {
      title = '已急停';
      alert = '已急停，待播队列已清空。请确认现场安全，在直播总控解除急停后再开启循环。';
    } else if (held) {
      title = '安全保持';
      const reason = p.hold_reason || run.hold_reason;
      const cause = {engine_lost:'引擎连接中断',no_start:'未检测到开口',no_end:'播报结束超时',engine_submit_failed:'语音提交失败',
        controller_restart:'上次退出时有播报尚未确认结束',card_stop_failed:'切品前未能确认旧播报已停止'};
      alert = (cause[reason] || reason || '播报异常') + '，已停止排播。核对引擎和输出后，在直播总控解除保持。';
      if (reason === 'audio_stalled') {
        title = '声卡输出中断';
        alert = '连续 3 秒无法写入声卡，已停止排播并保留讲稿进度。请检查 Windows 声音输出设备，连接恢复后点击「解除保持」，再点「开启循环讲解」。';
      }
    } else if (p.paused) {
      title = '排播已暂停';
      note = '暂停期间不会派发下一句。试听声音也会暂停排播，完成后点击继续排播。';
    } else if (desktop?.restarting || (desktop?.running && !h.engine_reachable && desktop.uptime < 120)) {
      title = desktop.restarting ? '切换数字人中' : '正在加载形象';
      note = '引擎就绪后会自动连接虚拟摄像头。你可以先检查商品和讲稿，工作台不会自动开播。';
    } else if (h.engine_reachable === false) {
      title = '引擎未连接';
      note = '请检查数字人引擎是否已启动。连接恢复后会自动刷新状态。';
    } else if (h.engine_reachable == null) {
      title = '正在检测引擎';
      note = '等待引擎状态，暂时无法确认是否在发声。';
    } else if (!valid) {
      title = st.sessionid == null ? '等待画面输出' : '舞台连接异常';
      note = '请在「输出与系统」检查舞台和心跳。虚拟摄像头接通后会自动登记。';
    } else if (speaking) {
      title = current?.kind === 'direct' ? '正在临时播报' : answering ? '正在回答弹幕' : current ? '正在讲解' : '引擎正在发声';
      note = current?.text || '当前语音由引擎播出，暂无对应话术。';
    } else if (pending) {
      title = '等待商品核对';
      note = '请到「商品切换」核对商品卡。';
    } else if (!hasCard) {
      title = '等待选择商品';
      note = '请先到「商品切换」选择当前商品，确认商品卡后开始讲解。';
    } else if (!current && s.card.needs_review) {
      title = '讲稿等待核对';
      note = '请点击上方「核对正式稿」，核对正文、勾选确认并填写有效期。'+
        (shelfIssue?'返回后还需保存点播配置。':'')+(p.loop?'通过后可能自动续讲。':'');
    } else if (!current && shelfIssue && !preparing && !s.queue.some(q=>['answer','handoff'].includes(q.kind))) {
      title = '等待核对货架';
      note = shelfIssue + '。请到「商品切换 → 链接与报价」核对并保存。' +
        (p.loop ? '核对通过后将自动续讲。' : '');
    } else if (current) {
      title = current.kind === 'direct' ? '临时播报待播' : answering ? '回答待播' : '讲解待播';
      note = current.text;
    } else if (s.queue.some(q => q.kind === 'direct')) {
      title = '临时播报排队中';
      note = '正在等待数字人接收临时播报。';
    } else if (preparing || onBreak) {
      title = '正在准备回答';
      note = onBreak ? '弹幕回答结束后将恢复循环讲解。' : '正在处理观众问题。';
    } else if (s.queue.some(q => ['answer','handoff'].includes(q.kind))) {
      title = '回答排队中';
      note = '正在等待引擎接收回答。';
    } else {
      title = p.loop ? '等待下一段' : '等待播报';
      note = p.loop ? '已开启循环讲解。如果持续没有声音，请核对当前商品的讲解脚本。' : '循环讲解已关闭。开启后，将按当前商品的脚本循环播报。';
    }
    if (!alert && pending) alert = '切品尚未完成，请到「商品切换」核对商品卡。';
    return {title, note: note || alert, alert, valid, virtual, speaking, stopped, held, paused,
      onBreak, hasCard, pending, shelfIssue, canStart:valid && hasCard && !shelfIssue &&
        s.card.script_ready !== false && !pending && h.engine_reachable === true};
  }

  const types = {script:'商品讲解',script_batch:'循环讲解',spot:'商品点播',answer:'弹幕回答',handoff:'转人工',direct:'临时播报'};
  const states = {requested:'点播排队',merged:'同链接已合并',answered:'已生成回答',asked:'待追问',handoff:'转人工',silent:'未回应',expired:'已过期',rejected:'未入队',
    queued:'等待中',dispatching:'准备中',playing:'播报中',played:'已播完',unknown:'未确认',canceled:'已取消',failed:'失败',received:'已接收'};
  const sources = {manual:'手动',wxlive:'视频号',douyin:'抖音',official:'平台',oba:'平台'};
  const providers = {preset:'预设',llm_cached:'模型回答复用', simple:'本机互动',llm:'大模型', rules:'规则', llm_pending:'等待模型', llm_blocked:'模型内容未核实，已用规则',llm_timeout:'模型等待超时，转本机处理',llm_fallback:'模型失败，已用规则'};
  const reasons = {
    offtopic:'未识别为商品问题', instruction:'过滤操作指令', other_product:'其他商品',
    test_data_in_live:'正式直播不可使用测试资料', unknown_model:'商品型号未收录',
    card_not_confirmed:'请先核对当前商品卡', card_change:'已换商品', card_epoch_changed:'已换商品',
    room_mismatch:'房间不匹配', catalog_changed:'资料已更新', switch_pending:'正在切品',
    stage_not_live:'未连接输出', stage_gone:'输出已断开', stage_lease_stale:'舞台心跳超时',
    stage_lease_missing:'舞台未登记', session_changed:'输出会话已变更', expired:'已超过等待时间',
    estop:'已急停', safe_hold:'安全保持中', operator_clear:'已清空待播', controller_restart:'控制器已重启',
    session_closed:'工作台已退出', run_changed:'排播状态已变化', source_changed:'已停止接收或场次、商品、设置已变更', reply_expired:'问题等候超过 30 秒，已跳过',
    dy_unbound:'请核对抖音链接或默认商品', dy_price:'缺少抖音核对价或涉及其他平台报价',
    dy_changed:'商品资料已变，请重新核对抖音绑定', dy_multiple:'一次只回答一个抖音商品',
    private:'已过滤联系方式或提及昵称', general_disabled:'未开启模型', simple:'简单互动', general:'普通问答',
    rule_disabled:'该商品已关闭这条规则', airline_partial:'登机与托运', airline_missing:'缺少登机所需电池资料',
    preset:'命中预设', grounded_summary:'按商品资料简述',
    source_time_too_old:'收到时已经过期', queue_full:'队列已满', engine_unreachable:'引擎连接失败',
    no_start:'未检测到开口', no_end:'播出结束超时', engine_busy:'等待引擎超时', audio_stalled:'声卡输出中断',
    no_field:'需进一步核实', component_missing:'缺少部件资料', grounded:'已匹配商品资料',
    guide_price:'引导查看价格', guide_stock:'引导查看库存或发货信息', need_model:'需要确认型号',
    model_unverified:'回复与已核准资料不符', script_unapproved:'讲稿未核对或已过期',
    operator_paused:'排播已暂停，跳过这条弹幕', shelf_mismatch:'本场商品或价格与绑定不符，请先核对货架',
    voice_unavailable:'所选音色暂时不可用，未更换声音',
  };
  function reason(item) {
    const code = item.playback_reason || item.reason || '';
    return reasons[code] || (code.startsWith('missing_') ? '缺少对应资料' : code);
  }
  function messageSource(item) {
    if (String(item.event_id || '').startsWith('sim-')) return '模拟';
    return sources[item.source] || item.source;
  }
  function replyText(item) {
    if (!item.reply_text) return '';
    const notice = item.state === 'handoff' || item.state === 'asked';
    const label = item.playback_state === 'played' ? (notice ? '提示已播' : '已播回答') :
      item.playback_state === 'playing' ? '正在播报' :
      ['canceled','failed','unknown'].includes(item.playback_state) ? '原定文案' :
      notice ? '待播提示' : '回答文案';
    return '<small class="reply-text' + (notice ? ' notice' : '') + '"><b>' + label + '</b>' +
      esc(item.reply_text) + '</small>' + (typeof Replies!=='undefined'?Replies.shortcut(item):'');
  }
  function outcome(item) {
    const notice = item.state === 'handoff' || item.state === 'asked';
    const via = item.answer_provider === 'rules' && item.reason === 'grounded_summary' ? '商品资料摘要'
      : item.answer_provider === 'rules' && item.reason === 'grounded' ? '商品资料'
      : providers[item.answer_provider] || '';
    const ms = item.model_ms == null ? '' : ' ' + (item.model_ms/1000).toFixed(1) + ' 秒';
    const delay = (Date.parse(item.spoke_at) - Date.parse(item.created_at))/1000;
    const elapsed = Number.isFinite(delay) && delay >= 0 ? ' · ' + (delay < 1 ? '不足 1 秒' : '约 ' + Math.round(delay) + ' 秒') + '开口' : '';
    const state = item.playback_state || item.state;
    const note = ['silent','expired','rejected','unknown','canceled'].includes(state) ? reason(item) : '';
    const bad = ['expired','rejected','failed','canceled','unknown'].includes(state);
    const label = notice && state === 'played' ? '已播提示' : states[state] || state;
    return badge(label, state === 'played' && !notice ? 'ok' : bad ? 'bad' : 'warn') +
      (via ? ' ' + esc(via + ms) : '') + elapsed + (note ? ' · ' + esc(note) : '');
  }
  function update(id, html) {
    const el = $(id);
    if (el._lastHTML !== html) {
      el.innerHTML = html;
      el._lastHTML = html;
    }
  }
  function messages(inbox, queue) {
    const counts = inbox.counts || {};
    $('message-total').textContent = Object.values(counts).reduce((a,v) => a+v,0);
    $('message-answers').textContent = counts.answered || 0;
    $('message-silent').textContent = counts.silent || 0;
    $('queue-count').textContent = queue.length;
    update('upcoming',queue.slice(0,3).map((q,i) => `<div class="track">
      <small>0${i+1}</small><b>${esc(types[q.kind] || q.kind)}</b><span title="${esc(q.text)}">${esc(q.text)}</span>
      ${badge(states[q.state] || q.state, q.state === 'dispatching' ? 'ok' : '')}</div>`).join('') ||
      '<div class="empty">' + icon('queue') + '暂无待播内容</div>');
    update('feed',inbox.inbox.slice(0,16).map(item => `<div class="comment">
      <div><b>${esc(messageSource(item))}</b>
      <time>${esc((item.created_at || '').slice(11,19))}</time>
      ${outcome(item)}</div>
      <p>${esc(item.text)}</p>${replyText(item)}</div>`).join('') ||
      '<div class="empty">'+icon('bubble')+'暂无弹幕，可在下方手动提问</div>');
  }

  function render(s, h, inbox, dm, desktop) {
    const v = describe(s,h,desktop), p = s.playout, card = s.card;
    const localAudio = desktop?.output === 'audio';
    const out = localAudio && v.valid ? '本机播放' : !v.valid ? (v.virtual ? '等待直出登记' : '未就绪') : v.virtual ? '虚拟摄像头' : h.transport === 'webrtc' ? 'WebRTC 舞台' : '会话已登记';
    $('mode').textContent = s.mode === 'rehearsal' ? '本机演练' : '直播模式';
    $('room-name').textContent = s.room;
    $('p-engine').textContent = h.engine_reachable == null ? '检测中' : h.engine_reachable ? '已连接' : '未连接';
    $('p-engine').className = h.engine_reachable == null ? '' : h.engine_reachable ? 'good' : 'danger-text';
    const model = dm.model;
    const mode = !model?.enabled ? '规则问答' : {primary:'大模型主答',auto:'规则优先',assist:'模型辅助'}[model.mode] || '检查模型';
    const link = $('answer-mode');
    link.textContent = mode;
    link.classList.toggle('primary-model',mode === '大模型主答');
    link.title = model?.enabled ? (model.name || '未指定模型') + ' · ' + mode + '，点击查看配置' : '当前仅使用商品规则，点击配置大模型';
    const wrongRoom = dm.receiver.running && dm.receiver.room && dm.receiver.room !== s.room;
    const r = dm.receiver, summary = channelState(r);
    $('p-receiver').textContent = wrongRoom ? '房间不匹配' : summary;
    $('p-receiver').className = wrongRoom || ['format','network','stale','error'].includes(r.phase)
      ? 'danger-text' : (r.phase === 'online' || (!r.source && r.running && r.forwarded)) ? 'good' : '';
    $('priority-link').classList.toggle('attention',!r.running);
    $('channel-shortcut').hidden = !dm.desktop || (r.running && r.source !== 'channels');
    $('channel-summary').textContent = summary + (r.running ? ' · 收到 ' + (r.received || 0) + ' 条' : '');
    $('btn-channel-quick').textContent = r.running ? '打开视频号助手' : '接入视频号';
    $('p-stage').textContent = out;
    $('p-card').textContent = v.hasCard ? (card.name || card.sku) + ((card.confirmation_kind || s.card_mode) === 'mock' ? ' · 演练卡' : ' · 已确认') : '未确认';
    $('hold-banner').hidden = !v.alert;
    $('hold-banner').textContent = v.alert;
    $('p-playout').textContent = v.title;
    $('p-playout').className = v.stopped || v.held || v.title==='等待核对货架' || v.title==='讲稿等待核对' ? 'danger-text' : '';
    $('levels').classList.toggle('active',v.speaking);
    $('levels').title = h.engine_speaking == null ? '发声状态未知' : v.speaking ? '引擎正在发声' : '引擎静音';
    if ($('script-line').textContent !== v.note) {
      $('script-line').textContent = v.note;
      $('script-line').scrollTop = 0;
    }
    const voice = s.config.voice_id || '';
    const known = {Xiaoxiao:'晓晓',Xiaoyi:'晓伊',Xiaobei:'晓北',Xiaoni:'晓妮',Yunxi:'云希',Yunjian:'云健',Yunxia:'云夏',Yunyang:'云扬'};
    const label = known[voice.replace(/^zh-CN-|Neural$/g,'')] || voice || '默认音色';
    const lastVoice=p.last_voice||{};
    const shown=lastVoice.source==='windows'?'Windows 备用音色':lastVoice.source==='external'?lastVoice.voice:label;
    update('voice-line',icon('mic') + esc(shown)+(p.voice_locked?' · 已锁定':''));
    $('voice-line').title=lastVoice.source ? '上次提交 '+lastVoice.voice : '尚未播报，点击查看音色设置';
    $('loop-state').textContent = card.needs_review && (p.loop || v.onBreak) ? '循环等待核稿' :
      v.shelfIssue && (p.loop || v.onBreak) ? '循环等待核价' :
      v.onBreak ? '插播后续讲' : p.loop ? '循环已开启' : '循环已关闭';
    const avatar = $('current-avatar'), id = s.config.avatar_id;
    if (id !== avatar.dataset.aid) {
      avatar.hidden = true;
      avatar.dataset.aid = id || '';
      if (id) avatar.src = '/v1/avatars/thumb?id=' + encodeURIComponent(id);
    }
    $('btn-resume').hidden = !v.paused;
    $('btn-resume').lastChild.textContent = v.stopped ? '解除急停' : v.held ? '解除保持' : '继续排播';
    $('btn-pause').hidden = v.paused;
    $('btn-pause').classList.toggle('primary', !!(p.loop || v.onBreak || p.current));
    $('btn-loop-on').hidden = p.loop || v.onBreak || v.paused;
    $('btn-loop-on').disabled = !v.canStart;
    $('btn-loop-on').title = v.shelfIssue || '';
    $('btn-loop-off').hidden = !p.loop && !v.onBreak;
    $('btn-skip').disabled = !p.current || v.stopped || v.held;
    $('stage-tools').hidden = v.virtual || localAudio;
    $('output-note').textContent = localAudio
      ? '讲解和回答由 Windows 默认播放设备输出。请在伴侣中单独选择音频来源。需要数字人画面时，请查看「数字人形象」。'
      : v.virtual
      ? '引擎通过虚拟摄像头直出。请在直播伴侣选择 OBS Virtual Camera，并单独检查音频源。'
      : '虚拟摄像头模式会自动登记。仅使用 WebRTC 时需要打开舞台或生成浏览器源链接。';
    $('btn-open-stage').disabled = localAudio || h.engine_reachable !== true;
    $('btn-copy-stage').disabled = localAudio || h.engine_reachable !== true;
    $('btn-release-stage').disabled = !s.stage.sessionid;
    messages(inbox,s.queue);
  }
  function channelState(r) {
    if (!r.running) return '未启动';
    if (r.source !== 'channels') return r.forwarded ? '收到过评论' : '等待转发';
    return ({opening:'启动中',loading:'连接中',login:'等待登录',waiting:'等待直播数据',offline:'未收到直播数据',
      online:'直播消息已接通',network:'正在重连',stale:'数据中断',format:'消息格式异常',error:'助手异常'})[r.phase] || '等待数据';
  }
  return {mount, render, describe, icon, types, states, sources, messageSource, replyText, outcome, reason, channelState};
})();
if (typeof module !== 'undefined') module.exports = Studio;
