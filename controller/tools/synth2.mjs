// Edge TTS v2 (token via bundled python gec.py) -> 16 kHz mono 16-bit PCM WAV.
import { randomUUID, randomBytes } from 'node:crypto';
import { writeFileSync, readFileSync, mkdirSync, unlinkSync, existsSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { dirname, resolve } from 'node:path';

// Python 解释器：优先环境变量 DIGILIVE_PYTHON，其次已知位置的 python，最后交给 PATH。
const PY = (() => {
  const env = process.env.DIGILIVE_PYTHON;
  if (env) return env;
  const home = process.env.USERPROFILE || '';
  const cands = [
    `${home}\\.dsh\\dsh-runtimes\\dsh-primary-runtime\\dependencies\\python\\python.exe`,
    'C:\\Python313\\python.exe',
    'C:\\Python312\\python.exe',
  ];
  for (const c of cands) { try { if (existsSync(c)) return c; } catch {} }
  return process.platform === 'win32' ? 'python' : 'python3';
})();
const ROOT = resolve('.');
const VERSION = '2-143.0.3650.75';
const TRUSTED = '6A5AA1D4EAFF4E9FB37E23D68491D6F4';
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0';

// Sandboxed node cannot capture piped stdio from child processes, so the token
// is written to a file and read back.
function gecToken() {
  // Separate parallel jobs and pass the path as an argument, including apostrophes in user names.
  const tmp = resolve(ROOT, '.gec-' + randomUUID() + '.txt');
  try {
    const r = spawnSync(PY, ['-c', 'import gec,sys;open(sys.argv[1],"w").write(gec.generate_sec_ms_gec_v2())', tmp], {
      cwd: ROOT, windowsHide: true, stdio: 'ignore',
    });
    if (r.status !== 0) throw new Error('gec failed: ' + r.status);
    return readFileSync(tmp, 'utf8').trim();
  } finally {
    try { unlinkSync(tmp); } catch {}
  }
}

function ts() {
  const d = new Date();
  const days = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const p = (n) => String(n).padStart(2, '0');
  return `${days[d.getUTCDay()]} ${months[d.getUTCMonth()]} ${p(d.getUTCDate())} ${d.getUTCFullYear()} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())} GMT+0000 (Coordinated Universal Time)`;
}

const esc = (t) => t.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[c]));

function ssml(voice, text, rate, pitch, volume) {
  return `<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'><voice name='${voice}'><prosody pitch='${pitch}' rate='${rate}' volume='${volume}'>${esc(text)}</prosody></voice></speak>`;
}

function pcmWav(pcm, rate) {
  const h = Buffer.alloc(44);
  h.write('RIFF', 0, 'ascii');
  h.writeUInt32LE(36 + pcm.length, 4);
  h.write('WAVE', 8, 'ascii');
  h.write('fmt ', 12, 'ascii');
  h.writeUInt32LE(16, 16);
  h.writeUInt16LE(1, 20);
  h.writeUInt16LE(1, 22);
  h.writeUInt32LE(rate, 24);
  h.writeUInt32LE(rate * 2, 28);
  h.writeUInt16LE(2, 32);
  h.writeUInt16LE(16, 34);
  h.write('data', 36, 'ascii');
  h.writeUInt32LE(pcm.length, 40);
  return Buffer.concat([h, pcm]);
}

function decodeWav(buf) {
  if (buf.length < 44 || buf.toString('ascii', 0, 4) !== 'RIFF') throw new Error('not RIFF: ' + buf.subarray(0, 16).toString('hex'));
  let off = 12, rate = 0, channels = 0, bits = 0, data = null;
  while (off + 8 <= buf.length) {
    const id = buf.toString('ascii', off, off + 4);
    const size = buf.readUInt32LE(off + 4);
    const body = buf.subarray(off + 8, off + 8 + size);
    if (id === 'fmt ') { channels = body.readUInt16LE(2); rate = body.readUInt32LE(4); bits = body.readUInt16LE(14); }
    else if (id === 'data') data = body;
    off += 8 + size + (size & 1);
  }
  if (!data) throw new Error('no data chunk');
  return { pcm: data, rate, channels, bits };
}

function resample(pcm, inRate) {
  const inN = pcm.length / 2;
  const outN = Math.floor((inN * 16000) / inRate);
  const out = Buffer.alloc(outN * 2);
  const ratio = inRate / 16000;
  for (let i = 0; i < outN; i++) {
    const t = i * ratio;
    const i0 = Math.floor(t);
    const i1 = Math.min(i0 + 1, inN - 1);
    const f = t - i0;
    let v = Math.round(pcm.readInt16LE(i0 * 2) + (pcm.readInt16LE(i1 * 2) - pcm.readInt16LE(i0 * 2)) * f);
    v = Math.max(-32768, Math.min(32767, v));
    out.writeInt16LE(v, i * 2);
  }
  return out;
}

