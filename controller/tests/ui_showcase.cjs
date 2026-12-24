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
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',r=>new URL(r.request().url()).origin===origin?r.continue():r.abort());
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
    assert.deepEqual(errors,[]);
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
