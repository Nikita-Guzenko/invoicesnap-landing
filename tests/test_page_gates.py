#!/usr/bin/env python3
"""NIK-862: verify rendered core metadata on the real 30-page build.

Usage: python3 build.py --check && python3 tests/test_page_gates.py [dist]
"""
import json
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
    pages = list(folder.rglob('index.html'))
    assert len(pages) == 30, f'Expected 30 pages, got {len(pages)}'
    subpages = 0
    for file in pages:
        tree = Page(file.read_text()).root
        all_nodes = list(nodes(tree))
        ga = [n for n in all_nodes if n['tag'] == 'script' and n['attrs'].get('src') == '/assets/ga.js']
        assert len(ga) == 1 and 'defer' in ga[0]['attrs'], f'{file}: analytics must defer once'
        graph = [json.loads(text(n)) for n in all_nodes if n['tag'] == 'script' and n['attrs'].get('type') == 'application/ld+json']
        schema = [item for data in graph for item in data.get('@graph', [data])]
        breadcrumb = [n for n in schema if n.get('@type') == 'BreadcrumbList']
        if not breadcrumb:
            continue
        subpages += 1
        nav = [n for n in all_nodes if n['tag'] == 'nav' and n['attrs'].get('aria-label') == 'Breadcrumb']
        assert len(nav) == 1 and {'breadcrumb', 'crumbs'} <= set(nav[0]['attrs'].get('class', '').split()), f'{file}: semantic breadcrumb nav missing'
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
        assert text(updated[0]).startswith('Updated: '), f'{file}: Updated label missing'
    assert subpages == 26, f'Expected 26 subpages, got {subpages}'
    print('PASS 30 deferred analytics tags; 26 semantic/schema breadcrumbs and Updated/dateModified pairs')


if __name__ == '__main__':
    check(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'dist')
