#!/usr/bin/env python3
"""NIK-863: verify built homepage links, schemas and all gallery assets over real HTTP.

Run python3 build.py, then heavy python3 tests/test_homepage_links.py.
Pass --base https://invoicesnap.work to verify the released page.
"""
import argparse
import http.server
import json
import re
import threading
import urllib.request
from functools import partial
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
TRADE_PATHS = [
    '/invoice-template/plumbing/', '/invoice-template/electrical/',
    '/invoice-template/hvac/', '/estimate-template/contractor/',
    '/estimate-template/landscaping/', '/invoice-template/handyman/',
]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base')
    args = parser.parse_args()
    server = None
    if args.base:
        base = args.base.rstrip('/')
    else:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), partial(QuietHandler, directory=ROOT / 'dist'))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{server.server_port}'
    try:
        with urllib.request.urlopen(base + '/') as response:
            raw = response.read()
        # Raised from 95KB to 115KB after Global i18n Waves 1-4 added 39-locale hreflang + footer switcher links (~102.5KB).
        assert len(raw) < 115000, f'Homepage exceeds 115KB: {len(raw)}'
        text = raw.decode()
        assert 'data:image' not in text, 'Inline screenshot returned'
        shots = json.loads(re.search(r'const SHOTS = (\[.*?\]);', text).group(1))
        assert len(shots) == 10
        assert len({shot['src'] for shot in shots}) == 10
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, channel='chrome')
            for width in (1440, 390, 320):
                ctx = browser.new_context(viewport={'width': width, 'height': 900})
                # Avoid analytics requests while exercising the actual generated page.
                ctx.route('**/*', lambda route: route.continue_() if route.request.url.startswith(base + '/') else route.abort())
                page = ctx.new_page()
                errors = []
                page.on('pageerror', lambda error: errors.append(str(error)))
                page.goto(base + '/')
                assert page.locator('#trades a.trade-card').evaluate_all('(els)=>els.map(e=>e.getAttribute("href"))') == TRADE_PATHS
                assert page.locator('.hero-cta-row a[href="/invoice-generator/"]').count() == 1
                assert page.locator('.hero-cta-row a[href="/estimate-generator/"]').count() == 1
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), f'Overflow at {width}'
                page.wait_for_function('() => [...document.images].every(i => i.complete && i.naturalWidth > 0)')
                img_boxes = page.evaluate('''() => [...document.querySelectorAll('img')].map(img => {
                    const r = img.getBoundingClientRect();
                    return {
                        src: img.getAttribute('src'),
                        attrW: img.getAttribute('width'),
                        attrH: img.getAttribute('height'),
                        w: r.width,
                        h: r.height,
                        natW: img.naturalWidth,
                        natH: img.naturalHeight,
                        complete: img.complete,
                    };
                })''')
                assert len(img_boxes) >= 13, f'Expected >=13 homepage images at {width}, got {len(img_boxes)}'
                for box in img_boxes:
                    assert box['attrW'] and re.fullmatch(r'[1-9]\d*', box['attrW']), f'Missing width attr at {width}: {box}'
                    assert box['attrH'] and re.fullmatch(r'[1-9]\d*', box['attrH']), f'Missing height attr at {width}: {box}'
                    assert box['complete'] and box['natW'] > 0 and box['natH'] > 0, f'Unloaded image at {width}: {box}'
                    assert box['w'] > 0 and box['h'] > 0, f'Collapsed image box at {width}: {box}'
                    attr_ratio = int(box['attrW']) / int(box['attrH'])
                    rendered_ratio = box['w'] / box['h']
                    natural_ratio = box['natW'] / box['natH']
                    assert abs(attr_ratio - natural_ratio) < 0.01, f'Mismatched attribute aspect ratio at {width}: {box}'
                    assert abs(rendered_ratio - natural_ratio) < 0.02, f'Distorted image aspect ratio at {width}: {box}'
                # NIK-1004, 2026-12-09: shorter generated class names must retain the existing footer's appearance and tap targets.
                footer_styles = page.evaluate('''() => {
                    // Flex parents blockify inline-flex children; compare appearance independently of that computed display difference.
                    const properties = ['alignItems', 'minHeight', 'color', 'fontSize', 'fontWeight', 'lineHeight'];
                    const styles = element => Object.fromEntries(properties.map(key => [key, getComputedStyle(element)[key]]));
                    const generated = [...document.querySelectorAll('nav.more-tools a')];
                    return generated.map(element => {
                        const actual = styles(element), height = element.getBoundingClientRect().height;
                        const originalClass = element.className;
                        element.className = 'footer-link';
                        const expected = styles(element), expectedHeight = element.getBoundingClientRect().height;
                        element.className = originalClass;
                        return {href: element.getAttribute('href'), actual, expected, height, expectedHeight};
                    });
                }''')
                assert footer_styles, f'No generated homepage tool links at {width}'
                for link in footer_styles:
                    assert link['actual'] == link['expected'] and link['height'] == link['expectedHeight'], f'Footer style mismatch at {width}: {link}'
                    assert link['height'] >= 44, f'Footer tap target below 44px at {width}: {link}'
                if width == 1440:
                    for path in TRADE_PATHS + ['/invoice-generator/', '/estimate-generator/']:
                        response = page.request.get(base + path)
                        assert response.status == 200 and response.url == base + path, (path, response.status, response.url)
                    graph = page.locator('script[type="application/ld+json"]').evaluate_all('(els)=>els.flatMap(e=>JSON.parse(e.textContent)["@graph"]||[])')
                    org = next(node for node in graph if node.get('@type') == 'Organization')
                    assert org['@id'] == 'https://invoicesnap.work/#organization'
                    assert org['name'] == '731labs' and org['alternateName'] == 'InvoiceSnap'
                    assert org['sameAs'] == ['https://apps.apple.com/app/id6759242022']
                    software = next(node for node in graph if node.get('@type') == 'SoftwareApplication')
                    assert software['publisher'] == {'@id': org['@id']}
                    for index, shot in enumerate(shots):
                        page.locator(f'.gallery-tab[data-idx="{index}"]').click()
                        page.wait_for_function('(path)=>{const i=document.querySelector("#shotImg");return i.getAttribute("src")===path && i.complete && i.naturalWidth>0}', arg=shot['src'])
                        assert page.request.get(base + shot['src']).status == 200
                assert not errors, errors
                print(f'PASS homepage {width}px: links, no overflow, no script errors', flush=True)
                ctx.close()
            browser.close()
        print(f'PASS homepage {len(raw)} bytes; 6 canonical trades, 2 generators, organization publisher, 10 rendered WebPs')
    finally:
        if server:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    main()
