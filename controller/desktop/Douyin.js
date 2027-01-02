// 由独立的静音 WebView 调用。仅返回绑定房间的新增评论正文，不读取账户或网络请求。
((room, pick) => {
  const merchant = room === 'shop';
  const panel = merchant && document.getElementById('live-control-root');
  if (merchant ? (location.origin !== 'https://fxg.jinritemai.com' ||
      !/^\/ffa\/content-tool\/live\/control\/?$/.test(location.pathname) || window !== top) :
      (location.origin !== 'https://live.douyin.com' || location.pathname.replace(/\/$/, '') !== '/'+room))
    return {state:'offline'};
  let zone;
  if(merchant){
    const liveLabel=text=>panel && [...panel.querySelectorAll('span,div,b,h1,h2,h3,p')].some(n=>n.childElementCount<2 &&
        n.textContent.trim()===text && n.getClientRects().length && !n.closest('[hidden],[aria-hidden=true],[role=log]'));
    if(!liveLabel('直播中') || liveLabel('直播已结束'))return {state:'offline'};
    zone=panel.querySelector('#input-comment-block-id')?.parentElement;
    for(let i=0;i<8 && zone && zone!==panel && !zone.innerText.includes('直播互动');i++)zone=zone.parentElement;
    if(!zone || zone===panel || !panel.contains(zone) || !zone.innerText.includes('直播互动') ||
       zone.innerText.includes('直播商品'))return {state:'format'};
  }
  const key = Symbol.for('digilive.douyin.rows');
  const state = window[key] ||= {seen:new WeakMap(), root:null};
  const rowSelector = '.webcast-chatroom___item,[data-e2e="chat-message"],[data-e2e="live-chat-message"]';
  const bodySelector = '[data-e2e="chat-message-text"],[data-e2e="chat-message-content"],.webcast-chatroom___content-with-emoji-text';
  const exclude = '[data-e2e*="gift"],[data-e2e*="notice"],[data-e2e*="system"],[data-e2e*="like"]';
  const plain = el => (el.innerText || '').replace(/[\u200B-\u200D\uFEFF]/g, '').trim();
  function body(row) {
    if (!row.getClientRects().length || row.matches(exclude) || row.querySelector(exclude)) return '';
    if(merchant && (!zone.contains(row)||row.closest('#input-comment-block-id,[class*=notice i],[class*=gift i]') ||
        row.querySelector('textarea,input,button,[contenteditable=true]')))return '';
    const node = row.querySelector(merchant?'[class*="comment-content" i],[class*="commentContent"]':bodySelector);
    const raw = plain(row);
    const match = raw.match(/^[^:：\r\n]{1,80}\s*[:：]\s*([\s\S]+)$/);
    // 有独立正文时直接读它。未知结构须有清晰的昵称分隔符，绝不转发整行。
    const isolated = node && !node.querySelector('a,[data-e2e*="name"]') ? plain(node) : '';
    let t = match ? match[1] : (isolated && raw !== isolated && raw.endsWith(isolated) ? isolated : '');
    t = t.replace(/^\s*[:：]\s*/, '').trim();
    if (!t || t.length > 300 || /[@＠]|进入了?直播间|来了$|送出|送给主播|关注了主播|为主播点赞|加入了粉丝团/.test(t)) return '';
    return t;
  }
  if (pick) {
    if (state.pick) document.removeEventListener('click', state.pick, true);
    state.pick = e => {
      e.preventDefault();
      e.stopImmediatePropagation();
      state.pick = null;
      state.error = true;
      let row = e.target;
      for (let depth=0; row && row.parentElement && depth<7; depth++, row=row.parentElement) {
        const parent = row.parentElement;
        if (parent === document.body || plain(row).length>400) break;
        if (!body(row)) continue;
        const siblings = [...parent.children].filter(el=>el.tagName===row.tagName && body(el));
        if (siblings.length<2) continue;
        state.manual = {root:parent,tag:row.tagName};
        state.root = null;
        state.error = false;
        break;
      }
    };
    document.addEventListener('click', state.pick, {capture:true,once:true});
  }
  if (state.pick) return {state:'selecting'};
  if (state.error) return {state:'format'};
  let rows, root;
  if (state.manual) {
    root = state.manual.root;
    if (!root.isConnected || !root.getClientRects().length || merchant && !zone.contains(root)) return {state:'format'};
    rows = [...root.children].filter(el=>el.tagName===state.manual.tag);
  } else {
    if(merchant){
      root=zone;
      rows=[...zone.querySelectorAll('[class*="comment-item" i],[class*="commentItem"],[class*="message-item" i],[class*="messageItem"],[role=listitem],li')];
      rows=rows.filter(el=>!el.closest('#input-comment-block-id') && !rows.some(n=>el!==n&&el.contains(n)));
      if(!rows.length && !zone.innerText.includes('暂无评论'))return {state:'format'};
    }else{
    rows = [...document.querySelectorAll(rowSelector)];
    root = document.querySelector('.webcast-chatroom___list,[data-e2e="chatroom-list"]') || rows[0]?.parentElement;
    if (!root || !root.getClientRects().length) {
      state.root = null;
      return {state:'waiting'};
    }
    rows = rows.filter(el=>root.contains(el) && !el.querySelector(rowSelector));
    }
  }
  const baseline = root !== state.root;
  state.root = root;
  if (baseline) {
    state.seen = new WeakMap();
    state.since = performance.now();
    state.recognized = false;
  }
  const comments = [];
  const initial = performance.now()-state.since < 1500;
  for (const row of rows.slice(-160)) {
    const text = body(row);
    if (!text) continue;
    state.recognized = true;
    if (!initial && state.seen.get(row) !== text) comments.push({text});
    state.seen.set(row,text);
  }
  if (initial) return {state:'waiting'};
  // 空列表也先建立空批次，避免把开场后第一条真实问题当成进场历史。
  if (!state.recognized && rows.length) return {state:'waiting'};
  return {state:'feed', live:room, comments};
})
