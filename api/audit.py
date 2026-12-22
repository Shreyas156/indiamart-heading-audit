import gzip
import ipaddress
import json
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, urlunparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import audit_engine

DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
ALLOWED_TYPES = {"pdp", "company-fcp", "company-mdc", "mcat", "city-mcat"}
MAX_BYTES = 4 * 1024 * 1024


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "page").lower()).strip("-")[:36] or "page"


def is_safe_public_url(url):
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        return False, "Only valid http/https URLs are supported."
    host = p.hostname.lower().strip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith(".local"):
        return False, "Localhost/private URLs are not allowed."
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False, f"Could not resolve hostname: {host}"
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                return False, "Private or internal IP addresses are not allowed."
        except ValueError:
            return False, "Invalid IP address."
    return True, ""


def detect_page_type(raw_url):
    u = (raw_url or "").lower()
    p = urlparse(u)
    path = p.path or ""
    if "/proddetail/" in path:
        return "pdp"
    if "/impcat/" in path:
        return "mcat"
    if path.startswith("/city/") or ("dir.indiamart.com" in p.netloc and path.endswith(".html") and "/impcat/" not in path):
        return "city-mcat"
    return "company-mdc"


def derive_pair_urls(raw_url):
    p = urlparse(raw_url)
    host = p.netloc.lower()
    desktop_url = raw_url
    mobile_url = raw_url
    if host == "m.indiamart.com":
        path = p.path
        if path.startswith("/city/"):
            desktop_url = urlunparse((p.scheme, "dir.indiamart.com", path[len("/city"):], p.params, p.query, p.fragment))
        elif path.startswith("/impcat/"):
            desktop_url = urlunparse((p.scheme, "dir.indiamart.com", path, p.params, p.query, p.fragment))
        else:
            desktop_url = urlunparse((p.scheme, "www.indiamart.com", path, p.params, p.query, p.fragment))
    elif host in ("www.indiamart.com", "dir.indiamart.com"):
        if host == "dir.indiamart.com":
            if p.path.startswith("/impcat/"):
                mobile_url = urlunparse((p.scheme, "m.indiamart.com", p.path, p.params, p.query, p.fragment))
            else:
                mobile_url = urlunparse((p.scheme, "m.indiamart.com", "/city" + p.path, p.params, p.query, p.fragment))
        else:
            mobile_url = urlunparse((p.scheme, "m.indiamart.com", p.path, p.params, p.query, p.fragment))
    return desktop_url, mobile_url


def fetch_ssr(url, ua):
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
        "Referer": "https://www.indiamart.com/",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-site",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
        "Connection": "close",
    }
    last_err = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    raise RuntimeError("Response exceeded 4 MB limit")
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                html = raw.decode("utf-8", errors="replace")
                return {
                    "status": resp.status,
                    "finalUrl": resp.geturl(),
                    "bytes": len(html.encode("utf-8")),
                    "html": html,
                }
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 429 and attempt == 0:
                time.sleep(1.2)
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.5)
                continue
    raise last_err


def run_live_ssr_audit(raw_url, ptype=None, label=None):
    ok, err = is_safe_public_url(raw_url)
    if not ok:
        raise ValueError(err)

    resolved_type = ptype if ptype in ALLOWED_TYPES else detect_page_type(raw_url)
    display_type = "COMPANY (FCP/MDC)" if resolved_type in ("company-fcp", "company-mdc") else resolved_type.upper()
    desktop_url, mobile_url = derive_pair_urls(raw_url)
    page_label = (label or "").strip() or f"{display_type} — {urlparse(desktop_url).path[:48] or desktop_url}"
    now = datetime.now(timezone.utc)
    page_id = f"live-{resolved_type}-{slugify(urlparse(desktop_url).path)}-{int(now.timestamp())}"

    variant_meta = {}
    variants_parsed = {}
    warnings = []

    def _fetch_one(args):
        key, target_url, ua = args
        try:
            res = fetch_ssr(target_url, ua)
            parsed = audit_engine.parse_html(res["html"])
            meta = {
                "ok": True,
                "status": res["status"],
                "finalUrl": res["finalUrl"],
                "bytes": res["bytes"],
                "block": None,
            }
            warn = None
            if parsed["totalHeadings"] == 0:
                side = "Desktop" if key.startswith("desktop") else "M-site"
                warn = (
                    f"{side} returned 0 headings in raw SSR HTML (likely a JS-rendered SPA shell). "
                    "Use 'Paste HTML' from browser DevTools or local server.py for full CSR."
                )
            return key, meta, parsed, warn
        except urllib.error.HTTPError as e:
            side = "Desktop" if key.startswith("desktop") else "M-site"
            if e.code == 429:
                msg = (
                    f"{side} was rate-limited by IndiaMART (HTTP 429) on Vercel's shared cloud IP. "
                    "M-site/Desktop tree for whichever side loaded is still shown below — or use the "
                    "'Paste HTML' tab (or local python3 server.py) for the blocked side."
                )
            else:
                msg = f"{side}: HTTP {e.code} {e.reason}"
            return key, {"ok": False, "error": f"HTTP {e.code}: {e.reason}"}, None, msg
        except Exception as e:
            return key, {"ok": False, "error": str(e)[:220]}, None, f"{key}: {str(e)[:120]}"

    targets = [
        ("desktop_ssr", desktop_url, DESKTOP_UA),
        ("mobile_ssr", mobile_url, MOBILE_UA),
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        for key, meta, parsed, warn in pool.map(_fetch_one, targets):
            variant_meta[key] = meta
            if parsed is not None:
                variants_parsed[key] = parsed
            if warn:
                warnings.append(warn)

    if not variants_parsed:
        raise RuntimeError(
            "Could not fetch Desktop or M-site HTML. " + "; ".join(warnings)
        )

    evaluation = audit_engine.run_page_rules(
        {"id": page_id, "type": resolved_type, "label": page_label, "url": desktop_url},
        variants_parsed,
    )
    evaluation["dataSource"] = "Live SSR (Cloud)"
    page = {
        "id": page_id,
        "type": resolved_type,
        "label": page_label,
        "url": desktop_url,
        "fetchedAt": now.isoformat(),
        "variantMeta": variant_meta,
        "variants": variants_parsed,
        "evaluation": evaluation,
        "warnings": warnings,
    }
    return page, warnings


class handler(BaseHTTPRequestHandler):
    def _send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > 64 * 1024:
                return self._send_json(413, {"error": "Request body too large"})
            raw_body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw_body.decode("utf-8", errors="replace"))
        except Exception:
            return self._send_json(400, {"error": "Invalid JSON body"})

        url = (payload.get("url") or "").strip()
        if not url:
            return self._send_json(400, {"error": "Missing URL"})
        if not url.startswith(("http://", "https://")):
            url = "https://" + url

        ptype = (payload.get("type") or "").strip()
        label = (payload.get("label") or "").strip()

        try:
            page, warnings = run_live_ssr_audit(url, ptype=ptype, label=label)
            return self._send_json(
                200,
                {
                    "ok": True,
                    "mode": "vercel-ssr",
                    "pageId": page["id"],
                    "page": page,
                    "warnings": warnings,
                },
            )
        except ValueError as e:
            return self._send_json(400, {"error": str(e)})
        except Exception as e:
            return self._send_json(502, {"error": str(e)})
