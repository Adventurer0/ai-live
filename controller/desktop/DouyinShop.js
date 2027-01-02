// 只在本人登录的抖店直播中控台读取可见货架。只有已在本场核对的「讲解」可以点击。
(command => {
  'use strict';
  const root = document.getElementById('live-control-root');
  if (window !== top || location.origin !== 'https://fxg.jinritemai.com' ||
      !/^\/ffa\/content-tool\/live\/control\/?$/.test(location.pathname) ||
      !Number.isSafeInteger(command.until) || Date.now() > command.until || !root) return {error:'page'};
  const shown = el => el && el.isConnected && el.getClientRects().length &&
    !el.closest('[hidden],[aria-hidden=true],[inert],[role=dialog],[contenteditable=true],[role=log]') &&
    (!el.checkVisibility || el.checkVisibility({opacityProperty:true,visibilityProperty:true}));
  const txt = el => (el?.innerText || '').normalize('NFKC').replace(/[\u200b-\u200f\ufeff]/g,'').trim();
  const exact = value => [...root.querySelectorAll('span,div,h1,h2,h3,p,b')].some(
    el => el.childElementCount<2 && el.textContent.trim()===value && shown(el));
  if (!exact('直播中') || !exact('直播商品') || exact('直播已结束')) return {error:'page'};
  const targets = [], numbers=new Set(), identities=new Set();
  for (const btn of root.querySelectorAll('button,[role=button]')) {
    if(!shown(btn) || !/^(讲解|开始讲解|讲解中|结束讲解|停止讲解|取消讲解)$/.test(txt(btn)))continue;
    let row = btn.parentElement;
    for(let i=0;i<10 && row && row!==root;i++,row=row.parentElement){
      const inputs=[...row.querySelectorAll('input:not([type=checkbox]):not([type=hidden])')]
        .filter(n=>shown(n)&&/^[1-9]\d{0,2}$/.test(n.value));
      if(inputs.length!==1) continue;
      const text=txt(row);
      if(!text.includes('到手价') || !text.includes('下架') || !text.includes('售出'))continue;
      const number=Number(inputs[0].value);
      const controls=[...row.querySelectorAll('button,[role=button]')].filter(
        el=>shown(el)&&/^(讲解|开始讲解|讲解中|结束讲解|停止讲解|取消讲解)$/.test(txt(el)));
      if(controls.length!==1||controls[0]!==btn||row.closest('#input-comment-block-id,[class*=comment i]'))return {error:'ambiguous'};
      const title=text.split(/\s*ID(?:\s|:|$)/i)[0].replace(/^\d{1,3}\s+/,'').replace(/\s+/g,' ').trim();
      const priceParts=[...text.matchAll(/[¥￥]\s*(\d+(?:\.\d{1,2})?)\s*到手价/g)];
      if(!title || title.length>180 || !/\bID\b/i.test(text.replace(/([\u4e00-\u9fff])ID/g,'$1 ID')) ||
        priceParts.length!==1 || Number(priceParts[0][1])<=0 || numbers.has(number)) return {error:'ambiguous'};
      const price=priceParts[0][1];
      const id=row.getAttribute('data-product-id') || row.getAttribute('data-goods-id') ||
        text.match(/ID\s*:?\s*(\d{6,32})\b/)?.[1] || '';
      const identity=id||title;
      if(identities.has(identity))return {error:'ambiguous'};
      identities.add(identity);numbers.add(number);
      const active=!/^(讲解|开始讲解)$/.test(txt(btn));
      const canStart=!active&&!btn.disabled&&!btn.closest('[aria-disabled=true],:disabled')&&getComputedStyle(btn).pointerEvents!=='none';
      targets.push({number,title,id,price,active,canStart,btn});
      break;
    }
    if(!targets.some(t=>t.btn===btn))return {error:'incomplete'};
  }
  targets.sort((a,b)=>a.number-b.number);
  if(!targets.length || targets.length>200 || targets.filter(x=>x.active).length>1)return {error:'unavailable'};
  const rows=targets.map(({btn,...row})=>row);
  if(command.op==='read')return {rows};
  if(command.op!=='take' || !Array.isArray(command.expected) || rows.length!==command.expected.length ||
      rows.some((r,i)=>['number','title','id','price'].some(k=>r[k]!==command.expected[i]?.[k])) ||
      (rows.find(r=>r.active)?.number??null)!==command.previous) return {error:'changed'};
  const goal=targets.find(r=>r.number===command.target);
  if(!goal?.canStart || !shown(goal.btn) || Date.now()>command.until ||
     document.querySelector('dialog[open],[role=dialog][aria-modal=true]:not([aria-hidden=true])'))return {error:'blocked'};
  goal.btn.click();
  return {clicked:true};
})
