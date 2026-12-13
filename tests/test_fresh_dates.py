#!/usr/bin/env python3
"""NIK-862 / NIK-870: real HTTP/Chrome checks for local-day fresh dates and retained edits.

Run python3 build.py, then heavy python3 tests/test_fresh_dates.py.
Uses the built pages; serves only loopback, without contacting analytics providers.
"""
import http.server
import json
import threading
from functools import partial
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_NON_EN_LOCALES = ('de', 'ar', 'ja', 'ru')


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    locales = json.loads((ROOT / 'data/locales.json').read_text())
    all_forms = []
    en_forms = []
    sampled_localized = {}
    for path in sorted((ROOT / 'data/tool-pages').glob('*.json')):
        record = json.loads(path.read_text())
        if not record.get('form'):
            continue
        loc = record.get('locale', 'en')
        prefix = locales[loc]['prefix']
        url_path = '/'.join(part for part in (prefix, record['slug'].strip('/')) if part)
        all_forms.append((loc, url_path))
        if loc == 'en':
            en_forms.append(url_path)
        elif loc in SAMPLE_NON_EN_LOCALES and loc not in sampled_localized:
            sampled_localized[loc] = url_path
    # NIK-959 (8 Dec 2026): +5 English form pages (receipt, quote, work order, change order).
    # NIK-960 (8 Dec 2026): +8 English trade form pages (construction x2, auto repair, independent contractor, landscaping, roofing, HVAC, handyman).
    # NIK-962 (8 Dec 2026): +8 English invoice form pages (commercial, proforma, self-employed, catering, photography, lawn care, painting, subcontractor).
    # NIK-973 (8 Dec 2026): +1 English form page (quote generator).
    # NIK-980 (8 Dec 2026): +7 English trade form pages (auto repair, remodeling, concrete, flooring, lawn care estimates + towing, moving company invoices).
    # NIK-981 (8 Dec 2026): +8 English trade form pages (pest control, tree service x2, carpentry, flooring, concrete, pressure washing, remodeling).
    # NIK-991 (9 Dec 2026): +3 English template form pages (hourly invoice, itemized invoice, request for quote).
    # NIK-992 (9 Dec 2026): +7 English template form pages (roofing, contractor, construction, hvac quotes + invoice statement, cash receipt, deposit receipt).
    # NIK-993 (9 Dec 2026): +5 English template form pages (landscaping, electrical, painting, cleaning quotes + rent receipt).
    # NIK-995 (9 Dec 2026): +4 English template form pages (plumbing, handyman, auto repair quotes + sales receipt).
    # NIK-996 (9 Dec 2026): +3 English template form pages (concrete quote, delivery receipt, contractor receipt).
    # NIK-997 (9 Dec 2026): +3 English template form pages (remodeling quote, catering quote, simple receipt).
    # NIK-998 (9 Dec 2026): +3 English forms (trucking invoice, fencing and drywall estimates).
    # NIK-1004 (9 Dec 2026): +4 English forms (simple/DJ invoices, moving/carpentry estimates).
    # NIK-1013 (9 Dec 2026): +8 English forms (graphic design invoice, pressure washing estimate & 6 trade quotes).
    # NIK-1047 (13 Dec 2026): +3 English format invoice template forms (Canva, Google Docs, Excel).
    assert len(en_forms) == 98, f'Expected 98 English form pages, got {len(en_forms)}'
    assert len(all_forms) >= len(en_forms), f'Unexpected total form count: {len(all_forms)}'
    checked_paths = en_forms + [sampled_localized[loc] for loc in SAMPLE_NON_EN_LOCALES if loc in sampled_localized]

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
                for url_path in checked_paths:
                    page.goto(f'{base}/{url_path}/')
                    page.wait_for_function('window.__invoice !== undefined')
                    keys = page.locator('input[type=date]').evaluate_all('(els)=>els.map(e=>e.dataset.f)')
                    assert keys, f'{url_path}: no date controls'
                    for key in keys:
                        field = page.locator(f'[data-f="{key}"]')
                        assert field.input_value() == expected, (url_path, zone, key, field.input_value(), expected)
                        field.fill('2025-03-04')
                    page.locator('[data-f="date"]').fill('')
                    # A second edit re-renders the document; it must preserve dates, including intentional blanks.
                    page.locator('[data-f="no"]').fill('edited-draft')
                    state = page.evaluate('window.__invoice.state()')
                    assert state['date'] == '', (url_path, 'blank date replaced')
                    for key in keys:
                        if key != 'date':
                            assert state[key] == '2025-03-04', (url_path, 'edited date replaced', key)
                    # A history-state restore does not start a fresh document.
                    page.evaluate("history.pushState({draft:1}, '', '#draft'); history.back()")
                    page.wait_for_timeout(20)
                    assert page.evaluate('window.__invoice.state()') == state, (url_path, 'restored draft changed')
                    page.locator('#clear').click()
                    assert all(page.locator(f'[data-f="{key}"]').input_value() == '' for key in keys), (url_path, 'clear refilled dates')
                ctx.close()
                print(
                    f'PASS {len(checked_paths)}/{len(all_forms)} fresh forms ({len(en_forms)} en + {len(checked_paths) - len(en_forms)} localized): {zone} → {expected}; edits, blanks, history and clear retained',
                    flush=True,
                )
            browser.close()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
