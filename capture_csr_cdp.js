const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');

const OUT_DIR = path.join(__dirname, 'snapshots');
const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const DESKTOP_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
const MOBILE_UA = 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36';

const manifestPath = path.join(OUT_DIR, 'manifest.json');
const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));

function wait(ms) { return new Promise(r => setTimeout(r, ms)); }

async function getWsUrl(port, retries = 30) {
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
    }, 45000);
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

async function capturePage(url, ua, isMobile, port) {
  const proc = spawn(CHROME, [
    '--headless=new',
    '--disable-gpu',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    '--disable-extensions',
    `--remote-debugging-port=${port}`,
    `--user-data-dir=/tmp/im_audit_chrome_${port}`,
    `--window-size=${isMobile ? '390,844' : '1440,900'}`,
    'about:blank',
  ], { stdio: 'ignore' });

  try {
    const wsUrl = await getWsUrl(port);
    const ws = new WebSocket(wsUrl);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = rej; });

    await sendCdp(ws, 'Network.enable');
    await sendCdp(ws, 'Page.enable');
    await sendCdp(ws, 'Network.setUserAgentOverride', { userAgent: ua });
    await sendCdp(ws, 'Emulation.setDeviceMetricsOverride', {
      width: isMobile ? 390 : 1440,
      height: isMobile ? 844 : 900,
      deviceScaleFactor: 1,
      mobile: isMobile,
    });

    // Block heavy trackers/images so JS renders fast & reliably
    await sendCdp(ws, 'Network.setBlockedURLs', {
      urls: [
        '*.doubleclick.net/*', '*.googlesyndication.com/*', '*.googletagmanager.com/*',
        '*.google-analytics.com/*', '*.facebook.net/*', '*.hotjar.com/*',
        '*.png', '*.jpg', '*.jpeg', '*.webp', '*.gif', '*.woff2', '*.mp4',
      ],
    });

    await sendCdp(ws, 'Page.navigate', { url }).catch(() => {});
    // Give page JS time to hydrate + trigger lazy sections via scroll
    await wait(6500);
    await sendCdp(ws, 'Runtime.evaluate', { expression: 'window.scrollTo(0, document.body.scrollHeight * 0.4)' }).catch(() => {});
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
    return { status: 200, finalUrl: parsed.url, bytes: Buffer.byteLength(parsed.html), html: parsed.html };
  } finally {
    try { proc.kill('SIGKILL'); } catch (_) {}
  }
}

(async () => {
  const onlyMissing = process.argv.includes('--missing');
  let port = 9333;
  for (const entry of manifest) {
    const targets = [
      { key: 'desktop_csr', ua: DESKTOP_UA, isMobile: false },
      { key: 'mobile_csr', ua: MOBILE_UA, isMobile: true },
    ];
    for (const t of targets) {
      const file = `${entry.id}__${t.key}.html`;
      const fullPath = path.join(OUT_DIR, file);
      if (onlyMissing && fs.existsSync(fullPath) && fs.statSync(fullPath).size > 10000) {
        entry.variants[t.key] = {
          ok: true, status: 200, finalUrl: entry.variants[t.key]?.finalUrl || entry.url,
          bytes: fs.statSync(fullPath).size, block: null, file,
        };
        console.log(`[${entry.id}] ${t.key}: SKIP (exists, ${fs.statSync(fullPath).size} bytes)`);
        continue;
      }
      const targetUrl = (t.isMobile && entry.variants.mobile_ssr?.finalUrl) ? entry.variants.mobile_ssr.finalUrl : entry.url;
      try {
        const res = await capturePage(targetUrl, t.ua, t.isMobile, port++);
        fs.writeFileSync(fullPath, res.html);
        entry.variants[t.key] = {
          ok: true, status: res.status, finalUrl: res.finalUrl,
          bytes: res.bytes, block: null, file,
        };
        console.log(`[${entry.id}] ${t.key}: OK bytes=${res.bytes} finalUrl=${res.finalUrl}`);
      } catch (err) {
        entry.variants[t.key] = { ok: false, error: err.message };
        console.log(`[${entry.id}] ${t.key}: ERROR ${err.message}`);
      }
    }
    entry.fetchedAt = new Date().toISOString();
    fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2));
  }
  console.log('\nDone! Updated snapshots/manifest.json');
})();
