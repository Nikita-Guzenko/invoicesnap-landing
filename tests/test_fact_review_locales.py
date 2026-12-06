#!/usr/bin/env python3
"""NIK-864: actual packet/cache boundary and exact native gate text (2026-12-05)."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fact_review as fr
import review_checks as rc
import gate


class LocaleReviewBoundary(unittest.TestCase):
    def test_packets_and_merge_exclude_foreign_pages(self):
        with tempfile.TemporaryDirectory(dir=Path.home() / '.cache') as name:
            tmp = Path(name)
            data = tmp / 'data'
            (data / 'law').mkdir(parents=True)
            (data / 'tool-pages').mkdir()
            (data / 'sources.json').write_text('{}')
            for law in ('en-US', 'de-DE'):
                (data / 'law' / f'{law}.json').write_text('{}')
                page = {'id': law, 'law': law, 'title': f'{law} marker text', 'h1': f'{law} marker text'}
                (data / 'tool-pages' / f'{law}.json').write_text(json.dumps(page))
                mapping = {s['id']: 'advice' for s in fr.page_statements(page, {})}
                (data / 'law' / f'{law}.fact-sources.json').write_text(json.dumps(mapping))
            kept = rc.ROOT, rc.CACHE
            rc.ROOT, rc.CACHE = tmp, tmp / 'cache'
            try:
                _, seen, _ = rc.load('de-DE')
                self.assertTrue(seen)
                self.assertTrue(all('en-US' not in s['claim'] for s in seen.values()))
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(rc.packets(law_id='de-DE'), 0)
                    self.assertEqual(rc.merge('de-DE'), 1)  # No fabricated verdicts => fail closed.
                packets = '\n'.join(p.read_text() for p in (rc.CACHE / 'packets').glob('*.txt'))
                self.assertIn('de-DE marker text', packets)
                self.assertNotIn('en-US marker text', packets)
                self.assertTrue((data / 'law/de-DE.review.json').exists())
                self.assertFalse((data / 'law/en-US.review.json').exists())
            finally:
                rc.ROOT, rc.CACHE = kept

    def test_cli_selects_isolated_law(self):
        with tempfile.TemporaryDirectory(dir=Path.home() / '.cache') as name:
            result = subprocess.run([sys.executable, str(ROOT / 'review_checks.py'), 'merge', '--law', 'missing-law', '--cache', name], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('missing-law.json', result.stderr)
            self.assertFalse((ROOT / 'data/law/missing-law.review.json').exists())

    def test_native_gate_requires_canonical_exact_text(self):
        page = {'locale': 'de', 'h1': 'Rechnung', 'form': {'sample': {}}}
        claims = {'app_note': [{'text': 'English proof-backed claim.'}], 'locales': {'de': {
            'not_advice': 'Keine Steuer- oder Rechtsberatung.', 'honest_line': 'Kein Mensch hat diese Seite geprüft.',
            'app_note': [{'text': 'Die App speichert Kunden.'}, {'text': 'Bedingter Hinweis.', 'only_if_field': 'svc'}]}}}
        raw = '<main><h1>Rechnung</h1><p>Keine Steuer- oder Rechtsberatung.</p><aside id="app"><p>Die App speichert Kunden.</p></aside></main>'
        self.assertEqual(gate.app_note_text(claims, page), 'Die App speichert Kunden.')
        self.assertEqual(gate.html_problems(page, raw, claims), [])
        self.assertTrue(any('gate 5' in p for p in gate.html_problems(page, raw.replace('Keine Steuer- oder Rechtsberatung.', ''), claims)))
        self.assertTrue(any('gate 9' in p for p in gate.html_problems(page, raw.replace('Die App speichert Kunden.', 'Andere Behauptung.'), claims)))
        broken = json.loads(json.dumps(claims)); broken['locales']['de']['not_advice'] = ''
        self.assertTrue(any('gate 5' in p for p in gate.html_problems(page, raw, broken)))

    def test_native_script_quotes_match_only_their_source(self):
        """NIK-865: a real Japanese/Korean/Chinese/Portuguese quote confirms; an invented one still becomes not_found."""
        cases = [
            ('適格請求書には、適格請求書発行事業者の氏名又は名称及び登録番号を記載します。', '登録番号を記載します', '登録番号は不要です'),
            ('전자세금계산서는 법인사업자가 의무적으로 발급해야 합니다.', '법인사업자가 의무적으로 발급', '모든 사업자가 면제됩니다'),
            ('数电票由税务机关统一赋码。', '税务机关统一赋码', '企业自行赋码'),
            ('O prazo de guarda é de 5 anos.', 'prazo de guarda é de 5 anos', 'prazo de guarda é de 10 anos'),
        ]
        for source, real, invented in cases:
            norm = rc.norm_q(source)
            self.assertTrue(rc.quote_ok(real, norm), real)
            self.assertFalse(rc.quote_ok(invented, norm), invented)
        self.assertFalse(rc.quote_ok('、。', rc.norm_q(cases[0][0])))  # punctuation alone is no quote
        rng = 'Reparo: JPY 8000-JPY 15000 per visit (column: x)'
        self.assertTrue(rc.quote_ok('8,000円～15,000円', rc.norm_q('修理 8,000円～15,000円 です'), rng, 'range'))
        self.assertFalse(rc.quote_ok('8,000円', rc.norm_q('修理 8,000円～15,000円 です'), rng, 'range'))
        broken = '營利事業之各項會計憑證，應於\n會計年度決算程序辦理終了後，至少保存五年。'  # real zh-TW source line break
        self.assertTrue(rc.quote_ok('應於會計年度決算程序辦理終了後，至少保存五年。', rc.norm_q(broken)))
        self.assertFalse(rc.quote_ok('應於會計年度決算程序辦理終了後，至少保存十年。', rc.norm_q(broken)))
        self.assertTrue(rc.quote_ok('keep it for 5 years', rc.norm_q('You must keep it\nfor 5 years.')))
        # Review round 1 (5 Dec 2026): a 3-character CJK quote is in almost every source, so it confirms nothing.
        src = rc.norm_q('消費税の適格請求書には登録番号を記載します。')
        self.assertFalse(rc.quote_ok('消費税', src, '請求書には登録番号が必要です', 'rule'))
        self.assertFalse(rc.quote_ok('keep records', rc.norm_q('You must keep records.'), 'Keep records for 3 years', 'law'))
        # A short name claim may stand on a short quote that holds the name itself (real records: tax_name 消費税, Btw, IVA).
        self.assertTrue(rc.quote_ok('対象税目 消費税', rc.norm_q('対象税目 消費税'), 'tax_name: 消費税', 'law'))
        self.assertTrue(rc.quote_ok('Btw', rc.norm_q('Btw en facturen'), 'tax_name: Btw', 'law'))
        self.assertFalse(rc.quote_ok('対象税目', rc.norm_q('対象税目 消費税'), 'tax_name: 消費税', 'law'))
        long_src = 'x' * 70000 + '登録番号の記載が必要です' + 'y' * 70000
        self.assertIn('登録番号', rc.trim_source(long_src, ['請求書に登録番号の記載が必要']))
        code = '/* PDF fonts header */ ' + 'var a=1;' * 12000  # English code, Chinese claim: no shared word
        kept = rc.trim_source(code, ['本页生成的 PDF 只是账单'])
        self.assertTrue(kept.startswith('/* PDF fonts header */'))
        self.assertGreater(len(kept), 2500)
        self.assertLessEqual(len(kept), rc.MAX_SOURCE)
        # NIK-866 (6 Dec 2026): Wave 3 Arabic/Hebrew/Latin-Ext quotes, European thousands separators, and working AGY Gemini model.
        self.assertEqual(rc.MODELS['gemini'], ('agy', 'AGY', 'gemini-4-neon-high'))
        self.assertTrue(rc.quote_ok('1 500–2 500 zł', rc.norm_q('Cena wynosi 1 500–2 500 zł za usługę'), 'Usługa: PLN 1500-PLN 2500 per job (column: x)', 'range'))
        self.assertFalse(rc.quote_ok('1 500 zł', rc.norm_q('Cena wynosi 1 500 zł za usługę'), 'Usługa: PLN 500-PLN 1500 per job (column: x)', 'range'))
        self.assertEqual(rc.quote_numbers('1,500 200–300'), {1500.0, 200.0, 300.0})
        self.assertEqual(rc.quote_numbers('45–75 100–300'), {45.0, 75.0, 100.0, 300.0})
        self.assertTrue(rc.quote_ok('Sähkökiukaan asennus 45–75 100–300', rc.norm_q('Sähkökiukaan asennus\t45–75\t100–300'), 'Asennus: EUR 100-EUR 300 per työ (column: x)', 'range'))
        # Bare Arabic-Indic year/number stays 1 token and cannot confirm a non-range rule.
        self.assertEqual(rc.norm_q('٢٠٢٦'), '٢٠٢٦')
        self.assertFalse(rc.quote_ok('٢٠٢٦', rc.norm_q('اللائحة التنفيذية لعام ٢٠٢٦'), 'قاعدة ضريبية في السعودية', 'rule'))
        self.assertTrue(rc.quote_ok('1.500 - 2.500 TL', rc.norm_q('Ücret 1.500 - 2.500 TL arasıdır'), 'İş: TRY 1500-TRY 2500 per job (column: x)', 'range'))
        self.assertTrue(rc.quote_ok('١٥٠ إلى ٣٠٠ ريال', rc.norm_q('السعر ١٥٠ إلى ٣٠٠ ريال سعودي'), 'عمل: SAR 150-SAR 300 per job (column: x)', 'range'))
        self.assertFalse(rc.quote_ok('1 500 zł', rc.norm_q('Cena wynosi 1 500 zł za usługę'), 'Usługa: PLN 1500-PLN 2500 per job (column: x)', 'range'))
        ar_src = 'يجب حفظ الفواتير لمدة ست سنوات من نهاية الفترة الضريبية.'
        self.assertTrue(rc.quote_ok('حفظ الفواتير لمدة ست سنوات', rc.norm_q(ar_src)))
        he_src = 'יש לשמור ספרי חשבונות במשך שבע שנים מתום שנת המס.'
        self.assertTrue(rc.quote_ok('לשמור ספרי חשבונות במשך שבע שנים', rc.norm_q(he_src)))
        long_ar = 'x' * 70000 + 'يجب حفظ الفواتير الضريبية ست سنوات' + 'y' * 70000
        self.assertIn('الفواتير', rc.trim_source(long_ar, ['حفظ الفواتير الضريبية']))
        # Poppler RTL PDFs insert \u202a-\u202c between digits and letters; stripping bidi controls keeps real quotes matching.
        poppler_he = '\u202bבצו המע"מ נקבעה הגדלה של מס ערך מוסף ב \u202a1\u202c%-לשיעור של \u202a18\u202c%.\u202c'
        self.assertTrue(rc.quote_ok('בצו המע"מ נקבעה הגדלה של מס ערך מוסף ב 1%-לשיעור של 18%', rc.norm_q(poppler_he)))
        poppler_he_item = '\u202b(\u202a )2\u202cהמלה "מקור" בדפוס על מקור חשבונית המס בלבד;\u202c'
        self.assertTrue(rc.quote_ok('(2) המלה "מקור" בדפוס על מקור חשבונית המס בלבד;', rc.norm_q(poppler_he_item)))
        self.assertEqual(rc.parse_json('[{"id":"a","verdict":"refuted"}]\nCorrection:\n[{"id":"a","verdict":"confirmed"}]'), [{"id": "a", "verdict": "confirmed"}])
        # Long statute: common early words must not crowd out rare later sections (§ 29, § 35).
        statute = ('daňový doklad obecné ustanovení ' * 3000) + '§ 29 Náležitosti daňového dokladu a § 35 uchovávají 10 let' + (' další text ' * 3000)
        trimmed = rc.trim_source(statute, ['Daňový doklad podle § 29 a archivace § 35 na 10 let'])
        self.assertIn('§ 29 Náležitosti', trimmed)
        self.assertIn('§ 35 uchovávají 10 let', trimmed)


if __name__ == '__main__':
    unittest.main()
