#!/usr/bin/env python3
"""
IndiaMART Heading (H1-H6) Audit Extractor & Rule Engine.
Zero external dependencies (Python 3 stdlib only).
Analyzes SSR & CSR HTML snapshots for Desktop vs M-site parity and
every agreed H1-H6 heading specification rule.
"""
import html as html_lib
import json
import os
import re
from html.parser import HTMLParser
from pathlib import Path

BASE_DIR = Path(__file__).parent
SNAP_DIR = BASE_DIR / "snapshots"


class HeadingExtractor(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }
    SKIP_CONTENT_TAGS = {"script", "style", "noscript", "svg", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.headings = []
        self.stack = []  # list of dict: {tag, attrs, id, cls, style, hidden}
        self.active_heading = None
        self.skip_depth = 0
        self.nested_p_issues = []
        self.section_hints = []
        self.title = ""
        self.in_title = False
        self.order_counter = 0

    def _is_hidden(self, attrs_dict):
        style = (attrs_dict.get("style") or "").lower().replace(" ", "")
        if "display:none" in style or "visibility:hidden" in style:
            return True
        if "hidden" in attrs_dict:
            return True
        return False

    def _context_hint(self):
        # Collect nearby semantic ids/classes from ancestor stack
        hints = []
        for node in reversed(self.stack[-10:]):
            ident = node.get("id") or ""
            cls = node.get("cls") or ""
            if ident:
                hints.append(f"#{ident}")
            if cls:
                short_cls = " ".join(cls.split()[:2])
                if short_cls:
                    hints.append(f".{short_cls}")
            if len(hints) >= 3:
                break
        return " > ".join(reversed(hints))

    def _ancestors_text(self):
        return " ".join(
            f"{n.get('id', '')} {n.get('cls', '')}" for n in self.stack
        ).lower()

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attrs_dict = {k.lower(): (v if v is not None else "") for k, v in attrs}

        if t == "title":
            self.in_title = True

        if t in self.SKIP_CONTENT_TAGS:
            self.skip_depth += 1
            return

        if self.skip_depth > 0:
            return

        # Detect invalid nested <p> inside <p> (Company About Us bug!)
        if t == "p" and any(n["tag"] == "p" for n in self.stack):
            # Capture context
            ctx = self._context_hint()
            self.nested_p_issues.append({
                "context": ctx,
                "class": attrs_dict.get("class", ""),
                "id": attrs_dict.get("id", ""),
            })

        is_heading_tag = t in ("h1", "h2", "h3", "h4", "h5", "h6")
        is_aria_heading = (attrs_dict.get("role") or "").lower() == "heading"

        node_hidden = self._is_hidden(attrs_dict) or (self.stack[-1]["hidden"] if self.stack else False)

        # HTML parser note: <p> doesn't auto-close in Python's HTMLParser, which is actually
        # what lets us detect raw literal nested <p><p> in SSR HTML!
        node = {
            "tag": t,
            "id": attrs_dict.get("id", ""),
            "cls": attrs_dict.get("class", ""),
            "href": attrs_dict.get("href", ""),
            "hidden": node_hidden,
            "style": attrs_dict.get("style", ""),
            "aria_level": attrs_dict.get("aria-level", ""),
        }

        if is_heading_tag or is_aria_heading:
            if self.active_heading is None:
                level = int(t[1]) if is_heading_tag else (int(attrs_dict.get("aria-level", 2)) if attrs_dict.get("aria-level", "").isdigit() else 2)
                self.order_counter += 1
                self.active_heading = {
                    "index": self.order_counter,
                    "tag": t.upper() if is_heading_tag else f"ARIA-H{level}",
                    "level": level,
                    "isAria": is_aria_heading and not is_heading_tag,
                    "parts": [],
                    "id": attrs_dict.get("id", ""),
                    "class": attrs_dict.get("class", ""),
                    "context": self._context_hint(),
                    "ancestors": self._ancestors_text(),
                    "hidden": node_hidden,
                    "hasLink": False,
                    "linkHref": "",
                    "insideLink": any(n["tag"] == "a" for n in self.stack),
                    "rawSnippet": "",
                }
                for n in reversed(self.stack):
                    if n["tag"] == "a" and n["href"]:
                        self.active_heading["linkHref"] = n["href"]
                        self.active_heading["hasLink"] = True
                        break
        elif self.active_heading is not None and t == "a":
            self.active_heading["hasLink"] = True
            if attrs_dict.get("href"):
                self.active_heading["linkHref"] = attrs_dict["href"]

        if t not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t == "title":
            self.in_title = False

        if t in self.SKIP_CONTENT_TAGS:
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return

        if self.skip_depth > 0:
            return

        if self.active_heading is not None:
            target = self.active_heading["tag"].lower()
            if t == target or (self.active_heading["isAria"] and t == self.stack[-1]["tag"] if self.stack else False):
                raw_text = " ".join("".join(self.active_heading["parts"]).split())
                del self.active_heading["parts"]
                self.active_heading["text"] = raw_text
                self.active_heading["charCount"] = len(raw_text)
                self.active_heading["hasDevanagari"] = bool(re.search(r"[\u0900-\u097F]", raw_text))
                self.active_heading["hasNonAscii"] = any(ord(ch) > 127 for ch in raw_text)
                # Detect missing space camelCase-like glitches e.g. "forGrouting", "inDelhi"
                # Ignore brand abbreviations or URLs
                self.active_heading["spacingIssues"] = find_spacing_issues(raw_text)
                self.active_heading["spellingIssues"] = find_spelling_issues(raw_text)
                self.active_heading["dateFormats"] = find_date_formats(raw_text)
                self.active_heading["isEmpty"] = len(raw_text) == 0
                in_footer_tag = any(n["tag"] == "footer" or re.search(r"\b(footer|ftr)\b", (n.get("id","") + " " + n.get("cls","")).lower()) for n in self.stack)
                is_im_footer_text = raw_text.strip().lower() in {
                    "company", "help & support", "suppliers tool kit", "buyers tool kit",
                    "accounting solutions", "also from indiamart",
                }
                self.active_heading["inFooter"] = in_footer_tag or (self.active_heading["level"] == 4 and is_im_footer_text)
                self.headings.append(self.active_heading)
                self.active_heading = None

        # Pop matching tag if present in stack
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i]["tag"] == t:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if self.skip_depth > 0:
            return
        if self.active_heading is not None:
            self.active_heading["parts"].append(data)


COMMON_TYPOS = {
    "gurgoan": "Gurgaon / Gurugram",
    "banaglore": "Bangalore / Bengaluru",
    "banglore": "Bangalore / Bengaluru",
    "hydrabad": "Hyderabad",
    "ahmadabad": "Ahmedabad",
    "maharastra": "Maharashtra",
    "specifiction": "Specification",
    "catagory": "Category",
    "catagories": "Categories",
    "avilable": "Available",
    "suplier": "Supplier",
    "supliers": "Suppliers",
    "manufactuer": "Manufacturer",
    "comapny": "Company",
}

ALLOW_CAMEL = {
    "indiamart", "iphone", "ipad", "youtube", "whatsapp", "linkedin",
    "pharma", "ecommerce", "ios", "macos", "wifi", "b2b", "hsn",
    "gst", "iso", "led", "lcd", "cnc", "pvc", "hdpe", "ldpe", "abs",
    "tmt", "fcp", "mdc", "faq", "faqs", "mcat", "pdp",
    "ayurvedic", "conbextra", "rajuri", "fosroc", "medicare",
    "biotech", "infotech", "fintech", "lifesciences", "healthcare",
    "powertools", "macbook", "wordPress", "javascript", "paypal",
    "amazon", "ebay", "flipkart", "meesho", "myntra", "oneplus",
    "realme", "redmi", "xiaomi", "oppo", "vivo", "samsung",
    "lg", "hp", "dell", "lenovo", "asus", "acer", "bosch",
    "makita", "hilti", "siemens", "schneider", "abb", "ge",
    "nokia", "apple", "sony", "panasonic", "godrej", "tata",
    "reliance", "bajaj", "hero", "mahindra", "ashok", "maruti",
    "hyundai", "honda", "toyota", "suzuki", "yamaha", "eicher",
    "apollo", "ceat", "mrf", "jk", "asianpaints", "berger",
    "nerolac", "pidilite", "fevicol", "ultratech", "ambuja", "acc",
    "shree", "dalmia", "birla", "jsw", "sail", "jindal", "essar",
    "srf", "upl", "cipla", "sunpharma", "drreddy", "lupin",
    "patanjali", "dabur", "himalaya", "baidyanath", "hamdard",
    "zandu", "kerala", "kottakkal", "arya", "vaidya", "sri",
    "mAh", "kVA", "kWh", "mL", "kHz", "MHz", "GHz", "dBm",
    "eBike", "eCommerce", "iCool", "iTech", "iCare", "iSmart",
}

