#!/usr/bin/env python3
"""NIK-862: real HTTP/Chrome checks for local-day fresh dates and retained edits.

Run python3 build.py, then heavy python3 tests/test_fresh_dates.py.
Uses the built pages; serves only loopback, without contacting analytics providers.
"""
import contextlib
import http.server
import json
import threading
from functools import partial
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    forms = []
    for path in (ROOT / 'data/tool-pages').glob('*.json'):
        record = json.loads(path.read_text())
        if record.get('form'):
            forms.append(record['slug'])
    assert len(forms) == 18, f'Expected 18 form pages, got {len(forms)}'
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=ROOT / 'dist'))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel='chrome')
            # The same instant belongs to opposite calendar years east/west of UTC.
            for zone, instant, expected in [
                ('America/Los_Angeles', '2027-01-01T00:30:00Z', '2026-12-31'),
                ('Pacific/Kiritimati', '2026-12-31T12:30:00Z', '2027-01-01'),
                ('America/Los_Angeles', '2028-03-01T00:30:00Z', '2028-02-29'),
            ]:
                ctx = browser.new_context(timezone_id=zone)
                ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base) else route.abort())
                page = ctx.new_page()
                page.clock.install(time=instant)
                for slug in forms:
                    page.goto(f'{base}/{slug}/')
                    page.wait_for_function('window.__invoice !== undefined')
                    keys = page.locator('input[type=date]').evaluate_all('(els)=>els.map(e=>e.dataset.f)')
                    assert keys, f'{slug}: no date controls'
                    for key in keys:
                        field = page.locator(f'[data-f="{key}"]')
                        assert field.input_value() == expected, (slug, zone, key, field.input_value(), expected)
                        field.fill('2025-03-04')
                    page.locator('[data-f="date"]').fill('')
                    # A second edit re-renders the document; it must preserve dates, including intentional blanks.
                    page.locator('[data-f="no"]').fill('edited-draft')
                    state = page.evaluate('window.__invoice.state()')
                    assert state['date'] == '', (slug, 'blank date replaced')
                    for key in keys:
                        if key != 'date':
                            assert state[key] == '2025-03-04', (slug, 'edited date replaced', key)
                    # A history-state restore does not start a fresh document.
                    page.evaluate("history.pushState({draft:1}, '', '#draft'); history.back()")
                    page.wait_for_timeout(20)
                    assert page.evaluate('window.__invoice.state()') == state, (slug, 'restored draft changed')
                    page.locator('#clear').click()
                    assert all(page.locator(f'[data-f="{key}"]').input_value() == '' for key in keys), (slug, 'clear refilled dates')
                ctx.close()
                print(f'PASS {len(forms)} fresh forms: {zone} → {expected}; edits, blanks, history and clear retained', flush=True)
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
