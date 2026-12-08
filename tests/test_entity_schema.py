#!/usr/bin/env python3
"""NIK-961, 8 Dec 2026: every built page names its publisher and its app, and every locale homepage has real content.

Usage: python3 tests/test_entity_schema.py   (or pytest tests/test_entity_schema.py). Builds the real data into ~/.cache.
1. content_words counts ja, zh and th by characters, so the MIN_WORDS bar means the same in every language.
2. The entity nodes that build.py adds to every page equal the hand-written homepage JSON-LD in src/pages/index.html.
3. On the real build: 0 indexable pages without the #organization node or an app node, 0 dangling @id references,
   and every locale homepage has at least ROOT_WORDS words in <main>.
The must-fail half (a thin page, a missing node, a dangling @id each fail the crawl) is in tests/test_site.py part 3.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import build  # noqa: E402
import check_site  # noqa: E402

ROOT_WORDS = 300  # Locale homepages carry the product story; the crawl floor for every page is check_site.MIN_WORDS.
OUT = Path.home() / ".cache" / "invoicesnap-landing-test-entity"


def graph(raw: str) -> list:
    nodes = []
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', raw, re.S):
        data = json.loads(block)
        nodes += data.get("@graph", [data])
    return nodes


def test_content_words_counts_scripts_without_spaces():
    assert check_site.content_words("one two three · ↗ 4") == 4
    assert check_site.content_words("請求書" * 100) == 150
    assert check_site.content_words("ใบแจ้งหนี้" * 40) == 100
    assert check_site.content_words("・" * 500) == 0  # punctuation is not a word
    assert check_site.content_words("InvoiceSnap 見積書 PDF") == 3  # 2 tokens + 3 kana/Han characters / 2, rounded down


def test_entity_problems_fail_closed():
    origin = "https://invoicesnap.work"
    good = build.Site(ROOT / "data", OUT, "2026-12-08", True).entity_nodes()
    assert check_site.schema_entity_problems(good, origin) == []
    as_array = [{**good[0], "@type": ["Organization"]}, good[1]]
    assert check_site.schema_entity_problems(as_array, origin) == [], "a JSON-LD @type array is valid"
    dangling = good + [{"@type": "WebPage", "about": {"@id": f"{origin}/#missing", "@context": "https://schema.org"}}]
    assert any("#missing" in p for p in check_site.schema_entity_problems(dangling, origin)), "extra keywords must not hide a dangling @id"
    assert any("no Organization" in p for p in check_site.schema_entity_problems(good[1:], origin))
    assert any("no SoftwareApplication" in p for p in check_site.schema_entity_problems(good[:1], origin))


def test_entity_nodes_match_the_homepage():
    site = build.Site(ROOT / "data", OUT, "2026-12-08", True)
    home = {n["@type"]: n for n in graph((ROOT / "src/pages/index.html").read_text(encoding="utf-8"))}
    for node in site.entity_nodes():
        for key, value in node.items():
            assert home[node["@type"]].get(key) == value, f"{node['@type']}.{key}: build {value!r} != homepage {home[node['@type']].get(key)!r}"


def test_real_build_has_entities_and_full_locale_roots():
    result = subprocess.run([sys.executable, str(ROOT / "build.py"), "--check", "--out", str(OUT)], capture_output=True, text=True, timeout=600)
    assert result.returncode == 0, result.stderr[-800:]
    locales = json.loads((ROOT / "data/locales.json").read_text(encoding="utf-8"))
    roots = {"/" + v["prefix"] + "/" if v["prefix"] else "/" for v in locales.values()}
    pages, thin = 0, []
    for file in sorted(OUT.rglob("index.html")):
        raw = file.read_text(encoding="utf-8")
        if 'name="robots" content="noindex"' in raw:
            continue
        path = "/" + "".join(f"{p}/" for p in file.parent.relative_to(OUT).parts)
        pages += 1
        problems = check_site.schema_entity_problems(graph(raw), "https://invoicesnap.work")
        assert not problems, f"{path}: {problems}"
        if path in roots:
            words = check_site.content_words(build.parse(raw).main_text())
            if words < ROOT_WORDS:
                thin.append(f"{path} {words}")
    assert pages >= 191, pages
    assert not thin, f"locale homepages under {ROOT_WORDS} words: {thin}"
    print(f"     {pages} indexable pages with publisher + app nodes; {len(roots)} locale homepages >= {ROOT_WORDS} words")


def main() -> int:
    failures = 0
    for name, test in [(k, v) for k, v in globals().items() if k.startswith("test_")]:
        try:
            test()
            print(f"ok   {name}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL {name}: {str(e)[:600]}")
    print(f"{failures} failure(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
