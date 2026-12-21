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
VISIBLE_SKIP = {'script', 'style', 'template', 'noscript', 'head'}
PLACEHOLDER_RE = re.compile(
    r'\{\{[^}]{1,40}\}\}|lorem\s+ipsum|\b(?:tbd|todo)\b|\[(?:phone|city|company|email|телефон|город)\]', re.I
)
QUESTION_START_RE = re.compile(
    r'^(?:как|что|сколько|почему|зачем|где|когда|можно|какой|какая|какие|каков|чем|нужно|'
    r'how|what|why|where|when|which|can|do|does|is|are|should)\b', re.I
)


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


def _is_hidden_node(node):
    if node['tag'] in VISIBLE_SKIP:
        return True
    attrs = node['attrs']
    if 'hidden' in attrs or (attrs.get('aria-hidden') or '').lower() == 'true':
        return True
    style = attrs.get('style') or ''
    return bool(re.search(r'display\s*:\s*none|visibility\s*:\s*hidden', style, re.I))


def visible_nodes(node):
    if _is_hidden_node(node):
        return
    yield node
    for child in node['children']:
        if isinstance(child, dict):
            yield from visible_nodes(child)


def visible_text(node):
    if _is_hidden_node(node):
        return ''
    return ''.join(visible_text(x) if isinstance(x, dict) else x for x in node['children'])


def visible_segments(node):
    if _is_hidden_node(node):
        return
    for child in node['children']:
        if isinstance(child, dict):
            yield from visible_segments(child)
        else:
            chunk = ' '.join(child.split())
            if chunk:
                yield chunk