def find_spacing_issues(text):
    issues = []
    # Pattern like "forGrouting", "inDelhi", "forTMT", "ofSteel", "nearYou"
    for m in re.finditer(r"\b(for|in|of|by|to|on|at|with|from|and|the|near|per)([A-Z][A-Za-z]{2,})", text):
        issues.append(m.group(0))
    # Punctuation glued to next letter like "Ltd.Products"
    for m in re.finditer(r"[a-z][,;:][A-Za-z]", text):
        issues.append(m.group(0))
    return issues


def find_spelling_issues(text):
    issues = []
    low = text.lower()
    for bad, good in COMMON_TYPOS.items():
        if re.search(rf"\b{re.escape(bad)}\b", low):
            issues.append({"found": bad, "suggestion": good})
    return issues


def find_date_formats(text):
    formats = []
    for m in re.finditer(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", text, re.I):
        formats.append({"kind": "DMY", "match": m.group(1)})
    # Only match MY if not already part of DMY
    dmy_spans = [m.span() for m in re.finditer(r"\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{4}\b", text, re.I)]
    for m in re.finditer(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", text, re.I):
        if not any(s <= m.start() and m.end() <= e for s, e in dmy_spans):
            formats.append({"kind": "MY", "match": m.group(1)})
    return formats


def check_raw_nested_p(raw_html):
    """Detect literal <p>...<p>...</p>...</p> patterns ignoring scripts/styles."""
    cleaned = re.sub(r"<(script|style|noscript|svg|template)\b[^>]*>.*?</\1>", "", raw_html, flags=re.S | re.I)
    cleaned = re.sub(r"<!--.*?-->", "", cleaned, flags=re.S)
    depth = 0
    hits = []
    for m in re.finditer(r"<(/?)p\b([^>]*)>", cleaned, flags=re.I):
        is_close = m.group(1) == "/"
        attrs = m.group(2)
        if not is_close:
            if depth >= 1:
                snippet = cleaned[max(0, m.start() - 80):min(len(cleaned), m.end() + 120)]
                snippet_text = re.sub(r"<[^>]+>", " ", snippet)
                snippet_text = " ".join(snippet_text.split())[:160]
                hits.append({"attrs": attrs.strip()[:100], "snippet": snippet_text})
            depth += 1
        else:
            if depth > 0:
                depth -= 1
    return hits


def parse_html(raw):
    parser = HeadingExtractor()
    parser.feed(raw)
    parser.close()
    nested_p = check_raw_nested_p(raw)

    headings = parser.headings
    counts = {f"H{i}": 0 for i in range(1, 7)}
    for h in headings:
        if 1 <= h["level"] <= 6:
            counts[f"H{h['level']}"] += 1

    # Duplicate checks
    dup_h2 = {}
    for h in headings:
        if h["level"] == 2 and h["text"]:
            key = h["text"].strip().lower()
            dup_h2[key] = dup_h2.get(key, 0) + 1
    duplicates = {k: v for k, v in dup_h2.items() if v > 1}

    # Pre-H1 headings
    first_h1_idx = next((i for i, h in enumerate(headings) if h["level"] == 1), None)
    pre_h1 = headings[:first_h1_idx] if first_h1_idx is not None else []

    # Skips in heading levels (e.g. H1 -> H3, H2 -> H4) — ignore global footer H4s for content skip checks
    content_headings = [h for h in headings if not h.get("inFooter")]
    level_skips = []
    for i in range(1, len(content_headings)):
        prev_lvl = content_headings[i - 1]["level"]
        curr_lvl = content_headings[i]["level"]
        if curr_lvl > prev_lvl + 1:
            level_skips.append({
                "from": f"H{prev_lvl}",
                "to": f"H{curr_lvl}",
                "prevText": content_headings[i - 1]["text"][:70],
                "currText": content_headings[i]["text"][:70],
                "index": content_headings[i]["index"],
            })

    # Visible vs hidden
    hidden_count = sum(1 for h in headings if h["hidden"])
    empty_count = sum(1 for h in headings if h["isEmpty"])
    devanagari = [h for h in headings if h["hasDevanagari"]]
    spacing_hits = [{"index": h["index"], "tag": h["tag"], "text": h["text"], "issues": h["spacingIssues"]} for h in headings if h["spacingIssues"]]
    spelling_hits = [{"index": h["index"], "tag": h["tag"], "text": h["text"], "issues": h["spellingIssues"]} for h in headings if h["spellingIssues"]]
    dates = []
    for h in headings:
        for d in h["dateFormats"]:
            dates.append({"index": h["index"], "tag": h["tag"], "text": h["text"], **d})

    return {
        "title": " ".join(parser.title.split()),
        "bytes": len(raw.encode("utf-8")),
        "totalHeadings": len(headings),
        "counts": counts,
        "hiddenCount": hidden_count,
        "emptyCount": empty_count,
        "h1Count": counts["H1"],
        "h1Texts": [h["text"] for h in headings if h["level"] == 1],
        "preH1": pre_h1,
        "duplicateH2": duplicates,
        "levelSkips": level_skips,
        "devanagariHeadings": [{"index": h["index"], "tag": h["tag"], "text": h["text"]} for h in devanagari],
        "spacingIssues": spacing_hits,
        "spellingIssues": spelling_hits,
        "dateFormats": dates,
        "nestedPCount": len(nested_p),
        "nestedPSamples": nested_p[:5],
        "headings": headings,
    }


def parse_snapshot(file_path):
    raw = Path(file_path).read_text(encoding="utf-8", errors="replace")
    return parse_html(raw)


def norm(text):
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def find_headings(data, pattern, level=None):
    if not data:
        return []
    rx = re.compile(pattern, re.I)
    out = []
    for h in data["headings"]:
        if level is not None and h["level"] != level:
            continue
        if rx.search(h["text"]):
            out.append(h)
    return out


def make_check(check_id, title, scope, status, expected, actual_desktop="", actual_mobile="", note="", email_ref="", severity="high"):
    return {
        "id": check_id,
        "title": title,
        "scope": scope,  # Universal | Desktop | M-site | Parity | SSR vs CSR
        "status": status,  # pass | fail | warn | info | excluded
        "expected": expected,
        "desktop": actual_desktop,
        "mobile": actual_mobile,
        "note": note,
        "emailRef": email_ref,
        "severity": severity,
    }


def run_page_rules(page_meta, variants_parsed):
    """Evaluate all email-specified rules against parsed Desktop/Mobile SSR & CSR."""
    ptype = page_meta["type"]
    d_csr = variants_parsed.get("desktop_csr")
    m_csr = variants_parsed.get("mobile_csr")
    d_ssr = variants_parsed.get("desktop_ssr")
    m_ssr = variants_parsed.get("mobile_ssr")

    # Prefer CSR (rendered DOM as Googlebot indexes); fall back to SSR if CSR missing
    d = d_csr or d_ssr
    m = m_csr or m_ssr
    data_source = "CSR (JS-rendered)" if (d_csr and m_csr) else ("Mixed" if (d_csr or m_csr) else "SSR (raw HTML)")

    checks = []

    if not d and not m:
        return {"dataSource": data_source, "checks": checks, "summary": {"pass": 0, "fail": 0, "warn": 0, "info": 0, "excluded": 0, "score": 0}}

    # Partial single-side fallback (e.g. when one side hits HTTP 429 on cloud IPs)
    if not d or not m:
        loaded_side = "M-site" if m else "Desktop"
        missing_side = "Desktop" if m else "M-site"
        x = m if m else d
        checks.append(make_check(
            "partial-fetch", f"Single-side audit ({missing_side} failed to fetch)", "Universal",
            "info", "Both Desktop and M-site HTML needed for parity checks",
            "Fetch failed" if missing_side == "Desktop" else f"{x['totalHeadings']} headings",
            "Fetch failed" if missing_side == "M-site" else f"{x['totalHeadings']} headings",
            note=f"Showing available heading checks for {loaded_side} only.",
            email_ref="Live SSR", severity="medium"
        ))
        checks.append(make_check(
            "univ-h1-count", f"Exactly one H1 on {loaded_side}", "Universal",
            "pass" if x["h1Count"] == 1 else "fail", "H1 count = 1",
            "—" if not d else f"{d['h1Count']} H1: {', '.join(d['h1Texts'][:2]) or '(none)'}",
            "—" if not m else f"{m['h1Count']} H1: {', '.join(m['h1Texts'][:2]) or '(none)'}",
            email_ref="SEO Spec"
        ))
        pre_n = len(x["preH1"])
        checks.append(make_check(
            "univ-pre-h1", f"H1 is strictly the first heading on {loaded_side}", "Universal",
            "pass" if pre_n == 0 else "fail", "0 headings before H1",
            "—" if not d else f"{len(d['preH1'])} before H1",
            "—" if not m else f"{len(m['preH1'])} before H1",
            email_ref="SEO / PDP Spec"
        ))
        dup_n = x["duplicateH2"]
        checks.append(make_check(
            "univ-dup-h2", f"No duplicate H2 headings on {loaded_side}", "Universal",
            "pass" if not dup_n else "fail", "0 duplicate H2s",
            "—" if not d else ("None" if not dup_n else ", ".join(f"'{k}' ×{v}" for k, v in list(dup_n.items())[:4])),
            "—" if not m else ("None" if not dup_n else ", ".join(f"'{k}' ×{v}" for k, v in list(dup_n.items())[:4])),
            email_ref="SEO Spec", severity="medium"
        ))
        sk_n = len(x["levelSkips"])
        sk_txt = f"{sk_n} skips" + (": " + ", ".join(f"{s['from']}→{s['to']}" for s in x["levelSkips"][:4]) if sk_n else "")
        checks.append(make_check(
            "univ-level-skips", f"No skipped heading levels on {loaded_side}", "Universal",
            "pass" if sk_n == 0 else "warn", "Sequential heading levels",
            "—" if not d else sk_txt, "—" if not m else sk_txt,
            email_ref="SEO Hierarchy", severity="medium"
        ))
        ftr_h4 = [h for h in x["headings"] if h["level"] == 4 and h.get("inFooter")]
        ftr_txt = f"{len(ftr_h4)} footer H4s" + (": " + ", ".join(h["text"] for h in ftr_h4[:6]) if ftr_h4 else "")
        checks.append(make_check(
            "univ-footer-h4", f"Footer H4 headings converted to plain text ({loaded_side})", "Universal",
            "pass" if not ftr_h4 else "warn", "0 footer H4 headings",
            "—" if not d else ftr_txt, "—" if not m else ftr_txt,
            email_ref="QA Checklist", severity="medium"
        ))
        popup_rx = re.compile(r"(login to view|login to connect|unlock more verified|looks like you.?re far from|^looking for\b)", re.I)
        pops = [h for h in x["headings"] if popup_rx.search(h["text"])]
        pop_txt = "None" if not pops else "; ".join(f"{h['tag']}: {h['text'][:45]}" for h in pops[:4])
        checks.append(make_check(
            "univ-popup-cta", f"No popup/login/CTA prompts as H tags ({loaded_side})", "Universal",
            "pass" if not pops else "fail", "Prompts rendered as div/p/span",
            "—" if not d else pop_txt, "—" if not m else pop_txt,
            email_ref="PDP Spec / QA Checklist", severity="high"
        ))
        summary = {"pass": 0, "fail": 0, "warn": 0, "info": 0, "excluded": 0}
        for c in checks:
            summary[c["status"]] = summary.get(c["status"], 0) + 1
        scored = summary["pass"] + summary["fail"] + summary["warn"]
        summary["score"] = round((summary["pass"] + 0.5 * summary["warn"]) / scored * 100) if scored else 0
        return {"dataSource": f"{loaded_side} SSR only ({missing_side} failed)", "checks": checks, "summary": summary}

    # ---- UNIVERSAL CHECKS ----
    # 1. Single H1 on both
    d_h1_ok = d["h1Count"] == 1
    m_h1_ok = m["h1Count"] == 1
    checks.append(make_check(
        "univ-h1-count", "Exactly one H1 on both Desktop & M-site", "Universal",
        "pass" if (d_h1_ok and m_h1_ok) else "fail",
        "H1 count = 1 on both",
        f"{d['h1Count']} H1: {', '.join(d['h1Texts'][:2]) or '(none)'}",
        f"{m['h1Count']} H1: {', '.join(m['h1Texts'][:2]) or '(none)'}",
        email_ref="SEO Spec"
    ))

    # 2. Strict Rule: No heading before H1
    d_pre = len(d["preH1"])
    m_pre = len(m["preH1"])
    checks.append(make_check(
        "univ-pre-h1", "H1 is strictly the first heading tag on the page", "Universal",
        "pass" if (d_pre == 0 and m_pre == 0) else "fail",
        "0 headings before H1 on both",
        f"{d_pre} before H1" + (": " + ", ".join(f"{h['tag']} '{h['text'][:35]}'" for h in d["preH1"][:4]) if d_pre else ""),
        f"{m_pre} before H1" + (": " + ", ".join(f"{h['tag']} '{h['text'][:35]}'" for h in m["preH1"][:4]) if m_pre else ""),
        email_ref="SEO / PDP Spec"
    ))

    # 3. H1 text parity
    d_h1 = d["h1Texts"][0] if d["h1Texts"] else ""
    m_h1 = m["h1Texts"][0] if m["h1Texts"] else ""
    if norm(d_h1) == norm(m_h1) and d_h1 == m_h1:
        h1_status = "pass"
        h1_note = "Exact character & case match"
    elif norm(d_h1) == norm(m_h1):
        h1_status = "warn"
        h1_note = "Same text, casing differs"
    else:
        h1_status = "fail"
        h1_note = "H1 text differs between Desktop and M-site"
    checks.append(make_check(
        "univ-h1-parity", "H1 text & casing match across Desktop & M-site", "Parity",
        h1_status, "Identical H1 text and case",
        d_h1 or "(missing)", m_h1 or "(missing)", note=h1_note,
        email_ref="SEO Spec"
    ))

    # 4. Duplicate H2s
    d_dup = d["duplicateH2"]
    m_dup = m["duplicateH2"]
    checks.append(make_check(
        "univ-dup-h2", "No duplicate H2 headings on the page", "Universal",
        "pass" if (not d_dup and not m_dup) else "fail",
        "0 duplicate H2s",
        "None" if not d_dup else ", ".join(f"'{k}' ×{v}" for k, v in list(d_dup.items())[:4]),
        "None" if not m_dup else ", ".join(f"'{k}' ×{v}" for k, v in list(m_dup.items())[:4]),
        email_ref="SEO Spec", severity="medium"
    ))

    # 5. Heading level skips
    d_sk = len(d["levelSkips"])
    m_sk = len(m["levelSkips"])
    checks.append(make_check(
        "univ-level-skips", "No skipped heading levels (e.g., H1→H3, H2→H4)", "Universal",
        "pass" if (d_sk == 0 and m_sk == 0) else "warn",
        "Sequential heading levels with no skips",
        f"{d_sk} skips" + (": " + ", ".join(f"{s['from']}→{s['to']}" for s in d["levelSkips"][:4]) if d_sk else ""),
        f"{m_sk} skips" + (": " + ", ".join(f"{s['from']}→{s['to']}" for s in m["levelSkips"][:4]) if m_sk else ""),
        email_ref="SEO Hierarchy", severity="medium"
    ))

    # 6. Spacing & Spelling glitches
    d_sp = len(d["spacingIssues"]) + len(d["spellingIssues"])
    m_sp = len(m["spacingIssues"]) + len(m["spellingIssues"])
    def fmt_sp(x):
        parts = []
        for s in x["spacingIssues"][:3]:
            parts.append("spacing: " + ", ".join(s["issues"]))
        for s in x["spellingIssues"][:3]:
            parts.append("typo: " + ", ".join(f"{i['found']}→{i['suggestion']}" for i in s["issues"]))
        return "; ".join(parts) if parts else "None found"
    checks.append(make_check(
        "univ-text-hygiene", "Clean heading text (no missing spaces or known typos)", "Universal",
        "pass" if (d_sp == 0 and m_sp == 0) else "warn",
        "No glued words (e.g., 'forGrouting') or typos (e.g., 'gurgoan')",
        fmt_sp(d), fmt_sp(m),
        email_ref="SEO Spec", severity="low"
    ))

    # 7. Exact H2 sequence parity
    d_h2s = [h["text"] for h in d["headings"] if h["level"] == 2]
    m_h2s = [h["text"] for h in m["headings"] if h["level"] == 2]
    d_h2_norm = [norm(x) for x in d_h2s]
    m_h2_norm = [norm(x) for x in m_h2s]
    only_d = [x for x in d_h2s if norm(x) not in m_h2_norm]
    only_m = [x for x in m_h2s if norm(x) not in d_h2_norm]
    if d_h2_norm == m_h2_norm:
        h2p_status = "pass"
        h2p_note = f"All {len(d_h2s)} H2s match in exact text & order"
    elif not only_d and not only_m:
        h2p_status = "warn"
        h2p_note = "Same H2 set, order differs"
    else:
        h2p_status = "fail"
        h2p_note = f"{len(only_d)} desktop-only H2s, {len(only_m)} m-site-only H2s"
    checks.append(make_check(
        "univ-h2-parity", "H2 list & order match between Desktop & M-site", "Parity",
        h2p_status, "Identical H2 headings and order",
        f"{len(d_h2s)} H2s", f"{len(m_h2s)} H2s", note=h2p_note,
        email_ref="SEO Spec"
    ))

    # 8. Footer H4 headings (QA Checklist)
    d_ftr_h4 = [h for h in d["headings"] if h["level"] == 4 and h.get("inFooter")]
    m_ftr_h4 = [h for h in m["headings"] if h["level"] == 4 and h.get("inFooter")]
    checks.append(make_check(
        "univ-footer-h4", "Footer H4 headings converted to plain text", "Universal",
        "pass" if (not d_ftr_h4 and not m_ftr_h4) else "warn",
        "0 footer H4 headings on both Desktop & M-site",
        f"{len(d_ftr_h4)} footer H4s" + (": " + ", ".join(h["text"] for h in d_ftr_h4[:6]) if d_ftr_h4 else ""),
        f"{len(m_ftr_h4)} footer H4s" + (": " + ", ".join(h["text"] for h in m_ftr_h4[:6]) if m_ftr_h4 else ""),
        email_ref="QA Checklist", severity="medium"
    ))

    # 9. Popup / Login / CTA prompt headings (QA Checklist)
    popup_rx = re.compile(r"(login to view|login to connect|unlock more verified|looks like you.?re far from|^looking for\b)", re.I)
    d_pop = [h for h in d["headings"] if popup_rx.search(h["text"])]
    m_pop = [h for h in m["headings"] if popup_rx.search(h["text"])]
    checks.append(make_check(
        "univ-popup-cta", "No popup, login gate, or inline CTA prompts as H tags", "Universal",
        "pass" if (not d_pop and not m_pop) else "fail",
        "Popup / login / 'Looking for...' prompts rendered as div/p/span",
        "None" if not d_pop else "; ".join(f"{h['tag']}: {h['text'][:45]}" for h in d_pop[:4]),
        "None" if not m_pop else "; ".join(f"{h['tag']}: {h['text'][:45]}" for h in m_pop[:4]),
        email_ref="PDP Spec / QA Checklist", severity="high"
    ))

    # 10. SSR vs CSR heading diff
    if d_ssr and d_csr:
        ssr_sig = [(h["level"], norm(h["text"])) for h in d_ssr["headings"]]
        csr_sig = [(h["level"], norm(h["text"])) for h in d_csr["headings"]]
        d_diff = abs(len(csr_sig) - len(ssr_sig))
        d_same = ssr_sig == csr_sig
    else:
        d_same, d_diff = None, 0
    if m_ssr and m_csr:
        mssr_sig = [(h["level"], norm(h["text"])) for h in m_ssr["headings"]]
        mcsr_sig = [(h["level"], norm(h["text"])) for h in m_csr["headings"]]
        m_diff = abs(len(mcsr_sig) - len(mssr_sig))
        m_same = mssr_sig == mcsr_sig
    else:
        m_same, m_diff = None, 0
    if d_same is not None and m_same is not None:
        checks.append(make_check(
            "univ-ssr-csr", "SSR (raw HTML) vs CSR (rendered DOM) heading parity", "SSR vs CSR",
            "pass" if (d_same and m_same) else "info",
            "Document any headings added/changed by client-side JS",
            "Identical" if d_same else f"SSR: {d_ssr['totalHeadings']} vs CSR: {d_csr['totalHeadings']} headings",
            "Identical" if m_same else f"SSR: {m_ssr['totalHeadings']} vs CSR: {m_csr['totalHeadings']} headings",
            note="Critical for Googlebot indexing and HSN SSR/CSR heading consistency.",
            email_ref="SEO / Company Spec", severity="medium"
        ))

    # ---- PAGE-SPECIFIC RULES ----
    if ptype == "pdp":
        checks.extend(_pdp_rules(d, m, d_ssr, m_ssr))
    elif ptype in ("company-fcp", "company-mdc"):
        checks.extend(_company_rules(ptype, d, m, d_ssr, m_ssr, d_csr, m_csr))
    elif ptype == "mcat":
        checks.extend(_mcat_rules(d, m, d_ssr, m_ssr, is_city=False))
    elif ptype == "city-mcat":
        checks.extend(_mcat_rules(d, m, d_ssr, m_ssr, is_city=True))

    summary = {"pass": 0, "fail": 0, "warn": 0, "info": 0, "excluded": 0}
    for c in checks:
        summary[c["status"]] = summary.get(c["status"], 0) + 1
    scored = summary["pass"] + summary["fail"] + summary["warn"]
    summary["score"] = round((summary["pass"] + 0.5 * summary["warn"]) / scored * 100) if scored else 0
    return {"dataSource": data_source, "checks": checks, "summary": summary}


def _pdp_rules(d, m, d_ssr, m_ssr):
    checks = []
    # Desktop login popup / factsheet H4 before H1
    d_login_pre = [h for h in d["preH1"] if re.search(r"login", h["text"], re.I)]
    d_fact_pre = [h for h in d["preH1"] if h["level"] == 4]
    checks.append(make_check(
        "pdp-login-pre-h1", "Desktop login popup & factsheet H4s removed from above H1", "Desktop",
        "pass" if (not d_login_pre and not d_fact_pre) else "fail",
        "Factsheet H4s → <p>, login popup moved below H1",
        f"Login pre-H1: {len(d_login_pre)}, H4 pre-H1: {len(d_fact_pre)}" + (f" ({', '.join(h['text'][:25] for h in d['preH1'][:4])})" if (d_login_pre or d_fact_pre) else ""),
        f"{len(m['preH1'])} pre-H1 headings",
        email_ref="PDP Spec"
    ))

    # M-site "Login to view seller ratings & reviews" not H2
    m_login_h = find_headings(m, r"login to view.*rating|login to connect")
    d_login_h = find_headings(d, r"login to view.*rating|login to connect")
    checks.append(make_check(
        "pdp-login-callout", "'Login to view seller ratings & reviews' is plain text (not heading)", "M-site",
        "pass" if not m_login_h else "fail",
        "No heading tag on login callout",
        "None" if not d_login_h else ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in d_login_h),
        "None" if not m_login_h else ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in m_login_h),
        email_ref="PDP Spec"
    ))

    # Top Local Sellers heading must be H2 (not H3)
    d_top = find_headings(d, r"top local seller|similar .*seller|find sellers near|sellers near you|more sellers")
    m_top = find_headings(m, r"top local seller|similar .*seller|find sellers near|sellers near you|more sellers")
    d_top_ok = any(h["level"] == 2 for h in d_top) if d_top else None
    m_top_ok = any(h["level"] == 2 for h in m_top) if m_top else None
    if d_top_ok is False or m_top_ok is False:
        st = "fail"
    elif d_top_ok is True and m_top_ok is True:
        st = "pass"
    else:
        st = "info"
    checks.append(make_check(
        "pdp-top-local-sellers", "Recommendation / 'Top Local Sellers' heading is H2 (not H3)", "Parity",
        st, "H2 on both Desktop & M-site",
        ", ".join(f"{h['tag']}: {h['text'][:55]}" for h in d_top) or "(not present)",
        ", ".join(f"{h['tag']}: {h['text'][:55]}" for h in m_top) or "(not present)",
        email_ref="PDP Spec"
    ))

    # Product cards demoted (no H2/H3 cards under recommendations)
    # Heuristic: detect headings inside recommendation/card/carousel/caps/local containers or >3 identical-level headings in a row
    def card_like_headings(data):
        hits = []
        for h in data["headings"]:
            if h["level"] in (2, 3) and not h.get("inFooter"):
                anc = h["ancestors"]
                is_card_ctx = bool(re.search(r"(card|caps|rel_prod|rec_prod|sim_prod|slr_prod|prod_name|prd_nam|p_nm|item_title|carousel|swiper)", anc))
                is_not_section = not re.search(r"(related categor|ratings|reviews|about |additional info|product spec|product desc|top local|sellers near|similar |frequently|looking to import|looking for |more from|other products|user satisfaction)", h["text"], re.I)
                if is_card_ctx and is_not_section:
                    hits.append(h)
        return hits

    d_cards = card_like_headings(d)
    m_cards = card_like_headings(m)
    # Check sequential children under Top Local Sellers or H2/H3 runs
    d_h3_count = d["counts"]["H3"]
    m_h2_extra = len([h for h in m["headings"] if h["level"] == 2 and not re.search(r"(product spec|product desc|ratings|reviews|about |additional info|related categor|top local|similar |looking to import|seller|faq|price|contact|more )", h["text"], re.I)])
    status_cards = "pass" if (not d_cards and not m_cards and m_h2_extra == 0) else "fail"
    checks.append(make_check(
        "pdp-card-demotion", "Product cards demoted to div/p (no H2/H3 tags on cards)", "Parity",
        status_cards, "0 product card headings on Desktop & M-site",
        f"{len(d_cards)} card-like H2/H3" + (": " + ", ".join(f"{h['tag']} '{h['text'][:25]}'" for h in d_cards[:4]) if d_cards else f" (total H3: {d_h3_count})"),
        f"{len(m_cards)} card-like H2/H3, {m_h2_extra} non-section H2s" + (": " + ", ".join(f"{h['tag']} '{h['text'][:25]}'" for h in m_cards[:4]) if m_cards else ""),
        email_ref="PDP Spec"
    ))

    # Related Categories must be H2 "Related Categories" and tiles as div (not H3)
    d_rel = find_headings(d, r"related categor")
    m_rel = find_headings(m, r"related categor")
    d_rel_h2 = any(h["level"] == 2 for h in d_rel)
    m_rel_h2 = any(h["level"] == 2 for h in m_rel)
    d_rel_exact = any(h["level"] == 2 and norm(h["text"]) == "related categories" for h in d_rel)
    m_rel_exact = any(h["level"] == 2 and norm(h["text"]) == "related categories" for h in m_rel)
    if d_rel_exact and m_rel_exact:
        rel_st = "pass"
    elif d_rel_h2 and m_rel_h2:
        rel_st = "warn"
    elif not d_rel and not m_rel:
        rel_st = "info"
    else:
        rel_st = "fail"
    checks.append(make_check(
        "pdp-related-cats", "Related Categories is H2 'Related Categories' (tiles as div)", "Parity",
        rel_st, "Exact H2 'Related Categories' on both, no H3 category tiles",
        ", ".join(f"{h['tag']}: {h['text']}" for h in d_rel) or "(not present)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in m_rel) or "(not present)",
        note="Check outline below to verify no H3 category tiles immediately follow this H2.",
        email_ref="PDP Spec"
    ))

    # Ratings & Reviews standalone H2 "Ratings & Reviews of {Seller}"
    d_rev = find_headings(d, r"ratings?\s*&?\s*reviews|seller rating")
    m_rev = find_headings(m, r"ratings?\s*&?\s*reviews|seller rating")
    d_rev_h2 = any(h["level"] == 2 for h in d_rev)
    m_rev_h2 = any(h["level"] == 2 for h in m_rev)
    if d_rev_h2 and m_rev_h2:
        rev_st = "pass"
    elif not d_rev and not m_rev:
        rev_st = "info"
    else:
        rev_st = "fail"
    checks.append(make_check(
        "pdp-ratings-reviews", "Standalone H2 'Ratings & Reviews of {Seller}' on both", "Parity",
        rev_st, "Independent H2 (not H3 under Product Specification)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in d_rev) or "(not present)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in m_rev) or "(not present)",
        email_ref="PDP Spec"
    ))

    # "Customer Reviews (N)" demoted from H3 to div/p
    d_cust = find_headings(d, r"customer reviews?\s*\(\d+\)")
    m_cust = find_headings(m, r"customer reviews?\s*\(\d+\)")
    checks.append(make_check(
        "pdp-customer-reviews-tag", "'Customer Reviews (N)' demoted from H3 to div/p", "Parity",
        "pass" if (not d_cust and not m_cust) else "fail",
        "No heading tag on 'Customer Reviews (N)'",
        "None" if not d_cust else ", ".join(f"{h['tag']}: {h['text']}" for h in d_cust),
        "None" if not m_cust else ", ".join(f"{h['tag']}: {h['text']}" for h in m_cust),
        email_ref="PDP Spec / QA Checklist"
    ))

    # Additional Information H2
    d_add = find_headings(d, r"additional information")
    m_add = find_headings(m, r"additional information")
    d_add_h2 = any(h["level"] == 2 for h in d_add)
    m_add_h2 = any(h["level"] == 2 for h in m_add)
    if d_add_h2 and m_add_h2:
        add_st = "pass"
    elif not d_add and not m_add:
        add_st = "info"
    else:
        add_st = "fail"
    checks.append(make_check(
        "pdp-additional-info", "'Additional Information' is H2 on both (incl. OOS pages)", "Parity",
        add_st, "H2 'Additional Information' on both",
        ", ".join(f"{h['tag']}: {h['text']}" for h in d_add) or "(not present)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in m_add) or "(not present)",
        email_ref="PDP Spec", severity="medium"
    ))

    # One-sided PDP heading checks
    for key, label, pat in [
        ("pdp-spec", "Product Specification heading parity", r"product specification"),
        ("pdp-desc", "Product Description heading parity", r"product description"),
        ("pdp-import", "'Looking to import from India?' heading parity", r"looking to import"),
        ("pdp-about", "About {Seller} heading parity", r"^about\b"),
    ]:
        dh = find_headings(d, pat)
        mh = find_headings(m, pat)
        if bool(dh) == bool(mh) and (not dh or dh[0]["level"] == mh[0]["level"]):
            st = "pass" if dh else "info"
        else:
            st = "warn"
        checks.append(make_check(
            key, label, "Parity", st,
            "Present at same heading level on both (or absent on both)",
            ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in dh) or "(absent)",
            ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in mh) or "(absent)",
            email_ref="SEO Spec", severity="medium"
        ))

    return checks


