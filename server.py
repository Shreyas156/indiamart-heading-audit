#!/usr/bin/env python3
"""
Lightweight local server for IndiaMART Heading Audit Dashboard.
Serves static files + POST /api/audit (SSR + scrolled Chrome CDP CSR)
+ DELETE /api/page/<id>.
"""
import json
import mimetypes
import re
import subprocess
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import build_dashboard_data

BASE = Path(__file__).parent
SNAP = BASE / "snapshots"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CDP_SCRIPT = BASE / "capture_one_cdp.js"

DESKTOP_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
MOBILE_UA = "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", (text or "page").lower()).strip("-")[:36] or "page"


def derive_pair_urls(raw_url):
    """If user pastes an m.indiamart.com URL, derive the matching Desktop URL too!"""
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
    req = urllib.request.Request(url, headers={
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = resp.read().decode("utf-8", errors="replace")
        return {"status": resp.status, "finalUrl": resp.geturl(), "bytes": len(data.encode("utf-8")), "html": data}


def fetch_csr(url, device, out_path, port):
    out = subprocess.check_output(
        ["node", str(CDP_SCRIPT), url, device, str(out_path), str(port)],
        timeout=45,
        stderr=subprocess.PIPE,
    )
    info = json.loads(out.decode("utf-8").strip().splitlines()[-1])
    if not info.get("ok"):
        raise RuntimeError(info.get("error", "CDP capture failed"))
    return {"status": 200, "finalUrl": info["finalUrl"], "bytes": info["bytes"]}


def is_allowed_url(url):
    p = urlparse(url)
    return p.scheme in ("http", "https") and bool(p.netloc)


class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, head_only=False):
        path = self.path.split("?", 1)[0]
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        if path == "/api/health":
            return self._send_json(200, {"ok": True, "chrome": Path(CHROME).exists()})

        if path == "/":
            path = "/index.html"
        file_path = (BASE / path.lstrip("/")).resolve()
        if not str(file_path).startswith(str(BASE.resolve())) or not file_path.is_file():
            self.send_error(404)
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", (mime or "application/octet-stream") + ("; charset=utf-8" if (mime or "").startswith("text/") or path.endswith(".js") else ""))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self):
        self._serve_static(head_only=True)

    def do_GET(self):
        self._serve_static(head_only=False)

    def do_DELETE(self):
        m = re.match(r"^/api/page/([a-zA-Z0-9_-]+)$", self.path)
        if not m:
            self.send_error(404)
            return
        page_id = m.group(1)
        manifest_path = SNAP / "manifest.json"
        if not manifest_path.exists():
            return self._send_json(404, {"error": "Manifest not found"})
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        new_manifest = [e for e in manifest if e["id"] != page_id]
        if len(new_manifest) == len(manifest):
            return self._send_json(404, {"error": "Page not found"})
        manifest_path.write_text(json.dumps(new_manifest, indent=2), encoding="utf-8")
        # Remove snapshot files
        for f in SNAP.glob(f"{page_id}__*.html"):
            try:
                f.unlink()
            except OSError:
                pass
        report = build_dashboard_data.rebuild()
        return self._send_json(200, {"ok": True, "report": report})

    def do_POST(self):
        if self.path != "/api/audit":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return self._send_json(400, {"error": "Invalid JSON body"})

        url = (body.get("url") or "").strip()
        ptype = body.get("type") or "pdp"
        label = (body.get("label") or url).strip()
        use_csr = bool(body.get("csr", True))

        if not is_allowed_url(url):
            return self._send_json(400, {"error": "Please provide a valid http(s) URL."})

        desktop_url, mobile_url = derive_pair_urls(url)
        SNAP.mkdir(parents=True, exist_ok=True)
        page_id = f"{slugify(ptype)}-{slugify(label)[:20]}-{int(datetime.now().timestamp())}"
        entry = {
            "id": page_id, "type": ptype, "label": label, "url": desktop_url,
            "fetchedAt": datetime.now().isoformat(), "variants": {},
        }

        # 1. SSR capture
        for vkey, target_url, ua in [
            ("desktop_ssr", desktop_url, DESKTOP_UA),
            ("mobile_ssr", mobile_url, MOBILE_UA),
        ]:
            try:
                res = fetch_ssr(target_url, ua)
                fname = f"{page_id}__{vkey}.html"
                (SNAP / fname).write_text(res["html"], encoding="utf-8")
                entry["variants"][vkey] = {
                    "ok": True, "status": res["status"], "finalUrl": res["finalUrl"],
                    "bytes": res["bytes"], "block": None, "file": fname,
                }
            except Exception as exc:
                entry["variants"][vkey] = {"ok": False, "error": str(exc)[:300]}

        # 2. CSR capture via scrolled Chrome CDP
        if use_csr and Path(CHROME).exists() and CDP_SCRIPT.exists():
            d_csr_url = entry["variants"].get("desktop_ssr", {}).get("finalUrl") or desktop_url
            m_csr_url = entry["variants"].get("mobile_ssr", {}).get("finalUrl") or mobile_url
            for vkey, device, target_url, port in [
                ("desktop_csr", "desktop", d_csr_url, 9555),
                ("mobile_csr", "mobile", m_csr_url, 9556),
            ]:
                fname = f"{page_id}__{vkey}.html"
                try:
                    res = fetch_csr(target_url, device, SNAP / fname, port)
                    entry["variants"][vkey] = {
                        "ok": True, "status": res["status"], "finalUrl": res["finalUrl"],
                        "bytes": res["bytes"], "block": None, "file": fname,
                    }
                except Exception as exc:
                    entry["variants"][vkey] = {"ok": False, "error": str(exc)[:300]}

        # Fail loudly if we didn't capture BOTH Desktop & M-site!
        has_desktop = entry["variants"].get("desktop_csr", {}).get("ok") or entry["variants"].get("desktop_ssr", {}).get("ok")
        has_mobile = entry["variants"].get("mobile_csr", {}).get("ok") or entry["variants"].get("mobile_ssr", {}).get("ok")
        if not has_desktop and not has_mobile:
            errs = "; ".join(f"{k}: {v.get('error', 'failed')}" for k, v in entry["variants"].items() if not v.get("ok"))
            return self._send_json(502, {"error": f"Could not fetch page HTML ({errs}). Make sure server.py has internet access."})

        manifest_path = SNAP / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else []
        manifest.append(entry)
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        report = build_dashboard_data.rebuild()
        return self._send_json(200, {"pageId": page_id, "report": report})

    def log_message(self, fmt, *args):
        print(f"[server] {fmt % args}")


if __name__ == "__main__":
    port = 8787
    print(f"IndiaMART Heading Audit Dashboard running at http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
