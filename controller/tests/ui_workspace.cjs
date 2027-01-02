// 合成商品和评论、模拟桌面消息。测试中的所有请求都在 Chromium 内拦截。
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');

async function verifyRestart(options, connect){
  const parent=fs.realpathSync(require('node:os').tmpdir());
  const directory=fs.mkdtempSync(path.join(parent,'digilive-drafts-'));
  const text='仅保留在草稿里的文字';
  try{
    for(const write of [true,false]){
      const context=await chromium.launchPersistentContext(directory,options);
      try{
        const page=context.pages()[0] || await context.newPage();
        page.setDefaultTimeout(5400);
        await connect(page);
        await page.goto('http://127.0.0.1:8030/control.html#sec-studio');
        await page.waitForSelector('#script-editor textarea');
        const field=page.locator('#script-editor textarea').first();
        if(write){
          await field.fill(text);
          await page.fill('#product-name','留给下次编辑');
          await page.check('#script-approved');
          assert.equal(await page.evaluate(()=>window.DigiDesktop.prepareClose()),'ready');
        }else{
          assert.equal(await field.inputValue(),text);
          assert.equal(await page.inputValue('#product-name'),'留给下次编辑');
          assert.ok(!await page.isChecked('#script-approved'));
          assert.ok((await page.innerText('#draft-status')).includes('2'));
        }
      }finally{await context.close()}
    }
  }finally{
    if(path.dirname(fs.realpathSync(directory))===parent && path.basename(directory).startsWith('digilive-drafts-')){
      fs.rmSync(directory,{recursive:true,force:true,maxRetries:8,retryDelay:200});
    }
  }
}

