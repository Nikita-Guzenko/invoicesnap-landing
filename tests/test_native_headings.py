#!/usr/bin/env python3
"""NIK-864: render actual native field tables; this does not certify legal release gates."""
from html.parser import HTMLParser
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build
import tool_pages


class RequiredHeading(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.section = False
        self.capture = False
        self.done = False
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag == 'section' and dict(attrs).get('id') == 'must-include':
            self.section = True
        if self.section and tag == 'th' and not self.done:
            self.capture = True

    def handle_data(self, data):
        if self.capture:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag == 'th' and self.capture:
            self.capture = False
            self.done = True
        if tag == 'section':
            self.section = False


class NativeTradeHeading(unittest.TestCase):
    def test_actual_eight_native_trade_tables_have_scalar_headings(self):
        site = build.Site(ROOT / 'data', Path.home() / '.cache/nik-864-heading-unused', '2026-12-05', True)
        site.tools = tool_pages.Context(ROOT / 'data')
        site.tool_default_law = 'en-US'
        seen = set()
        for page in site.tools.pages:
            tag = page.get('locale', 'en')
            if tag == 'en' or not page.get('type', '').startswith('trade_'):
                continue
            with self.subTest(locale=tag):
                parser = RequiredHeading()
                raw = site.render_tool(page, site.origin + site.tools.url_path(page), False)
                parser.feed(raw)
                self.assertEqual(''.join(parser.text), page['must_show'].get('field_label') or page['must_show']['heading'])
                self.assertNotIn('{&#x27;bizName&#x27;', raw)
                seen.add(tag)
        # Waves 1–4 (NIK-864..NIK-867): every native trade page across all 38 non-US locales renders a scalar heading.
        self.assertEqual(seen, {'de', 'fr', 'es', 'it', 'nl', 'en-GB', 'en-AU', 'en-CA',
                                'pt-BR', 'pt-PT', 'es-MX', 'fr-CA', 'ja', 'ko', 'zh-Hans', 'zh-Hant',
                                'pl', 'tr', 'ar', 'he', 'sv', 'nb', 'da', 'fi', 'cs', 'hu', 'ro',
                                'hi', 'id', 'ms', 'th', 'vi', 'el', 'ru', 'uk', 'sk', 'hr', 'ca'})


if __name__ == '__main__':
    unittest.main()
