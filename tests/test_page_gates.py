#!/usr/bin/env python3
"""NIK-862 / NIK-870: verify rendered core metadata across every built page (all locales).

Usage: python3 build.py --check && python3 tests/test_page_gates.py [dist]
"""
import json
import re
from html.parser import HTMLParser
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent


class Page(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.root = {'tag': '', 'attrs': {}, 'children': []}
        self.stack.append(self.root)
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        node = {'tag': tag, 'attrs': dict(attrs), 'children': []}
        self.stack[-1]['children'].append(node)
        if tag not in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]['tag'] == tag:
                del self.stack[i:]
                break

    def handle_data(self, text):
        self.stack[-1]['children'].append(text)


def nodes(node):
    yield node
    for child in node['children']:
        if isinstance(child, dict):
            yield from nodes(child)


def text(node):
    return ''.join(text(x) if isinstance(x, dict) else x for x in node['children'])


def check(folder):
    locales = json.loads((ROOT / 'data/locales.json').read_text())
    pages = sorted(folder.rglob('index.html'))
    sitemap_files = sorted(folder.glob('sitemap-*.xml')) or [folder / 'sitemap.xml']
    sitemap_urls = [
        url
        for sm in sitemap_files
        for url in re.findall(r'<loc>(https://invoicesnap\.work[^<]*)</loc>', sm.read_text())
    ]
    assert len(pages) >= 30, f'Expected at least 30 pages, got {len(pages)}'
    assert len(pages) == len(sitemap_urls), f'Built pages ({len(pages)}) != sitemap URLs ({len(sitemap_urls)})'
    subpages = 0
    for file in pages:
        raw = file.read_text()
        tree = Page(raw).root
        all_nodes = list(nodes(tree))
        html_tag = next((n for n in all_nodes if n['tag'] == 'html'), None)
        lang = (html_tag['attrs'].get('lang') if html_tag else None) or 'en'
        ui = locales.get(lang, {}).get('ui') or {}
        expected_breadcrumb = ui.get('breadcrumb', 'Breadcrumb')
        expected_updated = ui.get('updated', 'Updated')

        ga = [n for n in all_nodes if n['tag'] == 'script' and n['attrs'].get('src') == '/assets/ga.js']
        assert len(ga) == 1 and 'defer' in ga[0]['attrs'], f'{file}: analytics must defer once'
        for img in (n for n in all_nodes if n['tag'] == 'img'):
            src = img['attrs'].get('src', '')
            assert not src.endswith('/assets/invoicesnap-icon.png'), (
                f'{file}: <img> must use /assets/invoicesnap-icon-128.png (or -64.png), not 1.1 MB master ({src})'
            )
        for link in (n for n in all_nodes if n['tag'] == 'link' and 'icon' in (n['attrs'].get('rel') or '').split()):
            href = link['attrs'].get('href', '')
            assert not href.endswith('/assets/invoicesnap-icon.png'), (
                f'{file}: <link rel="icon"> must use /assets/invoicesnap-icon-64.png, not 1.1 MB master ({href})'
            )
        graph = [json.loads(text(n)) for n in all_nodes if n['tag'] == 'script' and n['attrs'].get('type') == 'application/ld+json']
        schema = [item for data in graph for item in data.get('@graph', [data])]
        breadcrumb = [n for n in schema if n.get('@type') == 'BreadcrumbList']
        if not breadcrumb:
            continue
        subpages += 1
        nav = [n for n in all_nodes if n['tag'] == 'nav' and n['attrs'].get('aria-label') == expected_breadcrumb]
        assert len(nav) == 1 and {'breadcrumb', 'crumbs'} <= set(nav[0]['attrs'].get('class', '').split()), f'{file}: semantic breadcrumb nav missing ({expected_breadcrumb})'
        ol = [n for n in nav[0]['children'] if isinstance(n, dict) and n['tag'] == 'ol']
        assert len(ol) == 1, f'{file}: breadcrumb must contain ol'
        items = [n for n in ol[0]['children'] if isinstance(n, dict) and n['tag'] == 'li' and n['attrs'].get('aria-hidden') != 'true']
        expected = breadcrumb[0]['itemListElement']
        assert len(items) == len(expected), f'{file}: breadcrumb length mismatch'
        for item, entry in zip(items, expected):
            assert text(item).strip() == entry['name'], f'{file}: breadcrumb label mismatch'
            links = [n for n in nodes(item) if n['tag'] == 'a']
            if 'item' in entry:
                assert len(links) == 1 and 'https://invoicesnap.work' + links[0]['attrs']['href'] == entry['item'], f'{file}: breadcrumb link mismatch'
            else:
                assert not links and any(n['attrs'].get('aria-current') == 'page' for n in nodes(item)), f'{file}: current page missing'
        modified = [n['dateModified'] for n in schema if 'dateModified' in n]
        updated = [n for n in all_nodes if 'updated' in n['attrs'].get('class', '').split()]
        assert len(updated) == 1, f'{file}: Updated metadata missing'
        times = [n for n in nodes(updated[0]) if n['tag'] == 'time']
        assert len(times) == 1 and modified == [times[0]['attrs'].get('datetime')] and text(times[0]) == modified[0], f'{file}: Updated/dateModified mismatch'
        assert text(updated[0]).startswith(f'{expected_updated}: '), f'{file}: Updated label missing ({expected_updated})'
    for icon_name in ('invoicesnap-icon-128.png', 'invoicesnap-icon-64.png'):
        icon_file = folder / 'assets' / icon_name
        assert icon_file.is_file(), f'missing {icon_file}'
        assert icon_file.stat().st_size < 20_480, f'{icon_file} too large: {icon_file.stat().st_size} bytes'
    tool_css = (folder / 'assets' / 'tool.css').read_text()
    base_grid2 = re.search(r'\.grid2\s*\{[^}]*grid-template-columns\s*:\s*repeat\(2[^}]*align-items\s*:\s*end', tool_css)
    stack_grid2 = re.search(r'@media\s*\(\s*max-width\s*:\s*480px\s*\)\s*\{[^}]*\.grid2\s*\{[^}]*grid-template-columns\s*:\s*minmax\(0,\s*1fr\)', tool_css)
    assert base_grid2 and stack_grid2 and stack_grid2.start() > base_grid2.start(), (
        'tool.css must baseline-align .grid2 and stack to 1 column on <=480px phones AFTER the 2-col rule (NIK-924)'
    )
    mq900 = re.search(r'@media\s*\(\s*max-width\s*:\s*900px\s*\)\s*\{(.*?)\n@media', tool_css, re.S)
    assert mq900, 'tool.css @media(max-width:900px) block missing'
    mq900_body = mq900.group(1)
    assert re.search(r'\.btn\.sm\s*\{[^}]*min-height\s*:\s*44px', mq900_body), (
        'tool.css @media(max-width:900px) must set min-height:44px on .btn.sm (NIK-924)'
    )
    assert re.search(r'\.row\s+\.x\s*\{[^}]*width\s*:\s*44px[^}]*height\s*:\s*44px', mq900_body), (
        'tool.css @media(max-width:900px) must set 44x44px on .row .x (NIK-924)'
    )
    assert re.search(r'\.links\s+a\s*\{[^}]*min-height\s*:\s*44px', tool_css), (
        'tool.css must set min-height:44px on .links a (NIK-924)'
    )
    site_css = (folder / 'assets' / 'site.css').read_text()
    for sel in (r'\.brand', r'\.nav\s+a', r'\.site-footer\s+a'):
        assert re.search(rf'{sel}\s*\{{[^}}]*min-height\s*:\s*44px', site_css), (
            f'site.css must set min-height:44px on {sel} (NIK-924)'
        )
    mq374_h1 = re.search(
        r'@media\s*\(\s*max-width\s*:\s*374px\s*\)\s*\{[^}]*h1\s*\{[^}]*font-size\s*:\s*clamp\(',
        site_css,
    )
    assert mq374_h1, (
        'site.css must scale h1 under @media(max-width:374px) so /de/ Kostenvoranschläge fits unbroken at 320-374px'
    )
    base_h1 = re.search(r'(?:^|[}\s])h1\s*\{([^}]*)\}', site_css[:mq374_h1.start()])
    assert base_h1 and re.search(r'overflow-wrap\s*:\s*break-word', base_h1.group(1)), (
        'site.css base h1 (before @media max-width:374px) must set overflow-wrap:break-word for narrow phones'
    )
    assert not re.search(r'hyphens\s*:\s*auto', base_h1.group(1)), (
        'site.css base h1 must not set unconditional hyphens:auto (causes mid-word breaks on 390px/1440px Safari/Firefox)'
    )
    assert subpages >= 26, f'Expected at least 26 subpages, got {subpages}'
    print(f'PASS {len(pages)} deferred analytics tags + lean icon checks; {subpages} semantic/schema breadcrumbs and Updated/dateModified pairs')


if __name__ == '__main__':
    check(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'dist')