def _company_rules(ptype, d, m, d_ssr, m_ssr, d_csr, m_csr):
    checks = []
    kind = "FCP" if ptype == "company-fcp" else "MDC"

    # Expected H2 sections
    section_defs = [
        ("co-about", "About H2 present on both", r"\babout\b"),
        ("co-products", "Products / Categories H2 present on both", r"(our products|products\s*&\s*services|products and services|more categories from this seller|other categories from this seller|product range|products we offer)"),
        ("co-photos", "Photos H2 present on both", r"\bphotos?\b|\bgallery\b"),
        ("co-reviews", "Reviews / Ratings H2 present on both", r"\breviews?\b|\bratings?\b"),
        ("co-contact", "Contact H2 present on both", r"(contact|get in touch|reach us)"),
        ("co-hsn", "HSN Codes H2 present on both", r"\bhsn\b"),
    ]
    for cid, title, pat in section_defs:
        dh = find_headings(d, pat, level=2)
        mh = find_headings(m, pat, level=2)
        dh_any = find_headings(d, pat)
        mh_any = find_headings(m, pat)
        if dh and mh:
            d_txt, m_txt = dh[0]["text"], mh[0]["text"]
            st = "pass" if norm(d_txt) == norm(m_txt) else "warn"
            note = "Exact H2 match" if st == "pass" else "Both H2, wording differs!"
        elif not dh_any and not mh_any:
            st = "info"
            note = "Section not present on this seller page"
        else:
            st = "fail"
            note = "Missing H2 or wrong heading level on one platform"
        checks.append(make_check(
            cid, f"[{kind}] {title}", "Parity", st,
            "Matching H2 on Desktop & M-site",
            ", ".join(f"{h['tag']}: {h['text'][:50]}" for h in (dh or dh_any)) or "(absent)",
            ", ".join(f"{h['tag']}: {h['text'][:50]}" for h in (mh or mh_any)) or "(absent)",
            note=note, email_ref="Company Spec"
        ))

    # Desktop About Us nested <p> inside <p>
    d_nested = d["nestedPCount"]
    m_nested = m["nestedPCount"]
    d_ssr_nested = d_ssr["nestedPCount"] if d_ssr else d_nested
    checks.append(make_check(
        "co-nested-p", f"[{kind}] About Us HTML fix: no nested <p> inside <p>", "Desktop",
        "pass" if (d_ssr_nested == 0 and d_nested == 0 and m_nested == 0) else "fail",
        "0 nested <p> tags (outer tag changed to <div>)",
        f"SSR: {d_ssr_nested}, CSR: {d_nested}" + (f" ({d_ssr['nestedPSamples'][0]['snippet'][:60]}...)" if d_ssr and d_ssr_nested else ""),
        f"CSR: {m_nested}",
        email_ref="Company Spec"
    ))

    # Desktop category names are visible linked H3s under Products
    d_h3_linked = [h for h in d["headings"] if h["level"] == 3 and h["hasLink"]]
    d_h3_all = [h for h in d["headings"] if h["level"] == 3]
    m_h3_linked = [h for h in m["headings"] if h["level"] == 3 and h["hasLink"]]
    m_h3_all = [h for h in m["headings"] if h["level"] == 3]
    checks.append(make_check(
        "co-cat-h3", f"[{kind}] Product categories are visible linked H3 headings", "Parity",
        "pass" if (len(d_h3_linked) > 0 and len(m_h3_linked) > 0) else ("warn" if (d_h3_linked or m_h3_linked) else "fail"),
        "Linked H3 per category on both Desktop & M-site",
        f"{len(d_h3_linked)} linked / {len(d_h3_all)} total H3s",
        f"{len(m_h3_linked)} linked / {len(m_h3_all)} total H3s",
        email_ref="Company Spec"
    ))

    # M-site product cards demoted (no 8 competing H2s)
    m_known_h2 = re.compile(r"(about|products|services|categories|photos?|gallery|reviews?|ratings?|contact|get in touch|reach us|hsn|company|featured|video|testimonial|brand|client|factsheet|business)", re.I)
    m_extra_h2 = [h for h in m["headings"] if h["level"] == 2 and not m_known_h2.search(h["text"])]
    d_extra_h2 = [h for h in d["headings"] if h["level"] == 2 and not m_known_h2.search(h["text"])]
    checks.append(make_check(
        "co-card-demotion", f"[{kind}] Product card titles demoted from H2/H3 to styled div", "M-site",
        "pass" if len(m_extra_h2) == 0 else "fail",
        "0 product-card H2s on M-site (previously 8 competing H2s)",
        f"{len(d_extra_h2)} non-section H2s" + (": " + ", ".join(h["text"][:25] for h in d_extra_h2[:4]) if d_extra_h2 else ""),
        f"{len(m_extra_h2)} non-section H2s" + (": " + ", ".join(h["text"][:25] for h in m_extra_h2[:4]) if m_extra_h2 else ""),
        email_ref="Company Spec"
    ))

    # M-site HSN SSR vs CSR consistency (both must be H2!)
    m_hsn_ssr = find_headings(m_ssr, r"\bhsn\b") if m_ssr else []
    m_hsn_csr = find_headings(m_csr, r"\bhsn\b") if m_csr else []
    d_hsn_ssr = find_headings(d_ssr, r"\bhsn\b") if d_ssr else []
    d_hsn_csr = find_headings(d_csr, r"\bhsn\b") if d_csr else []
    m_ssr_ok = any(h["level"] == 2 for h in m_hsn_ssr) if m_hsn_ssr else None
    m_csr_ok = any(h["level"] == 2 for h in m_hsn_csr) if m_hsn_csr else None
    if m_ssr_ok is True and m_csr_ok is True:
        hsn_st = "pass"
    elif m_ssr_ok is None and m_csr_ok is None:
        hsn_st = "info"
    else:
        hsn_st = "fail"
    checks.append(make_check(
        "co-hsn-ssr-csr", f"[{kind}] M-site HSN heading is H2 in BOTH SSR and CSR", "SSR vs CSR",
        hsn_st, "SSR = H2 AND CSR = H2 (SSR used to be H3)",
        f"SSR: {', '.join(h['tag']+':'+h['text'][:20] for h in d_hsn_ssr) or '(none)'} | CSR: {', '.join(h['tag']+':'+h['text'][:20] for h in d_hsn_csr) or '(none)'}",
        f"SSR: {', '.join(h['tag']+':'+h['text'][:20] for h in m_hsn_ssr) or '(none)'} | CSR: {', '.join(h['tag']+':'+h['text'][:20] for h in m_hsn_csr) or '(none)'}",
        email_ref="Company Spec"
    ))

    # M-site ARIA-H2 duplicate contact heading
    d_aria = [h for h in d["headings"] if h.get("isAria")]
    m_aria = [h for h in m["headings"] if h.get("isAria")]
    if d_aria or m_aria:
        checks.append(make_check(
            "co-aria-heading", f"[{kind}] Non-standard ARIA role=\"heading\" tags check", "M-site",
            "warn", "Use native semantic H2 tags once per section (no duplicate ARIA headings)",
            "None" if not d_aria else ", ".join(f"{h['tag']}: {h['text'][:40]}" for h in d_aria),
            "None" if not m_aria else ", ".join(f"{h['tag']}: {h['text'][:40]}" for h in m_aria),
            email_ref="QA Checklist", severity="low"
        ))

    return checks


