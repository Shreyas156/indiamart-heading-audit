# Heading Tag (H1–H6) Audit Dashboard

Static SEO audit dashboard comparing **Desktop vs M-site** and **SSR vs CSR (Chrome CDP)** heading hierarchies across PDP, MCAT, City MCAT, and Company (FCP/MDC) pages.

## Views Included
- **Simple Issues Guide** — plain-English, jargon-free cards grouped by page type so anyone can quickly understand what is wrong and what to fix.
- **Changes vs Initial QA** — live re-audit delta showing items already fixed, CSS false positives, root causes missed earlier, and template variations.
- **Overview & Matrix** — scores and failed checks across all 10 audited pages.
- **Per-Page Views** — side-by-side H1–H6 tree, SSR vs CSR diff, checklist, and raw signals.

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
