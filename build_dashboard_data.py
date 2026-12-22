#!/usr/bin/env python3
"""Run audit_engine.py and emit report_data.js for standalone index.html."""
import json
from pathlib import Path
import audit_engine

BASE = Path(__file__).parent

def rebuild():
    audit_engine.build_report()
    report = json.loads((BASE / "audit_report.json").read_text(encoding="utf-8"))
    js = "window.AUDIT_REPORT = " + json.dumps(report, ensure_ascii=False) + ";\n"
    (BASE / "report_data.js").write_text(js, encoding="utf-8")
    print(f"Wrote {BASE / 'report_data.js'} ({len(js):,} bytes)")
    return report

if __name__ == "__main__":
    rebuild()
