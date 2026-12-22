# IndiaMART Heading Tag (H1–H6) Audit Dashboard

Static SEO audit dashboard comparing **Desktop vs M-site** and **SSR vs CSR (Chrome CDP)** heading hierarchies across PDP, MCAT, City MCAT, and Company (FCP/MDC) pages.

Includes a dedicated **Diff vs Ankit QA** tab highlighting:
- Fixes already live since Ankit's sheet
- False positives caused by CSS `text-transform`
- Exact root causes missed in initial QA (m-site `<span>`/`<div>` FAQs, SSR→CSR FAQ wipe, `Related Categories` as `<div>`, `H1→H3` skips, duplicate `ARIA-H2`, geo-prompt `H2`, conditional pre-H1 `H4`s, FCP post-footer injected headings)

## Local Usage
Open `index.html` directly, or run `python3 server.py` for live in-app URL auditing.

## Rebuild Report Data
```bash
node capture_pages.js ssr
node capture_csr_cdp.js
python3 build_dashboard_data.py
```

## Static Deployment (Vercel / GitHub Pages)
Deploy the repo root directly — no build step required (`index.html` + `report_data.js`).
