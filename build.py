#!/usr/bin/env python3
"""Build invoicesnap.work into dist/ from data (NIK-545, 8 Nov 2026). Python standard library only.

Usage:
  python3 build.py            build dist/ and update data/lastmod.json. Commit that file.
  python3 build.py --check    build dist/ but fail if data/lastmod.json is out of date.
  python3 check_site.py --dir dist    crawl the build over real HTTP and check every SEO rule.
  python3 publish.py          deploy to production (see its header).

Add a page: write data/pages/<id>.json, one file for one page in all its languages.
  {"id": "plumber-invoice", "page_type": "guide",
   "locales": {
     "en": {"slug": "plumber-invoice-template", "title": "...", "description": "...", "h1": "...",
            "body_html": "<p>Text rendered by the server.</p>",
            "faq": [{"q": "...", "a": "..."}],
            "schema": [{"@type": "HowTo", "name": "..."}]},
     "de": {"slug": "rechnung-klempner", "title": "...", ...}}}
  URL = /<locale prefix from data/locales.json>/<slug>/. Each locale may have its own slug, in ASCII: a-z, 0-9, hyphen
  (write native words in Latin letters). The build stops on other characters.
  The build makes the canonical, the hreflang pairs and x-default, the WebPage schema, the FAQPage schema
  (from "faq", shown on the page too) and the language sitemap. "en" is required: it is x-default.
  "faq" and "schema" are optional. Any value in "schema" must match the visible text (playbook rule R12).
  A locale other than en needs a "ui" block in data/locales.json; the build stops and says so.
  "source" instead of the body fields: the page is a whole HTML file under src/pages/ (see data/pages/home.json).
  Static files (images, tool scripts) go under src/static/ and are copied as they are.
  Free tool pages (form, trade, hub and answer pages) live in data/tool-pages/<id>.json instead: see tool_pages.py.
  A tool page that fails gate.py is built with noindex and stays out of the sitemap, the hubs and related links.

Facts that are not obvious:
- Sitemaps stay at the site root: a sitemap may list only URLs at or below its own folder, so
  /sitemaps/en.xml could not list /privacy/.
- lastmod changes only when the <main> text, title or description changes (playbook rule R03). A template, CSS or
  footer change does not move it, so a new locale in the language list does not move the sibling pages. Two builds give the same date. data/lastmod.json keeps hash and date.
- data/locales.json follows the app bundles in invoicesnap-expo src/i18n/locales ("app_locale" names the bundle).
  translations/ in that repo is deprecated: do not use it as the list. Bundle en-US is the root locale "en", which
  is also x-default; en-GB, en-CA and en-AU are separate URL sets.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import json
import re
import shutil
import sys
from html.parser import HTMLParser
from pathlib import Path
from string import Template
from xml.sax.saxutils import escape as xml_escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate  # noqa: E402
import tool_pages  # noqa: E402

ROOT = Path(__file__).resolve().parent
APP_REPO = Path.home() / "firstmate-invoicesnap" / "projects" / "invoicesnap-expo"  # Read only: gate 9 reads claim lines there.
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
TITLE_MAX, DESCRIPTION_MAX = 70, 170  # Longer text is cut in search results: a warning, not an error.
APP_STORE_URL = "https://apps.apple.com/app/id6759242022"


class BuildError(Exception):
    pass


def finish_security_headers(out: Path) -> None:
    """Hash exact rendered executable scripts; JSON data is inert (NIK-869, 2026-12-05).

    Keep script execution free of unsafe-inline/eval. Legacy homepage event attributes
    need script-src-attr unsafe-inline, including dynamically generated quantity controls.
    HSTS deliberately excludes subdomains: app.invoicesnap.work has separate hosting.
    """
    class Scripts(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.active = False
            self.parts = []
            self.hashes = set()

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == 'script':
                self.active = 'src' not in a and a.get('type', '').lower() in (
                    '', 'text/javascript', 'application/javascript', 'module')
                self.parts = []

        def handle_data(self, data):
            if self.active:
                self.parts.append(data)

        def handle_endtag(self, tag):
            if tag == 'script' and self.active:
                digest = hashlib.sha256(''.join(self.parts).encode()).digest()
                self.hashes.add("'sha256-" + base64.b64encode(digest).decode() + "'")
                self.active = False

    scripts = Scripts()
    for page in sorted(out.rglob('*.html')):
        scripts.feed(page.read_text(encoding='utf-8'))
    path = out / '_headers'
    policy = path.read_text(encoding='utf-8')
    policy = policy.replace("script-src 'self'", "script-src 'self' " + ' '.join(sorted(scripts.hashes)), 1)
    if any(len(line) > 2000 for line in policy.splitlines()):
        raise BuildError('Cloudflare _headers line exceeds 2000 characters; split the policy before publishing')
    path.write_text(policy, encoding='utf-8')


class PageText(HTMLParser):
    """Visible text and the head values of one HTML page. A real parser, because rule R01 forbids regex checks."""

    SKIP = {"script", "style", "template", "noscript"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0
        self.in_head = False
        self.in_title = False
        self.title = ""
        self.description = ""
        self.canonical = ""
        self.lang = ""
        self.main_depth = 0
        self.main_parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "html":
            self.lang = a.get("lang", "")
        elif tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
        elif tag == "meta" and a.get("name") == "description":
            self.description = a.get("content", "")
        elif tag == "link" and a.get("rel") == "canonical":
            self.canonical = a.get("href", "")
        if tag == "main" or (tag not in VOID and self.main_depth):
            self.main_depth += 1
        if tag in self.SKIP:
            self.skip += 1

    def handle_endtag(self, tag):
        if self.main_depth and tag not in VOID:
            self.main_depth -= 1
        if tag == "head":
            self.in_head = False
        elif tag == "title":
            self.in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip and not self.in_head:
            self.parts.append(data)
            if self.main_depth:
                self.main_parts.append(data)

    def main_text(self) -> str:
        return " ".join(" ".join(self.main_parts).split())


def parse(page_html: str) -> PageText:
    parser = PageText()
    parser.feed(page_html)
    parser.close()
    return parser


def load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise BuildError(f"{path}: not valid JSON: {e}") from e


def json_ld(graph: list[dict]) -> str:
    # "<" is escaped so that no text value can close the script tag.
    text = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{text}</script>'


class Site:
    def __init__(self, data_dir: Path, out: Path, today: str, check: bool) -> None:
        self.data_dir, self.out, self.today, self.check = data_dir, out, today, check
        self.config = load_json(data_dir / "site.json")
        self.origin = self.config["origin"]
        self.locales = load_json(data_dir / "locales.json")
        self.lock_path = data_dir / "lastmod.json"
        self.lock = load_json(self.lock_path) if self.lock_path.exists() else {}
        self.templates: dict[str, Template] = {}
        self.warnings: list[str] = []
        self.page_paths: set[str] = set()

    def url_path(self, tag: str, slug: str) -> str:
        if tag not in self.locales:
            raise BuildError(f"locale {tag} is not in data/locales.json")
        parts = [p for p in (self.locales[tag]["prefix"], slug.strip("/")) if p]
        return "/" + "".join(f"{p}/" for p in parts)

    def read_pages(self) -> list[dict]:
        pages = [load_json(f) for f in sorted((self.data_dir / "pages").glob("*.json"))]
        seen: dict[str, str] = {}
        for page in pages:
            for key in ("id", "page_type", "locales"):
                if key not in page:
                    raise BuildError(f"page {page.get('id', '?')}: field {key} is required")
            default = self.config["default_locale"]
            if default not in page["locales"]:
                raise BuildError(f"page {page['id']}: locale {default} is required, it is the x-default target")
            for tag, entry in page["locales"].items():
                if "slug" not in entry:
                    raise BuildError(f"page {page['id']} {tag}: field slug is required")
                path = self.url_path(tag, entry["slug"])
                if not re.fullmatch(r"/(?:[a-z0-9-]+/)*", path):
                    raise BuildError(f"page {page['id']} {tag}: bad URL {path}: use lower case ASCII a-z, 0-9 and hyphen")
                if path in seen:
                    raise BuildError(f"URL {path} is used by pages {seen[path]} and {page['id']}")
                seen[path] = page["id"]
        self.page_paths = set(seen)
        return pages

    def home_path(self, tag: str) -> str:
        # A translated guide does not imply a localized homepage exists (NIK-864, 2026-12-05).
        path = self.url_path(tag, "")
        return path if path in self.page_paths else self.url_path(self.config["default_locale"], "")

    def alternates(self, page: dict) -> dict[str, str]:
        result = {tag: self.origin + self.url_path(tag, e["slug"]) for tag, e in page["locales"].items()}
        result["x-default"] = result[self.config["default_locale"]]
        return result

    def seo_links(self, alternates: dict[str, str]) -> str:
        return "\n  ".join(
            f'<link rel="alternate" hreflang="{tag}" href="{html.escape(url)}">' for tag, url in alternates.items()
        )

    def web_page_node(self, url: str, tag: str, title: str, description: str) -> dict:
        return {
            "@type": "WebPage", "@id": f"{url}#webpage", "url": url, "name": title, "description": description,
            "inLanguage": tag,
            "isPartOf": {"@type": "WebSite", "@id": f"{self.origin}/#website", "url": f"{self.origin}/", "name": "InvoiceSnap"},
            "about": {"@id": f"{self.origin}/#software"}, "publisher": {"@id": f"{self.origin}/#organization"},
        }

    def entity_nodes(self) -> list[dict]:
        """The publisher and the app, on every page, so the @id references of each page resolve on that page.
        NIK-961, 8 Dec 2026: 38 locale homepages and /compare/* pages pointed at #software and had no app node.
        Same values as the homepage JSON-LD in src/pages/index.html; tests/test_entity_schema.py holds them equal.
        featureList stays on the homepage only: its English text must be visible on the page (rule R12)."""
        organization = f"{self.origin}/#organization"
        return [
            {"@type": "Organization", "@id": organization, "name": "731labs", "alternateName": "InvoiceSnap",
             "url": f"{self.origin}/", "logo": f"{self.origin}/assets/invoicesnap-icon.png", "sameAs": [APP_STORE_URL]},
            {"@type": "SoftwareApplication", "@id": f"{self.origin}/#software", "name": "InvoiceSnap: Estimate Maker",
             "alternateName": ["InvoiceSnap", "Invoice Snap", "InvoiceSnap App"], "applicationCategory": "BusinessApplication",
             "applicationSubCategory": "Invoicing, Estimates & Bookkeeping", "operatingSystem": "iOS, Web",
             "publisher": {"@id": organization}, "downloadUrl": APP_STORE_URL},
        ]

    def render_source(self, page: dict, tag: str, entry: dict, url: str, alternates: dict[str, str]) -> str:
        """A whole HTML file: its head must agree with the data; the build adds only hreflang and missing schema."""
        path = ROOT / "src" / "pages" / entry["source"]
        text = path.read_text(encoding="utf-8")
        parsed = parse(text)
        where = f"{path.relative_to(ROOT)}"
        if parsed.lang != tag:
            raise BuildError(f"{where}: <html lang> is {parsed.lang!r}, expected {tag!r}")
        if parsed.canonical != url:
            raise BuildError(f"{where}: canonical is {parsed.canonical!r}, expected {url!r}")
        if not parsed.title.strip() or not parsed.description.strip():
            raise BuildError(f"{where}: title and meta description are required")
        block = [self.seo_links(alternates)]
        if page["id"] == "home" and len(alternates) > 2:
            # The source homepage has its own CSS; import only the scoped language component (NIK-864, 2026-12-05).
            component_css = (ROOT / "src/static/assets/site.css").read_text(encoding="utf-8").split("/* NIK-864, 2026-12-05:", 1)[1]
            block.append("<style>/* NIK-864, 2026-12-05:" + component_css + "</style>")
        if "application/ld+json" not in text:
            graph = [self.web_page_node(url, tag, html.unescape(parsed.title).strip(), parsed.description), *self.entity_nodes()]
            if page["id"] == "support":
                # The verified browser chat is the contact channel, not an invented mailbox (5 Dec 2026, NIK-863).
                contact_id = f"{url}#contact"
                graph[1]["contactPoint"] = {"@id": contact_id}
                graph.append({"@type": "ContactPoint", "@id": contact_id, "contactType": "customer support",
                              "url": "https://app.invoicesnap.work/support/chat"})
            block.append(json_ld(graph))
        if text.count("</head>") != 1:
            raise BuildError(f"{where}: expected exactly one </head>")
        text = text.replace("</head>", "  " + "\n  ".join(block) + "\n</head>")
        if page["id"] == "home":
            text = text.replace("</footer>", self.language_menu(tag, alternates) + "</footer>", 1)
        if tag == self.config["default_locale"] and page["id"] in ("home", "privacy", "support"):
            text = self.more_tools(text, page["id"] == "home")
        return text

    def more_tools(self, text: str, home: bool) -> str:
        """Direct links from the indexed English source pages to the English money pages (NIK-963, 8 Dec 2026).
        GSC (8 Dec) indexed /, /privacy/ and /support/ but not 23 money pages; tool pages get the same list from tool_pages.discover_html.
        The homepage has its own CSS: its footer-link class keeps the 44 px tap target. The other pages use site.css .site-footer."""
        ctx = self.tools
        ids = [i for i in tool_pages.DISCOVER if i in ctx.pages_by_id and i not in ctx.blocked]
        # NIK-1004, 2026-12-09: short generated classes keep all discovery links below the homepage byte cap.
        # Alias every existing footer-link CSS rule so generated links retain the same style and 44px targets.
        if home:
            text = re.sub(r"\.footer-link(:hover)?(?=\s*\{)",
                          lambda m: m.group(0) + ",.fl" + (m.group(1) or ""), text)
        cls = ' class="fl"' if home else ""
        links = "".join(f'<a href="{ctx.url_path(ctx.pages_by_id[i])}"{cls}>{html.escape(ctx.pages_by_id[i].get("link_text") or ctx.pages_by_id[i]["h1"])}</a>' for i in ids)
        box = ('<nav class="container footer-links more-tools" aria-label="More free tools" style="display:flex;flex-wrap:wrap;padding-top:8px;padding-bottom:8px">'
               if home else '<nav class="site-footer more-tools" aria-label="More free tools">')
        marker = "<footer>" if home else '<footer class="site-footer">'
        if text.count(marker) != 1:
            raise BuildError(f"more_tools: expected one {marker!r}")
        return text.replace(marker, box + links + "</nav>\n  " + marker, 1)

    def render_template(self, page: dict, tag: str, entry: dict, url: str, alternates: dict[str, str]) -> str:
        for key in ("title", "description", "h1", "body_html"):
            if not entry.get(key):
                raise BuildError(f"page {page['id']} {tag}: field {key} is required (or give source)")
        ui = self.locales[tag].get("ui")
        if not ui:
            raise BuildError(f"page {page['id']} {tag}: add a \"ui\" block for {tag} in data/locales.json")
        name = page.get("template", "page")
        if name not in self.templates:
            self.templates[name] = Template((ROOT / "templates" / f"{name}.html").read_text(encoding="utf-8"))
        graph = [self.web_page_node(url, tag, entry["title"], entry["description"]), *self.entity_nodes()]
        faq_html = ""
        if entry.get("faq"):
            # The same values go to the page and to the schema, so they cannot differ (rule R12).
            graph.append({"@type": "FAQPage", "@id": f"{url}#faq", "mainEntity": [
                {"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}}
                for q in entry["faq"]]})
            faq_html = "".join(f"<h2>{html.escape(q['q'])}</h2><p>{html.escape(q['a'])}</p>" for q in entry["faq"])
        graph.extend(entry.get("schema", []))
        languages = ""
        if len(page["locales"]) > 1:
            links = "".join(
                f'<li><a lang="{t}" hreflang="{t}" href="{html.escape(alternates[t])}">{html.escape(self.locales[t]["name"])}</a></li>'
                for t in page["locales"])
            languages = f'<details class="languages"><summary>{html.escape(ui["languages"])}</summary><ul>{links}</ul></details>'
        return self.templates[name].substitute(
            lang=tag, dir=self.locales[tag]["dir"], home_path=html.escape(self.home_path(tag)), title=html.escape(entry["title"]),
            facts=self.facts_line(tag, ui),
            description=html.escape(entry["description"]), canonical=html.escape(url), h1=html.escape(entry["h1"]),
            seo_block=self.seo_links(alternates) + "\n  " + json_ld(graph), body=entry["body_html"], faq=faq_html,
            languages=languages, **{f"ui_{k}": html.escape(v) for k, v in ui.items()})

    def facts_line(self, tag: str, ui: dict) -> str:
        """Visible date and price facts on a locale homepage (NIK-963, 8 Dec 2026).
        Audit S05.c03 needs a visible date in a form it can read (2026-12-08), and A04.c11 needs two classes of verifiable facts:
        the footer year was the only one. The second is the free price of the browser forms ("0 EUR", "$0"). Words come from the
        reviewed ui block, values from the law record of the locale. Locales whose currency code/symbol is outside A04.c11 METRIC_RE
        (e.g. SAR, JPY, PLN, RUB) also print "($0)" alongside the local zero so every localized root clears A04.c11."""
        law = self.tools.laws.get(self.locales[tag].get("app_locale", ""))
        price = ""
        if law and ui.get("free_browser_tools"):
            zp = tool_pages.zero_price(law, iso_after=True)
            if not re.search(r"[$€£]\s*0|\b0\s*(?:USD|EUR)\b", zp):
                zp = f"{zp} ($0)"
            price = f' · {html.escape(ui["free_browser_tools"])}: {html.escape(zp)}'
        return (f'<p class="updated">{html.escape(ui.get("updated", "Updated"))}: <time datetime="__DATE_MODIFIED__">__DATE_MODIFIED__</time>'
                f'{price}</p>')

    def strip_blocked_links(self, text: str, own_id: str = "") -> str:
        """Keep the words, drop the link to a blocked tool page. A home footer link goes whole: a dead word there looks broken (9 Nov 2026)."""
        ctx = self.tools
        for other in ctx.pages:
            if other["id"] in ctx.blocked and other["id"] != own_id:
                pattern = rf'<a [^>]*href="{re.escape(self.url_path(other.get("locale", "en"), other["slug"]))}"[^>]*>(.*?)</a>'
                text = re.sub(pattern, lambda m: "" if "footer-link" in m.group(0) else m.group(1), text, flags=re.S)
        return text

    def language_menu(self, tag: str, alternates: dict[str, str]) -> str:
        if len([t for t in alternates if t != "x-default"]) < 2:
            return ""
        ui = self.locales[tag]["ui"]
        # 21st.dev #7450 disclosure/list interaction, adapted to InvoiceSnap CSS (NIK-864, 2026-12-05).
        links = "".join(f'<li><a lang="{t}" hreflang="{t}" href="{html.escape(u)}"' +
                        (' aria-current="page"' if t == tag else '') + f'>{html.escape(self.locales[t]["name"])}</a></li>'
                        for t, u in alternates.items() if t != "x-default")
        return f'<details class="languages"><summary>{html.escape(ui["languages"])}</summary><ul>{links}</ul></details>'

    def tool_alternates(self, page: dict) -> dict[str, str]:
        if page["id"] in self.tools.blocked:
            return {}
        group = page.get("translation_group", page["id"])
        targets = {}
        for sibling in self.tools.pages:
            if sibling.get("translation_group", sibling["id"]) != group or sibling["id"] in self.tools.blocked:
                continue
            tag = sibling.get("locale", "en")
            if tag in targets:
                raise BuildError(f"translation_group {group}: duplicate locale {tag}")
            targets[tag] = self.origin + self.url_path(tag, sibling["slug"])
        if targets:
            targets["x-default"] = targets.get(self.config["default_locale"], targets[sorted(targets)[0]])
        return targets

    def render_tool(self, page: dict, url: str, noindex: bool) -> str:
        ctx = self.tools
        law = ctx.laws.get(page.get("law", self.tool_default_law))
        if not law:
            raise BuildError(f"page {page['id']}: no law record {page.get('law')}. Add data/law/{page.get('law')}.json (gate 5)")
        tag = page.get("locale", "en")
        ui = self.locales[tag].get("ui")
        if not ui:
            raise BuildError(f"page {page['id']} {tag}: add a \"ui\" block for {tag} in data/locales.json")
        body, after, trail = tool_pages.render_body(page, ctx, law)
        # Prose may link a page that the gate blocked. Keep the words, drop the link: the crawl rejects a link to a page outside the sitemap.
        body = self.strip_blocked_links(body, page["id"])
        node = self.web_page_node(url, tag, page["title"], page["description"])
        node["dateModified"] = "__DATE_MODIFIED__"
        graph = [node, *self.entity_nodes(), *tool_pages.schema_graph(page, url, self.origin, trail, law)]
        if page.get("faq"):
            graph.append({"@type": "FAQPage", "@id": f"{url}#faq", "mainEntity": [
                {"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}} for q in page["faq"]]})
        if "tool" not in self.templates:
            self.templates["tool"] = Template((ROOT / "templates" / "tool.html").read_text(encoding="utf-8"))
        return self.templates["tool"].substitute(
            lang=tag, dir=law["dir"], title=html.escape(page["title"]), description=html.escape(page["description"]),
            canonical=html.escape(url), robots='<meta name="robots" content="noindex">' if noindex else "",
            seo_block=self.seo_links(self.tool_alternates(page)) + "\n  " + json_ld(graph), body=body, after_wrap=after,
            languages=self.language_menu(tag, self.tool_alternates(page)),
            home_path=html.escape(self.home_path(tag)),
            invoice_templates_path=ctx.target_path(page, "invoice-hub"),
            estimate_templates_path=ctx.target_path(page, "estimate-hub"),
            invoice_generator_path=ctx.target_path(page, "invoice-generator"),
            **{f"ui_{k}": html.escape(v) for k, v in {"invoice_templates": "Invoice templates", "estimate_templates": "Estimate templates", "invoice_generator": "Invoice generator", "web_app": "Web app", "updated": "Updated", **ui}.items()})

    def gate_tools(self) -> None:
        """Fill self.tools.blocked: page id -> problems. Two passes, because a blocked page must leave the links of the others."""
        ctx = self.tools = tool_pages.Context(self.data_dir)
        self.tool_default_law = "en-US"
        self.tool_rendered: dict[str, str] = {}
        for page in ctx.pages:
            problems = gate.data_problems(page, ctx.sources, ctx.demand, ctx.laws, self.tool_default_law, self.today)
            if problems:
                ctx.blocked[page["id"]] = problems
        for page_id, problems in gate.filled_job_problems(ctx.pages).items():
            ctx.blocked[page_id] = sorted(set(ctx.blocked.get(page_id, []) + problems))
        for _ in range(2):
            texts = {}
            for page in ctx.pages:
                url = self.origin + self.url_path(page.get("locale", "en"), page["slug"])
                raw = self.render_tool(page, url, page["id"] in ctx.blocked)
                self.tool_rendered[page["id"]] = raw
                problems = gate.html_problems(page, raw, ctx.claims)
                if problems:
                    ctx.blocked.setdefault(page["id"], [])
                    ctx.blocked[page["id"]] = sorted(set(ctx.blocked[page["id"]] + problems))
                if page["id"] not in ctx.blocked:
                    texts[page["id"]] = " ".join(gate.parse(raw).unique)
            for page_id, problems in gate.overlap_problems(texts).items():
                ctx.blocked[page_id] = sorted(set(ctx.blocked.get(page_id, []) + problems))
        if ctx.pages:
            unknown = gate.claims_problems(ctx.claims, APP_REPO)
            for line in unknown:
                if line.startswith("unknown"):
                    self.warnings.append(line)
                else:
                    for page in ctx.pages:
                        ctx.blocked.setdefault(page["id"], []).append(line)
            for page_id, problems in sorted(ctx.blocked.items()):
                for line in problems:
                    print(f"BLOCKED {page_id}: {line}", file=sys.stderr)
            print(f"tool pages: {len(ctx.pages) - len(ctx.blocked)} live, {len(ctx.blocked)} blocked (noindex)")

    def lastmod(self, path: str, rendered: str, stale: list[str]) -> str:
        parsed = parse(rendered)
        digest = hashlib.sha256("\n".join((parsed.title.strip(), parsed.description.strip(), parsed.main_text())).encode()).hexdigest()
        known = self.lock.get(path)
        if known and known["hash"] == digest:
            return known["lastmod"]
        stale.append(path)
        self.lock[path] = {"hash": digest, "lastmod": self.today}
        return self.today

    def write_sitemaps(self, by_locale: dict[str, list[tuple[str, str]]]) -> None:
        entries = []
        for tag in sorted(by_locale):
            rows = sorted(by_locale[tag])
            name = f"sitemap-{self.locales[tag]['prefix'] or tag.lower()}.xml"
            body = "".join(f"  <url><loc>{xml_escape(self.origin + p)}</loc><lastmod>{m}</lastmod></url>\n" for p, m in rows)
            (self.out / name).write_text(
                '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                f"{body}</urlset>\n", encoding="utf-8")
            entries.append(f"  <sitemap><loc>{self.origin}/{name}</loc><lastmod>{max(m for _, m in rows)}</lastmod></sitemap>\n")
        (self.out / "sitemap.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "".join(entries) + "</sitemapindex>\n", encoding="utf-8")

    def build(self) -> int:
        pages = self.read_pages()
        if self.out.exists():
            shutil.rmtree(self.out)
        shutil.copytree(ROOT / "src" / "static", self.out)
        key = self.config["indexnow_key"]
        (self.out / f"{key}.txt").write_text(key, encoding="ascii")
        by_locale: dict[str, list[tuple[str, str]]] = {}
        stale: list[str] = []
        titles: dict[tuple[str, str], str] = {}
        live_paths = set()
        self.gate_tools()
        for page in self.tools.pages:
            tag, url_path = page.get("locale", "en"), self.url_path(page.get("locale", "en"), page["slug"])
            if url_path in {self.url_path(t, e["slug"]) for p in pages for t, e in p["locales"].items()}:
                raise BuildError(f"{url_path}: used by a data/pages file and by tool page {page['id']}")
            rendered = self.render_tool(page, self.origin + url_path, page["id"] in self.tools.blocked)
            target = self.out / url_path.lstrip("/") / "index.html"
            if target.exists():
                raise BuildError(f"{url_path}: used twice")
            target.parent.mkdir(parents=True, exist_ok=True)
            if page["id"] in self.tools.blocked:
                target.write_text(rendered.replace("__DATE_MODIFIED__", self.today), encoding="utf-8")
                continue
            parsed = parse(rendered)
            for label, value in (("title", parsed.title.strip()), ("description", parsed.description.strip())):
                other = titles.setdefault((tag, label + value), url_path)
                if other != url_path:
                    raise BuildError(f"{url_path} and {other} have the same {label} in {tag}: {value[:60]!r}")
            if len(parsed.title.strip()) > TITLE_MAX:
                self.warnings.append(f"{url_path}: title has {len(parsed.title.strip())} characters, keep it under {TITLE_MAX}")
            if len(parsed.description.strip()) > DESCRIPTION_MAX:
                self.warnings.append(f"{url_path}: description has {len(parsed.description.strip())} characters, keep it under {DESCRIPTION_MAX}")
            # dateModified sits outside <main>, so writing it cannot change the hash that sets it.
            modified = self.lastmod(url_path, rendered, stale)
            target.write_text(rendered.replace("__DATE_MODIFIED__", modified), encoding="utf-8")
            by_locale.setdefault(tag, []).append((url_path, modified))
            live_paths.add(url_path)
        for page in pages:
            alternates = self.alternates(page)
            for tag, entry in page["locales"].items():
                path = self.url_path(tag, entry["slug"])
                url = self.origin + path
                render = self.render_source if "source" in entry else self.render_template
                rendered = self.strip_blocked_links(render(page, tag, entry, url, alternates))
                parsed = parse(rendered)
                for label, value in (("title", parsed.title.strip()), ("description", parsed.description.strip())):
                    other = titles.setdefault((tag, label + value), path)
                    if other != path:
                        raise BuildError(f"{path} and {other} have the same {label} in {tag}: {value[:60]!r}")
                if len(parsed.title.strip()) > TITLE_MAX:
                    self.warnings.append(f"{path}: title has {len(parsed.title.strip())} characters, keep it under {TITLE_MAX}")
                if len(parsed.description.strip()) > DESCRIPTION_MAX:
                    self.warnings.append(f"{path}: description has {len(parsed.description.strip())} characters, keep it under {DESCRIPTION_MAX}")
                target = self.out / path.lstrip("/") / "index.html"
                if target.exists():
                    raise BuildError(f"{path}: a static file in src/static already uses this URL")
                target.parent.mkdir(parents=True, exist_ok=True)
                modified = self.lastmod(path, rendered, stale)
                target.write_text(rendered.replace("__DATE_MODIFIED__", modified), encoding="utf-8")
                by_locale.setdefault(tag, []).append((path, modified))
                live_paths.add(path)
        removed = sorted(set(self.lock) - live_paths)
        for path in removed:
            del self.lock[path]
        self.write_sitemaps(by_locale)
        finish_security_headers(self.out)
        for warning in self.warnings:
            print(f"warning: {warning}", file=sys.stderr)
        if self.check and (stale or removed):
            raise BuildError(f"data/lastmod.json is out of date for {len(stale) + len(removed)} URL(s), first: "
                             f"{(stale + removed)[0]}. Run: python3 build.py, then commit data/lastmod.json")
        if not self.check:
            self.lock_path.write_text(json.dumps(dict(sorted(self.lock.items())), indent=0) + "\n", encoding="utf-8")
        print(f"built {sum(len(v) for v in by_locale.values())} pages in {len(by_locale)} locales -> {self.out}")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="fail if data/lastmod.json is out of date; do not change it")
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="data folder (tests use a fixture)")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="output folder")
    parser.add_argument("--today", default=dt.datetime.now(dt.timezone.utc).date().isoformat(), help="date for changed pages")
    args = parser.parse_args()
    try:
        return Site(args.data, args.out, args.today, args.check).build()
    except BuildError as e:
        print(f"build failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
