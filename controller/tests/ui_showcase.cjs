// 独立本机测试。所有助手页面均由测试夹具直接返回，不加载平台或用户登录资料。
const {chromium}=require('playwright-core');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
const script=fs.readFileSync(path.join(__dirname,'../desktop/Shop.js'),'utf8');
async function controls(browser){
  const page=await browser.newPage();
  const goods=(n,t,active=false,extra='')=>'<div class="goods-item" data-product-id="p'+n+'">'+
    '<span class="num">'+n+'</span><div class="product-title">'+t+
    '</div><div class="goods-price">¥'+n+'00</div><button '+extra+
    ' onclick="this.dataset.clicked=1"><span>'+(active?'结束讲解':'开始讲解')+'</span></button></div>';
  const fake='<div class="chat">'+goods(9,'冒充商品')+'</div><div style="display:none">'+goods(7,'隐藏')+'</div>';
  const main='<div class="goods-list">'+goods(1,'甲 · 标准款',true)+goods(3,'乙 · 标准款')+'</div>'+fake;
  await page.route('**/*',r=>r.fulfill({status:200,contentType:'text/html; charset=utf-8',body:main}));
  const run=(args={})=>page.evaluate('('+script+')('+JSON.stringify({op:'read',until:Date.now()+2000,...args})+')');
  await page.goto('https://channels.weixin.qq.com/platform/live/liveBuild');
  const rows=(await run()).rows;
  assert.equal(rows.length,2);
  assert.equal(rows[0].title,'甲 · 标准款');
  assert.equal(rows[0].active,true);
  assert.equal(rows[1].price,'300');
  const take={op:'take',previous:1,target:3,expected:rows};
  for(const args of [{target:9},{previous:3},{until:1},{expected:rows.slice(1)},{expected:[rows[0],{...rows[1],id:'p8'}]}]){
    assert.ok((await run({...take,...args})).error);
  }
  assert.equal(await page.locator('[data-clicked]').count(),0);
  assert.deepEqual(await run(take),{clicked:true});
  assert.equal(await page.locator('[data-clicked]').count(),1);
  assert.equal(await page.locator('[data-product-id="p3"] button').getAttribute('data-clicked'),'1');
  assert.equal((await run()).rows[0].active,true,'点击不构成回执');
  await page.locator('[data-product-id="p1"] button').evaluate(b=>b.textContent='讲解');
  await page.locator('[data-product-id="p3"] button').evaluate(b=>b.textContent='讲解中');
  assert.equal((await run()).rows[1].active,true);
  await page.setContent(goods(1,'甲 · 标准款',true)+goods(3,'乙 · 标准款',false,'disabled'));
  assert.ok((await run(take)).error);
  await page.setContent(goods(1,'甲',true)+goods(3,'乙')+goods(3,'丙'));
  assert.equal((await run()).error,'ambiguous');
  // 普通容器、长标题重复省略、纯文本 ID、活动价和起价，均来自直播管理页的呈现形式。
  const shelfRow=(n,price,action='讲解',id='9999000000000'+n)=>
    '<section><div><span>'+n+'</span></div><div><img><div><div>样例箱包'+n+'号展示</div>'+
    '<div>样例箱包'+n+'号…</div></div><div>ID:'+id+'</div><div>样例店铺</div>'+
    '<span>库存397</span><span>浏览0</span><div>写推荐语</div></div><div>'+price+'</div>'+
    '<div style="cursor:pointer" onclick="this.dataset.ran=1"><span>'+action+'</span></div><ul><li></li><li></li></ul></section>';
  const list=()=>shelfRow(1,'¥100','结束讲解')+shelfRow(2,'<span>¥150</span> 活动价 <s>¥199</s>')+
    shelfRow(3,'¥120 起')+shelfRow(4,'¥200 ¥300')+'<div class="chat">'+shelfRow(5,'¥123')+'</div>';
  await page.setContent('<div style="overflow:auto;height:110px">'+list()+'</div>');
  const roster=(await run()).rows;
  assert.deepEqual(roster.map(r=>[r.number,r.price,r.priceKind,r.canStart]),
    [[1,'100','fixed',false],[2,'150','promotion',true],[3,'120','from',false],[4,'200','pair',true]]);
  assert.equal(roster[0].title,'样例箱包1号展示');
  assert.equal(roster[1].id,'99990000000002');
  assert.equal(roster[1].originalPrice,'199');
  assert.equal(await page.locator('[data-ran]').count(),0);
  for(const target of [3,4,5])assert.ok((await run({op:'take',expected:roster,previous:1,target})).error);
  assert.equal(await page.locator('[data-ran]').count(),0);
  assert.ok((await run({op:'take',previous:1,target:2,expected:roster.map(r=>({...r,priceKind:'fixed'}))})).error);
  assert.deepEqual(await run({op:'take',previous:1,target:2,expected:roster}),{clicked:true});
  assert.equal(await page.locator('[data-ran]').count(),1);
  await page.setContent(shelfRow(1,'¥1280','结束讲解')+
    shelfRow(2,'原价 ¥1,550 自动领券 券后价 ¥1,450')+
    shelfRow(3,'<i>¥</i><b>1450</b><s>￥1550</s>')+shelfRow(4,'原价1550元 优惠券100元')+
    shelfRow(5,'¥1450 - ¥1550')+shelfRow(6,'券后价1450元')+shelfRow(7,'¥1550 减¥100 券后¥1399')+
    shelfRow(8,'￥1550 起')+shelfRow(9,'¥1550 ¥1450'));
  const promo=(await run()).rows;
  assert.deepEqual(promo.map(r=>[r.priceKind,r.price,r.originalPrice]),[
    ['fixed','1280',''],['coupon','1450','1550'],['pair','1450','1550'],['pair','1450','1550'],
    ['from','1450',''],['coupon','1450',''],['unknown','',''],['from','1550',''],['pair','1450','1550']]);
  assert.ok((await run({op:'take',previous:1,target:3,expected:promo})).error);
  assert.ok((await run({op:'take',previous:1,target:3,expected:promo,confirmedPair:9})).error);
  assert.deepEqual(await run({op:'take',previous:1,target:3,expected:promo,confirmedPair:3}),{clicked:true});
  await page.setContent(list()+shelfRow(6,'¥150','讲解','99990000000002'));
  assert.equal((await run()).error,'ambiguous');
  const startShelf='<button>添加商品</button><button>搜索</button><button>待播商品</button><button>分类</button>';
  const tailShelf='<h2>送礼记录</h2><div class="chat">'+shelfRow(6,'¥999')+'</div>';
  const loose=(n,name)=>'<div><i>'+n+'</i><img><div>'+name+name.slice(0,6)+'…</div>'+
    'ID:<span>8888000000000'+n+'</span>商店<i>库存</i>50<span>浏览0</span><span>写推荐语</span>'+
    '<i>￥</i><b>1,099</b>活动价<s>￥1299</s></div><div style="cursor:pointer"><span>讲解</span></div>';
  const plain='<main class="live-preview"><div>'+startShelf+'</div><div style="max-height:50px;overflow:auto">'+
      Array.from({length:8},(_,i)=>'<section>'+loose(i+1,'样例智能旅行箱展示'+(i+1))+'</section>').join('')+'</div>'+tailShelf+'</main>';
  await page.setContent(plain);
  const actual=(await run()).rows;
  assert.equal(actual.length,8);
  assert.equal(actual[0].title,'样例智能旅行箱展示1');
  assert.equal(actual[7].price,'1099');
  assert.equal(actual[7].originalPrice,'1299');
  assert.ok(actual.every(row=>row.canStart&&!row.active));
  await page.setContent('<main>'+startShelf+loose(1,'样例智能旅行箱展示1')+loose(2,'样例超轻箱包展示2')+tailShelf+'</main>');
  const separated=(await run()).rows;
  assert.equal(separated.length,2);
  assert.ok(separated.every(row=>!row.canStart));
  assert.ok((await run({op:'take',expected:separated,previous:1,target:2})).error);
  await page.setContent('<section id="custom"></section>');
  await page.locator('#custom').evaluate((el,html)=>{el.attachShadow({mode:'open'}).innerHTML=html},plain);
  assert.equal((await run()).rows.length,8);
  await page.setContent(fake);
  assert.equal((await run()).error,'unavailable');
  await page.goto('https://channels.weixin.qq.com/example');
  assert.equal((await run()).error,'page');
  await page.goto('https://localhost/platform/live/liveBuild');
  assert.equal((await run()).error,'page');
  await page.close();
  console.log('PASS: isolated assistant UI, current row, target, hidden controls, false positives, stale binding, duplicate, disabled and origin guards');
}
async function run(browser,origin){
  await controls(browser);
  const page=await browser.newPage({viewport:{width:1366,height:840}});
  page.setDefaultTimeout(5700);
  const errors=[];
  let appearOffline=true,readCount=0;
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
    const req=r.request(), url=new URL(req.url());
    if(url.origin!==origin)return r.abort();
    if(url.pathname==='/v1/showcase' && req.method()==='POST' && req.postDataJSON().action==='read')readCount++;
    if(appearOffline && ['/v1/showcase','/v1/dashboard'].includes(url.pathname) && req.method()==='GET'){
      const response=await r.fetch();
      if(!response.ok())return r.fulfill({response});
      const body=await response.json();
      const info=body.shop||body;
      Object.assign(info,{connected:false,observed:[],read_id:''});
      return r.fulfill({response,json:body});
    }
    return r.continue();
  });
  const shot=async id=>{
    const dir=process.env.DIGILIVE_SHOP_SHOTS;
    if(dir){fs.mkdirSync(dir,{recursive:true});await page.mouse.move(0,0);await page.screenshot({path:path.join(dir,id+'.png'),animations:'disabled'});}
  };
  const width=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'横向溢出');
  const tab=t=>page.click('[data-sh-tab="'+t+'"]');
  try{
    assert.equal((await page.request.get(origin+'/v1/showcase')).status(),401);
    await page.goto(origin+'/control.html#sec-switch');
    await page.fill('#login-pwd','showcase-ui-test');
    await page.click('#btn-login');
    await page.waitForSelector('#sh-lines [data-field="sku"]');
    assert.equal(await page.locator('#sh-lines .sh-line').count(),3);
    await shot('links');await width();
    let done=false;
    const dual=async route=>{
      if(route.request().method()!=='POST')return route.fallback();
      const body=route.request().postDataJSON();
      const item={number:1,title:'样例甲',price:'80'};
      if(body.action==='dual_read')return route.fulfill({json:{
        wx:[item],dy:[{...item,number:7}],proof:'fixture',message:'请核对',
        pairs:[{wx:1,dy:7,quote:'标准款80元',title:'样例甲',other:'<img src=invalid>'}]}});
      assert.deepEqual(body,{action:'dual_switch',proof:'fixture',verified:true,number:1,pairs:[{wx:1,dy:7}]});
      done=true;
      return route.fulfill({json:{message:'模拟已对齐'}});
    };
    await page.route('**/v1/showcase',dual);
    await page.click('#pair-panel summary');
    await page.click('#pair-read');
    await page.waitForSelector('#pair-list button');
    assert.ok(await page.isDisabled('#pair-list button'));
    assert.equal(await page.locator('#pair-list img').count(),0);
    await page.check('#pair-list input');
    assert.ok(await page.isDisabled('#pair-arm'));
    await page.check('#pair-verified');
    assert.ok(await page.isEnabled('#pair-arm'));
    await shot('paired');await width();
    await page.click('#pair-list button');
    await page.waitForSelector('#pair-note:text("模拟已对齐")');
    assert.ok(done);
    assert.ok(await page.isHidden('#pair-options'));
    await page.unroute('**/v1/showcase',dual);
    await page.click('#pair-panel summary');
    assert.ok(await page.isDisabled('#sh-sync-list'));
    const file=async rows=>page.setInputFiles('#sh-ref-file',{
      name:'本机参考.json', mimeType:'application/json',
      buffer:Buffer.from(JSON.stringify({format:'DigiLive-shelf-1',rows}))});
    const one={number:1,id:'ID1',title:'样例甲 单电',price:'1280',priceKind:'fixed',active:true,canStart:true};
    await file([one,one]);
    await page.waitForSelector('#sh-alert:text("无法读取")');
    assert.equal(await page.locator('.shelf-row').count(),0);
    const fixture=[one,{number:2,id:'ID2',title:'样例甲 另一款',price:'800',priceKind:'promotion',originalPrice:'899'},
      {number:7,id:'ID7',title:'<img src=invalid> 至少两种套餐',price:'280',priceKind:'from'}];
    await file(fixture);
    await page.waitForSelector('#sh-shelf-title:text("离线参考货架")');
    assert.equal(await page.locator('.shelf-row').count(),3);
    assert.equal(await page.locator('#sh-shelf img').count(),0);
    assert.ok(!(await page.innerText('#sh-shelf')).includes('讲解中'));
    assert.ok((await page.innerText('[data-shelf="2"]')).includes('报价不符'));
    assert.ok((await page.innerText('[data-shelf="7"]')).includes('起价'));
    await page.click('[data-shelf="1"] [data-confirm-id]');
    await page.waitForSelector('[data-shelf="1"] small:text("待现场复核")');
    await shot('reference');await width();
    await tab('check');
    assert.equal(await page.locator('#sh-observed strong').count(),0);
    assert.ok(await page.isDisabled('#sh-arm') && await page.isDisabled('#sh-verify'));
    assert.equal(readCount,0);
    await tab('links');
    await page.click('#sh-ref-clear');
    assert.equal(await page.locator('.shelf-row').count(),0);
    page.once('dialog',d=>d.accept());
    await page.click('#sh-reload');
    await page.waitForFunction(()=>!document.getElementById('sh-dirty').innerText.includes('本机草稿'));
    await file(fixture);
    await page.waitForSelector('#sh-shelf-title:text("离线参考货架")');
    appearOffline=false;
    await page.click('#btn-refresh');
    await page.waitForSelector('#sh-shelf-title:text("本场货架")');
    await page.waitForSelector('[data-shelf="3"]');
    assert.equal(await page.locator('[data-shelf="7"]').count(),0);
    assert.equal(readCount,1);
    const [download]=await Promise.all([page.waitForEvent('download'),page.click('#sh-ref-save')]);
    const exported=JSON.parse(fs.readFileSync(await download.path(),'utf8'));
    assert.deepEqual(Object.keys(exported).sort(),['format','rows']);
    assert.deepEqual(exported.rows.map(o=>o.id),['ID1','ID2','ID3']);
    for(const row of exported.rows)assert.deepEqual(Object.keys(row).sort(),
      ['id','number','originalPrice','price','priceKind','title']);
    assert.equal(await page.isChecked('#sh-verify'),false);
    console.log('PASS: reference imports and exports, untrusted fields, price conflicts, automatic read upon connection without arming');
    await tab('talks');
    assert.equal(await page.locator('#sh-scripts textarea').count(),2);
    await page.fill('#sh-text-0','甲的展示话术。');
    await page.fill('#sh-seconds','36');
    await tab('video');
    await page.check('input[value="mix"]');
    await page.focus('#sh-scale');
    await page.keyboard.press('ArrowRight');
    await shot('mix');
    await page.reload();
    await page.waitForSelector('#sh:visible');
    await tab('video');
    assert.ok(await page.isChecked('input[value="mix"]'));
    assert.equal(await page.inputValue('#sh-scale'),'49');
    await tab('talks');
    assert.equal(await page.inputValue('#sh-text-0'),'甲的展示话术。');
    assert.equal(await page.inputValue('#sh-seconds'),'36');
    await page.click('#sh-save');
    await page.waitForFunction(()=>document.getElementById('sh-dirty').innerText.includes('配置已保存'));
    await tab('links');
    await page.fill('#sh-input','讲讲三号链接');
    await page.click('#sh-plan');
    await page.waitForFunction(()=>document.getElementById('sh-result').innerText.includes('2199'));
    await page.fill('#sh-input','3号多少钱');
    await page.click('#sh-plan');
    await page.waitForFunction(()=>document.getElementById('sh-result').innerText.includes('不切卡'));
    await page.setViewportSize({width:390,height:844});
    for(const name of ['links','talks','video','check']){await tab(name);await width();await shot('mobile-'+name)}
    await page.setViewportSize({width:1366,height:840});
    await page.click('#sh-read');
    await page.waitForSelector('#sh-observed strong');
    assert.ok(await page.isDisabled('#sh-arm'));
    await shot('check');
    await page.check('#sh-verify');
    await page.click('#sh-arm');
    await page.waitForSelector('#sh-disable:visible');
    assert.ok(await page.isHidden('#sh-legacy'));
    assert.ok(await page.isHidden('#sh-save'));
    await shot('active');
    await page.click('#sh-disable');
    await page.waitForSelector('#sh-disable',{state:'hidden'});
    assert.equal(await page.isChecked('#sh-verify'),false);
    await tab('links');
    await page.click('#sh-sync-list');
    const card=n=>'#sh-shelf [data-shelf="'+n+'"] ';
    await page.waitForSelector(card(2)+'[data-confirm-id]');
    assert.equal(await page.locator('#sh-shelf .shelf-row').count(),3);
    await page.click(card(1)+'[data-confirm-id]');
    await page.selectOption(card(2)+'[data-bind="sku"]','');
    assert.equal(await page.locator('#sh-lines .sh-line').count(),2);
    await page.selectOption(card(2)+'[data-bind="sku"]','BAGTWO');
    assert.equal(await page.inputValue(card(2)+'[data-bind="quote"]'),'');
    await page.selectOption(card(2)+'[data-bind="sku"]','BAGONE');
    assert.equal(await page.inputValue(card(2)+'[data-bind="quote"]'),'双电池套餐1450元');
    await page.click(card(3)+'[data-confirm-id]');
    await page.waitForSelector('#sh-shelf-count:text("已匹配 3 件")');
    await shot('shelf');await width();
    await page.setViewportSize({width:390,height:844});
    await shot('mobile-shelf');await width();
    await page.setViewportSize({width:1366,height:840});
    await page.click(card(2)+'[data-pick-video]');
    const pickClip=i=>page.locator('#sh-clip-available input').nth(i);
    await pickClip(0).waitFor();
    assert.equal(await page.locator('#sh-clip-available input').count(),3);
    assert.equal(await page.inputValue('#sh-clip-sku'),'BAGONE');
    const a=await pickClip(0).inputValue(), b=await pickClip(1).inputValue();
    await pickClip(0).check();
    await pickClip(1).check();
    await page.click('#sh-clip-order [data-move="1"][data-step="-1"]');
    const order=()=>page.locator('#sh-clip-order>div>span').allTextContents();
    assert.deepEqual(await order(),['1'+b,'2'+a]);
    await page.fill('#sh-clip-search','试用');
    assert.equal(await page.locator('#sh-clip-available input').count(),1);
    await page.fill('#sh-clip-search','');
    await page.selectOption('#sh-clip-sku','BAGTWO');
    assert.deepEqual(await order(),[]);
    await page.selectOption('#sh-clip-sku','BAGONE');
    await page.locator('#sh-clip-state').scrollIntoViewIfNeeded();
    await shot('playlist');await width();
    await page.setViewportSize({width:390,height:844});
    await shot('mobile-playlist');await width();
    await page.setViewportSize({width:1366,height:840});
    await page.reload();
    await page.waitForSelector('#sh:visible');
    await tab('links');
    await page.waitForSelector('#sh-shelf-count:text("已匹配 3 件")');
    await page.click(card(1)+'[data-pick-video]');
    assert.deepEqual(await order(),['1'+b,'2'+a]);
    const saved=page.waitForResponse(r=>r.url().endsWith('/v1/showcase') && r.request().method()==='POST' &&
      r.request().postDataJSON().action==='save');
    await page.click('#sh-save');
    const reply=await (await saved).json();
    assert.deepEqual(reply.settings.links.map(row=>row.product_id),['ID1','ID2','ID3']);
    assert.deepEqual(reply.settings.video.playlists.BAGONE,[b,a]);
    assert.equal(reply.armed,false);
    await page.waitForFunction(()=>document.getElementById('sh-dirty').innerText.includes('配置已保存'));
    await page.click('#sh-auto-clips');
    assert.deepEqual(await order(),[]);
    await page.reload();
    await page.waitForSelector('#sh:visible');
    await tab('video');
    assert.deepEqual(await order(),[]);
    assert.deepEqual(errors,[]);
    console.log('PASS: manual shelf mapping, offer verification, per-SKU playlists, sort order, filtering, persistence and mobile views');
    console.log('PASS: protected local UI, suggested offers, shared scripts, composition, drafts, preview, width, verification and operator takeover');
  }catch(e){
    await shot('failed');
    console.error('errors',errors,'status',await page.locator('#sh-alert').textContent().catch(()=>'?'));
    throw e;
  }
}
async function coupons(browser,origin){
  const page=await browser.newPage({viewport:{width:1366,height:840}});
  page.setDefaultTimeout(6000);
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
  try{
    await page.goto(origin+'/control.html#sec-switch');
    await page.fill('#login-pwd','showcase-ui-test');
    await page.click('#btn-login');
    await page.waitForSelector('[data-shelf="2"] [data-coupon]');
    assert.match(await page.innerText('[data-shelf="2"]'),/商品 ID 变化/);
    await page.selectOption('[data-shelf="1"] [data-bind="sku"]','BAGONE');
    await page.click('[data-shelf="2"] [data-coupon]');
    await page.waitForSelector('#sh-coupon:visible');
    assert.match(await page.innerText('#sh-coupon-item'),/ID1.*1280/);
    assert.equal(await page.inputValue('#sh-coupon-quote'),'双电池套餐1450元');
    assert.equal(await page.inputValue('#sh-original'),'1550');
    assert.equal(await page.inputValue('#sh-discount'),'100');
    assert.ok(await page.isDisabled('#sh-coupon-ok'));
    await page.fill('#sh-discount','101');
    await page.check('#sh-coupon-verified');
    assert.ok(await page.isDisabled('#sh-coupon-ok'));
    await page.fill('#sh-discount','100');
    assert.ok(!await page.isChecked('#sh-coupon-verified'));
    await page.check('#sh-coupon-verified');
    const shot=async id=>{
      const dir=process.env.DIGILIVE_SHOP_SHOTS;
      if(dir)await page.screenshot({path:path.join(dir,id+'.png'),animations:'disabled'});
    };
    await shot('coupon');
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.locator('#sh-coupon').evaluate(d=>d.scrollWidth<=d.clientWidth+1));
    await shot('mobile-coupon');
    await page.setViewportSize({width:1366,height:840});
    await page.click('#sh-coupon-ok');
    await page.waitForSelector('[data-shelf="2"] small:text("待保存")');
    const response=page.waitForResponse(r=>r.url().endsWith('/v1/showcase') && r.request().method()==='POST' &&
      r.request().postDataJSON().action==='save');
    await page.click('#sh-save');
    const saved=await (await response).json();
    assert.deepEqual(saved.conflicts,{});
    assert.equal(saved.coupons['2'].final,'1450');
    assert.deepEqual(saved.settings.links.map(b=>[b.number,b.product_id,b.quote]),
      [[1,'ID1','单电池款1280元'],[2,'ID2','双电池套餐1450元']]);
    assert.equal(saved.armed,false);
    await page.reload();
    await page.waitForSelector('[data-shelf="2"] small:text("本场已核价")');
    await page.locator('[data-shelf="2"]').scrollIntoViewIfNeeded();
    await shot('coupon-saved');
    await page.fill('#sh-input','2号多少钱');
    await page.click('#sh-plan');
    await page.waitForSelector('#sh-result:text("券后1450")');
    assert.deepEqual(errors,[]);
    console.log('PASS: session coupon, stale ID replacement, net quote, explicit consent, server save and silent preview');
  }catch(e){
    console.error('coupon errors',errors,await page.locator('#sh-alert').textContent().catch(()=>'?'));
    throw e;
  }finally{await page.close()}
}
async function reviewFlow(browser,origin){
  const page=await browser.newPage({viewport:{width:1366,height:850}});
  page.setDefaultTimeout(6500);
  const errors=[],writes=[];
  page.on('pageerror',e=>errors.push(e.message));
  const shot=async name=>{
    const dir=process.env.DIGILIVE_SHOP_SHOTS;
    if(dir)await page.screenshot({path:path.join(dir,name+'.png'),animations:'disabled'});
  };
  await page.route('**/*',r=>{
    const req=r.request(),url=new URL(req.url());
    if(url.origin!==origin)return r.abort();
    if(req.method()==='POST')writes.push([url.pathname,req.postDataJSON()]);
    return r.continue();
  });
  try{
    await page.goto(origin+'/control.html#sec-switch');
    await page.fill('#login-pwd','showcase-ui-test');
    await page.click('#btn-login');
    await page.waitForSelector('[data-shelf="3"]');
    await page.waitForSelector('#sh-reviews:has-text("2026-12-29")');
    await page.click('[data-shelf="3"] [data-confirm-id]');
    await page.click('[data-sh-tab="talks"]');
    await page.fill('#sh-seconds','41');
    await page.fill('#sh-scripts textarea[data-sku="BAGTWO"]','我的短讲草稿。');
    await page.click('#sh-save');
    await page.waitForSelector('#script-approved:focus');
    assert.equal(await page.inputValue('#script-sku'),'BAGTWO');
    assert.equal(await page.isChecked('#script-approved'),false);
    assert.equal(await page.inputValue('#script-until'),'');
    assert.equal(await page.getAttribute('#script-until','min'),'2026-12-30');
    assert.equal(await page.getAttribute('#script-until','max'),'2027-01-31');
    assert.match(await page.innerText('#script-review-status'),/已过期/);
    assert.ok(await page.locator('#script-review').evaluate(el=>el.getBoundingClientRect().top>50&&el.getBoundingClientRect().bottom<innerHeight));
    await shot('review-expired');
    await page.click('#btn-script-save');
    await page.waitForSelector('#field-error:text("勾选")');
    await page.check('#script-approved');
    await page.click('#btn-script-save');
    await page.waitForSelector('#script-until:focus');
    await page.fill('#script-until','2026-12-29');
    await page.click('#btn-script-save');
    await page.waitForSelector('#field-error:text("已过期")');
    await page.fill('#script-until','2027-02-01');
    await page.click('#btn-script-save');
    await page.waitForSelector('#field-error:text("最晚可填")');
    assert.ok(!writes.some(([k,d])=>k==='/v1/catalog/scripts'||d.action==='save'));
    await page.click('#script-use-limit');
    assert.equal(await page.inputValue('#script-until'),'2027-01-31');
    await page.setViewportSize({width:390,height:844});
    await page.locator('#script-review').scrollIntoViewIfNeeded();
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    await shot('review-mobile');
    await page.click('#btn-script-save');
    await page.waitForSelector('#sh-alert:text("已核对至")');
    const updates=writes.filter(([path])=>path==='/v1/catalog/scripts');
    assert.equal(updates.length,1);
    assert.equal(updates[0][1].sku,'BAGTWO');
    assert.equal(updates[0][1].approved_until,'2027-01-31');
    assert.equal(updates[0][1].texts.length,10);
    assert.equal(writes.filter(([,p])=>p.action==='save').length,0);
    await page.click('[data-sh-tab="talks"]');
    assert.equal(await page.inputValue('#sh-seconds'),'41');
    const talk='#sh-scripts textarea[data-sku="BAGTWO"]';
    assert.equal(await page.inputValue(talk),'我的短讲草稿。');
    await page.fill(talk,'');
    await page.click('[data-sh-tab="links"]');
    await page.click('#sh-save');
    await page.waitForSelector(talk+':focus');
    await page.fill(talk,'我的短讲草稿。');
    await page.click('#sh-save');
    await page.waitForSelector('#sh-dirty:text("配置已保存")');
    const settings=writes.find(([,p])=>p.action==='save')[1];
    assert.equal(settings.links.find(b=>b.sku==='BAGTWO').product_id,'ID3');
    await page.setViewportSize({width:1366,height:850});
    await page.click('nav a[href="#sec-studio"]');
    await page.click('[data-review-sku="BAGONE"]');
    await page.waitForSelector('#script-until:focus');
    assert.equal(await page.inputValue('#script-sku'),'BAGONE');
    assert.ok(await page.isHidden('#review-back'));
    assert.equal(await page.textContent('#btn-script-save'),'保存正式稿');
    await page.check('#script-permanent');
    assert.ok(await page.isHidden('#script-until'));
    await page.click('#btn-script-save');
    await page.waitForSelector('#script-review-status:has-text("长期有效")');
    assert.ok(await page.isChecked('#script-permanent'));
    const permanent=writes.filter(([path])=>path==='/v1/catalog/scripts').at(-1)[1];
    assert.equal(permanent.approved_permanent,true);
    assert.equal(permanent.approved_until,'');
    await shot('permanent');
    await page.fill('#script-editor textarea:first-of-type','修改一句，保留未提交的改稿。');
    assert.equal(await page.textContent('#btn-script-save'),'保存为未核对稿');
    let warning='';
    page.once('dialog',async dialog=>{warning=dialog.message();await dialog.dismiss()});
    await page.click('#btn-script-save');
    await page.waitForSelector('#script-approved:focus');
    assert.match(warning,/保存未核对稿会替换正式稿/);
    assert.equal(await page.inputValue('#script-editor textarea:first-of-type'),'修改一句，保留未提交的改稿。');
    assert.equal(writes.filter(([k])=>k==='/v1/catalog/scripts').length,2);
    assert.ok(writes.every(([,p])=>!p.action||['read','save'].includes(p.action)));
    assert.deepEqual(errors,[]);
    console.log('PASS: expired script guidance, correct product, day limits, return to draft, no implicit review or automatic card change');
  }catch(e){
    await shot('review-failed');
    console.error('review errors',errors,await page.locator('#sh-alert').textContent().catch(()=>'?'));
    throw e;
  }finally{await page.close()}
}
async function suite(test,extra=[]){
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith('CTL_')));
  env.CTL_TOKEN='showcase-ui-test';
  env.PYTHONDONTWRITEBYTECODE='1';
  const child=spawn(process.env.DIGILIVE_TEST_PYTHON||'python',['-B','-X','utf8',path.join(__dirname,'test_showcase.py'),'--serve-ui',...extra],
    {env,windowsHide:true,stdio:['pipe','pipe','inherit']});
  const exit=once(child,'exit');
  let browser;
  try{
    const port=await Promise.race([once(child.stdout,'data').then(([b])=>Number(b.toString().trim())),exit.then(()=>0)]);
    assert.ok(port>0 && port<65536,'临时测试服务未启动');
    const localChrome=path.join(process.env.LOCALAPPDATA||'','Google/Chrome/Application/chrome.exe');
    browser=await chromium.launch({executablePath:process.env.CHROME_EXE||(fs.existsSync(localChrome)?localChrome:undefined),
                                  headless:true,args:['--disable-gpu','--disable-background-networking']});
    await test(browser,'http://127.0.0.1:'+port);
  }finally{
    if(browser)await browser.close();
    child.stdin.end('\n');
    const [code]=await exit;
    if(code)process.exitCode=1;
  }
}