def is_question_heading(heading_text):
    clean = ' '.join(heading_text.split())
    return clean.endswith('?') or bool(QUESTION_START_RE.match(clean))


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
        heads = [n for n in all_nodes if n['tag'] == 'head']
        assert len(heads) == 1, f'{file}: expected exactly one <head>'
        head_nodes = list(nodes(heads[0]))
        head_ids = {id(n) for n in head_nodes}
        assert id(ga[0]) in head_ids, f'{file}: deferred /assets/ga.js loader must sit inside <head>'
        assert ga[0]['attrs'].get('data-gtag-src') == 'https://www.googletagmanager.com/gtag/js?id=G-X4TCVJMVEP', (
            f'{file}: <script src="/assets/ga.js"> missing configured GA4 stream G-X4TCVJMVEP (NIK-1050)'
        )
        footers = [n for n in all_nodes if n['tag'] == 'footer']
        assert len(footers) == 1, f'{file}: expected exactly one <footer>'
        footer_mailtos = [
            n for n in nodes(footers[0])
            if n['tag'] == 'a'
            and n['attrs'].get('href') == 'mailto:support@invoicesnap.work'
            and text(n).strip() == 'support@invoicesnap.work'
        ]
        assert footer_mailtos, f'{file}: <footer> missing visible mailto:support@invoicesnap.work link (NIK-1050)'
        titles = [n for n in head_nodes if n['tag'] == 'title']
        assert len(titles) == 1 and text(titles[0]).strip(), f'{file}: non-empty <title> in <head> required'
        page_title = text(titles[0]).strip()
        canonical_links = [n for n in head_nodes if n['tag'] == 'link' and n['attrs'].get('rel') == 'canonical']
        assert len(canonical_links) == 1, f'{file}: single canonical link in <head> required'
        canonical_url = (canonical_links[0]['attrs'].get('href') or '').strip()
        assert canonical_url, f'{file}: non-empty canonical href required'
        outside_canonical = [
            n for n in all_nodes
            if id(n) not in head_ids and n['tag'] == 'link' and n['attrs'].get('rel') == 'canonical'
        ]
        assert not outside_canonical, f'{file}: canonical link outside <head>'
        outside_social = [
            n for n in all_nodes
            if id(n) not in head_ids and n['tag'] == 'meta' and (
                (n['attrs'].get('property') or '').startswith('og:')
                or (n['attrs'].get('name') or '').startswith('twitter:')
            )
        ]
        assert not outside_social, f'{file}: social meta tag outside <head>'
        prop_counts = {}
        prop_values = {}
        name_counts = {}
        name_values = {}
        for m in (n for n in head_nodes if n['tag'] == 'meta'):
            prop = (m['attrs'].get('property') or '').strip()
            name = (m['attrs'].get('name') or '').strip()
            assert not (prop and name), f'{file}: <meta> must not set both property={prop!r} and name={name!r}'
            content = (m['attrs'].get('content') or '').strip()
            if prop:
                if prop != 'og:locale:alternate':
                    prop_counts[prop] = prop_counts.get(prop, 0) + 1
                    prop_values[prop] = content
            elif name:
                name_counts[name] = name_counts.get(name, 0) + 1
                name_values[name] = content
        dup_props = {k: v for k, v in prop_counts.items() if v > 1}
        dup_names = {k: v for k, v in name_counts.items() if v > 1}
        assert not dup_props, f'{file}: duplicate <meta property> tags {dup_props}'
        assert not dup_names, f'{file}: duplicate <meta name> tags {dup_names}'
        assert not any(k.startswith('og:') for k in name_counts), f'{file}: og:* tag must use property, not name'
        assert not any(k.startswith('twitter:') for k in prop_counts), f'{file}: twitter:* tag must use name, not property'
        for required_og in ('og:type', 'og:site_name', 'og:url', 'og:title', 'og:description'):
            assert prop_values.get(required_og), f'{file}: missing non-empty <meta property="{required_og}">'
        for required_tw in ('twitter:card', 'twitter:title', 'twitter:description'):
            assert name_values.get(required_tw), f'{file}: missing non-empty <meta name="{required_tw}">'
        assert prop_values['og:type'] == 'website', f'{file}: unexpected og:type {prop_values["og:type"]!r}'
        assert prop_values['og:site_name'] == 'InvoiceSnap', f'{file}: unexpected og:site_name {prop_values["og:site_name"]!r}'
        assert prop_values['og:url'] == canonical_url, f'{file}: og:url ({prop_values["og:url"]}) != canonical ({canonical_url})'
        assert prop_values['og:title'] == page_title, f'{file}: og:title ({prop_values["og:title"]!r}) != <title> ({page_title!r})'
        assert name_values['twitter:card'] == 'summary', f'{file}: unexpected twitter:card {name_values["twitter:card"]!r}'
        assert name_values['twitter:title'] == page_title, f'{file}: twitter:title ({name_values["twitter:title"]!r}) != <title> ({page_title!r})'
        assert name_values['twitter:description'] == prop_values['og:description'], (
            f'{file}: twitter:description != og:description'
        )
        if file != folder / 'index.html':
            assert prop_values['og:description'] == name_values.get('description', ''), (
                f'{file}: og:description != meta[name="description"]'
            )
        meta_desc = name_values.get('description', '')
        assert 15 <= len(page_title) <= 95, (
            f'{file}: <title> length {len(page_title)} outside 15..95 ({page_title!r}) (NIK-1051)'
        )
        assert 40 <= len(meta_desc) <= 240, (
            f'{file}: meta description length {len(meta_desc)} outside 40..240 (NIK-1051)'
        )
        vis_body = ' '.join(visible_segments(tree))
        for field_name, field_val in (('title', page_title), ('meta description', meta_desc), ('visible body', vis_body)):
            ph_match = PLACEHOLDER_RE.search(field_val)
            assert not ph_match, f'{file}: unreplaced placeholder {ph_match.group(0)!r} in {field_name} (NIK-1051)'
        vis_list = list(visible_nodes(tree))
        q_headings = []
        for idx, vnode in enumerate(vis_list):
            if vnode['tag'] in {'h2', 'h3', 'h4', 'h5', 'h6'}:
                htxt = ' '.join(visible_text(vnode).split())
                if htxt and is_question_heading(htxt):
                    q_headings.append((idx, vnode, htxt))
        assert q_headings, f'{file}: missing visible buyer-question H2-H6 heading (NIK-1051)'
        for idx, hnode, htxt in q_headings:
            desc_ids = {id(d) for d in visible_nodes(hnode)}
            ans_txt = ''
            for sib in vis_list[idx + 1:]:
                if id(sib) in desc_ids:
                    continue
                if sib['tag'] in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
                    break
                if sib['tag'] in {'p', 'li', 'div', 'dd', 'span'}:
                    candidate = ' '.join(visible_text(sib).split())
                    has_nested = any(d is not sib and d['tag'] in {'p', 'div', 'li'} for d in visible_nodes(sib))
                    if candidate and not has_nested:
                        ans_txt = candidate
                        break
            ans_words = len(ans_txt.split())
            assert 12 <= ans_words <= 120, (
                f'{file}: question heading {htxt!r} has {ans_words}-word answer outside 12..120 (NIK-1051)'
            )
        for img in (n for n in all_nodes if n['tag'] == 'img'):
            src = img['attrs'].get('src', '')
            assert not src.endswith('/assets/invoicesnap-icon.png'), (
                f'{file}: <img> must use /assets/invoicesnap-icon-128.png (or -64.png), not 1.1 MB master ({src})'
            )
            w = (img['attrs'].get('width') or '').strip()
            h = (img['attrs'].get('height') or '').strip()
            assert re.fullmatch(r'[1-9]\d*', w) and re.fullmatch(r'[1-9]\d*', h), (
                f'{file}: <img> missing explicit positive integer width/height ({src}: width={w!r}, height={h!r})'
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
        # NIK-960: FAQ answers are escaped as plain text; raw HTML tags inside #faq text indicate a broken markup escape.
        for faq_sec in (n for n in all_nodes if n['tag'] == 'section' and n['attrs'].get('id') == 'faq'):
            faq_text = text(faq_sec)
            assert not re.search(r'</?[a-z][^>]*>', faq_text, re.I), f'{file}: raw HTML tag rendered in #faq text'
    terms_file = folder / 'terms' / 'index.html'
    if terms_file.is_file():
        terms_mains = [n for n in nodes(Page(terms_file.read_text()).root) if n['tag'] == 'main']
        assert terms_mains and any(
            n['tag'] == 'a' and (n['attrs'].get('href') or '').startswith('mailto:support@invoicesnap.work')
            for n in nodes(terms_mains[0])
        ), f'{terms_file}: <main> missing mailto:support@invoicesnap.work contact link (NIK-1051 S04.c04)'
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
    sys.path.insert(0, str(ROOT))
    import gate as tool_gate
    core_floors = {
        'invoice-generator': (1400, 832),
        'invoice-template': (1800, 1137),
        'receipt-generator': (1350, 600),
        'invoice-template/proforma': (2000, 1250),
        'invoice-template/canva': (1400, 800),
        'invoice-template/google-docs': (1500, 900),
        'invoice-template/excel': (1800, 1100),
        'invoice-template/word': (1700, 1200),
        'invoice-template/pdf': (1500, 1000),
        'invoice-template/google-sheets': (1500, 1000),
        'receipt-template/word': (1550, 1100),
        'guides/field-service-management-software': (3175, 2500),
        'guides/what-is-an-invoice': (1800, 1400),
        'for/free-billing-software': (1800, 1400),
        'compare/invoicesnap-vs-quickbooks': (2000, 1850),
        'compare/invoicesnap-vs-housecall-pro': (1300, 850),
        'compare/invoicesnap-vs-invoice-simple': (1300, 850),
        'compare/invoicesnap-vs-freshbooks': (1600, 1150),
        'compare/invoicesnap-vs-wave': (1650, 1200),
        'compare/invoicesnap-vs-zoho-invoice': (1650, 1200),
    }
    compare_slugs = (
        'compare/invoicesnap-vs-quickbooks',
        'compare/invoicesnap-vs-housecall-pro',
        'compare/invoicesnap-vs-invoice-simple',
        'compare/invoicesnap-vs-freshbooks',
        'compare/invoicesnap-vs-wave',
        'compare/invoicesnap-vs-zoho-invoice',
    )
    qb_non_discover = (folder / 'compare/invoicesnap-vs-quickbooks/index.html').read_text(encoding='utf-8').split('<nav id="more-tools"', 1)[0]
    for cmp_slug in compare_slugs[1:]:
        cmp_non_discover = (folder / cmp_slug / 'index.html').read_text(encoding='utf-8').split('<nav id="more-tools"', 1)[0]
        assert 'href="/compare/invoicesnap-vs-quickbooks/"' in cmp_non_discover, (
            f'{cmp_slug} missing reciprocal link to /compare/invoicesnap-vs-quickbooks/ outside #more-tools (NIK-1049)'
        )
        assert f'href="/{cmp_slug}/"' in qb_non_discover, (
            f'compare/invoicesnap-vs-quickbooks missing reciprocal link to /{cmp_slug}/ outside #more-tools (NIK-1049)'
        )
    hub_raw = (folder / 'invoice-template' / 'index.html').read_text(encoding='utf-8')
    for fmt_href in (
        '/invoice-template/canva/',
        '/invoice-template/google-docs/',
        '/invoice-template/excel/',
        '/invoice-template/word/',
        '/invoice-template/pdf/',
        '/invoice-template/google-sheets/',
    ):
        assert f'href="{fmt_href}"' in hub_raw, f'invoice-template hub missing link to {fmt_href} (NIK-1047)'
    for rel_slug, (min_words, min_unique) in core_floors.items():
        core_file = folder / rel_slug / 'index.html'
        assert core_file.is_file(), f'missing core page {core_file}'
        core_raw = core_file.read_text(encoding='utf-8')
        core_tree = Page(core_raw).root
        core_nodes = list(nodes(core_tree))
        mains = [n for n in core_nodes if n['tag'] == 'main']
        assert len(mains) == 1, f'{core_file}: expected one <main>'
        words = sum(1 for tok in text(mains[0]).split() if any(ch.isalnum() for ch in tok))
        assert words >= min_words, f'{core_file}: <main> has {words} words, expected >= {min_words} (NIK-1046)'
        uniq_words = len(re.findall(r'[\w$%.,/-]+', ' '.join(tool_gate.parse(core_raw).unique)))
        assert uniq_words >= min_unique, f'{core_file}: unique words={uniq_words}, expected >= {min_unique} (NIK-1046)'
        faq_secs = [n for n in core_nodes if n['tag'] == 'section' and n['attrs'].get('id') == 'faq']
        assert len(faq_secs) == 1, f'{core_file}: missing visible #faq section (NIK-1046)'
        data_tables = [n for n in core_nodes if n['tag'] == 'table' and 'data' in (n['attrs'].get('class') or '').split()]
        assert data_tables, f'{core_file}: missing structured <table class="data"> block (NIK-1046)'
        core_graph = [json.loads(text(n)) for n in core_nodes if n['tag'] == 'script' and n['attrs'].get('type') == 'application/ld+json']
        core_schema = [item for data in core_graph for item in data.get('@graph', [data])]
        min_faqs = 7 if rel_slug == 'compare/invoicesnap-vs-quickbooks' else (6 if rel_slug in compare_slugs else 5)
        faq_ld = [n for n in core_schema if n.get('@type') == 'FAQPage' and len(n.get('mainEntity') or []) >= min_faqs]
        assert len(faq_ld) == 1, f'{core_file}: missing FAQPage JSON-LD with >={min_faqs} Q&A items (NIK-1046/NIK-1049)'
    print(f'PASS {len(pages)} deferred analytics + social meta parity + lean icon + img dimension + {len(core_floors)} core/format/guide/compare FAQ/word gates; {subpages} semantic/schema breadcrumbs and Updated/dateModified pairs')


def test_built_page_gates():
    check(ROOT / 'dist')


def test_core_faq_missing_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    hub = tmp_path / 'dist' / 'invoice-template' / 'index.html'
    poisoned = hub.read_text(encoding='utf-8').replace('"@type": "FAQPage"', '"@type": "Thing"', 1)
    assert poisoned != hub.read_text(encoding='utf-8')
    hub.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing FAQPage JSON-LD' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when FAQPage JSON-LD is missing on a core URL')


