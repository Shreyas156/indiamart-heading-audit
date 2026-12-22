# Heading Tag (H1–H6) Audit Dashboard

SEO heading audit dashboard comparing **Desktop vs M-site** and **SSR vs CSR (Chrome CDP)** heading hierarchies across PDP, IMPCAT, City MCAT, and Company (FCP/MDC) pages.

## Views
- **Audit URL (Default Landing View)** — paste any `www.`, `dir.`, or `m.` IndiaMART URL with automatic page-type detection (`PDP`, `IMPCAT`, `City MCAT`, `Company (FCP/MDC)`). Supports **Cloud Live SSR** on Vercel (`/api/audit`), **full Chrome CDP CSR** locally (`python3 server.py`), and offline **Paste HTML**.
- **Already Audited Data** — parity overview & matrix for all 8 pre-audited URLs (full SSR + JS-rendered CSR).
- **Simple Issues Guide** — plain-English, jargon-free cards summarizing every issue found on the 8 audited URLs.
- **Per-Page Views** — side-by-side H1–H6 tree, SSR vs CSR diff, checklist, and raw signals.

## Local Usage
Open `index.html` directly, or run `python3 server.py` (port `8787`) for live crawling with Chrome CSR.
