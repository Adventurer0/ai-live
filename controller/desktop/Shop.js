// 仅由宿主在本人已登录的直播管理页调用。按整行核对商品，不读聊天、账号、存储或网络。
(command => {
  'use strict';
  if (location.origin !== 'https://channels.weixin.qq.com' ||
      !/^\/platform\/live(?:\/|$)/.test(location.pathname) || window !== window.top ||
      !Number.isSafeInteger(command.until) || Date.now() > command.until) return {error:'page'};
  const clean = v => String(v || '').normalize('NFKC').replace(/\s+/g, ' ').trim();
  const visible = el => {
    if (!el || !el.isConnected || !el.getClientRects().length ||
        el.closest('[hidden],[aria-hidden="true"],[inert]')) return false;
    if (el.checkVisibility) return el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const style = getComputedStyle(el);
    return style.visibility === 'visible' && style.display !== 'none' && style.opacity !== '0';
  };
  const labels = /^(?:讲解|开始讲解|重新讲解|讲解中|正在讲解|结束讲解|取消讲解|停止讲解)$/;
  const showing = /^(?:正在讲解|讲解中|结束讲解|取消讲解|停止讲解)$/;
  const start = /^(?:开始讲解|讲解|重新讲解)$/;
  const banned = '[role="dialog"],[role="log"],[contenteditable="true"],[class*="chat" i],[class*="comment" i],'
               + '[class*="message" i],[class*="question" i],[class*="preview" i],[class*="template" i]';
  const clickables = 'button,[role="button"],[class*="button" i],[class*="btn" i],a';
  const goods = /(?:goods|product|commodity|shelf|shopping|shop[-_]?item|商品列表|直播商品|直播间商品|商品管理|小店商品)/i;
  const getText = el => clean(el?.innerText || el?.getAttribute('aria-label'));
  const rows = new Map();
  function read(row, controls) {
    const parents = [];
    for (let n=row; n && n!==document.body && parents.length<6; n=n.parentElement) parents.push(n);
    const evidence = parents.map(n => String(n.className) + ' ' + (n.getAttribute('aria-label') || '')).join(' ');
    if (!goods.test(evidence) && !row.matches('[data-product-id],[data-goods-id],[data-commodity-id]')) return null;
    const nodes = [...row.querySelectorAll('td,[role="cell"],span,div,p,strong,em,b,img')].filter(visible);
    const ordinal = n => /^(?:第|#)?\s*([1-9]\d{0,2})\s*(?:号(?:链接)?|[.、])?$/.exec(clean(n));
    let order = row.getAttribute('data-link-no') || row.getAttribute('data-product-no');
    const indexNode = nodes.find(n => /(?:^|[-_\s])(?:num(?:ber)?|index|sort|order|rank|serial|seq)(?:$|[-_\s])/i.test(n.className)
                                    && ordinal(getText(n)));
    if (!order && indexNode) order = getText(indexNode);
    if (!order && row.matches('tr,[role="row"]')) order = getText(row.querySelector('td,[role="cell"]'));
    if (!order) {
      const first = String(row.innerText).split(/\r?\n/).map(clean).filter(Boolean)[0];
      if (ordinal(first)) order = first;
    }
    const number = Number(ordinal(order)?.[1]);
    if (!number) return null;
    const named = nodes.filter(n => /(?:title|(?:goods|product|commodity)[-_]*(?:name|text)|^name$|[-_]name$)/i.test(n.className));
    const titles = [...named.map(n => clean(n.title)), ...named.map(getText),
                    ...nodes.filter(n => n.tagName === 'IMG').map(n => clean(n.alt)),
                    ...nodes.map(n => clean(n.title))];
    if (row.matches('tr,[role="row"]')) titles.push(...nodes.filter(n => n.matches('td,[role="cell"]')).map(getText));
    const title = titles.find(t => t && t.length <= 180 && /[\p{L}]/u.test(t) && !ordinal(t) &&
      !labels.test(t) && !/^(?:商品|序号|操作|库存|价格|销量|编辑|删除|移除|上架|下架|置顶|取消置顶|售罄|已售|剩余)$/.test(t)
      && !/(?:\.{3}|…)$/.test(t));
    if (!title || /(进入直播间|送出|关注了主播)/.test(title)) return null;
    let id = '';
    for (const k of ['data-product-id','data-goods-id','data-commodity-id']) {
      const candidate = row.getAttribute(k);
      if (/^[\w.-]{2,96}$/.test(candidate || '')) { id=candidate; break; }
    }
    const prices = nodes.filter(n => /price/i.test(n.className) && !/(?:original|market|old|line|before)/i.test(n.className));
    const readPrice = (s, labeled) => {
      const m = /^(?:[¥￥]|价格[: ]*|售价[: ]*)?\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d{1,2})?\s*元?$/.exec(s);
      return m && (labeled || /[¥￥元]|价格|售价/.test(s)) ? m[1].replace(/,/g,'')+(m[2]||'') : '';
    };
    const reported = [...new Set(prices.map(n=>readPrice(getText(n),true)).filter(Boolean))];
    const other = [...new Set(nodes.map(n=>readPrice(getText(n),false)).filter(Boolean))];
    if (reported.length>1 || !reported.length && other.length>1) return null;
    const price = reported[0] || other[0] || '';
    const active = controls.some(c => showing.test(getText(c)));
    const buttons = new Set();
    for (const c of controls) {
      if (!start.test(getText(c))) continue;
      const button = c.closest(clickables) || (getComputedStyle(c).cursor === 'pointer' ? c : null);
      if (!button || !row.contains(button) || !visible(button) || !start.test(getText(button)) ||
          button.matches(':disabled,[aria-disabled="true"],.disabled,[class*="disabled" i]') ||
          button.closest('[disabled],[aria-disabled="true"]') ||
          getComputedStyle(button).pointerEvents === 'none' || button.closest('form') ||
          button.matches('a[href]:not([href=""]):not([href="#"])')) continue;
      buttons.add(button);
    }
    if (buttons.size > 1 || (active && buttons.size)) return null;
    return {number, id, title, price, active, canStart:buttons.size===1, button:[...buttons][0]};
  }
  const targets = [...document.querySelectorAll(clickables + ',span,div,p,em,strong')]
    .filter(el => el.childElementCount < 5 && !el.closest(banned) && el.textContent.length < 60 &&
            labels.test(getText(el)) && visible(el));
  if (targets.length > 1000) return {error:'ambiguous'};
  for (const control of targets) {
    for (let row=control.parentElement, level=0; row && level<9 && row!==document.body; row=row.parentElement,level++) {
      if (!(row.matches('tr,li,[role="row"],[role="listitem"],[data-product-id],[data-commodity-id],[data-goods-id]') ||
           /(?:item|row|card|cell)/i.test(row.className))) continue;
      if (row.querySelectorAll('tr,li,[role="row"],[role="listitem"],[data-product-id],[data-goods-id]').length > 1) break;
      if (rows.has(row)) break;
      const data = read(row,targets.filter(c=>row.contains(c)));
      if (data) { rows.set(row,data);break; }
    }
  }
  const all = [...rows.values()].sort((a,b)=>a.number-b.number);
  if (!all.length) return {error:'unavailable'};
  if (all.length > 200 || new Set(all.map(r=>r.number)).size !== all.length ||
      new Set(all.map(r=>r.id ? 'id:'+r.id : 'title:'+r.title+'|'+r.price)).size !== all.length ||
      all.filter(r=>r.active).length > 1) return {error:'ambiguous'};
  const output = all.map(({button,...row}) => row);
  if (command.op === 'read') return {rows:output};
  if (command.op !== 'take' || !Array.isArray(command.expected) || Date.now() > command.until ||
      command.expected.length !== all.length || command.expected.some((r,i) =>
        !['number','id','title','price'].every(k => r[k] === all[i][k])) ||
      all.find(r=>r.active)?.number !== command.previous) return {error:'changed'};
  const chosen = all.find(r=>r.number===command.target);
  if (!chosen || chosen.active || !chosen.canStart || !visible(chosen.button) ||
      document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]:not([aria-hidden="true"])'))
    return {error:'blocked'};
  // 单次操作。调用者必须重新读取状态并核对整张表，不能把 clicked 视为切卡成功。
  chosen.button.click();
  return {clicked:true};
})