async function run(browser,options){
  const page=await browser.newPage({viewport:{width:1440,height:900},reducedMotion:'reduce'});
  page.setDefaultTimeout(4700);
  const errors=[],writes=[];
  let bridgeMode=0, submitted, continueSaving;
  const state={room:'demo',mode:'rehearsal',stage:{leased:true,sessionid:'0',state:'live'},lease_age:2,run:{},
    queue:[],playout:{loop:false},stats:{catalog_version:1},card:{sku:'A11',platform_state:'confirmed'},
    card_mode:'mock',switches:[],config:{voice_id:'zh-CN-XiaoxiaoNeural',avatar_id:'model_1206',break_in:{enabled:true}}};
  const sample={state,draft_scope:'sandbox',desktop:{running:true,restarting:false,uptime:1},
    health:{transport:'virtualcam',engine_reachable:false,engine_speaking:false},
    caps:{can_request:true,can_verify:true,mode:'mock'},dm:{model:{enabled:true,mode:'auto',name:'demo-model'},receiver:{running:false},config:{}},inbox:{counts:{},inbox:[]}};
  const llm={enabled:false,model:'default',base_url:'http://localhost:8080/v1',system_prompt:''};
  const catalog={version:1,products:['A09','A11'].map(sku=>({sku,name:'测试商品',facts:[],
    script_review:{version:1,valid:true,until:'2099-12-31'}})),scripts:[{sku:'A09',text:'原有第一段'},{sku:'A11',text:'另一份原稿'}]};
  const cfg={voices:[{voice_id:'voice',label:'测试音色'}],avatars:[],llm,tts:{}};
  const getRoutes={'/v1/dashboard':sample,'/v1/catalog':catalog,'/v1/config':cfg};
  const open=async id=>{
    await page.locator('nav a[href="#sec-'+id+'"]').click();
    await page.waitForSelector('#sec-'+id+':visible');
  };
  const update=async()=>{
    const reply=page.waitForResponse(r=>r.url().endsWith('/v1/dashboard'));
    await page.click('#btn-refresh');await reply;
  };
  const local=()=>page.evaluate(()=>Object.values(localStorage).join('\n'));
  const last=()=>page.evaluate(()=>window.outgoing.at(-1));
  const ask=mode=>page.evaluate(n=>window.DigiDesktop.request('ask',n),mode);
  const shots=process.env.DIGILIVE_UI_SHOTS;
  const shot=async name=>{
    if(!shots)return;
    fs.mkdirSync(shots,{recursive:true});
    await page.mouse.move(2,2);
    await page.screenshot({path:path.join(shots,name+'.png'),animations:'disabled'});
  };
  async function connect(page){
    await page.addInitScript(()=>{
      window.outgoing=[];
      window.chrome??={};
      const events=new EventTarget();
      window.chrome.webview={postMessage:s=>window.outgoing.push(s),addEventListener:(type,f)=>events.addEventListener(type,f)};
      window.incoming=data=>events.dispatchEvent(new MessageEvent('message',{data}));
    });
    page.on('pageerror',e=>errors.push(e.message));
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url()), key=url.pathname;
      if(url.origin!=='http://127.0.0.1:8030'){errors.push('外部请求 '+url.origin);return route.abort()}
      if(['/control.html','/static/style.css','/static/dashboard.js','/static/workspace.js','/static/importer.js','/static/showcase.js','/static/replies.js','/static/avatar_jobs.js','/static/control.js'].includes(key)){
        return route.fulfill({path:path.join(__dirname,'../static',path.basename(key))});
      }
      if(key==='/v1/avatars/thumb'){
        assert.equal(url.searchParams.get('id'),'model_1206');
        const image=process.env.DIGILIVE_UI_THUMB;
        return image ? route.fulfill({path:image}) : route.fulfill({status:404});
      }
      if(req.method()==='POST'){
        const data=req.postDataJSON();
        writes.push({key,data});
        if(key==='/v1/catalog/scripts'){
          if(submitted){
            submitted();
            await new Promise(resolve=>{continueSaving=resolve});
            submitted=null;
          }
          assert.equal(data.expected_version,catalog.version);
          catalog.scripts=catalog.scripts.filter(x=>x.sku!==data.sku).concat(data.texts.map(text=>({sku:data.sku,text})));
          state.stats.catalog_version=++catalog.version;
          return route.fulfill({json:{scripts:catalog.scripts,version:catalog.version,review:null}});
        }
        if(key==='/v1/models/llm/save')Object.assign(llm,data);
        if(key==='/v1/danmaku')return route.fulfill({json:{receiver:{url:'http://127.0.0.1:8040'}}});
        return route.fulfill({json:{ok:true}});
      }
      if(!(key in getRoutes))errors.push('未知请求 '+key);
      return route.fulfill({json:getRoutes[key]||{}});
    });
  }
  await verifyRestart(options,connect);
  assert.equal(writes.length,0);
  await connect(page);
  await page.goto('http://127.0.0.1:8030/control.html');
  await page.waitForSelector('#p-playout:text("正在加载形象")');
  assert.equal(await last(),'ready');
  if(process.env.DIGILIVE_UI_THUMB) await page.waitForSelector('#current-avatar:visible');
  else assert.ok(!await page.isVisible('#current-avatar'));
  await page.evaluate(n=>window.incoming('mode'+n),bridgeMode);
  await page.waitForSelector('#app-tools');
  sample.health.engine_reachable=true;
  await update();
  await page.waitForSelector('#p-playout:text("等待播报")');
  await page.waitForSelector('#startup-status',{state:'hidden'});
  await page.click('#sec-live .player a[href="#sec-system"]');
  await page.waitForSelector('#cast-panel:visible');
  assert.ok(await page.isDisabled('#cast-open'));
  await page.evaluate(()=>window.incoming('cast-enabled'));
  assert.equal(await last(),'ready');
  await page.click('#cast-test');
  assert.equal(await last(),'cast-test');
  assert.ok(await page.isDisabled('#cast-open'));
  const dual={video:true,readers:2,shared:29,wechat:true,douyin:false,installed:true,
    sound:{device:'测试设备 · 扬声器',muted:false,active:true}};
  const supply=payload=>page.evaluate(data=>window.incoming('cast '+JSON.stringify(data)),payload);
  await supply(dual);
  assert.match(await page.innerText('#cast-camera'),/两路画面一致/);
  assert.match(await page.innerText('#cast-device'),/测试设备/);
  assert.match(await page.innerText('#cast-result'),/不代表平台开播/);
  await shot('dual');
  await page.click('#cast-open');
  assert.equal(await last(),'cast-open');
  await page.evaluate(()=>window.incoming('cast 已请求打开抖音直播伴侣'));
  await page.click('#cast-panel summary');
  await page.click('#cast-screen');
  assert.equal(await last(),'cast-screen');
  await page.evaluate(()=>window.incoming('cast 备用窗口已打开'));
  await page.click('#cast-test');
  await supply({...dual,shared:0,readers:1,sound:{muted:true,active:false}});
  assert.match(await page.innerText('#cast-camera'),/1 路/);
  assert.match(await page.innerText('#cast-sound'),/静音/);
  await page.setViewportSize({width:390,height:820});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await shot('dual-mobile');
  await page.setViewportSize({width:1360,height:820});
  sample.health.transport='webrtc';
  await update();
  await page.waitForSelector('#cast-test:text("检查伴侣与声音")');
  assert.ok(await page.isDisabled('#cast-screen'));
  await page.click('#cast-test');
  assert.equal(await last(),'cast-audio');
  await supply({...dual,video:false,sound:null});
  assert.match(await page.innerText('#cast-camera'),/未检测到/);
  assert.equal(writes.length,0);
  // 绑定只写抖音设置。核对价只由手工确认，房间启用必须单独操作。
  const dy={settings:{links:[],current:0,revision:0,room:''},desktop:true,products:catalog.products,
    catalog_version:catalog.version,receiver:{running:false}};
  const actions=[];
  await page.route('**/v1/douyin',async route=>{
    const req=route.request();
    if(req.method()==='POST'){
      const body=req.postDataJSON();
      actions.push(body.action);
      if(body.action==='save'){
        if(!body.links[0].confirmed)return route.fulfill({status:400,json:{error:'请核对抖音 3 号的实际价格'}});
        assert.deepEqual(body.links,[{number:3,sku:'A11',price:'119.90',confirmed:true}]);
        assert.equal(body.current,3);
        dy.settings={...body,revision:1};
      }else if(body.action==='test'){
        return route.fulfill({json:{model:false,result:{spoken:'抖音3号链接，核对价是119.90元。'}}});
      }else if(body.action==='start'){
        assert.equal(body.reviewed,true);assert.equal(body.revision,1);
        sample.douyin=dy.receiver={running:true,phase:'online',received:2,answered:1};
      }else if(body.action==='stop'){
        sample.douyin=dy.receiver={running:false};
      }
    }
    await route.fulfill({json:dy});
  });
  await page.click('#cast-bind');
  await page.waitForSelector('#dy-form:visible');
  assert.ok(await page.isChecked('#dy-facts'));
  await page.uncheck('#dy-facts');
  await page.check('#dy-merchant');
  assert.equal(await page.isVisible('#dy-room'),false);
  assert.ok(await page.isVisible('#dy-merchant-help'));
  await page.uncheck('#dy-merchant');
  await page.fill('#dy-room','12345');
  await page.click('#dy-add');
  await page.fill('#dy-rows .dy-number','3');
  await page.selectOption('#dy-rows select','A11');
  await page.check('#dy-rows [type=radio]');
  await page.check('#dy-rows [type=checkbox]');
  await page.fill('#dy-rows .dy-price','119.90');
  assert.ok(!await page.isChecked('#dy-rows [type=checkbox]'));
  assert.ok(await page.isDisabled('#dy-start'));
  await page.click('#dy-save');
  await page.waitForSelector('#dy-message:text("请核对抖音")');
  await page.check('#dy-rows [type=checkbox]');
  await page.click('#dy-save');
  await page.waitForSelector('#dy-message:text("已保存")');
  assert.ok(await page.isDisabled('#dy-start'));
  await page.fill('#dy-question','三号多少钱');
  await page.click('#dy-test');
  await page.waitForSelector('#dy-answer:text("119.90")');
  await page.locator('#dy-panel').scrollIntoViewIfNeeded();
  await shot('douyin');
  await page.setViewportSize({width:390,height:840});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await shot('douyin-mobile');
  await page.setViewportSize({width:1360,height:820});
  await page.check('#dy-review');
  await page.click('#dy-start');
  await page.waitForSelector('#dy-state:text("已识别")');
  assert.ok(await page.isDisabled('#dy-room'));
  await page.click('#dy-show');
  await page.click('#dy-stop');
  await page.waitForSelector('#dy-state:text("未启动")');
  assert.ok(!(await page.isChecked('#dy-review')));
  assert.deepEqual(actions,['save','save','test','start','show','stop']);
  assert.equal(writes.length,0);
  sample.health.transport='virtualcam';
  await update();
  await open('live');
  await page.fill('#quick-text','绝不保存的测试评论');
  assert.ok(!(await local()).includes('绝不保存'));
  await page.fill('#quick-text','');
  await page.click('#tray-hide');
  await page.keyboard.press('Control+Shift+H');
  assert.deepEqual(await page.evaluate(()=>window.outgoing.slice(-2)),['hide','hide']);
  await ask(0);
  await page.waitForSelector('#close-dialog');
  await shot('close-options');
  await page.check('#close-remember');
  await page.click('#close-hide');
  assert.deepEqual(await page.evaluate(()=>window.outgoing.slice(-2)),['mode1','hide']);
  await open('system');
  assert.equal(await page.inputValue('#close-behavior'),'1');
  await page.selectOption('#close-behavior','2');
  assert.equal(await last(),'mode2');
  await page.evaluate(()=>window.incoming('mode0'));
  assert.equal(await page.inputValue('#close-behavior'),'0');
  await page.click('#app-quit');
  await page.waitForFunction(()=>window.outgoing.at(-1)==='exit');
  await page.keyboard.press('Control+Shift+Q');
  await page.waitForFunction(()=>window.outgoing.slice(-2).join(',')==='exit,exit');
  await open('live');
  state.playout={loop:true,current:{text:'刚刚有朋友在问电池能不能单独取出。接下来我给大家讲讲这款箱子的拆装步骤。',kind:'script_batch'}};
  state.queue=[{kind:'answer',text:'可以拆卸，取出前先关掉电源。',state:'queued'},{kind:'script',text:'再来看看收纳空间和拉杆设计。',state:'queued'}];
  sample.health.engine_speaking=true;
  sample.dm.receiver={running:true,forwarded:8};
  sample.inbox={counts:{answered:7,silent:1},inbox:['电池可以取下来吗？','想看看内部空间','拉杆能调节几档？','这款有多重？'].map((text,i)=>({
    text,state:i===1?'silent':'answered',provider:'rules',source:'wxlive',created_at:'2026-01-01T10:39:0'+(8-i)}))};
  await update();
  await page.waitForSelector('#p-playout:text("正在讲解")');
  assert.equal(await page.innerText('#answer-mode'),'规则优先');
  await shot('desktop');
  for(const [width,height] of [[1280,720],[1024,720],[850,680],[390,844],[320,700]]){
    await page.setViewportSize({width,height});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'header overflow at '+width);
    if(width===1280)assert.ok(await page.locator('#quick-send').evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight));
    if(width===390)await shot('mobile');
  }
  await page.setViewportSize({width:1440,height:900});
  await page.click('#app-quit');
  await page.waitForSelector('#close-confirm:visible');
  assert.ok((await page.innerText('#close-info')).includes('退出将停止'));
  await page.click('#close-confirm [data-dismiss]');
  assert.equal(await last(),'exit');
  await ask(0);
  await page.check('#close-remember');
  await page.click('#close-all');
  await page.click('#exit-anyway');
  assert.deepEqual(await page.evaluate(()=>window.outgoing.slice(-2)),['mode2','confirmed']);
  await page.evaluate(()=>window.DigiDesktop.request('exit',2));
  assert.equal(await last(),'exit');
  assert.ok(!await page.isVisible('#close-dialog'));
  sample.health.engine_speaking=false;state.queue=[];state.playout={loop:false};
  sample.dm.receiver={source:'channels',running:true,pending:0};
  await update();
  await page.waitForFunction(()=>window.DigiDesktop.prepareClose()==='ready');
  sample.dm.receiver.pending=1;
  await update();
  await page.waitForFunction(()=>window.DigiDesktop.prepareClose()==='playing');
  sample.dm.receiver={running:false};
  await update();
  await open('studio');
  const area=page.locator('#script-editor textarea');
  assert.equal(await page.inputValue('#script-sku'),state.card.sku);
  await page.click('[data-edit-sku="A11"]');
  assert.equal(await page.inputValue('#product-sku'),'A11');
  assert.equal(await page.inputValue('#script-sku'),'A11');
  await page.click('#clear-product');
  await page.selectOption('#script-sku','A09');
  await shot('editor');
  await area.first().fill('A09 · 未提交第一段');
  await page.click('#btn-script-add');
  await area.nth(1).fill('第二段');
  await page.check('#script-approved');
  await page.selectOption('#script-sku','A11');
  assert.equal(await area.first().inputValue(),'另一份原稿');
  await area.first().fill('A11 草稿');
  await page.fill('#product-sku','T01');
  await page.fill('#product-name','测试商品名');
  await page.selectOption('#script-sku','A09');
  assert.equal(await area.nth(1).inputValue(),'第二段');
  assert.ok(!await page.isChecked('#script-approved'));
  await open('catalog');
  assert.equal(await page.inputValue('#fact-sku'),state.card.sku);
  await page.selectOption('#fact-sku','A09');
  await page.fill('#fact-value','9.5');
  await page.fill('#fact-unit','kg');
  await page.selectOption('#fact-sku','A11');
  assert.equal(await page.inputValue('#fact-value'),'');
  await page.fill('#fact-value','12');
  await page.selectOption('#fact-sku','A09');
  assert.equal(await page.inputValue('#fact-value'),'9.5');
  await open('models');
  await page.waitForFunction(()=>document.getElementById('llm-model').value==='default');
  await shot('models');
  assert.ok(await page.isChecked('#voice-locked'));
  await page.fill('#voice-preview-text','只编辑试听文字，不能改变音色设置。');
  assert.ok(!await page.isDisabled('#voice-prepare'));
  await page.uncheck('#voice-locked');
  assert.ok(await page.isDisabled('#voice-prepare'));
  await page.fill('#llm-model','local-draft');
  await page.fill('#llm-base','https://test.invalid/never-persist');
  await page.click('#app-quit');
  await page.waitForSelector('#close-info:text("接口地址")');
  await page.keyboard.press('Escape');
  await page.fill('#llm-key','never-persist-llm');
  await page.fill('#tts-key','never-persist-tts');
  await page.fill('#tts-voice','test-voice');
  await page.fill('#voice-custom','test-custom');
  await page.check('#llm-enabled');
  await page.click('#app-quit');
  await page.waitForSelector('#close-info:text("密钥")');
  await page.keyboard.press('Escape');
  await open('danmaku');
  await shot('comments');
  await page.locator('details').filter({has: page.locator('#dm-port')}).locator('summary').click();
  await page.fill('#dm-port','8765');
  const storage=await local();
  assert.ok(!/never-persist|script-approved|绝不保存|llm-enabled|api_key|llm-base/.test(storage));
  assert.equal(writes.length,0);
  await page.reload();
  await page.waitForFunction(()=>document.getElementById('dm-port').value==='8765');
  await open('models');
  await page.waitForFunction(()=>document.getElementById('llm-model').value==='local-draft');
  assert.equal(await page.inputValue('#llm-base'),llm.base_url);
  assert.equal(await page.inputValue('#llm-key'),'');
  assert.equal(await page.inputValue('#tts-key'),'');
  assert.equal(await page.inputValue('#tts-voice'),'test-voice');
  assert.equal(await page.inputValue('#voice-custom'),'test-custom');
  assert.ok(!await page.isChecked('#voice-locked'));
  assert.ok(await page.isDisabled('#voice-prepare'));
  assert.ok(!await page.isChecked('#llm-enabled'));
  await open('studio');
  await page.waitForFunction(()=>document.getElementById('script-sku').value==='A11');
  assert.equal(await area.first().inputValue(),'A11 草稿');
  assert.equal(await page.inputValue('#product-name'),'测试商品名');
  assert.ok(!await page.isChecked('#script-approved'));
  await page.click('#draft-status');
  assert.equal(await page.locator('#draft-list>div').count(),9);
  await shot('drafts');
  await page.locator('#draft-list>div').filter({hasText:'讲解稿 A09'}).getByText('继续编辑').click();
  assert.equal(await area.nth(1).inputValue(),'第二段');
  assert.ok(!await page.isChecked('#script-approved'));
  assert.equal(writes.length,0);
  catalog.scripts[0].text='另一台设备改过的原稿';
  state.stats.catalog_version=++catalog.version;
  await page.click('#btn-refresh');
  await page.waitForSelector('#script-draft-note.conflict');
  page.once('dialog',d=>d.dismiss());
  await page.click('#btn-script-save');
  assert.equal(writes.length,0);
  assert.ok((await local()).includes('未提交第一段'));
  const posted=new Promise(resolve=>{submitted=resolve});
  page.once('dialog',d=>d.accept());
  await page.click('#btn-script-save');
  await posted;
  await area.first().fill('等待提交时继续打字');
  continueSaving();
  await page.waitForSelector('#btn-script-save:not([data-busy])');
  assert.equal(await area.first().inputValue(),'等待提交时继续打字');
  assert.ok((await local()).includes('继续打字'));
  assert.ok(!await page.isVisible('#script-draft-note.conflict'));
  assert.equal(writes.at(-1).data.approved_until,'');
  await page.selectOption('#script-sku','A11');
  await page.click('#btn-script-save');
  await page.waitForSelector('#btn-script-save:not([data-busy])');
  assert.ok(!(await local()).includes('A11 草稿'));
  assert.ok((await local()).includes('继续打字'));
  await open('catalog');
  await page.selectOption('#fact-sku','A09');
  assert.equal(await page.inputValue('#fact-unit'),'kg');
  await page.click('#btn-fact');
  await page.waitForSelector('#btn-fact:not([data-busy])');
  assert.ok(!(await local()).includes('9.5'));
  await page.click('#draft-status');
  page.once('dialog',d=>d.accept());
  await page.locator('#draft-list>div').filter({hasText:'商品信息'}).getByText('丢弃').click();
  assert.ok(!(await local()).includes('测试商品名'));
  await page.keyboard.press('Escape');
  sample.draft_scope='independent';
  await page.reload();await open('studio');
  await page.waitForSelector('#script-editor textarea');
  assert.equal(await page.inputValue('#script-sku'),state.card.sku);
  assert.equal(await area.first().inputValue(),'A11 草稿');
  await page.selectOption('#script-sku','A09');
  assert.equal(await area.first().inputValue(),'A09 · 未提交第一段');
  assert.equal(await page.innerText('#draft-status'),'自动保存');
  sample.draft_scope='sandbox';
  await page.reload();await page.waitForSelector('#script-editor textarea');
  assert.equal(await area.first().inputValue(),'等待提交时继续打字');
  await page.evaluate(()=>{Storage.prototype.setItem=function(){throw new DOMException('disk full','QuotaExceededError')}});
  await area.first().fill('磁盘空间不足时');
  await page.waitForSelector('#draft-status.failed');
  await page.click('#app-quit');
  await page.waitForSelector('#close-info:text("草稿写入失败")');
  assert.deepEqual(errors,[]);
  console.log('PASS: fresh process restart, desktop bridge, tray, close choices & safety, mobile sizing, 9 drafts, conflict, in-flight saves, isolation and disk errors');
}
(async()=>{
  const localChrome=path.join(process.env.LOCALAPPDATA||'','Google/Chrome/Application/chrome.exe');
  const executablePath=process.env.CHROME_EXE || (fs.existsSync(localChrome)?localChrome:undefined);
  const options={executablePath,headless:true,args:['--disable-gpu','--disable-background-networking']};
  const browser=await chromium.launch(options);
  try{await run(browser,options)}finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
