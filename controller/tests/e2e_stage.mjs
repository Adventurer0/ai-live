const DEV = 'http://127.0.0.1:9333';
const CTL = 'http://127.0.0.1:8030';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function cdp(url) {
  const ws = new WebSocket(url);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
  let n = 1; const pending = new Map();
  ws.addEventListener('message', (e) => {
    const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); }
  });
  return { ws, send: (method, params = {}) => new Promise((res, rej) => { const id = n++; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); }) };
}

async function main() {
  const tab = await (await fetch(`${DEV}/json/new?${encodeURIComponent(CTL + '/stage')}`, { method: 'PUT' })).json();
  const { ws, send } = await cdp(tab.webSocketDebuggerUrl);
  await send('Runtime.enable');
  await sleep(6000);
  const ev = async (expr) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise: true });
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails).slice(0, 300));
    return r.result?.value;
  };
  const state = async () => (await fetch(CTL + '/v1/state')).json();
  let st = await state();
  console.log('stage:', JSON.stringify(st.stage));
  console.log('video:', await ev(`(() => { const v = document.getElementById('video'); return {readyState: v.readyState, w: v.videoWidth, h: v.videoHeight, paused: v.paused, tracks: v.srcObject ? v.srcObject.getTracks().length : 0}; })()`));
  if (!st.stage.sessionid) { console.log('NO SESSION — stage failed'); }
  const post = (p, b) => fetch(CTL + p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(b) }).then(r => r.json());
  console.log('set-card:', JSON.stringify(await post('/v1/catalog/rooms/set-card', { sku: 'A09', kind: 'mock' })));
  const c = await post('/v1/events/comments', { source: 'manual', room_id: 'rehearsal', text: '这个电池能拆下来吗？', event_id: 'e2e-1' });
  console.log('comment:', JSON.stringify(c));
  for (let i = 0; i < 40; i++) {
    await sleep(500);
    const u = (await (await fetch(CTL + '/v1/utterances')).json()).utterances.find(x => x.id === c.utterance_id);
    if (u.state === 'played' || u.state === 'failed' || u.state === 'unknown' || u.state === 'canceled') { console.log('utterance:', JSON.stringify(u)); break; }
    if (i % 4 === 0) console.log('...', u.state);
  }
  st = await state();
  console.log('card:', JSON.stringify(st.card), 'playout:', JSON.stringify(st.playout));
  console.log('video-after:', await ev(`(() => { const v = document.getElementById('video'); return {readyState: v.readyState, w: v.videoWidth, h: v.videoHeight}; })()`));
  ws.close();
  process.exit(0);
}
main().catch(e => { console.error('E2E FAIL', e.message); process.exit(1); });