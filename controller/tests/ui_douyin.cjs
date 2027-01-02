// 离线模拟直播页，浏览器的所有请求都由本地测试拦截。不连接直播间。
const {chromium}=require('playwright-core');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const reader=fs.readFileSync(path.join(__dirname,'../desktop/Douyin.js'),'utf8');
const room='12345';
const url='https://live.douyin.com/'+room;
async function test(browser){
  const page=await browser.newPage();
  await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8"><main></main>'}));
  let clock=5000;
  await page.addInitScript(()=>Object.defineProperty(performance,'now',{value:()=>window.fakeTime||5000}));
  const tick=async(pick=false)=>{
    await page.evaluate(n=>{window.fakeTime=n},clock);
    return page.evaluate(reader+"('"+room+"',"+pick+")");
  };
  const add=html=>page.evaluate(h=>document.querySelector('main').insertAdjacentHTML('beforeend',h),html);
  await page.goto(url);
  assert.equal((await tick()).state,'waiting');
  await add('<div class="webcast-chatroom___list" style="min-height:80px"></div>');
  const append=html=>page.evaluate(h=>document.querySelector('main>div').insertAdjacentHTML('beforeend',h),html);
  assert.equal((await tick()).state,'waiting');
  clock+=1600;
  assert.deepEqual(await tick(),{state:'feed',live:room,comments:[]});
  await append('<div class="webcast-chatroom___item"><span>测试昵称：</span>3号多少钱</div>');
  assert.deepEqual((await tick()).comments,[{text:'3号多少钱'}]);
  assert.deepEqual((await tick()).comments,[]);
  await append('<div data-e2e="chat-message"><b>测试昵称</b> <span data-e2e="chat-message-text">能背吗</span></div>'+
    '<div data-e2e="chat-message"><span class="webcast-chatroom___content-with-emoji-text">只应过滤的昵称</span>：怎么用？</div>'+
    '<div data-e2e="chat-message"><span data-e2e="gift">测试昵称：礼物</span></div>'+
    '<div data-e2e="chat-message">测试昵称：@小明 在吗</div><div data-e2e="chat-message">测试昵称 进入直播间</div>');
  assert.deepEqual((await tick()).comments,[{text:'能背吗'},{text:'怎么用？'}]);
  await page.locator('.webcast-chatroom___item').evaluate(el=>el.innerText='新昵称：充电多久');
  assert.deepEqual((await tick()).comments,[{text:'充电多久'}]);
  await page.goto(url+'?case=2');
  await add('<div><p data-e2e="live-chat-message">昵称：已存在的历史消息</p></div>');
  assert.equal((await tick()).state,'waiting');
  clock+=1700;
  assert.deepEqual((await tick()).comments,[]);
  await page.goto(url+'?case=3');
  await add('<div><p><b>观众甲：</b>旧消息</p><p>观众乙：另一条</p></div>');
  assert.equal((await tick(true)).state,'selecting');
  await page.click('p b');
  assert.equal((await tick()).state,'waiting');
  clock+=1600;
  assert.deepEqual((await tick()).comments,[]);
  await append('<p>某观众：背包有多重</p>');
  assert.deepEqual((await tick()).comments,[{text:'背包有多重'}]);
  await page.evaluate(()=>document.querySelector('main>div').remove());
  assert.equal((await tick()).state,'format');
  await page.goto(url+'6');
  assert.equal((await tick()).state,'offline');
  await page.goto('https://example.invalid/'+room);
  assert.equal((await tick()).state,'offline');
  const merchant=fs.readFileSync(path.join(__dirname,'../desktop/DouyinShop.js'),'utf8');
  const shop=async(cmd={})=>page.evaluate(merchant+"("+JSON.stringify({op:'read',until:Date.now()+2000,...cmd})+")");
  assert.equal((await shop()).error,'page');
  await page.goto('https://fxg.jinritemai.com/ffa/content-tool/live/control');
  await add('<div id="live-control-root"><span id="live">直播中</span><section>直播互动'+
    '<div id="messages"><div class="comment-item">旧昵称：旧消息</div></div>'+
    '<div id="input-comment-block-id"><input></div></section><h2>直播商品</h2>'+
    '<section data-product-id="fixture"><input value="9"><div>样例甲 单电池</div><div>ID</div>'+
    '<span>¥86.00</span> 到手价 <span>0/15 售出/库存</span><button>讲解</button><button>下架</button></section></div>');
  const scan=async()=>page.evaluate(reader+"('shop',false)");
  assert.equal((await scan()).state,'waiting');
  await page.evaluate(()=>{window.fakeTime=7500;window.touched=[];
    document.addEventListener('click',e=>window.touched.push(e.target.innerText));});
  assert.deepEqual(await scan(),{state:'feed',live:'shop',comments:[]});
  await page.evaluate(()=>document.querySelector('#messages').insertAdjacentHTML('beforeend',
    '<div class="comment-item">观众甲：想看9号</div><div class="comment-item">观众乙：@某人 在吗</div>'));
  assert.deepEqual((await scan()).comments,[{text:'想看9号'}]);
  assert.deepEqual((await scan()).comments,[]);
  const listing=await shop();
  assert.deepEqual(listing.rows,[{number:9,title:'样例甲 单电池',id:'fixture',price:'86.00',active:false,canStart:true}]);
  const take={op:'take',target:9,previous:null,expected:listing.rows};
  assert.equal((await shop({...take,previous:2})).error,'changed');
  assert.equal((await shop({...take,until:1})).error,'page');
  await page.locator('[data-product-id] input').fill('8');
  assert.equal((await shop(take)).error,'changed');
  await page.locator('[data-product-id] input').fill('9');
  assert.deepEqual(await shop(take),{clicked:true});
  await page.evaluate(()=>document.getElementById('live').innerText='直播已结束');
  assert.equal((await shop(take)).error,'page');
  assert.equal((await scan()).state,'offline');
  assert.deepEqual(await page.evaluate(()=>window.touched),['讲解']);
  console.log('PASS: Merchant feed, paired read, changed number, exact control and ended stream');
  console.log('PASS: Douyin fixture, empty room, first question, history, nickname, gifts, reused rows, manual location and origin/room checks');
}
(async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROME_EXE||undefined,headless:true,args:['--disable-gpu','--disable-background-networking']});
  try{await test(b)}finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
