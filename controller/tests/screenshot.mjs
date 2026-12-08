import fs from 'node:fs';
const DEV = 'http://127.0.0.1:9333';
const sleep = (ms) => new Promise(r => setTimeout(r, ms));
async function cdp(url) {
  const ws = new WebSocket(url);
  await new Promise((res, rej) => { ws.addEventListener('open', res); ws.addEventListener('error', rej); });
  let n = 1; const pending = new Map();
  ws.addEventListener('message', (e) => { const m = JSON.parse(e.data); if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); } });
  return { ws, send: (method, params = {}) => new Promise((res, rej) => { const id = n++; pending.set(id, { res, rej }); ws.send(JSON.stringify({ id, method, params })); }) };
}
async function shot(page, out, width = 1440, height = 1000) {
  const tab = await (await fetch(`${DEV}/json/new?${encodeURIComponent(page)}`, { method: 'PUT' })).json();
  const { ws, send } = await cdp(tab.webSocketDebuggerUrl);
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  await sleep(5000);
  const { data } = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true });
  fs.writeFileSync(out, Buffer.from(data, 'base64'));
  ws.close();
  console.log(out, 'bytes', Buffer.from(data, 'base64').length);
}
(async () => {
  await shot('http://127.0.0.1:8030/', 'D:/DigiLive/controller/docs/control.png');
  await shot('http://127.0.0.1:8030/stage', 'D:/DigiLive/controller/docs/stage.png', 720, 880);
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });