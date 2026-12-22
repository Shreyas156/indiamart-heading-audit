// Usage: node capture_one_cdp.js <url> <desktop|mobile> <outFile> [port]
const { spawn } = require('child_process');
const fs = require('fs');

const url = process.argv[2];
const device = process.argv[3] || 'desktop';
const outFile = process.argv[4];
const port = parseInt(process.argv[5] || '9555', 10);
const isMobile = device === 'mobile';

const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const UA = isMobile
  ? 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36'
  : 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

const wait = ms => new Promise(r => setTimeout(r, ms));

async function getWsUrl(retries = 35) {
  for (let i = 0; i < retries; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' });
      const data = await res.json();
      if (data.webSocketDebuggerUrl) return data.webSocketDebuggerUrl;
    } catch (_) {}
    await wait(200);
  }
  throw new Error('Could not connect to Chrome CDP');
}

function sendCdp(ws, method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = Math.floor(Math.random() * 1e9);
    const timer = setTimeout(() => {
      ws.removeEventListener('message', onMsg);
      reject(new Error(`CDP timeout: ${method}`));
    }, 15000);
    function onMsg(ev) {
      const msg = JSON.parse(ev.data);
      if (msg.id === id) {
        clearTimeout(timer);
        ws.removeEventListener('message', onMsg);
        if (msg.error) reject(new Error(msg.error.message));
        else resolve(msg.result);
      }
    }
    ws.addEventListener('message', onMsg);
    ws.send(JSON.stringify({ id, method, params }));
  });
}

(async () => {
  const proc = spawn(CHROME, [
    '--headless=new', '--disable-gpu', '--no-sandbox', '--disable-dev-shm-usage',
    '--disable-extensions', `--remote-debugging-port=${port}`,
    `--user-data-dir=/tmp/im_audit_single_${port}`,
    `--window-size=${isMobile ? '390,844' : '1440,900'}`,
    'about:blank',
  ], { stdio: 'ignore' });

  try {
    const wsUrl = await getWsUrl();
    const ws = new WebSocket(wsUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });

    await sendCdp(ws, 'Network.enable');
    await sendCdp(ws, 'Page.enable');
    await sendCdp(ws, 'Network.setUserAgentOverride', { userAgent: UA });
    await sendCdp(ws, 'Emulation.setDeviceMetricsOverride', {
      width: isMobile ? 390 : 1440, height: isMobile ? 844 : 900,
      deviceScaleFactor: 1, mobile: isMobile,
    });
    await sendCdp(ws, 'Network.setBlockedURLs', {
      urls: [
        '*.doubleclick.net/*', '*.googlesyndication.com/*', '*.googletagmanager.com/*',
        '*.google-analytics.com/*', '*.facebook.net/*', '*.hotjar.com/*',
        '*.png', '*.jpg', '*.jpeg', '*.webp', '*.gif', '*.woff2', '*.mp4',
      ],
    });

    await sendCdp(ws, 'Page.navigate', { url });
    await wait(5500);
    await sendCdp(ws, 'Runtime.evaluate', { expression: 'window.scrollTo(0, document.body.scrollHeight * 0.45)' }).catch(() => {});
    await wait(1200);
    await sendCdp(ws, 'Runtime.evaluate', { expression: 'window.scrollTo(0, document.body.scrollHeight * 0.85)' }).catch(() => {});
    await wait(1200);
    await sendCdp(ws, 'Runtime.evaluate', { expression: 'window.scrollTo(0, document.body.scrollHeight)' }).catch(() => {});
    await wait(1500);

    const evalRes = await sendCdp(ws, 'Runtime.evaluate', {
      expression: 'JSON.stringify({ url: location.href, html: document.documentElement.outerHTML })',
      returnByValue: true,
    });
    ws.close();
    const parsed = JSON.parse(evalRes.result.value);
    fs.writeFileSync(outFile, parsed.html);
    console.log(JSON.stringify({ ok: true, finalUrl: parsed.url, bytes: Buffer.byteLength(parsed.html) }));
  } catch (err) {
    console.error(JSON.stringify({ ok: false, error: err.message }));
    process.exitCode = 1;
  } finally {
    try { proc.kill('SIGKILL'); } catch (_) {}
  }
})();
