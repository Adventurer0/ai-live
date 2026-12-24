// 离线 Chromium 回归。使用 playwright-core 和 CHROME_EXE，所有请求均在页内测试环境拦截。
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const localChrome = path.join(process.env.LOCALAPPDATA || '', 'Google/Chrome/Application/chrome.exe');
const executablePath = process.env.CHROME_EXE || (fs.existsSync(localChrome) ? localChrome : undefined);

async function run(browser) {
  const page = await browser.newPage({viewport:{width:1280,height:720}});
  page.setDefaultTimeout(4200);
  const errors = [], writes = [], requests = [];
  let loggedIn = false, fail = false, slow = false, inFlight = 0, peak = 0;
  const sample = {
    state:{room:'room-42', mode:'rehearsal', stage:{leased:true,sessionid:'0',state:'live'},
      lease_age:3, queue:[], run:{}, playout:{loop:true,current:{kind:'script_batch',text:'讲解测试'}},
      card:{sku:'A09',platform_state:'confirmed'},card_mode:'mock',switches:[],stats:{catalog_version:1},
      config:{voice_id:'zh-CN-XiaoxiaoNeural',avatar_id:'',break_in:{enabled:true,soft:false}}},
    health:{transport:'virtualcam',engine_reachable:true,engine_speaking:true},
    caps:{can_request:true,can_verify:true,mode:'mock'}, dm:{receiver:{running:true},config:{}},
    inbox:{counts:{answered:20},inbox:Array.from({length:18},(_,i)=>({
      source:'manual',text:'问答内容'+i,state:'answered',created_at:'2026-01-01T10:09:08'}))},
  };
  const routes = {
    '/v1/catalog':{products:['A09','A11'].map(sku=>({sku,name:'测试商品',facts:[]})),scripts:[],version:1},
    '/v1/config':{voices:[],avatars:[],llm:{},tts:{}}, '/v1/avatars/tasks':{tasks:[]},
    '/v1/utterances':{utterances:[]},'/v1/audit':{audit:[]},
  };
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = url.pathname;
    if (key === '/control.html' || ['/static/style.css','/static/control.js','/static/dashboard.js','/static/workspace.js','/static/importer.js','/static/showcase.js'].includes(key)) {
      return route.fulfill({path:path.join(__dirname,'../static',path.basename(key))});
    }
    requests.push(key);
    if (req.method() === 'POST') {
      const data = req.postDataJSON();
      writes.push([key,data]);
      if (key === '/v1/login') loggedIn = true;
      if (key === '/v1/danmaku') {
        if (data.action === 'auto') sample.dm.receiver={running:true,room:'room-42',source:'channels',phase:'login'};
        if (data.action === 'stop') sample.dm.receiver={running:false};
      }
      if (key === '/v1/qa/trial') {
        return route.fulfill({json:{state:'answered',answer_provider:'llm',model_ms:1850,answer:'月亮会反射太阳光。'}});
      }
      if (key === '/v1/interaction') {
        const interaction=sample.state.config.interaction;
        assert.equal(data.revision,interaction.revision);
        Object.assign(interaction,data,{revision:data.revision+1});
        return route.fulfill({json:{ok:true,interaction}});
      }
      if (key === '/v1/playout/actions') sample.state.playout.paused = data.action === 'pause';
      return route.fulfill({json:{ok:true,answer:'测试回复'}});
    }
    if (key === '/v1/dashboard') {
      if (!loggedIn) return route.fulfill({status:401,json:{error:'未登录'}});
      peak = Math.max(peak, ++inFlight);
      if (slow) await new Promise(resolve=>setTimeout(resolve,240));
      inFlight--;
      return fail ? route.fulfill({status:500,json:{error:'test'}}) : route.fulfill({json:sample});
    }
    if (!routes[key]) errors.push('未预期的请求 '+key);
    return route.fulfill({json:routes[key] || {}});
  });
  const unauthenticated = page.waitForResponse(r=>r.status() === 401);
  await page.goto('http://127.0.0.1:8030/control.html');
  await unauthenticated;
  await page.fill('#login-pwd','test');
  await page.press('#login-pwd','Enter');
  await page.waitForSelector('#p-playout:text("正在讲解")');
  assert.equal(await page.innerText('#p-stage'),'虚拟摄像头');
  assert.equal(await page.locator('#quick-send').evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight),true);
  assert.ok(requests.every(key=>key === '/v1/dashboard' || key === '/v1/login'));
  await page.fill('#quick-text','多重？');
  await page.click('#quick-send button');
  await page.waitForSelector('#quick-status:text("测试回复")');
  assert.equal(writes.at(-1)[1].room_id,'room-42');
  assert.equal(writes.at(-1)[1].source,'manual');
  await page.click('#btn-pause');
  await page.waitForSelector('#p-playout:text("排播已暂停")');
  await page.click('#btn-resume');
  await page.waitForSelector('#p-playout:text("正在讲解")');

  const open = async id => {
    await page.locator('nav a[href="#sec-'+id+'"]').click();
    await page.waitForSelector('#sec-'+id+':visible');
  };
  await open('system');
  assert.equal(await page.isVisible('#stage-tools'),false);
  sample.health.transport = 'webrtc';
  await page.click('#btn-refresh');
  await page.waitForSelector('#stage-tools:visible');
  await open('live');
  sample.state.lease_age = 53;
  await page.click('#btn-refresh');
  await page.waitForSelector('#p-playout:text("舞台连接异常")');
  sample.state.lease_age = 0;
  sample.health.engine_reachable = false;
  sample.health.engine_speaking = null;
  await page.click('#btn-refresh');
  await page.waitForSelector('#p-playout:text("引擎未连接")');
  sample.state.run.estop = true;
  await page.click('#btn-refresh');
  await page.waitForSelector('#btn-resume:text("解除急停")');
  assert.ok(await page.isVisible('#hold-banner'));
  sample.state.run.estop = false;
  sample.state.playout.loop = false;
  sample.state.playout.current = null;
  sample.health.engine_reachable = true;
  sample.health.engine_speaking = false;
  await page.click('#btn-refresh');
  await page.waitForSelector('#p-playout:text("等待播报")');
  assert.ok(await page.isEnabled('#btn-loop-on'));
  // Native desktop channel sign-in, staged consent, drafts and actual delivery indicators.
  sample.dm.desktop=true;
  sample.dm.receiver={running:false};
  sample.state.config.interaction={sku:'A09',scope:'product',auto_start:false,presets:'',revision:0};
  await page.click('#btn-refresh');
  await page.waitForSelector('#btn-channel-quick:visible');
  await page.click('#btn-channel-quick');
  await page.waitForSelector('#p-receiver:text("等待登录")');
  assert.deepEqual(writes.at(-1),['/v1/danmaku',{action:'auto'}]);
  await open('danmaku');
  assert.equal(await page.locator('[id*="ocr"]').count(),0);
  assert.equal(await page.innerText('#dm-state'),'等待登录');
  await page.click('#btn-channel-auto');
  assert.deepEqual(writes.at(-1),['/v1/danmaku',{action:'show'}]);
  const preset='充多久|充电时间 = 请看当前商品详情。';
  await page.check('input[name=dm-scope][value=simple]');
  await page.check('#channel-startup');
  await page.fill('#dm-presets',preset);
  await page.click('#btn-refresh');
  await page.waitForFunction(()=>document.getElementById('dm-saved').innerText.includes('草稿'));
  assert.ok(await page.isChecked('input[name=dm-scope][value=simple]'));
  assert.equal(await page.inputValue('#dm-presets'),preset);
  await page.reload();
  await page.waitForFunction(v=>document.getElementById('dm-presets').value===v,preset);
  assert.ok(await page.isChecked('input[name=dm-scope][value=product]'));
  assert.ok(!await page.isChecked('#channel-startup'));
  await page.check('input[name=dm-scope][value=simple]');
  await page.check('#channel-startup');
  await page.click('#btn-reply-save');
  await page.waitForSelector('#dm-saved:text("下次启动自动接收")');
  assert.deepEqual(writes.at(-1),['/v1/interaction',{scope:'simple',auto_start:true,revision:0,sku:'A09',presets:preset}]);
  assert.ok(!(await page.evaluate(()=>Object.values(localStorage).join())).includes('充多久'));
  await page.check('input[name=dm-scope][value=all]');
  const count=writes.length;
  page.once('dialog', d=>d.dismiss());
  await page.click('#btn-reply-save');
  await page.waitForSelector('#toast:text("未更改回答范围")');
  assert.equal(writes.length,count);
  await page.check('input[name=dm-scope][value=simple]');
  Object.assign(sample.dm.receiver,{phase:'online',last_packet:'15:01:00',received:2,answered:1,pending:1});
  sample.inbox.inbox.unshift({source:'wxlive',event_id:'channels:test',text:'能充多久',state:'answered',
    answer_provider:'preset',reply_text:'原装充电器 <sample> 约四小时',playback_state:'played',created_at:'2026-01-01T10:09:08',spoke_at:'2026-01-01T10:09:10'});
  await page.click('#btn-refresh');
  await page.waitForSelector('#dm-state:text("直播消息已接通")');
  assert.equal(await page.innerText('#dm-answered'),'1');
  assert.equal(await page.innerText('#dm-last-packet'),'15:01:00');
  assert.match(await page.innerText('#dm-latest'),/预设.*约 2 秒开口/);
  assert.match(await page.innerText('#dm-latest'),/已播回答.*原装充电器 <sample>/);
  assert.equal(await page.locator('#dm-latest sample').count(),0);
  Object.assign(sample.dm.receiver,{pending:0,answered:1,model_timeouts:1,notices:1,model_answers:0});
  sample.inbox.inbox.unshift({source:'wxlive',event_id:'channels:notice',text:'请问一个常识问题',state:'handoff',
    answer_provider:'llm_timeout',reply_text:'我还不确定',playback_state:'played',model_ms:14001,
    created_at:'2026-01-01T10:10:08',spoke_at:'2026-01-01T10:10:24'});
  sample.inbox.inbox.unshift({source:'wxlive',event_id:'sim-987',text:'模拟问题',state:'answered',
    answer_provider:'rules',playback_state:'played',created_at:'2026-01-01T10:11:08'});
  await page.click('#btn-refresh');
  await page.waitForSelector('#dm-latest .badge:text("已播提示")');
  assert.match(await page.innerText('#dm-latest'),/模型等待超时/);
  assert.match(await page.innerText('#dm-counts'),/追问或提示 1.*模型超时 1/);
  assert.equal(await page.innerText('#dm-answered'),'1');
  assert.match(await page.textContent('#feed'),/模拟/);
  await page.fill('#dm-text','月球为什么会发光？');
  await page.fill('#dm-nickname','示例昵称');
  await page.click('#btn-dm-trial');
  await page.waitForSelector('#dm-result:text("反射太阳光")');
  assert.match(await page.innerText('#dm-result'),/无声试答.*模型用时.*秒\s*大模型/);
  assert.deepEqual(writes.at(-1),['/v1/qa/trial',{text:'月球为什么会发光？',nickname:'示例昵称'}]);
  assert.equal(await page.innerText('#dm-answered'),'1');
  assert.ok(await page.isDisabled('#btn-dm-start'));
  await page.click('#btn-dm-stop');
  await page.waitForSelector('#dm-state:text("未启动")');
  assert.deepEqual(writes.at(-1),['/v1/danmaku',{action:'stop'}]);
  assert.ok(!requests.some(p=>p.startsWith('/v1/screen')));
  await open('live');
  assert.ok(await page.locator('#quick-send').evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight));
  await open('studio');
  await page.fill('#script-editor textarea','第一段');
  await page.click('#btn-script-add');
  assert.equal(await page.locator('#script-editor textarea').count(),2);
  await page.click('#btn-refresh');
  await page.waitForTimeout(120);
  assert.equal(await page.locator('#script-editor textarea').first().inputValue(),'第一段');
  await open('catalog');
  await page.fill('#fact-value','previous');
  await page.selectOption('#fact-sku','A11');
  assert.equal(await page.inputValue('#fact-value'),'');
  for (const width of [1360,390]) {
    await page.setViewportSize({width,height:820});
    for (const id of ['avatar','models','audit','danmaku','comments','switch','queue','studio','catalog','system','live']) {
      await open(id);
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth),id+' overflow at '+width);
      assert.ok(await page.isVisible('#btn-estop'));
    }
  }
  fail=true;
  await page.click('#btn-refresh');
  await page.waitForSelector('#sync-error:visible');
  fail=false;
  slow=true;
  await page.evaluate(()=>{for(let i=0;i<8;i++)document.getElementById('btn-refresh').click()});
  await page.waitForSelector('#sync-error',{state:'hidden'});
  await page.waitForTimeout(350);
  assert.equal(peak,1);
  assert.deepEqual(errors,[]);
  console.log('PASS: desktop channel, scope consent, presets and drafts, login, live state, room routing, playback controls, edits, desktop/mobile, retry and single-flight refresh');
}
(async()=>{
  const browser=await chromium.launch({executablePath,headless:true,args:['--disable-gpu']});
  try { await run(browser); } finally { await browser.close(); }
})().catch(error=>{ console.error(error); process.exitCode=1; });
