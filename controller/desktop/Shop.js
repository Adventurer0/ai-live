// 仅由宿主在本人已登录的直播管理页调用。按整行核对商品，不读聊天、账号、存储或网络。
(command => {
  'use strict';
  if (location.origin !== 'https://channels.weixin.qq.com' ||
      !/^\/platform\/live(?:\/|$)/.test(location.pathname) || window !== window.top ||
      !Number.isSafeInteger(command.until) || Date.now() > command.until) return {error:'page'};
  const clean = v => String(v || '').normalize('NFKC').replace(/[\u200b-\u200f\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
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
  // 直播管理的货架采用普通 div。用「序号、商品名、平台 ID、库存、价格」
  // 确认单行，不依赖易变的 CSS 类名。多价格与起价只在界面能区分时解析。
  const orderOf = t => /^(?:第|#)?\s*([1-9]\d{0,2})\s*(?:号(?:链接)?|[.、])?$/.exec(t)?.[1];
  const itemIds = new Set(), idRows = new Set();
  const skip = 'script,style,template,noscript,svg,[role="log"],[role="dialog"],[contenteditable="true"],[hidden],[inert]';
  const detailId = /(?:商品\s*)?ID\s*:\s*(\d{6,32})(?!\d)/ig;
  const stock = /库存\s*:?\s*(?:[\d,]+|充足|不限|售罄)/;
  const detailMark = /写推荐语|推荐语|浏览\s*[\d,]+|已售\s*[\d,]+|销量\s*[\d,]+/;
  function nameOf(raw) {
    const t=clean(raw).replace(/\uFFFC/g,'').trim();
    if(!t || t.length>380 || !/[\p{L}]/u.test(t) || labels.test(t) ||
       /^(库存|已售|商品ID|写推荐语|销量|推荐语|浏览|添加商品|待播商品)|进入直播间|送出|关注了主播/.test(t))return '';
    // WebView2 会同时保留完整标题和窄栏中带省略号的标题。
    if (/(?:…|\.{3})$/.test(t)) {
      for(let i=2;i<t.length;i++) {
        const prefix=t.slice(0,i).trim(),rest=t.slice(i).replace(/(?:…|\.{3})$/,'').trim();
        if(rest.length>=4 && prefix.startsWith(rest))return prefix.length<=180?prefix:'';
      }
      return '';
    }
    return t.length<=180?t:'';
  }
  function priceFields(text){
    const values=[...text.matchAll(/(?:(券后(?:价|到手价)?|用券后|领券后|原价|划线价|优惠券|减)\s*:?\s*[¥￥]?|[¥￥])\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\s*(\.\d{1,2}))?(?![\d.])/g)]
      .map(m=>({label:m[1]||'',amount:m[2].replace(/,/g,'')+(m[3]||'')}));
    const prices=[...new Map(values.map(v=>[+v.amount,v.amount])).values()];
    const unknown={price:'',priceKind:'unknown',originalPrice:''};
    if(!prices.length || prices.length>3)return unknown;
    const from=/[¥￥]\s*[\d,.]+\s*(?:元\s*)?起|起售|起价|[¥￥]\s*[\d,.]+\s*[-~至–—]\s*[¥￥]?\s*\d/.test(text);
    if(from)return {price:prices.slice().sort((a,b)=>a-b)[0],priceKind:'from',originalPrice:''};
    const coupon=values.filter(v=>/券后/.test(v.label));
    const deductions=values.filter(v=>/^(优惠券|减)$/.test(v.label));
    const other=values.filter(v=>!deductions.includes(v) && !coupon.includes(v));
    const base=other[0]?.amount, net=coupon[0]?.amount;
    const cents=n=>Math.round(+n*100);
    if(coupon.length || deductions.length){
      if(coupon.length>1||deductions.length>1||other.length>1)return unknown;
      if(!base && net && !deductions.length)return {price:net,priceKind:'coupon',originalPrice:''};
      if(!base)return unknown;
      const after=deductions.length ? cents(base)-cents(deductions[0].amount) : cents(net);
      if(!deductions.length && +net>+base)return {price:base,priceKind:'pair',originalPrice:net};
      if(!(after>0 && after<cents(base)) || net && after!==cents(net) || deductions.length && /满\s*[¥￥]?\s*\d/.test(text))return unknown;
      // 只看见面额时，计算结果还需要操作员核对领券条件。
      return {price:net||String(after/100),priceKind:net?'coupon':'pair',originalPrice:base};
    }
    const promo=/活动价|优惠价|直播价|到手价/.test(text);
    if(prices.length===1)return {price:prices[0],priceKind:promo?'promotion':'fixed',originalPrice:''};
    if(prices.length!==2)return unknown;
    // 两个没有明确含义的数字仅作核价依据，不能直接把较低的金额当成成交价。
    const [low,high]=prices.slice().sort((a,b)=>a-b);
    const sale=promo && !/券/.test(text) && prices[0]===low;
    return {price:low,priceKind:sale?'promotion':'pair',originalPrice:high};
  }
  function texts(node,visit){
    // 只用页面公开呈现的文字节点，兼容序号、标题和 ID 没有独立标签的货架。
    const it=document.createTreeWalker(node,NodeFilter.SHOW_TEXT);
    for(let t=it.nextNode();t;t=it.nextNode()){
      if(!t.parentElement || !t.data.trim() || t.parentElement.closest(skip))continue;
      const v=clean(t.data);
      if(v)visit(v,t);
    }
  }
  function describeRow(values){
    const joined=values.join('\n');
    if(joined.length>3200 || !stock.test(joined)||!detailMark.test(joined))return null;
    const ids=[...joined.matchAll(detailId)];
    if(ids.length!==1)return null;
    const id=ids[0][1], head=joined.slice(0,ids[0].index).trim().split('\n');
    const num=head.findIndex(x=>orderOf(x));
    if(num<0||num>5)return null;
    const number=Number(orderOf(head[num]));
    const titles=head.slice(num+1).map(nameOf).filter(Boolean);
    const title=titles[0];
    if(!title)return null;
    const rest=joined.slice(ids[0].index+ids[0][0].length);
    const price=priceFields(rest);
    return {number,id,title,...price,active:values.some(x=>showing.test(x)),canStart:false,button:null};
  }
  function attachControl(row,data,entries){
    const controls=new Set();
    for(const [label,t] of entries){
      if(!labels.test(label))continue;
      let c=t.parentElement;
      if(!visible(c))continue;
      if(showing.test(label)){data.active=true;continue}
      let target=c.closest(clickables);
      if(!target || !row.contains(target) || !start.test(getText(target))){
        target=null;
        for(;c && c!==row && row.contains(c);c=c.parentElement){
          if(!start.test(getText(c)))break;
          if(getComputedStyle(c).cursor==='pointer'){target=c;break}
        }
      }
      if(!target || !visible(target) || !row.contains(target) ||
         target.closest('form,[disabled],[aria-disabled="true"],[class*="disabled" i],a[href]:not([href=""]):not([href="#"])') ||
         getComputedStyle(target).pointerEvents==='none' || target.matches(':disabled')) continue;
      if([...controls].some(n=>n.contains(target)||target.contains(n)))continue;
      controls.add(target);
    }
    if(controls.size===1&&!data.active&&!['from','unknown'].includes(data.priceKind)){
      data.button=[...controls][0];data.canStart=true;
    }
  }
  const roots=[document.body];
  for(let i=0;i<roots.length && i<64;i++){
    for(const el of roots[i].querySelectorAll('*'))if(el.shadowRoot)roots.push(el.shadowRoot);
  }
  let anchored=false, recognized=false;
  for(const root of roots){
    const hints=[], bars=[], end=[];
    texts(root,(v,t)=>{
      if(/^(添加商品|待播商品|商品列表|直播商品|分类|优惠券)$/.test(v))bars.push([v,t]);
      else if(/^(送礼记录|本场直播未开通打赏|评论|敏感词)$/.test(v))end.push(t);
      else if(/^(?:商品\s*)?ID\s*:|库存|写推荐语/i.test(v)&&v.length<100)hints.push(t);
    });
    const bar=bars.find(([v])=>v==='待播商品')?.[1];
    const after=(a,b)=>!!(a.compareDocumentPosition(b)&Node.DOCUMENT_POSITION_FOLLOWING);
    const finish=bar && end.find(t=>after(bar,t));
    const zone=bar && finish && bars.some(([v,t])=>v==='添加商品' && after(t,bar));
    const inZone=t=>!!zone&&after(bar,t)&&after(t,finish);
    const valid=t=>!t.parentElement.closest(banned) || (inZone(t)&&
      !t.parentElement.closest('[class*="chat" i],[class*="comment" i],[class*="question" i]'));
    // 先查单行，价格和按钮可以位于商品详情的同级。在找到按钮以前不要过早停止上溯。
    for(const hint of hints){
      if(!valid(hint)||[...idRows].some(r=>r.contains(hint)))continue;
      anchored=true;
      let best;
      for(let row=hint.parentElement,level=0;row&&row!==document.body&&level<16;row=row.parentElement,level++){
        if(row.textContent.length>6200||idRows.has(row))break;
        if(!/库存/.test(row.textContent)||!/(?:浏览|推荐语|已售|销量)/.test(row.textContent))continue;
        if(!visible(row))continue;
        const entries=[];
        texts(row,(value,t)=>{if(visible(t.parentElement))entries.push([value,t])});
        const data=describeRow(entries.map(([v])=>v));
        if(!data)continue;
        recognized=true;
        if(!best||data.price||best[1].priceKind==='unknown')best=[row,data];
        if(entries.some(([v])=>labels.test(v))){
          // 有序号、ID、库存和推荐语的同一行才可能拿到讲解按钮。
          attachControl(row,data,entries);
          best=[row,data];break;
        }
      }
      if(!best)continue;
      const [row,data]=best;
      if(itemIds.has(data.id))return {error:'ambiguous'};
      rows.set(row,data);idRows.add(row);itemIds.add(data.id);
    }
    // 部分窄版把商品分散在平级标签中。只取货架工具栏到送礼/评论区域之前的片段。
    // 这种情况无法保证按钮归属，只返回对照清单，绝不从字符串推测可点击控件。
    if(zone){
      let segment=[];
      texts(root,(v,t)=>{
        if(!inZone(t)||!valid(t)||!visible(t.parentElement))return;
        if(!segment.length && !orderOf(v))return;
        segment.push(v);
        if(!labels.test(v))return;
        const data=describeRow(segment);segment=[];
        if(data&&!itemIds.has(data.id)){
          rows.set(t,data);itemIds.add(data.id);
        }
      });
    }
  }
  const targets = [...document.querySelectorAll(clickables + ',span,div,p,em,strong')]
    .filter(el => el.childElementCount < 5 && !el.closest(banned) && el.textContent.length < 60 &&
            labels.test(getText(el)) && visible(el));
  if (targets.length > 1000) return {error:'ambiguous'};
  for (const control of targets) {
    if ([...idRows].some(row=>row.contains(control))) continue;
    for (let row=control.parentElement, level=0; row && level<9 && row!==document.body; row=row.parentElement,level++) {
      // 带可见平台 ID 的商品由上面的专用读取器处理，不能降级为只看标题的可点击行。
      if (/\bID\s*[:：]\s*\d{6,32}/i.test(row.textContent)) break;
      if (!(row.matches('tr,li,[role="row"],[role="listitem"],[data-product-id],[data-commodity-id],[data-goods-id]') ||
           /(?:item|row|card|cell)/i.test(row.className))) continue;
      if (row.querySelectorAll('tr,li,[role="row"],[role="listitem"],[data-product-id],[data-goods-id]').length > 1) break;
      if (rows.has(row)) break;
      const data = read(row,targets.filter(c=>row.contains(c)));
      if (data) { rows.set(row,data);break; }
    }
  }
  const all = [...rows.values()].sort((a,b)=>a.number-b.number);
  if (!all.length) return {error:recognized?'ambiguous':anchored?'incomplete':'unavailable'};
  if (all.length > 200 || new Set(all.map(r=>r.number)).size !== all.length ||
      new Set(all.map(r=>r.id ? 'id:'+r.id : 'title:'+r.title+'|'+r.price)).size !== all.length ||
      all.filter(r=>r.active).length > 1) return {error:'ambiguous'};
  const output = all.map(({button,...row}) => row);
  if (command.op === 'read') return {rows:output};
  if (command.op !== 'take' || !Array.isArray(command.expected) || Date.now() > command.until ||
      command.expected.length !== all.length || command.expected.some((r,i) =>
        !['number','id','title','price','priceKind','originalPrice'].every(k => (r[k]??'') === (all[i][k]??''))) ||
      (all.find(r=>r.active)?.number ?? null) !== command.previous) return {error:'changed'};
  const chosen = all.find(r=>r.number===command.target);
  if (!chosen || chosen.active || !chosen.canStart || !visible(chosen.button) ||
      (chosen.priceKind==='pair' && command.confirmedPair!==chosen.number) ||
      document.querySelector('dialog[open], [role="dialog"][aria-modal="true"]:not([aria-hidden="true"])'))
    return {error:'blocked'};
  // 单次操作。调用者必须重新读取状态并核对整张表，不能把 clicked 视为切卡成功。
  chosen.button.click();
  return {clicked:true};
})