def test_img_missing_dimensions_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    home = tmp_path / 'dist' / 'index.html'
    poisoned = home.read_text(encoding='utf-8').replace('width="540" height="1170"', '', 1)
    assert poisoned != home.read_text(encoding='utf-8')
    home.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing explicit positive integer width/height' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when an <img> lacks width/height')


def test_missing_ga4_stream_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    sample = tmp_path / 'dist' / 'invoice-template' / 'index.html'
    original = sample.read_text(encoding='utf-8')
    poisoned = original.replace(' data-gtag-src="https://www.googletagmanager.com/gtag/js?id=G-X4TCVJMVEP"', '', 1)
    assert poisoned != original
    sample.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing configured GA4 stream G-X4TCVJMVEP' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when a built page lacks G-X4TCVJMVEP in <head>')


def test_missing_footer_mailto_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    sample = tmp_path / 'dist' / 'vi' / 'index.html'
    original = sample.read_text(encoding='utf-8')
    poisoned = original.replace('<a href="mailto:support@invoicesnap.work">support@invoicesnap.work</a>', '', 1)
    assert poisoned != original
    sample.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing visible mailto:support@invoicesnap.work link' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when a built page lacks footer mailto:support@invoicesnap.work')


def test_missing_format_hub_link_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    hub = tmp_path / 'dist' / 'invoice-template' / 'index.html'
    original = hub.read_text(encoding='utf-8')
    poisoned = original.replace('href="/invoice-template/canva/"', 'href="/invoice-template/"')
    assert poisoned != original
    hub.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'invoice-template hub missing link to /invoice-template/canva/' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when /invoice-template/ drops a format template link')


