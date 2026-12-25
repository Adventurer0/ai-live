// 真实本机 HTTP 接口和临时数据库。只替换模型、引擎和测试口令。
const {chromium}=require('playwright-core');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const assert=require('node:assert/strict');
const path=require('node:path');
const fs=require('node:fs');
const sample='大家好，给大家介绍云朵旅行箱。箱子净重6.8公斤，容量25升。标准款699元，套装799元。谢谢大家！';

async function run(browser, origin){
  const page=await browser.newPage({viewport:{width:1366,height:825}});
  page.setDefaultTimeout(5700);
  const errors=[], posts=[];
  await page.route('**/*',route=>{
    const request=route.request(), url=new URL(request.url());
    if(url.origin!==origin){errors.push(url.origin);return route.abort()}
    if(request.method()==='POST') posts.push(url.pathname);
    return route.continue();
  });
  page.on('pageerror',e=>errors.push(e.message));
  const shot=async id=>{
    const dir=process.env.DIGILIVE_IMPORT_SHOTS;
    if(dir){
      fs.mkdirSync(dir,{recursive:true});
      await page.mouse.move(0,0);
      await page.screenshot({path:path.join(dir,id+'.png'),animations:'disabled'});
    }
  };
  const checkWidth=async()=>{
    const space=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
    assert.ok(space<=1,'横向溢出 '+space);
  };
  const waitFor=async id=>page.waitForSelector('#'+id+':visible');
  const open=async()=>{
    if(!await page.isVisible('#imp-content'))await page.click('#btn-script-import');
    await waitFor('imp-content');
  };
  const save=async()=>{
    await page.click('#imp-save');
    await waitFor('imp-complete');
  };
  const scripts=()=>page.locator('#script-editor textarea').evaluateAll(rows=>rows.map(n=>n.value));
  const local=()=>page.evaluate(()=>Object.values(localStorage).join('\n'));
  const post=async (action,data)=>page.request.post(origin+'/v1/catalog/'+action,{data});
  const catalog=async()=> (await page.request.get(origin+'/v1/catalog')).json();
  try {
    assert.equal((await post('import/prepare',{source:'本地',method:'local'})).status(),401);
    await page.goto(origin+'/control.html#sec-studio');
    await page.fill('#login-pwd','import-ui-test');
    await page.click('#btn-login');
    await page.waitForSelector('#script-editor textarea');
    await checkWidth();
    await shot('studio');
    await open();
    assert.match(await page.innerText('#imp-model'),/model\.invalid/);
    assert.match(await page.innerText('#imp-privacy'),/外部接口/);
    await page.fill('#imp-source',sample);
    assert.ok(!posts.includes('/v1/catalog/import/prepare'));
    assert.ok((await local()).includes('云朵旅行箱'));
    assert.ok(!(await local()).includes('hidden-demo'));
    await shot('paste');
    await page.reload();await page.waitForSelector('#script-editor textarea');await open();
    assert.equal(await page.inputValue('#imp-source'),sample);
    assert.ok(!posts.includes('/v1/catalog/import/prepare'));
    await page.click('#imp-ai');
    await waitFor('imp-review');
    assert.equal(await page.inputValue('#imp-name'),'云朵旅行箱');
    assert.equal((await page.inputValue('#imp-body')).replace(/\n/g,''),sample);
    assert.equal((await catalog()).products.length,3);
    await page.check('#imp-approved');
    await page.fill('#imp-until','2099-01-01');
    await page.click('#imp-fact-summary');
    await page.check('#imp-all');await page.check('#imp-qa');
    await checkWidth();
    await shot('review');
    await page.reload();await page.waitForSelector('#script-editor textarea');await open();
    await waitFor('imp-review');
    assert.ok(!await page.isChecked('#imp-approved'));
    assert.ok(!await page.isChecked('#imp-all'));
    assert.equal(await page.inputValue('#imp-until'),'');
    assert.equal(posts.filter(key=>key.endsWith('/prepare')).length,1);
    await page.check('#imp-approved');await page.fill('#imp-until','2099-01-01');
    await page.click('#imp-fact-summary');
    await page.check('#imp-all');await page.check('#imp-qa');
    await page.click('#imp-fact-summary');
    await shot('review-compact');
    await save();
    const sku=await page.inputValue('#script-sku');
    assert.equal(sku,'P0001');
    assert.equal((await scripts()).join(''),sample);
    const product=(await catalog()).products.find(p=>p.sku===sku);
    assert.equal(product.name,'云朵旅行箱');
    assert.equal(product.facts.length,3);
    assert.equal(product.script_review.until,'2099-01-01');
    assert.match(await page.innerText('#imp-complete'),/2 组预设/);
    assert.equal(await page.inputValue('#fact-sku'),sku);
    assert.ok(!(await local()).includes(sample));
    await shot('saved');
    await page.click('#imp-archive summary');
    await page.waitForFunction(()=>document.querySelector('#imp-archive-text').value.includes('云朵旅行箱'));
    assert.equal(await page.inputValue('#imp-archive-text'),sample);
    await open();
    await page.selectOption('#imp-target',sku);
    await page.setInputFiles('#imp-file',{name:'追加.txt',mimeType:'text/plain',buffer:Buffer.from('第二轮第一句。\r\n收尾不能少！')});
    await page.waitForFunction(()=>document.querySelector('#imp-source').value.includes('收尾'));
    await page.click('#imp-local');await waitFor('imp-review');
    assert.ok(await page.isHidden('#imp-fact-box'));
    await save();
    const appended=await scripts();
    assert.deepEqual(appended.slice(-2),['第二轮第一句。','收尾不能少！']);
    assert.ok(!await page.isChecked('#script-approved'));
    await open();
    await page.selectOption('#imp-target',sku);
    await page.selectOption('#imp-mode','replace');
    await page.click('#imp-prior summary');
    assert.equal(await page.inputValue('#imp-prior-text'),appended.join('\n'));
    await page.click('#imp-prior summary');
    await page.fill('#imp-source','唯一的替换段落。<img src=x onerror=alert(1)>');
    await page.click('#imp-local');await waitFor('imp-review');
    await page.click('#imp-save');
    assert.match(await page.innerText('#imp-error'),/确认替换/);
    await page.check('#imp-replace');
    await save();
    assert.equal((await scripts()).length,1);
    assert.equal(await page.locator('#script-editor img').count(),0);
    await page.click('#imp-archive summary');
    await page.waitForFunction(()=>!document.querySelector('#imp-recover').disabled);
    await page.selectOption('#imp-archive-which','previous');
    await page.click('#imp-recover');
    assert.deepEqual(await scripts(),appended);
    assert.equal((await catalog()).scripts.filter(x=>x.sku===sku).length,1);
    await open();
    await page.fill('#imp-source','慢请求。刷新过程中保留这句话。');
    const started=posts.filter(k=>k.endsWith('/prepare')).length;
    await page.click('#imp-ai');
    await page.waitForFunction(()=>Object.values(localStorage).some(v=>JSON.parse(v).value?.job?.length===32));
    await page.reload();await page.waitForSelector('#script-editor textarea');await open();
    await waitFor('imp-review');
    assert.equal(await page.inputValue('#imp-body'),'慢请求。刷新过程中保留这句话。');
    assert.equal(posts.filter(k=>k.endsWith('/prepare')).length,started+1);
    await page.click('#imp-edit');
    await page.fill('#imp-source','慢请求。');
    await page.click('#imp-ai');await waitFor('imp-working');await page.click('#imp-cancel');
    await waitFor('imp-entry');
    assert.equal(await page.inputValue('#imp-source'),'慢请求。');
    await page.fill('#imp-source','接口异常。');
    await page.click('#imp-ai');
    await page.waitForFunction(()=>/HTTP 503/.test(document.querySelector('#imp-error').innerText));
    assert.ok(!(await page.innerText('#imp-error')).includes('hidden-demo'));
    await page.setViewportSize({width:375,height:780});
    await page.fill('#imp-source','手机上粘贴的正式讲稿。');
    await page.fill('#imp-name','手机测试');
    await checkWidth();await shot('mobile');
    await page.click('#imp-local');await waitFor('imp-review');
    await checkWidth();await shot('mobile-review');
    await page.fill('#imp-body','手工修改后的讲稿。');
    await page.click('#imp-save');
    assert.match(await page.innerText('#imp-error'),/正文有修改/);
    await page.check('#imp-edited');
    await save();
    assert.equal((await scripts())[0],'手工修改后的讲稿。');
    assert.ok(!await page.isChecked('#script-approved'));
    await open();
    await page.fill('#imp-source','目录发生更新时，保持这个草稿。');
    await page.fill('#imp-name','更新校验');
    assert.equal(await page.inputValue('#imp-source'),'目录发生更新时，保持这个草稿。');
    assert.equal(await page.inputValue('#imp-name'),'更新校验');
    await page.click('#imp-local');await waitFor('imp-review');
    const changed=await post('products',{name:'另一窗口添加的测试商品',sku:'TESTAX',aliases:[],status:'draft'});
    assert.equal(changed.status(),200);
    await page.click('#btn-refresh');
    await waitFor('imp-recheck');
    assert.ok(await page.isDisabled('#imp-save'));
    await page.click('#imp-recheck');
    await page.waitForSelector('#imp-save:enabled');
    assert.equal(await page.inputValue('#imp-body'),'目录发生更新时，保持这个草稿。');
    await save();
    const dash=await(await page.request.get(origin+'/v1/dashboard')).json();
    assert.equal(dash.state.card.sku,'A09');
    assert.equal(dash.state.playout.loop,false);
    assert.deepEqual(errors,[]);
    console.log('PASS: real local API, AI preview, resume without resending, full draft recovery, review consent, new product, presets, file, append, replace, backup, cancellation, error privacy, mobile');
  } catch(e) {
    await shot('failed');
    console.error('errors', errors, 'state',await page.locator('#imp-error').textContent().catch(()=>'?'));
    throw e;
  }
}
(async()=>{
  const env=Object.fromEntries(Object.entries(process.env).filter(([k])=>!k.startsWith('CTL_')));
  env.CTL_TOKEN='import-ui-test';
  env.PYTHONDONTWRITEBYTECODE='1';
  const child=spawn(process.env.DIGILIVE_TEST_PYTHON||'python',['-B','-X','utf8',path.join(__dirname,'test_script_import.py'),'--serve-ui'],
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
