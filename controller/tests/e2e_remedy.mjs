import fs from 'node:fs';
const DEV = 'http://127.0.0.1:9333';
const CTL = 'http://127.0.0.1:8030';
const TOKEN = fs.readFileSync('D:/DigiLive/controller/data/operator-token.txt', 'utf8').trim();
const sleep = (ms) => new Promise(r => setTimeout(r, ms));

async function cdp(url) {
  const ws = new WebSocket(url);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
  let n = 1; const pending = new Map();
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } });
  return { ws, send: (method, params = {}) => new Promise((res, rej) => { const id = n++; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); }) };
}
async function api(path, body) {
  const r = await fetch(CTL + path, { method: body ? 'POST' : 'GET', headers: { 'Content-Type': 'application/json', 'X-Operator': TOKEN }, body: body ? JSON.stringify(body) : undefined });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(path + ' HTTP ' + r.status + ' ' + (data.error || ''));
  return data;
}
async function waitState(uid, states, ms = 20000) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    const rows = (await api('/v1/utterances')).utterances;
    const u = rows.find(x => x.id === uid);
    if (u && states.includes(u.state)) return u;
    await sleep(400);
  }
  throw new Error('timeout ' + uid);
}
(async () => {
  // 无令牌请求必须被拒绝
  const unauth = await fetch(CTL + '/v1/state');
  console.log('unauth status:', unauth.status);
  const tabs = await (await fetch(DEV + '/json/list')).json();
  for (const t of tabs) if (t.type === 'page') await fetch(DEV + '/json/close/' + t.id).catch(() => {});
  await sleep(1500);
  const tab = await (await fetch(DEV + '/json/new?' + encodeURIComponent(CTL + '/stage'), { method: 'PUT' })).json();
  const { ws, send } = await cdp(tab.webSocketDebuggerUrl);
  await sleep(8000);
  const ev = async (e) => (await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: true })).result?.value;
  console.log('video:', await ev(`(()=>{const v=document.getElementById('video');return {rs:v.readyState,w:v.videoWidth,h:v.videoHeight}})()`));
  console.log('stage:', JSON.stringify((await api('/v1/state')).stage));

  const card0 = (await api('/v1/state')).card;
  console.log('card0:', card0.sku, card0.card_epoch);
  await api('/v1/playout/actions', { action: 'resume' });
  const a = await api('/v1/catalog/rooms/set-card', { sku: 'A09' });
  console.log('set-card:', a.sku, a.card_epoch);
  const RUN = Date.now();
  const c1 = await api('/v1/events/comments', { source: 'manual', room_id: 'rehearsal', text: '这个电池能拆下来吗？', event_id: 'remedy-1-' + RUN });
  console.log('answer1:', c1.answer);
  console.log('played1:', (await waitState(c1.utterance_id, ['played', 'unknown', 'failed'])).state);

  await api('/v1/playout/actions', { action: 'estop' });
  await sleep(2000);
  console.log('muted after estop:', await ev(`document.getElementById('video').muted`));
  await api('/v1/playout/actions', { action: 'resume' });

  const card = (await api('/v1/state')).card;
  const sw = await api('/v1/catalog/switches', { room_id: 'rehearsal', to_sku: 'A11', expected_card_epoch: card.card_epoch });
  console.log('switch:', sw.id.slice(0, 8), sw.state);
  const c2 = await api('/v1/events/comments', { source: 'manual', room_id: 'rehearsal', text: 'A09 多重？', event_id: 'remedy-2-' + RUN });
  const u2 = await waitState(c2.utterance_id, ['canceled', 'played']);
  console.log('pending answer:', u2.state, u2.reason);
  const conf = await api(`/v1/catalog/switches/${sw.id}/confirmations`, { kind: 'mock', observed_card_id: 'mock-A11', room_id: 'rehearsal', expected_card_epoch: card.card_epoch });
  console.log('confirm:', conf.state, conf.confirmed_sku);
  const c3 = await api('/v1/events/comments', { source: 'manual', room_id: 'rehearsal', text: '这个多重？', event_id: 'remedy-3-' + RUN });
  console.log('answer3:', c3.answer);
  console.log('played3:', (await waitState(c3.utterance_id, ['played', 'unknown', 'failed'])).state);
  // 释放舞台并验证会话清空
  const rel = await fetch(CTL + '/v1/stage/actions', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Operator': TOKEN }, body: JSON.stringify({ action: 'release' }) });
  console.log('release:', rel.status, JSON.stringify((await api('/v1/state')).stage));
  ws.close();
  process.exit(0);
})().catch(e => { console.error('E2E FAIL', e.message); process.exit(1); });