def _mcat_rules(d, m, d_ssr=None, m_ssr=None, is_city=False):
    checks = []
    # H1 Hindi / Devanagari check (City MCAT & All-India)
    m_h1_hi = any(re.search(r"[\u0900-\u097F]", t) for t in m["h1Texts"])
    d_h1_hi = any(re.search(r"[\u0900-\u097F]", t) for t in d["h1Texts"])
    checks.append(make_check(
        "mcat-no-hindi-h1", "No Hindi/Devanagari name in H1", "M-site",
        "pass" if (not m_h1_hi and not d_h1_hi) else "fail",
        "English only in H1 on both Desktop & M-site",
        d["h1Texts"][0] if d["h1Texts"] else "(none)",
        m["h1Texts"][0] if m["h1Texts"] else "(none)",
        email_ref="MCAT Spec"
    ))

    if is_city:
        # "in {City}" lowercase "in"
        d_in_bad = bool(d["h1Texts"] and re.search(r"\bIn\s+[A-Z]", d["h1Texts"][0]))
        m_in_bad = bool(m["h1Texts"] and re.search(r"\bIn\s+[A-Z]", m["h1Texts"][0]))
        d_in_ok = bool(d["h1Texts"] and re.search(r"\bin\s+[A-Z]", d["h1Texts"][0]))
        m_in_ok = bool(m["h1Texts"] and re.search(r"\bin\s+[A-Z]", m["h1Texts"][0]))
        checks.append(make_check(
            "city-h1-case", "City H1 casing uses lowercase 'in {City}' (not 'In {City}')", "Desktop",
            "pass" if (d_in_ok and m_in_ok and not d_in_bad and not m_in_bad) else "fail",
            "'{MCAT} in {City}' on both",
            d["h1Texts"][0] if d["h1Texts"] else "(none)",
            m["h1Texts"][0] if m["h1Texts"] else "(none)",
            email_ref="MCAT Spec"
        ))

        # Price heading H2 right after H1 + no lower H3 "Popular Price in..."
        d_price = find_headings(d, r"\bprice\b")
        m_price = find_headings(m, r"\bprice\b")
        d_price_h2 = [h for h in d_price if h["level"] == 2]
        m_price_h2 = [h for h in m_price if h["level"] == 2]
        d_pop_h3 = find_headings(d, r"popular price", level=3)
        m_pop_h3 = find_headings(m, r"popular price", level=3)
        checks.append(make_check(
            "city-price-h2", "City price line is H2 (and lower H3 'Popular Price' removed)", "Parity",
            "pass" if (d_price_h2 and m_price_h2 and not d_pop_h3 and not m_pop_h3) else "fail",
            "H2 'Price in {City}' right under H1; no H3 'Popular Price'",
            ", ".join(f"{h['tag']} (#{h['index']}): {h['text'][:50]}" for h in d_price) or "(none)",
            ", ".join(f"{h['tag']} (#{h['index']}): {h['text'][:50]}" for h in m_price) or "(none)",
            email_ref="MCAT Spec"
        ))

        # Date format parity in price line
        d_dates = [x for x in d["dateFormats"]]
        m_dates = [x for x in m["dateFormats"]]
        d_kinds = set(x["kind"] for x in d_dates)
        m_kinds = set(x["kind"] for x in m_dates)
        if d_kinds and m_kinds and d_kinds == m_kinds:
            dt_st = "pass"
        elif not d_dates and not m_dates:
            dt_st = "info"
        else:
            dt_st = "warn"
        checks.append(make_check(
            "city-date-format", "Consistent date format in City price line", "Parity",
            dt_st, "Same format on both ('14 Dec 2026' OR 'Dec 2026')",
            ", ".join(f"{x['match']} ({x['kind']})" for x in d_dates[:3]) or "(none)",
            ", ".join(f"{x['match']} ({x['kind']})" for x in m_dates[:3]) or "(none)",
            note="Date format (DMY vs MY) is not finalized yet — verify both use the same format.",
            email_ref="MCAT Spec", severity="medium"
        ))

        # Nearby cities H2
        d_near = find_headings(d, r"nearby cities|other cities|cities near", level=2)
        m_near = find_headings(m, r"nearby cities|other cities|cities near", level=2)
        checks.append(make_check(
            "city-nearby", "'Nearby cities' H2 present on both", "Parity",
            "pass" if (d_near and m_near) else "fail",
            "H2 'Nearby cities' on both Desktop & M-site",
            ", ".join(f"{h['tag']}: {h['text']}" for h in d_near) or "(missing)",
            ", ".join(f"{h['tag']}: {h['text']}" for h in m_near) or "(missing)",
            email_ref="MCAT Spec"
        ))
    else:
        # All-India has NO price block
        d_price = find_headings(d, r"price list|price in ")
        m_price = find_headings(m, r"price list|price in ")
        checks.append(make_check(
            "mcat-no-price", "All-India MCAT has no price heading block", "Parity",
            "pass" if (not d_price and not m_price) else "warn",
            "No price block/H2 on All-India MCAT",
            ", ".join(f"{h['tag']}: {h['text'][:40]}" for h in d_price) or "None (expected)",
            ", ".join(f"{h['tag']}: {h['text'][:40]}" for h in m_price) or "None (expected)",
            email_ref="MCAT Spec", severity="low"
        ))

    # Shop by type / brand OR Browse by category / brand
    type_pat = r"(shop by type|browse by category|browse by type|type\s*/\s*brand|category\s*/\s*brand)"
    old_sep_pat = r"^(categories|brands|top brands|popular brands|product types)$"
    d_tb = find_headings(d, type_pat, level=2)
    m_tb = find_headings(m, type_pat, level=2)
    d_old = find_headings(d, old_sep_pat)
    m_old = find_headings(m, old_sep_pat)
    if d_tb and m_tb:
        tb_st = "pass" if norm(d_tb[0]["text"]) == norm(m_tb[0]["text"]) else "warn"
    else:
        tb_st = "fail"
    checks.append(make_check(
        "mcat-type-brand", "Agreed 'Shop by type / brand' (or 'Browse by category / brand') H2", "Parity",
        tb_st, "Single matching H2 on both (no separate 'Categories' / 'Brands')",
        ", ".join(f"{h['tag']}: {h['text']}" for h in (d_tb + d_old)) or "(missing)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in (m_tb + m_old)) or "(missing)",
        note="Open spec ambiguity: summary says 'Shop by type / brand', bullets say 'Browse by category / brand'.",
        email_ref="MCAT Spec"
    ))

    # FAQs H2 + H3 per question + identical question set
    d_faq_h2 = find_headings(d, r"\bfaqs?\b|frequently asked", level=2)
    m_faq_h2 = find_headings(m, r"\bfaqs?\b|frequently asked", level=2)
    def faq_questions(data, faq_h2s):
        if not faq_h2s:
            return []
        start_idx = faq_h2s[0]["index"]
        qs = []
        for h in data["headings"]:
            if h["index"] <= start_idx:
                continue
            if h["level"] <= 2:
                break
            if h["level"] == 3:
                qs.append(h["text"])
        return qs
    d_qs = faq_questions(d, d_faq_h2)
    m_qs = faq_questions(m, m_faq_h2)
    d_qnorm = [norm(x) for x in d_qs]
    m_qnorm = [norm(x) for x in m_qs]
    if d_faq_h2 and m_faq_h2 and d_qs and d_qnorm == m_qnorm:
        faq_st = "pass"
        faq_note = f"Both have {len(d_qs)} matching H3 FAQ questions!"
    elif d_faq_h2 and m_faq_h2 and d_qs and m_qs:
        faq_st = "warn"
        faq_note = f"Desktop has {len(d_qs)} Qs vs M-site has {len(m_qs)} Qs"
    else:
        faq_st = "fail"
        faq_note = "Missing FAQ H2 or H3 questions on one or both platforms"
    checks.append(make_check(
        "mcat-faqs", "Full FAQ section: one H2 + identical H3 questions on both", "Parity",
        faq_st, "Same FAQ H2 and same H3 questions on Desktop & M-site",
        f"H2: {d_faq_h2[0]['text'] if d_faq_h2 else '(missing)'} | {len(d_qs)} H3 Qs",
        f"H2: {m_faq_h2[0]['text'] if m_faq_h2 else '(missing)'} | {len(m_qs)} H3 Qs",
        note=faq_note, email_ref="MCAT Spec"
    ))

    # Related categories H2
    d_rel = find_headings(d, r"related categor", level=2)
    m_rel = find_headings(m, r"related categor", level=2)
    checks.append(make_check(
        "mcat-related-cats", "'Related categories' H2 present on both", "Parity",
        "pass" if (d_rel and m_rel) else "fail",
        "H2 'Related categories' on both Desktop & M-site",
        ", ".join(f"{h['tag']}: {h['text']}" for h in d_rel) or "(missing)",
        ", ".join(f"{h['tag']}: {h['text']}" for h in m_rel) or "(missing)",
        email_ref="MCAT Spec"
    ))

    # Known scope exclusions + heading-level consistency check
    d_best = find_headings(d, r"^best .+ sellers")
    m_best = find_headings(m, r"^best .+ sellers")
    best_match = (bool(d_best) and bool(m_best) and d_best[0]["level"] == m_best[0]["level"])
    checks.append(make_check(
        "mcat-best-sellers-parity", "'Best ... Sellers' heading level parity", "Parity",
        "pass" if best_match else ("fail" if (d_best or m_best) else "info"),
        "Same heading level (H2) on both Desktop & M-site",
        ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in d_best) or "(missing)",
        ", ".join(f"{h['tag']}: {h['text'][:45]}" for h in m_best) or "(missing)",
        email_ref="SEO Spec / QA Checklist", severity="high"
    ))

    # Product card heading level consistency across Desktop vs M-site (QA Checklist)
    def dominant_card_level(data):
        non_sec = [
            h["level"] for h in data["headings"]
            if h["level"] in (2, 3) and not h.get("inFooter")
            and not re.search(r"(browse by|shop by|frequently asked|faq|related categor|nearby cit|best .+ sellers|price in|looking for|unlock more|^q:)", h["text"], re.I)
        ]
        if not non_sec:
            return None, 0
        from collections import Counter
        lvl, cnt = Counter(non_sec).most_common(1)[0]
        return f"H{lvl}", cnt

    d_clvl, d_ccnt = dominant_card_level(d)
    m_clvl, m_ccnt = dominant_card_level(m)
    checks.append(make_check(
        "mcat-card-level-parity", "Product cards use one consistent heading level on Desktop & M-site", "Parity",
        "pass" if (d_clvl and d_clvl == m_clvl) else "fail",
        "Same heading level for product cards on both (Removal is out of scope; QA Checklist requests one level)",
        f"{d_clvl} ({d_ccnt} cards)" if d_clvl else "(none)",
        f"{m_clvl} ({m_ccnt} cards)" if m_clvl else "(none)",
        note="Desktop uses H2 for main listing cards (H3 for Best Sellers); M-site uses H3 (skipping H2).",
        email_ref="QA Checklist", severity="medium"
    ))

    checks.append(make_check(
        "mcat-excl-cards", "Product card headings kept (out of current scope)", "Universal",
        "excluded", "Not being removed per MCAT Spec",
        f"Total headings: {d['totalHeadings']} (H2: {d['counts']['H2']}, H3: {d['counts']['H3']})",
        f"Total headings: {m['totalHeadings']} (H2: {m['counts']['H2']}, H3: {m['counts']['H3']})",
        note="Removing headings from product names on cards is currently out of scope and adding 'Suppliers and products' H2.",
        email_ref="MCAT Spec", severity="low"
    ))

    # SSR vs CSR FAQ note
    if d_ssr or m_ssr:
        d_ssr_faq = find_headings(d_ssr, r"\bfaqs?\b|frequently asked|^q:") if d_ssr else []
        m_ssr_faq = find_headings(m_ssr, r"\bfaqs?\b|frequently asked|^q:") if m_ssr else []
        d_csr_faq = find_headings(d, r"\bfaqs?\b|frequently asked|^q:")
        m_csr_faq = find_headings(m, r"\bfaqs?\b|frequently asked|^q:")
        if (d_ssr_faq and not d_csr_faq) or (m_ssr_faq and not m_csr_faq):
            checks.append(make_check(
                "mcat-faq-ssr-csr-drop", "FAQ headings survive JS hydration (SSR → CSR)", "SSR vs CSR",
                "fail", "FAQ H2/H3 present in SSR must remain in rendered CSR DOM",
                f"SSR: {len(d_ssr_faq)} FAQ tags → CSR: {len(d_csr_faq)}",
                f"SSR: {len(m_ssr_faq)} FAQ tags → CSR: {len(m_csr_faq)}",
                note="FAQ heading tags exist in initial SSR HTML but disappear after JS renders!",
                email_ref="QA Checklist", severity="high"
            ))

    return checks