function synthRaw(text, voice, { rate = '+0%', pitch = '+0Hz', volume = '+0%', format = 'audio-24khz-48kbitrate-mono-mp3', timeoutMs = 45000 } = {}) {
  return new Promise((resolveP, reject) => {
    const token = gecToken();
    const cid = randomUUID().replace(/-/g, '');
    const muid = randomBytes(16).toString('hex').toUpperCase();
    const url =
      `wss://speech.platform.bing.com/consumer/speech/synthesize/readaloud/edge/v1?TrustedClientToken=${TRUSTED}` +
      `&ConnectionId=${cid}&Sec-MS-GEC=${token}&Sec-MS-GEC-Version=${VERSION}`;
    const ws = new WebSocket(url, {
      headers: {
        'User-Agent': UA,
        'Accept-Encoding': 'gzip, deflate, br, zstd',
        'Accept-Language': 'en-US,en;q=0.9',
        Pragma: 'no-cache',
        'Cache-Control': 'no-cache',
        Origin: 'chrome-extension://jdiccldimpdaibmpdkjnbmckianbfold',
        Cookie: `muid=${muid};`,
      },
    });
    ws.binaryType = 'arraybuffer';
    const chunks = [];
    let settled = false;
    const finish = (fn, arg) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { ws.close(); } catch {}
      fn(arg);
    };
    const timer = setTimeout(() => finish(reject, new Error('timeout')), timeoutMs);
    ws.onopen = () => {
      const t = ts();
      ws.send(
        `X-Timestamp:${t}\r\nContent-Type:application/json; charset=utf-8\r\nPath:speech.config\r\n\r\n` +
          JSON.stringify({
            context: { synthesis: { audio: { metadataoptions: { sentenceBoundaryEnabled: 'false', wordBoundaryEnabled: 'false' }, outputFormat: format } } },
          }) + '\r\n'
      );
      ws.send(
        `X-RequestId:${randomUUID().replace(/-/g, '')}\r\nContent-Type:application/ssml+xml\r\nX-Timestamp:${t}Z\r\nPath:ssml\r\n\r\n` +
          ssml(voice, text, rate, pitch, volume)
      );
    };
    ws.onerror = () => finish(reject, new Error('websocket error'));
    ws.onclose = (e) => finish(reject, new Error(`closed ${e.code} ${e.reason || ''} chunks=${chunks.length}`));
    ws.onmessage = (ev) => {
      if (typeof ev.data === 'string') {
        const path = (ev.data.match(/Path:([^\r\n]+)/) || [])[1];
        if (path === 'turn.end') return finish(resolveP, chunks);
        if (path && !['turn.start', 'response', 'audio.metadata'].includes(path)) {
          return finish(reject, new Error(`unexpected path ${path}: ${ev.data.slice(0, 200)}`));
        }
        return;
      }
      const b = Buffer.from(ev.data);
      const hl = b.readUInt16BE(0);
      const header = b.subarray(2, 2 + hl).toString('utf8');
      if (!header.includes('Path:audio')) return;
      chunks.push(b.subarray(2 + hl));
    };
  });
}

function toWav16k(chunks) {
  const buf = Buffer.concat(chunks);
  const { pcm, rate, channels, bits } = decodeWav(buf);
  if (bits !== 16 || channels !== 1) throw new Error(`unexpected pcm ch=${channels} bits=${bits}`);
  return rate === 16000 ? pcmWav(pcm, 16000) : pcmWav(resample(pcm, rate), 16000);
}

// ffmpeg 可执行文件：优先环境变量 DIGILIVE_FFMPEG，未设置则用 PATH 里的 ffmpeg。
const FFMPEG = process.env.DIGILIVE_FFMPEG || 'ffmpeg';

// Edge only offers MP3/Opus; decode the MP3 frames to 16 kHz mono PCM WAV with ffmpeg.
function mp3ToWav16k(mp3, wavPath) {
  const tmpMp3 = wavPath.replace(/\.wav$/i, '.tmp.mp3');
  writeFileSync(tmpMp3, mp3);
  const r = spawnSync(FFMPEG, ['-hide_banner', '-loglevel', 'error', '-y', '-i', tmpMp3, '-ar', '16000', '-ac', '1', '-c:a', 'pcm_s16le', wavPath], {
    windowsHide: true, stdio: 'ignore',
  });
  try { unlinkSync(tmpMp3); } catch {}
  if (r.status !== 0) throw new Error('ffmpeg failed: ' + r.status);
}

const args = process.argv.slice(2);
const opt = (k) => { const i = args.indexOf(`--${k}`); return i >= 0 ? args[i + 1] : undefined; };
const voice = opt('voice');
const json = opt('json');
const outdir = opt('outdir');
const text = opt('text');
const out = opt('out');
const format = opt('format') || 'audio-24khz-48kbitrate-mono-mp3';
const rate = opt('rate') || '+0%';

if (!voice) {
  console.error('usage: node synth2.mjs --voice <name> (--json <file> --outdir <dir> | --text <s> --out <file>) [--format x] [--rate +0%]');
  process.exit(2);
}

const write = async (t, target) => {
  let last;
  for (let attempt = 1; attempt <= 4; attempt++) {
    try {
      const chunks = await synthRaw(t, voice, { format, rate });
      mkdirSync(dirname(target), { recursive: true });
      const buf = Buffer.concat(chunks);
      // 服务端返回 WAV（format 指定了 pcm）时纯 JS 重采样，绕开 ffmpeg。
      if (buf.subarray(0, 4).toString('ascii') === 'RIFF') writeFileSync(target, toWav16k([buf]));
      else mp3ToWav16k(buf, target);
      console.log(`ok ${voice} -> ${target} (${chunks.length} audio frames)`);
      return;
    } catch (e) {
      last = e;
      console.log(`retry ${attempt}/4 ${target}: ${e.message}`);
      await new Promise((r) => setTimeout(r, 1500 * attempt));
    }
  }
  throw last;
};

if (json) {
  const corpus = JSON.parse(readFileSync(json, 'utf8').replace(/^\uFEFF/, ''));
  for (const c of [...corpus.scripts, ...corpus.faq]) await write(c.text, `${outdir}/${c.id}.wav`);
} else if (text && out) {
  await write(text, out);
} else {
  console.error('missing --text/--out or --json/--outdir');
  process.exit(2);
}
