import http from 'node:http';
import fs from 'node:fs';
import { spawn } from 'node:child_process';
import { join } from 'node:path';
import { tmpdir } from 'node:os';

const EDGE = process.env.EDGE_PATH
  || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
const PORT = 9350;
const PROFILE = process.env.EDGE_PROFILE
  || join(tmpdir(), 'edge-break-in-profile');
// 登录口令从环境变量读取，不要写死在代码里：
//   PowerShell:  $env:CTL_OPERATOR_PASSWORD = '<你的口令>'; node break-in-test.mjs
// 首次启动时控制台会把随机口令生成到 controller/data/operator-password.txt
const PW = process.env.CTL_OPERATOR_PASSWORD;
if (!PW) {
  console.error('缺少 CTL_OPERATOR_PASSWORD 环境变量。请先设置控制台登录口令再运行本脚本。');
  process.exit(1);
}
const Q = process.argv[2] || 'A12 多重？';

function get(p, port = PORT) { return new Promise((res, rej) => { http.get({ host: '127.0.0.1', port, path: p }, r => { let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res(JSON.parse(d)); } catch { res(d); } }); }).on('error', rej); }); }
function post(p, body, headers = {}, port = 8030) { return new Promise((res, rej) => { const data = JSON.stringify(body); const rq = http.request({ host: '127.0.0.1', port, path: p, method: 'POST', headers: { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data), ...headers } }, r => { let d = ''; r.on('data', c => d += c); r.on('end', () => { try { res({ status: r.statusCode, cookie: r.headers['set-cookie'], body: JSON.parse(d) }); } catch { res({ status: r.statusCode, body: d }); } }); }); rq.on('error', rej); rq.write(data); rq.end(); }); }
const sleep = ms => new Promise(r => setTimeout(r, ms));

// login
const lg = await post('/v1/login', { password: PW });
const cookie = (lg.cookie || []).map(c => c.split(';')[0]).join('; ');
const H = { Cookie: cookie, 'X-Operator': 'lead' };
const api = async (m, p, b) => { if (m === 'GET') { const r = await new Promise((res, rej) => { http.get({ host: '127.0.0.1', port: 8030, path: p, headers: H }, rr => { let d = ''; rr.on('data', c => d += c); rr.on('end', () => res(JSON.parse(d))); }).on('error', rej); }); return r; } const r = await post(p, b, H); return r.body; };

const tk = await api('POST', '/v1/stage/ticket', {});
console.log('ticket', tk.ticket);
spawn(EDGE, ['--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${PROFILE}`, '--autoplay-policy=no-user-gesture-required', '--window-size=900,1100', `http://127.0.0.1:8030/stage?ticket=${tk.ticket}`], { detached: true, stdio: 'ignore' }).unref();
await sleep(5000);
let list = await get('/json/list');
const page = list.find(x => x.url.includes('/stage?ticket='));
const ws = new WebSocket(page.webSocketDebuggerUrl); let id = 0; const pend = new Map();
ws.addEventListener('message', m => { const o = JSON.parse(m.data); if (o.id && pend.has(o.id)) { pend.get(o.id)(o.result || o.error); pend.delete(o.id); } });
await new Promise(r => ws.addEventListener('open', r));
const send = (method, params = {}) => new Promise(r => { const i = ++id; pend.set(i, r); ws.send(JSON.stringify({ id: i, method, params })); });
const ev = async expr => { const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true, userGesture: true }); return r.result?.value ?? r; };
for (let i = 0; i < 20; i++) { await sleep(1000); const st = await api('GET', '/v1/state'); if (st.stage.state === 'live') break; }
const v = await ev(`(()=>{const v=document.querySelector('video');if(!v)return 'no video';v.muted=true;return v.play().then(()=>'paused='+v.paused+' muted='+v.muted).catch(e=>'play err '+e.message)})()`);
console.log('video', v);
let st = await api('GET', '/v1/state'); console.log('stage', st.stage.state, st.stage.sessionid, 'avatar', st.stage.avatar_id || st.stage.avatar);
console.log('loop_on', await api('POST', '/v1/playout/actions', { action: 'loop_on' }));
// wait for script_batch to start
let started = null;
for (let i = 0; i < 90; i++) { await sleep(1000); st = await api('GET', '/v1/state'); const c = st.playout.current; if (c && /script/.test(c.kind)) { started = st; break; } }
if (!started) { console.log('script did not start', JSON.stringify(st.playout).slice(0, 400)); process.exit(1); }
console.log('script started', started.playout.current.kind, started.playout.current.id, 'loop', started.playout.loop);
await sleep(6000);
const t0 = Date.now();
const ans = await api('POST', '/v1/events/comments', { source: 'screen', room_id: 'rehearsal', event_id: 'bi-' + t0, text: Q });
console.log('answer result', JSON.stringify(ans).slice(0, 500));
const timeline = [];
for (let i = 0; i < 120; i++) { await sleep(1000); st = await api('GET', '/v1/state'); const p = st.playout; const c = p.current; const key = (c ? c.kind + ':' + c.state : '-') + '|loop=' + p.loop + '|paused=' + p.paused; if (!timeline.length || timeline[timeline.length - 1].k !== key) timeline.push({ t: (Date.now() - t0) / 1000, k: key, txt: c ? (c.text || '').slice(0, 30) : '' }); if (/script/.test(c ? c.kind : '') && p.loop) { if (timeline.length > 2) break; } }
timeline.forEach(x => console.log(x.t.toFixed(1) + 's', x.k, x.txt));
const aud = await api('GET', '/v1/audit?limit=40');
const rows = (aud.audit || aud.rows || aud).filter(r => /break_in|resume_script|utterance\.(played|canceled)|comment/.test(r.action || r.event || ''));
rows.slice(-20).forEach(r => console.log('AUDIT', r.created_at || r.at, r.action || r.event, (r.detail || r.note || JSON.stringify(r)).toString().slice(0, 140)));
const shot = await send('Page.captureScreenshot', { format: 'png' });
fs.writeFileSync('digilive-acceptance/break-in-stage.png', Buffer.from(shot.data, 'base64'));
await api('POST', '/v1/playout/actions', { action: 'loop_off' });
const lease = st.stage.lease_id || (await api('GET', '/v1/stage/state')).lease;
if (lease) await post('/v1/stage/actions', { action: 'release' }, { ...H, 'X-Stage-Lease': lease });
process.exit(0);
