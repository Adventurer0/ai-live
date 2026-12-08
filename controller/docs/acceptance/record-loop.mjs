import http from 'node:http';
import fs from 'node:fs';
const port=9340, ticket=process.argv[3]||'';
function get(p){return new Promise((res,rej)=>{http.get({host:'127.0.0.1',port,path:p},r=>{let d='';r.on('data',c=>d+=c);r.on('end',()=>res(JSON.parse(d)));}).on('error',rej);});}
const list=await get('/json/list');
const page=list.find(x=>x.url.includes('/stage?ticket='+(ticket||'')));
if(!page) throw new Error('stage page not found');
const ws=new WebSocket(page.webSocketDebuggerUrl); let id=0; const pend=new Map();
ws.addEventListener('message',m=>{const o=JSON.parse(m.data);if(o.id&&pend.has(o.id)){pend.get(o.id)(o.result||o.error);pend.delete(o.id);}});
await new Promise(r=>ws.addEventListener('open',r));
const send=(method,params={})=>new Promise(r=>{const i=++id;pend.set(i,r);ws.send(JSON.stringify({id:i,method,params}));});
const ev=async(expr)=>{const r=await send('Runtime.evaluate',{expression:expr,awaitPromise:true,returnByValue:true,userGesture:true});return r.result?.value??r;};
console.log(await ev(`(async()=>{const v=document.querySelector('video');if(!v)return 'no video';const s=v.captureStream();const ac=new AudioContext();const src=ac.createMediaStreamSource(s);const dest=ac.createMediaStreamDestination();src.connect(dest);const rec=new MediaRecorder(dest.stream,{mimeType:'audio/webm;codecs=opus'});window.__chunks=[];rec.ondataavailable=e=>{if(e.data.size)window.__chunks.push(e.data)};rec.start(500);window.__rec=rec;return 'started '+s.getAudioTracks().length;})()`));
await new Promise(r=>setTimeout(r,Number(process.argv[2]||140000)));
const data=await ev(`(async()=>{window.__rec.stop();await new Promise(r=>setTimeout(r,700));const b=new Blob(window.__chunks,{type:'audio/webm'});return await new Promise(r=>{const fr=new FileReader();fr.onload=()=>r(fr.result);fr.readAsDataURL(b)});})()`);
fs.writeFileSync('loop-audio.webm',Buffer.from(String(data).split(',')[1],'base64'));
console.log('saved',fs.statSync('loop-audio.webm').size);
process.exit(0);
