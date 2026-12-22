const { execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');

const OUT_DIR = path.join(__dirname, 'snapshots');
fs.mkdirSync(OUT_DIR, { recursive: true });

const DESKTOP_UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';
const MOBILE_UA = 'Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36';
const GOOGLEBOT_DESKTOP_UA = 'Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)';
const GOOGLEBOT_MOBILE_UA = 'Mozilla/5.0 (Linux; Android 6.0.1; Nexus 5X Build/MMB29P) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)';

const PAGES = [
  {
    id: 'pdp-rajuri',
    type: 'pdp',
    label: 'PDP — Rajuri FE 550 Steel TMT Bar',
    url: 'https://www.indiamart.com/proddetail/rajuri-fe-550-steel-tmt-bar-27423286988.html?pos=3&kwd=tmt%20bars&tags=rk:A|plc:1|dt:0|db:01|prc:1|dtp:p|pfs:1|sv:S|rsf:emg|prv:57|ri:S_A_0_P|em:1-|-res:RC2|hqfr:62|ktp:N0|emo:1|mtp:G|hq:1|emr:1|wc:2|lcf:3|cq:pune|qr_nm:emg-emp-gl-gd|cs:19926|com-cf:nl|ptrs:na|intr:1|mcatc:1|mc:2475|cat:795|hqa:1|qry_typ:P|lang:en|tyr:1|qrd:261221|mrd:261208|prdt:261221|msf:ms|gli:U0G1I0|gc:Noida|ic:Pune|scw:1|emt:10|v=4|crs=city-landing|r=4',
    canonicalUrl: 'https://www.indiamart.com/proddetail/rajuri-fe-550-steel-tmt-bar-27423286988.html',
  },
  {
    id: 'pdp-fosroc',
    type: 'pdp',
    label: 'PDP — Fosroc Conbextra GP2 (NP Digital Email)',
    url: 'https://www.indiamart.com/proddetail/fosroc-conbextra-gp2-chemical-22383075912.html',
    canonicalUrl: 'https://www.indiamart.com/proddetail/fosroc-conbextra-gp2-chemical-22383075912.html',
  },
  {
    id: 'company-fcp',
    type: 'company-fcp',
    label: 'Company (FCP) — MR Silk',
    url: 'https://www.indiamart.com/mr-silk/',
    canonicalUrl: 'https://www.indiamart.com/mr-silk/',
  },
  {
    id: 'company-mdc',
    type: 'company-mdc',
    label: 'Company (MDC) — Kubereshwar Machine Products',
    url: 'https://www.indiamart.com/kubereshwar-machine-products/',
    canonicalUrl: 'https://www.indiamart.com/kubereshwar-machine-products/',
  },
  {
    id: 'mcat-all-india',
    type: 'mcat',
    label: 'IMPCAT (All-India) — Ayurvedic Medicine',
    url: 'https://dir.indiamart.com/impcat/ayurvedic-medicine.html',
    canonicalUrl: 'https://dir.indiamart.com/impcat/ayurvedic-medicine.html',
  },
  {
    id: 'mcat-city',
    type: 'city-mcat',
    label: 'City MCAT — College Bag in Pune',
    url: 'https://dir.indiamart.com/pune/college-bag.html',
    canonicalUrl: 'https://dir.indiamart.com/pune/college-bag.html',
  },
];

const CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const mode = process.argv[2] || 'both'; // ssr | csr | both

async function fetchSSR(url, ua) {
  const res = await fetch(url, {
    headers: {
      'User-Agent': ua,
      'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
      'Accept-Language': 'en-IN,en;q=0.9',
    },
    redirect: 'follow',
  });
  const html = await res.text();
  return { status: res.status, finalUrl: res.url, bytes: Buffer.byteLength(html), html };
}

function fetchCSR(url, ua, isMobile) {
  const args = [
    '--headless=new',
    '--disable-gpu',
    '--no-sandbox',
    '--disable-dev-shm-usage',
    `--user-agent=${ua}`,
    `--window-size=${isMobile ? '390,844' : '1440,900'}`,
    '--virtual-time-budget=12000',
    '--dump-dom',
    url,
  ];
  const html = execFileSync(CHROME, args, {
    maxBuffer: 25 * 1024 * 1024,
    timeout: 45000,
    encoding: 'utf8',
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  return { status: 200, finalUrl: url, bytes: Buffer.byteLength(html), html };
}

function detectBlock(html) {
  const head = html.slice(0, 5000).toLowerCase();
  if (head.includes('captcha') && html.length < 25000) return 'captcha';
  if (head.includes('access denied') && html.length < 15000) return 'access_denied';
  if (head.includes('cloudflare') && head.includes('challenge') && html.length < 25000) return 'cf_challenge';
  return null;
}

(async () => {
  const manifestPath = path.join(OUT_DIR, 'manifest.json');
  const existing = fs.existsSync(manifestPath) ? JSON.parse(fs.readFileSync(manifestPath, 'utf8')) : [];
  const byId = Object.fromEntries(existing.map(e => [e.id, e]));
  const results = [];
  for (const p of PAGES) {
    const prev = byId[p.id];
    const entry = {
      id: p.id,
      type: p.type,
      label: p.label,
      url: p.url,
      fetchedAt: new Date().toISOString(),
      variants: prev ? { ...prev.variants } : {},
    };
    const variants = [
      { key: 'desktop_ssr', kind: 'ssr', ua: DESKTOP_UA, isMobile: false },
      { key: 'mobile_ssr', kind: 'ssr', ua: MOBILE_UA, isMobile: true },
      { key: 'desktop_csr', kind: 'csr', ua: DESKTOP_UA, isMobile: false },
      { key: 'mobile_csr', kind: 'csr', ua: MOBILE_UA, isMobile: true },
    ];
    for (const v of variants) {
      if (mode !== 'both' && v.kind !== mode) continue;
      try {
        const res = v.kind === 'ssr'
          ? await fetchSSR(p.url, v.ua)
          : fetchCSR(p.url, v.ua, v.isMobile);
        const block = detectBlock(res.html);
        const file = `${p.id}__${v.key}.html`;
        fs.writeFileSync(path.join(OUT_DIR, file), res.html);
        entry.variants[v.key] = { ok: !block, status: res.status, finalUrl: res.finalUrl, bytes: res.bytes, block, file };
        console.log(`[${p.id}] ${v.key}: status=${res.status} bytes=${res.bytes} block=${block || 'none'} finalUrl=${res.finalUrl}`);
      } catch (err) {
        entry.variants[v.key] = { ok: false, error: err.message.slice(0, 300) };
        console.log(`[${p.id}] ${v.key}: ERROR ${err.message.slice(0, 200)}`);
      }
    }
    results.push(entry);
  }
  fs.writeFileSync(path.join(OUT_DIR, 'manifest.json'), JSON.stringify(results, null, 2));
  console.log('\nSaved manifest to snapshots/manifest.json');
})();
