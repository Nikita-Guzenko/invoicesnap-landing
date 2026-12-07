#!/usr/bin/env python3
"""Enforce dist/_headers over real HTTP/TLS, then run SDK and document gates.

Usage: heavy python3 tests/test_security_headers.py
Build first: heavy python3 build.py --check. Needs free ports 8738 and 8740,
Playwright/Chromium, openssl and the dependencies of gate_browser.py.
Local enforcement is not a Cloudflare staging deployment.
"""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gate_browser
from playwright.sync_api import sync_playwright


def main():
    headers = {}
    for line in (ROOT / 'dist/_headers').read_text().splitlines():
        if line.startswith('  '):
            name, value = line.strip().split(': ', 1)
            headers[name] = value
    assert len(headers) == 5, headers
    csp = headers['Content-Security-Policy']
    assert 'sha256-' in csp, 'build must hash executable homepage script'
    script = next(d for d in csp.split(';') if d.strip().startswith('script-src '))
    assert "'unsafe-inline'" not in script and "'unsafe-eval'" not in csp
    assert 'includeSubDomains' not in headers['Strict-Transport-Security']
    assert max(map(len, (ROOT / 'dist/_headers').read_text().splitlines())) <= 2000

    class Handler(SimpleHTTPRequestHandler):
        def end_headers(self):
            for name, value in headers.items():
                self.send_header(name, value)
            super().end_headers()

        def log_message(self, *args):
            pass

    handler = partial(Handler, directory=str(ROOT / 'dist'))
    with tempfile.TemporaryDirectory(prefix='nik-869-', dir=Path.home() / '.cache') as scratch:
        cert, key = Path(scratch) / 'cert.pem', Path(scratch) / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=invoicesnap.work', '-keyout', str(key), '-out', str(cert)],
                       check=True, capture_output=True)
        http = ThreadingHTTPServer(('127.0.0.1', 8740), handler)
        https = ThreadingHTTPServer(('127.0.0.1', 8738), handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        https.socket = tls.wrap_socket(https.socket, server_side=True)
        servers = (http, https)
        try:
            for server in servers:
                threading.Thread(target=server.serve_forever, daemon=True).start()
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel='chrome')
                page = browser.new_page()
                errors = []
                page.on('pageerror', lambda e: errors.append(str(e)))
                page.add_init_script("window.csp=[];document.addEventListener('securitypolicyviolation',e=>csp.push(e.effectiveDirective))")
                response = page.goto('http://127.0.0.1:8740/', wait_until='networkidle')
                assert response.status == 200
                assert all(response.headers[k.lower()] == v for k,v in headers.items())
                page.locator('.gallery-tab').nth(1).click()
                assert page.locator('.gallery-tab').nth(1).evaluate("e=>e.classList.contains('active')")
                page.locator('#preview-pdf-btn').click()
                assert page.locator('#invoiceModal').is_visible()
                page.locator('.modal-close').click()
                assert not page.locator('#invoiceModal').is_visible()
                assert not errors, errors
                assert not page.evaluate('csp'), page.evaluate('csp')
                # Negative control: the same delivered policy must block unapproved script execution.
                page.evaluate("window.injected=false;const s=document.createElement('script');s.textContent='window.injected=true';document.body.append(s)")
                page.wait_for_function("() => window.csp.includes('script-src-elem')")
                assert not page.evaluate('window.injected')
                browser.close()
            print('PASS homepage controls, five HTTP headers and CSP negative control', flush=True)
            subprocess.run([sys.executable, str(ROOT / 'tests/test_analytics_browser.py')], cwd=ROOT, check=True)
            results = gate_browser.run('http://127.0.0.1:8740', ['/invoice-generator/', '/estimate-generator/', '/hi/invoice-generator/'])
            assert all(not errors for errors in results.values()), results
            print('PASS real PDF/Word/Excel/blank downloads, privacy and responsive gates:', results, flush=True)
        finally:
            for server in servers:
                server.shutdown()
                server.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
