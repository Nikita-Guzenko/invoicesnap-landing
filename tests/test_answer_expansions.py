#!/usr/bin/env python3
"""NIK-863: verify the ten expanded answers on actual built HTML, 5 Dec 2026.

Run after build.py: python3 tests/test_answer_expansions.py.
The audit counts lead answers under headings as well as FAQ answers; its
Joist, painting, change-order and privacy findings are not FAQ objects.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import gate

FAQ_QUESTIONS = {
    'invoicesnap-vs-jobber': 'Can I make a quote with InvoiceSnap?',
    'cleaning-estimate': 'Should I show a price per square foot?',
    'electrical-invoice': 'Can I show an apprentice and a journeyman on one job?',
    'estimate-vs-invoice': 'Is a signed estimate a contract?',
    'landscaping-estimate': 'Do I need a separate line for delivery?',
    'what-to-include-on-an-invoice': 'Does an invoice need a signature?',
}


def main():
    targets = []
    for key, question in FAQ_QUESTIONS.items():
        data = json.loads((ROOT / 'data/tool-pages' / f'{key}.json').read_text())
        answer = next(row['a'] for row in data['faq'] if row['q'] == question)
        targets.append((data['slug'], question, answer))
    for key, heading in [
        ('invoicesnap-vs-joist', 'What Joist lists on its features page'),
        ('how-much-over-an-estimate', 'How to go over without a dispute'),
    ]:
        data = json.loads((ROOT / 'data/tool-pages' / f'{key}.json').read_text())
        match = re.search(r'<h2>' + re.escape(heading) + r'</h2><p>(.*?)</p>', data['body_html'])
        assert match, f'{key}: missing direct answer paragraph'
        targets.append((data['slug'], heading, match[1]))
    data = json.loads((ROOT / 'data/tool-pages/painting-estimate.json').read_text())
    targets.append((data['slug'], data['must_show']['heading'], data['must_show']['intro_html']))
    privacy = (ROOT / 'dist/privacy/index.html').read_text()
    match = re.search(r'<h2>Where information is stored</h2>\s*<p>(.*?)</p>', privacy)
    assert match, 'privacy: missing storage lead paragraph'
    targets.append(('privacy', 'Where information is stored', match[1]))
    for slug, heading, answer in targets:
        count = len(answer.split())
        assert 18 <= count <= 35, (slug, heading, count)
        raw = (ROOT / 'dist' / slug / 'index.html').read_text()
        visible = gate.norm(' '.join(gate.parse(raw).visible))
        assert gate.norm(answer) in visible, (slug, 'answer missing from visible HTML')
        assert not gate.FORBIDDEN_TEXT.search(answer), (slug, 'forbidden claim')
        print(f'PASS {slug}: {heading} ({count} words)')
    locales = json.loads((ROOT / 'data/locales.json').read_text())
    claims = json.loads((ROOT / 'data/claims.json').read_text())
    texts = {}
    for path in sorted((ROOT / 'data/tool-pages').glob('*.json')):
        record = json.loads(path.read_text())
        prefix = locales[record.get('locale', 'en')]['prefix']
        rel = '/'.join(part for part in (prefix, record['slug'].strip('/')) if part)
        raw = (ROOT / 'dist' / rel / 'index.html').read_text()
        assert not gate.html_problems(record, raw, claims), (record['id'], gate.html_problems(record, raw, claims))
        texts[record['id']] = ' '.join(gate.parse(raw).unique)
    assert not gate.overlap_problems(texts), gate.overlap_problems(texts)
    maximum, a, b = gate.max_overlap(texts)
    print(f'PASS {len(texts)} built tool pages: HTML gates; maximum sibling overlap {maximum:.3f} ({a}, {b})')
    print('PASS ten expanded answers are visible, 18–35 words, and free of forbidden claims')


if __name__ == '__main__':
    main()
