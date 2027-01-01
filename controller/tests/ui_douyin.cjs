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
  console.log('PASS: Douyin fixture, empty room, first question, history, nickname, gifts, reused rows, manual location and origin/room checks');
}
(async()=>{
  const b=await chromium.launch({executablePath:process.env.CHROME_EXE||undefined,headless:true,args:['--disable-gpu','--disable-background-networking']});
  try{await test(b)}finally{await b.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