def test_nik1048_guide_word_floor_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    fsm = tmp_path / 'dist' / 'guides' / 'field-service-management-software' / 'index.html'
    original = fsm.read_text(encoding='utf-8')
    poisoned = re.sub(r'<div class="answer">.*?</div><section id="faq"', '<div class="answer"><p>Short stub.</p></div><section id="faq"', original, count=1, flags=re.S)
    assert poisoned != original
    fsm.write_text(poisoned, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'words, expected >= 3175' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when /guides/field-service-management-software/ falls below 3175 words')


def test_missing_quickbooks_compare_link_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    cmp_file = tmp_path / 'dist' / 'compare' / 'invoicesnap-vs-freshbooks' / 'index.html'
    original = cmp_file.read_text(encoding='utf-8')
    head, sep, tail = original.partition('<nav id="more-tools"')
    assert sep, 'Expected #more-tools nav on English compare page'
    # Leave an injected QuickBooks link inside #more-tools while stripping non-shared body/related links: must still fail closed.
    poisoned_head = head.replace('href="/compare/invoicesnap-vs-quickbooks/"', 'href="/compare/invoicesnap-vs-wave/"')
    assert poisoned_head != head
    injected_tail = tail.replace('</ul>', '<li><a href="/compare/invoicesnap-vs-quickbooks/">QuickBooks</a></li></ul>', 1)
    cmp_file.write_text(poisoned_head + sep + injected_tail, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing reciprocal link to /compare/invoicesnap-vs-quickbooks/ outside #more-tools' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when a rival compare page only links QuickBooks inside #more-tools')
    cmp_file.write_text(original, encoding='utf-8')
    qb_file = tmp_path / 'dist' / 'compare' / 'invoicesnap-vs-quickbooks' / 'index.html'
    qb_orig = qb_file.read_text(encoding='utf-8')
    q_head, q_sep, q_tail = qb_orig.partition('<nav id="more-tools"')
    qb_file.write_text(q_head.replace('href="/compare/invoicesnap-vs-invoice-simple/"', 'href="/invoice-generator/"') + q_sep + q_tail, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'compare/invoicesnap-vs-quickbooks missing reciprocal link to /compare/invoicesnap-vs-invoice-simple/ outside #more-tools' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when QuickBooks compare page drops a rival link outside #more-tools')
    qb_file.write_text(re.sub(r'<div class="answer">.*?</div><section id="faq"', '<div class="answer"><p>Short stub.</p></div><section id="faq"', qb_orig, count=1, flags=re.S), encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'words, expected >= 2000' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when /compare/invoicesnap-vs-quickbooks/ falls below word floor')


def test_nik1051_meta_and_placeholder_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    ko_page = tmp_path / 'dist' / 'ko' / 'estimate-template' / 'plumbing' / 'index.html'
    ko_orig = ko_page.read_text(encoding='utf-8')
    short_desc = '배관 공사 견적서를 작성하세요.'
    poisoned_ko = re.sub(
        r'(<meta name="description" content=")[^"]*(")',
        rf'\g<1>{short_desc}\2',
        ko_orig,
    )
    poisoned_ko = re.sub(
        r'(<meta property="og:description" content=")[^"]*(")',
        rf'\g<1>{short_desc}\2',
        poisoned_ko,
    )
    poisoned_ko = re.sub(
        r'(<meta name="twitter:description" content=")[^"]*(")',
        rf'\g<1>{short_desc}\2',
        poisoned_ko,
    )
    assert poisoned_ko != ko_orig
    ko_page.write_text(poisoned_ko, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'meta description length' in str(exc) and 'outside 40..240' in str(exc)
    else:
        raise AssertionError('Expected check() to fail on < 40-char meta description')
    ko_page.write_text(ko_orig, encoding='utf-8')

    es_page = tmp_path / 'dist' / 'es' / 'invoice-generator' / 'index.html'
    es_orig = es_page.read_text(encoding='utf-8')
    poisoned_es = es_orig.replace('Importe total', 'Todo', 1)
    assert poisoned_es != es_orig
    es_page.write_text(poisoned_es, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert "unreplaced placeholder 'Todo'" in str(exc)
    else:
        raise AssertionError('Expected check() to fail when Spanish form exposes raw "Todo" token')
    es_page.write_text(es_orig, encoding='utf-8')

    zhs_page = tmp_path / 'dist' / 'zh-hans' / 'invoice-generator' / 'index.html'
    zhs_orig = zhs_page.read_text(encoding='utf-8')
    short_title = '免费发票生成器'
    poisoned_zhs = re.sub(r'<title>[^<]*</title>', f'<title>{short_title}</title>', zhs_orig)
    poisoned_zhs = re.sub(r'(<meta property="og:title" content=")[^"]*(")', rf'\g<1>{short_title}\2', poisoned_zhs)
    poisoned_zhs = re.sub(r'(<meta name="twitter:title" content=")[^"]*(")', rf'\g<1>{short_title}\2', poisoned_zhs)
    assert poisoned_zhs != zhs_orig
    zhs_page.write_text(poisoned_zhs, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert '<title> length' in str(exc) and 'outside 15..95' in str(exc)
    else:
        raise AssertionError('Expected check() to fail on < 15-char <title>')
    zhs_page.write_text(zhs_orig, encoding='utf-8')

    terms_page = tmp_path / 'dist' / 'terms' / 'index.html'
    terms_orig = terms_page.read_text(encoding='utf-8')
    poisoned_terms = terms_orig.replace('href="mailto:support@invoicesnap.work"', 'href="/support/"', 1)
    assert poisoned_terms != terms_orig
    terms_page.write_text(poisoned_terms, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert '<main> missing mailto:support@invoicesnap.work contact link' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when /terms/ <main> drops mailto:support@invoicesnap.work')


def test_nik1051_question_and_answer_first_rejected(tmp_path):
    import shutil
    shutil.copytree(ROOT / 'dist', tmp_path / 'dist')
    zh_page = tmp_path / 'dist' / 'zh-hant' / 'estimate-generator' / 'index.html'
    zh_orig = zh_page.read_text(encoding='utf-8')
    poisoned_zh = zh_orig.replace('InvoiceSnap App 還能做什麼?', 'InvoiceSnap App 還能做什麼', 1)
    assert poisoned_zh != zh_orig
    zh_page.write_text(poisoned_zh, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'missing visible buyer-question H2-H6 heading' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when a page has zero detected buyer-question headings')
    zh_page.write_text(zh_orig, encoding='utf-8')

    bk_page = tmp_path / 'dist' / 'compare' / 'invoicesnap-vs-bookipi' / 'index.html'
    bk_orig = bk_page.read_text(encoding='utf-8')
    poisoned_bk = bk_orig.replace(
        '<h2>What are the limits of this page?</h2><p>Before you choose or pay for a plan, open bookipi.com to check the current plan details, limits and terms.</p>',
        '<h2>What are the limits of this page?</h2><p>Check bookipi.com before paying.</p>',
        1,
    )
    assert poisoned_bk != bk_orig
    bk_page.write_text(poisoned_bk, encoding='utf-8')
    try:
        check(tmp_path / 'dist')
    except AssertionError as exc:
        assert 'What are the limits of this page?' in str(exc) and 'outside 12..120' in str(exc)
    else:
        raise AssertionError('Expected check() to fail when a question heading is followed by a < 12-word answer')


if __name__ == '__main__':
    import tempfile
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'dist'
    check(target)
    if target.resolve() == (ROOT / 'dist').resolve():
        cache_dir = Path.home() / '.cache'
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache_dir, prefix='nik-1050-poison-') as td:
            base = Path(td)
            test_core_faq_missing_rejected(base / 'faq')
            test_img_missing_dimensions_rejected(base / 'img')
            test_missing_ga4_stream_rejected(base / 'ga4')
            test_missing_footer_mailto_rejected(base / 'mailto')
            test_missing_format_hub_link_rejected(base / 'fmt')
            test_nik1048_guide_word_floor_rejected(base / 'nik1048')
            test_missing_quickbooks_compare_link_rejected(base / 'qb')
            test_nik1051_meta_and_placeholder_rejected(base / 'nik1051_meta')
            test_nik1051_question_and_answer_first_rejected(base / 'nik1051_qa')
            print('PASS poison controls: missing core FAQPage, missing img width/height, missing GA4 stream, missing footer mailto, missing format hub link, NIK-1048 word floor truncation, missing QuickBooks compare link, NIK-1051 short meta/Todo placeholder, and NIK-1051 missing question/short answer rejected')