def build_report():
    manifest_path = SNAP_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    pages_report = []

    for item in manifest:
        variants_parsed = {}
        variant_meta = {}
        for vkey, vinfo in item.get("variants", {}).items():
            variant_meta[vkey] = vinfo
            if vinfo.get("ok") and vinfo.get("file"):
                fpath = SNAP_DIR / vinfo["file"]
                if fpath.exists():
                    variants_parsed[vkey] = parse_snapshot(fpath)

        evaluation = run_page_rules(item, variants_parsed)
        pages_report.append({
            "id": item["id"],
            "type": item["type"],
            "label": item["label"],
            "url": item["url"],
            "fetchedAt": item.get("fetchedAt"),
            "variantMeta": variant_meta,
            "variants": variants_parsed,
            "evaluation": evaluation,
        })

    # Overall stats
    totals = {"pass": 0, "fail": 0, "warn": 0, "info": 0, "excluded": 0}
    for p in pages_report:
        for k in totals:
            totals[k] += p["evaluation"]["summary"].get(k, 0)
    scored = totals["pass"] + totals["fail"] + totals["warn"]
    totals["score"] = round((totals["pass"] + 0.5 * totals["warn"]) / scored * 100) if scored else 0

    report = {
        "generatedAt": __import__("datetime").datetime.now().isoformat(),
        "totals": totals,
        "emailContext": {
            "subject": "Heading tags (H1–H6) parity audit — Desktop vs M-site (PDP, MCAT, City MCAT, Company)",
            "statusTable": [
                {"pageType": "Company (FCP & MDC)", "owner": "Company Pages Team", "status": "Claimed Fixed", "date": "Phase 1"},
                {"pageType": "IMPCAT (All-India)", "owner": "MCAT Team", "status": "Claimed Live", "date": "Phase 1"},
                {"pageType": "City MCAT", "owner": "MCAT Team", "status": "Verify if live w/ MCAT", "date": "Phase 1"},
                {"pageType": "PDP", "owner": "PDP Team", "status": "Spec only (Unconfirmed)", "date": "Phase 2"},
            ],
            "ambiguities": [
                "MCAT heading wording conflict: 'Shop by type / brand' (common spec) vs 'Browse by category / brand' (bullets).",
                "City MCAT price date format undecided: '14 Dec 2026' (m-site) vs 'Dec 2026' (desktop).",
                "Company section wording conflict: 'Products and Services' (target) vs 'More/Other categories from this seller' (m-site fix).",
                "PDP deployment was never confirmed live before the QA re-audit.",
                "PDP parity matrix lists 'None' under Desktop for Recommendations & Reviews while requiring H2 on both.",
            ],
        },
        "pages": pages_report,
    }

    out_path = BASE_DIR / "audit_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {out_path} ({len(pages_report)} pages, score={totals['score']}%, pass={totals['pass']}, fail={totals['fail']}, warn={totals['warn']})")
    for p in pages_report:
        s = p["evaluation"]["summary"]
        print(f"  - {p['label']} [{p['evaluation']['dataSource']}]: score={s['score']}% | pass={s['pass']} fail={s['fail']} warn={s['warn']} info={s['info']}")


if __name__ == "__main__":
    build_report()
