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
  let jobFail=false, uploads=0;
  let loggedIn = false, fail = false, slow = false, inFlight = 0, peak = 0;
  const sample = {
    state:{room:'room-42', mode:'rehearsal', stage:{leased:true,sessionid:'0',state:'live',session_epoch:5},
      lease_age:3, queue:[], run:{run_epoch:8}, playout:{loop:true,current:{kind:'script',text:'讲解测试'}},
      live_tools:{paragraph:1,cursor:1},
      card:{sku:'A09',platform_state:'confirmed',card_epoch:3},card_mode:'mock',switches:[],stats:{catalog_version:1},
      config:{voice_id:'zh-CN-XiaoxiaoNeural',avatar_id:'',break_in:{enabled:true,soft:false}}},
    health:{transport:'virtualcam',engine_reachable:true,engine_speaking:true},
    caps:{can_request:true,can_verify:true,mode:'mock'}, dm:{receiver:{running:true},config:{}},
    inbox:{counts:{answered:20},inbox:Array.from({length:18},(_,i)=>({
      source:'manual',text:'问答内容'+i,state:'answered',created_at:'2026-01-01T10:09:08'}))},
  };
  const routes = {
    '/v1/catalog':{products:['A09','A11'].map(sku=>({sku,name:'测试商品',facts:[]})),scripts:[],version:1},
    '/v1/config':{voices:[],avatars:[],llm:{},tts:{}}, '/v1/avatars/tasks':{tasks:[]},
    '/v1/avatars/trial':{models:{feathertalk:true,musetalk15:true,ultralight:true},jobs:[]},
    '/v1/utterances':{utterances:[]},'/v1/audit':{audit:[]},
  };
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url()), key = url.pathname;
    if (key === '/control.html' || ['/static/style.css','/static/control.js','/static/dashboard.js','/static/workspace.js','/static/importer.js','/static/showcase.js','/static/replies.js','/static/avatar_jobs.js'].includes(key)) {
      return route.fulfill({path:path.join(__dirname,'../static',path.basename(key))});
    }
    requests.push(key);
    if(key==='/v1/avatars/trial' && req.method()==='POST'){
      assert.match(req.postDataBuffer().toString(),/musetalk15/);
      const record={name:'演示人物',model:'musetalk15',progress:50,message:'生成口型',start_time:1798701257,
        id:'f'.repeat(32),base:'',status:'running'};
      routes[key].jobs=[record];
      return route.fulfill({status:202,json:{ok:true,id:record.id}});
    }
    if(key.startsWith('/v1/avatars/trial/') && key.endsWith('.mp4'))return route.fulfill({status:200,contentType:'video/mp4',body:'mock'});
    if (key==='/v1/avatars/tasks' && jobFail)
      return route.fulfill({status:503,json:{error:'引擎离线'}});
    if (key==='/v1/avatars/generate') {
      uploads++;
      assert.match(req.headers()['content-type'],/^multipart\/form-data/);
      assert.match(req.postDataBuffer().toString(),/sample_host/);
      await new Promise(resolve=>setTimeout(resolve,200));
      routes['/v1/avatars/tasks'].tasks.unshift({task_id:'new',avatar_id:'sample_host',model_type:'wav2lip',progress:0,status:'pending'});
      return route.fulfill({status:202,json:{code:0,data:{task_id:'new'}}});
    }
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
      if (key === '/v1/playout/say') {
        routes['/v1/utterances'].utterances=[{id:'u1',kind:'direct',state:'played',text:data.text}];
        return route.fulfill({status:202,json:{ok:true,id:'u1',wait:data.timing==='after'}});
      }
      if (key === '/v1/catalog/scripts/line') {
        const cat = routes['/v1/catalog'];
        cat.scripts[data.index].text = data.text;
        sample.state.stats.catalog_version = ++cat.version;
        return route.fulfill({json:{ok:true,version:cat.version,index:data.index,text:data.text}});
      }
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
  if (process.env.UI_SHOTS) await page.screenshot({path:path.join(process.env.UI_SHOTS,'say.png')});
  const raw = '想看三号链接？这一句直接说出来。';
  await page.fill('#say-text',raw);
  await page.press('#say-text','Control+Enter');
  await page.waitForSelector('#say-note:text("已完成")');
  assert.deepEqual(writes.at(-1),['/v1/playout/say',{text:raw,timing:'now',sku:'A09',room_id:'room-42',
    card_epoch:3,catalog_version:1,session_epoch:5,run_epoch:8}]);
  assert.equal(await page.inputValue('#say-text'),'');
  await page.fill('#say-text','等这一段结束。');
  await page.click('#say-after');
  await page.waitForSelector('#say-note:text("已完成")');
  assert.equal(writes.at(-1)[1].timing,'after');
  const cat = routes['/v1/catalog'];
  cat.products[0].script_review = {valid:true,until:'2099-01-01',version:1};
  cat.scripts = ['开场','讲解测试','下一段'].map(text=>({sku:'A09',text}));
  await page.click('#mode-edit');
  await page.waitForSelector('#line-text:read-write');
  assert.equal(await page.inputValue('#line-select'),'1');
  await page.selectOption('#line-select','2');
  await page.fill('#line-text','新的一段');
  await page.click('#btn-refresh');
  await page.waitForTimeout(150);
  assert.equal(await page.inputValue('#line-text'),'新的一段');
  assert.ok(await page.isDisabled('#line-save'));
  await page.check('#line-approved');
  if (process.env.UI_SHOTS) await page.screenshot({path:path.join(process.env.UI_SHOTS,'edit.png')});
  await page.click('#line-save');
  await page.waitForSelector('#line-note:text("已保存")');
  assert.deepEqual(writes.at(-1),['/v1/catalog/scripts/line',{text:'新的一段',index:2,sku:'A09',
    expected_version:1,card_epoch:3,approved_until:'2099-01-01'}]);
  await page.click('#line-locate');
  assert.equal(await page.inputValue('#line-text'),'讲解测试');
  await page.fill('#line-text','保留本机草稿');
  sample.state.stats.catalog_version = ++cat.version;
  await page.click('#btn-refresh');
  await page.waitForSelector('#line-note:text("原稿或商品已变化")');
  assert.equal(await page.inputValue('#line-text'),'保留本机草稿');
  assert.ok(await page.isDisabled('#line-save'));
  page.once('dialog',dialog=>dialog.accept());
  await page.click('#line-reload');
  await page.waitForSelector('#line-text:read-write');
  await page.click('#mode-say');
  cat.scripts=[];
  delete cat.products[0].script_review;
  await page.fill('#quick-text','多重？');
  await page.click('#quick-send button');
  await page.waitForSelector('#quick-status:text("测试回复")');
  assert.equal(writes.at(-1)[1].room_id,'room-42');
  assert.equal(writes.at(-1)[1].source,'manual');
  await page.click('#btn-pause');
  await page.waitForSelector('#p-playout:text("排播已暂停")');
  await page.fill('#say-text','只写不播');
  assert.ok(await page.isDisabled('#say-now'));
  assert.ok(await page.isDisabled('#say-after'));
  await page.fill('#say-text','');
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
  sample.shop={connected:true,script_warnings:{A09:'2 号商品 ID 已变化'},conflicts:{2:'2 号商品 ID 已变化'},
    observed:[],queue:[],video:{},phase:'off',armed:false};
  sample.state.playout.loop=true;
  sample.state.card.script_fact_notice='价格资料已过期';
  await page.click('#btn-refresh');
  await page.waitForSelector('#fact-expiry-alert:has-text("价格资料已过期")');
  delete sample.state.card.script_fact_notice;
  await page.waitForSelector('#p-playout:text("等待核对货架")');
  await page.fill('#say-text','保留输入');
  assert.ok(await page.isDisabled('#say-now') && await page.isDisabled('#say-after'));
  assert.match(await page.innerText('#script-line'),/商品 ID 已变化.*自动续讲/);
  assert.match(await page.innerText('#loop-state'),/等待核价/);
  assert.ok(await page.isVisible('#sh-live'));
  if(process.env.UI_SHOTS)await page.screenshot({path:path.join(process.env.UI_SHOTS,'blocked.png')});
  // 演练状态允许非正式稿，但点播配置仍要求核对。直接定位当前商品，不改变循环。
  const beforeReview=writes.length;
  cat.products[0].status='active';
  cat.scripts=[{sku:'A09',text:'待核对的正文。'}];
  sample.state.stats.catalog_version=++cat.version;
  sample.state.card.script_ready=true;
  sample.shop.script_warnings.A09='商品资料已更新，请在「商品切换」重新核对讲稿和报价并保存';
  await page.click('#btn-refresh');
  await page.waitForSelector('#sh-live:has-text("核对正式稿")');
  assert.match(await page.innerText('#loop-state'),/等待核稿/);
  await page.click('#sh-live');
  await page.waitForSelector('#script-approved:focus');
  assert.equal(await page.inputValue('#script-sku'),'A09');
  assert.match(await page.innerText('#script-review-help'),/可能自动续讲/);
  assert.equal(writes.length,beforeReview);
  cat.scripts=[];
  delete cat.products[0].status;
  delete sample.state.card.script_ready;
  sample.state.stats.catalog_version=++cat.version;
  await open('live');
  sample.state.playout.loop=false;
  await page.click('#btn-refresh');
  await page.waitForSelector('#btn-loop-on:visible');
  assert.ok(await page.isDisabled('#btn-loop-on'));
  sample.shop.script_warnings={A11:'另一件商品核价中'};
  await page.click('#btn-refresh');
  await page.waitForSelector('#btn-loop-on:enabled');
  assert.equal(await page.inputValue('#say-text'),'保留输入');
  assert.ok(await page.isEnabled('#say-now'));
  await page.fill('#say-text','');
  delete sample.shop;
  await page.click('#btn-refresh');
  await page.waitForSelector('#p-playout:text("等待播报")');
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
  routes['/v1/config'].llm={api_key_set:true,model:'deepseek-v4.1-flash',temperature:0};
  routes['/v1/config'].tts={api_key_set:true};
  await open('models');
  await page.waitForSelector('#llm-clear-wrap:visible');
  assert.equal(await page.inputValue('#llm-temp'),'0');
  assert.match(await page.innerText('#llm-thinking-hint'),/优先请求关闭/);
  await page.selectOption('#llm-thinking','disabled');
  await page.check('#llm-clear');
  assert.ok(await page.isDisabled('#llm-key'));
  const total=writes.length;
  await page.click('#btn-llm-test');
  await page.waitForSelector('#llm-msg:text("尚未保存")');
  assert.equal(writes.length,total);
  if(process.env.UI_SHOTS)await page.screenshot({path:path.join(process.env.UI_SHOTS,'model-options.png')});
  await page.click('#btn-llm-save');
  await page.waitForSelector('#llm-msg:text("已保存")');
  assert.equal(writes.at(-1)[1].thinking,'disabled');
  assert.equal(writes.at(-1)[1].temperature,0);
  assert.equal(writes.at(-1)[1].clear_api_key,true);
  assert.ok(await page.isHidden('#tts-rate-wrap'));
  await page.selectOption('#tts-format','pcm');
  await page.selectOption('#tts-rate','16000');
  await page.check('#tts-clear');
  await page.click('#btn-tts-save');
  await page.waitForSelector('#tts-msg:text("已保存")');
  assert.equal(writes.at(-1)[1].pcm_rate,16000);
  assert.equal(writes.at(-1)[1].clear_api_key,true);
  routes['/v1/config'].avatar_limits={musetalk:'请先配置 MuseTalk 权重'};
  const jobs=routes['/v1/avatars/tasks'].tasks;
  jobs.push({task_id:'old',avatar_id:'previous',model_type:'musetalk',status:'failed',error_msg:"No module named 'face_detection'",progress:0});
  await open('avatar');
  await page.waitForSelector('#avatar-model-note:has-text("权重")');
  assert.equal(await page.locator('#avatar-model option[value="musetalk"]').evaluate(o=>o.disabled),true);
  await page.waitForSelector('.avatar-job.error:has-text("缺少人脸检测组件")');
  await page.fill('#avatar-id','sample_host');
  await page.setInputFiles('#avatar-video',{name:'example.mp4',mimeType:'video/mp4',buffer:Buffer.alloc(4096)});
  await page.click('#btn-avatar-generate');
  await page.waitForSelector('#avatar-upload progress');
  assert.ok(await page.isDisabled('#btn-avatar-generate'));
  await page.waitForSelector('.avatar-job:has-text("排队中") progress[value="0"]');
  assert.equal(uploads,1);
  Object.assign(jobs[0],{status:'processing',progress:63});
  await page.waitForSelector('#avatar-tasks-body progress[value="63"]',{timeout:5500});
  assert.ok(await page.isDisabled('#btn-engine-restart'));
  await page.click('#avatar-jump');
  if(process.env.UI_SHOTS)await page.screenshot({path:path.join(process.env.UI_SHOTS,'avatar-progress.png')});
  jobFail=true;
  await page.click('#avatar-refresh-jobs');
  await page.waitForSelector('#avatar-poll:has-text("保留上次进度")');
  assert.ok(await page.isVisible('#avatar-tasks-body progress[value="63"]'));
  jobFail=false;
  delete jobs[0].progress;
  await page.click('#avatar-refresh-jobs');
  await page.waitForSelector('#avatar-tasks-body progress:not([value])');
  routes['/v1/config'].avatars=[{id:'sample_host',name:'sample_host',frames:52,has_coords:true}];
  jobs[0].status='completed';
  await page.click('#avatar-refresh-jobs');
  await page.waitForSelector('.avatar-job.complete progress[value="100"]');
  assert.ok(await page.isEnabled('#btn-engine-restart'));
  await page.waitForSelector('[data-avatar="sample_host"]');
  await page.click('#lab-open');
  await page.waitForSelector('#lab-submit:enabled');
  await page.check('[name="lab-kind"][value="ultralight"]');
  assert.ok(await page.isVisible('#lab-rounds'));
  await page.check('[name="lab-kind"][value="musetalk15"]');
  assert.ok(await page.isHidden('#lab-rounds'));
  await page.setInputFiles('#lab-source',{name:'trial.mp4',mimeType:'video/mp4',buffer:Buffer.alloc(100)});
  sample.state.playout.paused=true;
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/v1/dashboard')),page.click('#btn-refresh')]);
  await page.click('#lab-submit');
  await page.waitForSelector('#lab-list progress[value="50"]');
  const job=routes['/v1/avatars/trial'].jobs[0];
  Object.assign(job,{status:'completed',progress:100,seconds:6,message:'预览已生成'});
  await page.click('#lab-refresh');
  await page.click('#lab-list [data-op="play"]');
  assert.ok(await page.locator('#lab-video').evaluate(v=>v.muted && v.paused));
  await page.click('#lab-list [data-op="reuse"]');
  assert.equal(await page.inputValue('#lab-base'),job.id);
  assert.ok(await page.isHidden('#lab-source'));
  await page.click('#lab-submit');
  assert.match(await page.innerText('#lab-state'),/试音文件/);
  if(process.env.UI_SHOTS)await page.screenshot({path:path.join(process.env.UI_SHOTS,'lab.png')});
  await page.setViewportSize({width:390,height:820});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  await page.setViewportSize({width:1360,height:820});
  await page.click('#lab-open');
  assert.ok(await page.isHidden('#lab-panel'));
  assert.equal(uploads,1);
  assert.ok(!writes.some(([key])=>['/v1/avatars/select','/v1/engine/restart'].includes(key)));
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