async function replyFlow(browser,origin){
  const page=await browser.newPage({viewport:{width:1366,height:850}});
  const errors=[],writes=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(e.message));
  const shot=async name=>{
    const dir=process.env.DIGILIVE_SHOP_SHOTS;
    if(dir)await page.screenshot({path:path.join(dir,name+'.png'),animations:'disabled'});
  };
  await page.route('**/*',r=>{
    const req=r.request(),url=new URL(req.url());
    if(url.origin!==origin)return r.abort();
    if(req.method()==='POST')writes.push([url.pathname,req.postDataJSON().action]);
    return r.continue();
  });
  try{
    await page.goto(origin+'/control.html#sec-live');
    await page.fill('#login-pwd','showcase-ui-test');
    await page.click('#btn-login');
    await page.click('#feed .rr-shortcut');
    await page.waitForSelector('#rr-title:text("登机与托运")');
    assert.equal(await page.inputValue('#rr-sku'),'BAGONE');
    assert.match(await page.innerText('#rr-preview'),/93.6瓦时/);
    assert.match(await page.innerText('#rr-history'),/航司/);
    assert.match(await page.innerText('#rr-related-title'),/3 种/);
    await shot('reply-editor');
    const blocked='电池有3c认证，放包里就可以过安检了。';
    await page.fill('#rr-text',blocked);
    await page.click('#rr-more summary');
    await page.check('#rr-targets [value="BAGTWO"]');
    await page.click('#rr-save');
    await page.waitForSelector('#rr-error [data-word="就可以过安检"]');
    assert.equal(await page.locator('.rr-issue').count(),2);
    assert.match(await page.innerText('#rr-error'),/样例乙（BAGTWO）/);
    assert.equal(await page.inputValue('#rr-text'),blocked);
    assert.ok(!writes.some(([,a])=>a==='save'));
    await shot('reply-errors');
    await page.click('#rr-error [data-word="3c认证"]');
    assert.equal(await page.locator('#rr-text').evaluate(e=>e.value.slice(e.selectionStart,e.selectionEnd)),'3c认证');
    await page.click('#rr-error [data-only]');
    assert.equal(await page.locator('#rr-targets input:checked').count(),1);
    await page.click('#rr-save');
    await page.waitForSelector('#rr-error [data-example]');
    assert.equal(await page.locator('.rr-issue').count(),1);
    await page.click('#rr-error [data-example]');
    assert.match(await page.inputValue('#rr-text'),/向所乘航司确认/);
    await page.click('#rr-undo');
    assert.equal(await page.inputValue('#rr-text'),blocked);
    await page.click('#rr-drop');
    await page.fill('#rr-text','这款的电池是{电池能量}，乘机前请咨询航司。');
    await page.fill('#rr-question','能上飞机吗');
    await page.click('#rr-test');
    await page.waitForSelector('#rr-result:has-text("精确预设")');
    await page.check('#rr-first');
    await page.click('#rr-test');
    await page.waitForSelector('#rr-result:has-text("乘机前请咨询航司")');
    assert.equal(writes.filter(([,a])=>a==='save').length,1);
    await page.click('#rr-save');
    await page.waitForSelector('#rr-status:has-text("已保存")');
    await page.selectOption('#rr-sku','BAGTWO');
    await page.waitForSelector('#rr-preview:has-text("88瓦时")');
    assert.match(await page.innerText('#rr-preview'),/我这边不能替/);
    await page.selectOption('#rr-sku','BAGONE');
    await page.waitForSelector('#rr-preview:has-text("乘机前请咨询航司")');
    await page.fill('#rr-search','上飞机');
    await page.click('[data-rr-mode="mute"]');
    await page.click('#rr-test');
    await page.waitForSelector('#rr-result:has-text("已关闭")');
    await page.click('#rr-drop');
    await page.click('#rr-more summary');
    await page.check('#rr-targets [value="BAGTWO"]');
    page.once('dialog',d=>d.accept());
    await page.click('#rr-save');
    await page.waitForSelector('#rr-status:has-text("样例乙")');
    await page.click('#rr-new');
    await page.fill('#rr-questions','怎么清洁\n箱子怎么清洁');
    await page.fill('#rr-text','请看随附的保养说明。');
    await page.fill('#rr-question','怎么清洁');
    await page.click('#rr-test');
    await page.waitForSelector('#rr-result:has-text("保养说明")');
    await page.click('#rr-save');
    await page.waitForSelector('#rr-title:text("怎么清洁")');
    page.once('dialog',d=>d.accept());
    await page.click('#rr-delete');
    await page.waitForSelector('#rr-status:has-text("已删除")');
    await page.click('nav a[href="#sec-catalog"]');
    await page.selectOption('#fact-sku','BAGTWO');
    await page.click('[data-replies-for="fact-sku"]');
    await page.waitForSelector('#rr-preview:has-text("88瓦时")');
    assert.match(await page.innerText('#rr-preview'),/请咨询航司/);
    await page.click('nav a[href="#sec-studio"]');
    await page.click('#products-body [data-reply-sku="BAGONE"]');
    await page.waitForSelector('#rr-preview:has-text("93.6瓦时")');
    await page.setViewportSize({width:390,height:844});
    await page.fill('#rr-search','登机');
    await page.click('[data-item="airline_missing"]');
    await page.click('[data-item="airline"]');
    await shot('reply-mobile');
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(errors,[]);
    assert.ok(writes.every(([url])=>['/v1/login','/v1/qa/rules'].includes(url)));
    console.log('PASS: old inbox to rule editor, product isolation, custom, mute, preview, multiple targets, preset CRUD, links from catalog and studio, mobile');
  }catch(e){
    await shot('reply-failed');
    console.error(errors,await page.locator('#rr-error').innerText().catch(()=>''),await page.locator('#rr-status').textContent().catch(()=>''));
    throw e;
  }finally{await page.close()}
}
const runs=suite(replyFlow,['--replies']);
(process.argv.includes('--rules-only') ? runs : runs.then(()=>suite(reviewFlow,['--expired'])).then(()=>suite(run)).then(()=>suite(coupons,['--coupon']))).catch(err=>{console.error(err);process.exitCode=1});
