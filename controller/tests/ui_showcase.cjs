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
    [[1,'100','fixed',false],[2,'150','promotion',true],[3,'120','from',false],[4,'','unknown',false]]);
  assert.equal(roster[0].title,'样例箱包1号展示');
  assert.equal(roster[1].id,'99990000000002');
  assert.equal(roster[1].originalPrice,'199');
  assert.equal(await page.locator('[data-ran]').count(),0);
  for(const target of [3,4,5])assert.ok((await run({op:'take',expected:roster,previous:1,target})).error);
  assert.equal(await page.locator('[data-ran]').count(),0);
  assert.ok((await run({op:'take',previous:1,target:2,expected:roster.map(r=>({...r,priceKind:'fixed'}))})).error);
  assert.deepEqual(await run({op:'take',previous:1,target:2,expected:roster}),{clicked:true});
  assert.equal(await page.locator('[data-ran]').count(),1);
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
(async()=>{
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith('CTL_')));
  env.CTL_TOKEN='showcase-ui-test';
  env.PYTHONDONTWRITEBYTECODE='1';
  const child=spawn(process.env.DIGILIVE_TEST_PYTHON||'python',['-B','-X','utf8',path.join(__dirname,'test_showcase.py'),'--serve-ui'],
    {env,windowsHide:true,stdio:['pipe','pipe','inherit']});
  const exit=once(child,'exit');
  let browser;
  try{
    const port=await Promise.race([once(child.stdout,'data').then(([b])=>Number(b.toString().trim())),exit.then(()=>0)]);
    assert.ok(port>0 && port<65536,'临时测试服务未启动');
    const localChrome=path.join(process.env.LOCALAPPDATA||'','Google/Chrome/Application/chrome.exe');
    browser=await chromium.launch({executablePath:process.env.CHROME_EXE||(fs.existsSync(localChrome)?localChrome:undefined),
                                  headless:true,args:['--disable-gpu','--disable-background-networking']});
    await run(browser,'http://127.0.0.1:'+port);
  }finally{
    if(browser)await browser.close();
    child.stdin.end('\n');
    const [code]=await exit;
    if(code)process.exitCode=1;
  }
})().catch(err=>{console.error(err);process.exitCode=1});
