#!/usr/bin/env python3
"""NIK-999, 2026-12-09: verify visible pricing states through real HTTP and Chrome.

Run python3 tests/test_source_pricing_tabs.py, or include this file in pytest.
The source starts with annual prices only; monthly prices appear after a real click.
Removing the required tab must fail the same collector, not retain a green result.
"""
import functools
import http.server
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent.parent
HTML = """<!doctype html><html><body>
<h1>Construction software pricing</h1>
<p>Compare the billing options for Core and Advanced. Both plans include
construction invoicing, contracts and financial reports. Choose the billing
period below to inspect the actual subscription prices for each plan.</p>
<button data-pricing="yearly" class="active">Yearly</button>
<button data-pricing="monthly" onclick="
document.querySelector('[data-pricing=yearly]').classList.remove('active');
this.classList.add('active');
document.getElementById('prices').textContent='Core $149; Advanced $399';
">Monthly</button>
<p id="prices">Core $99; Advanced $329</p>
</body></html>"""


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def test_pricing_tabs_collected_and_missing_tab_fails():
    with tempfile.TemporaryDirectory(prefix="invoicesnap-pricing-tabs-") as temp:
        root = Path(temp)
        data = root / "data"
        pages = data / "tool-pages"
        pages.mkdir(parents=True)
        shutil.copyfile(ROOT / "verify_sources.py", root / "verify_sources.py")
        (root / "pricing.html").write_text(HTML)
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(QuietHandler, directory=root)
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/pricing.html"
        (data / "sources.json").write_text(json.dumps({
            "knowify-pricing": {"url": url}
        }))
        # An explicit source id keeps the fixture on loopback HTTP; inline body
        # citations normally require HTTPS in quoted_numbers.
        (pages / "pricing.json").write_text(json.dumps({
            "rules": {"items": [{
                "src": "knowify-pricing",
                "html": "Core $99 yearly or $149 monthly; Advanced $329 yearly or $399 monthly."
            }]}
        }))
        command = [sys.executable, str(root / "verify_sources.py"), "--only", "knowify-pricing"]
        try:
            valid = subprocess.run(command, capture_output=True, text=True, timeout=60)
            assert valid.returncode == 0, valid.stdout + valid.stderr
            record = json.loads((data / "source-check.json").read_text())["knowify-pricing"]
            assert record["status"] == "ok" and record["numbers"] == 4 and record["missing"] == [], record
            (root / "pricing.html").write_text(HTML.replace('data-pricing="monthly"', 'data-pricing="removed"'))
            missing = subprocess.run(command, capture_output=True, text=True, timeout=60)
            assert missing.returncode == 1, missing.stdout + missing.stderr
            record = json.loads((data / "source-check.json").read_text())["knowify-pricing"]
            assert record["status"] == "unknown", record
            assert "Monthly billing tab missing" in record.get("why", ""), record
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    test_pricing_tabs_collected_and_missing_tab_fails()
    print("PASS: both actual billing states checked; a missing required tab fails closed")
