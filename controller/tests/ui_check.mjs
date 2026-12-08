import fs from 'node:fs';
const DEV='http://127.0.0.1:9333';
const sleep=(ms)=>new Promise(r=>setTimeout(r,ms));
async function cdp(url){const ws=new WebSocket(url);await new Promise((res,rej)=>{ws.addEventListener('open',res);ws.addEventListener('error',rej);});let n=1;const pending=new Map();ws.addEventListener('message',(e)=>{const m=JSON.parse(e.data);if(m.id&&pending.has(m.id)){const p=pending.get(m.id);pending.delete(m.id);m.error?p.rej(new Error(JSON.stringify(m.error))):p.res(m.result);}});return {ws,send:(method,params={})=>new Promise((res,rej)=>{const id=n++;pending.set(id,{res,rej});ws.send(JSON.stringify({id,method,params}));})};}
const tabs=await (await fetch(`${DEV}/json/list`)).json();
for(const t of tabs){ if(t.type==='page'){ await fetch(`${DEV}/json/close/${t.id}`).catch(()=>{}); } }
await sleep(1500);
const tab=await (await fetch(`${DEV}/json/new?${encodeURIComponent('http://127.0.0.1:8030/stage')}`,{method:'PUT'})).json();
const {ws,send}=await cdp(tab.webSocketDebuggerUrl);
await send('Emulation.setDeviceMetricsOverride',{width:720,height:880,deviceScaleFactor:1,mobile:false});
await sleep(8000);
const {data}=await send('Page.captureScreenshot',{format:'png'});
fs.writeFileSync('D:/DigiLive/controller/docs/stage.png',Buffer.from(data,'base64'));
const ev=async(e)=>{const r=await send('Runtime.evaluate',{expression:e,returnByValue:true,awaitPromise:true});return r.result?.value;};
console.log('stage video', await ev(`(()=>{const v=document.getElementById('video');return {rs:v.readyState,w:v.videoWidth,h:v.videoHeight}})()`));
ws.close();
const ct=await (await fetch(`${DEV}/json/new?${encodeURIComponent('http://127.0.0.1:8030/')}`,{method:'PUT'})).json();
const c=await cdp(ct.webSocketDebuggerUrl);
await sleep(4000);
const ev2=async(e)=>{const r=await c.send('Runtime.evaluate',{expression:e,returnByValue:true,awaitPromise:true});return r.result?.value;};
console.log('control title', await ev2(`document.title`));
console.log('has sections', await ev2(`document.querySelectorAll('section').length`));
console.log('pills', await ev2(`[...document.querySelectorAll('.pill')].map(p=>p.textContent)`));
console.log('state rows', await ev2(`document.querySelectorAll('#state-table tr').length`));
console.log('queue rows', await ev2(`document.querySelectorAll('#queue-body tr').length`));
console.log('errors', await ev2(`document.getElementById('result').textContent.slice(0,120)`));
c.ws.close();
process.exit(0);
