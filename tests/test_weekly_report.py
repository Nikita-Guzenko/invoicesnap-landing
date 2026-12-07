"""NIK-634: provider failures stay unknown; appended Sheet fields preserve legacy rows."""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location('weekly_report', Path(__file__).resolve().parents[1] / 'measure/weekly_report.py')
report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(report)
START, END = dt.date(2026, 11, 9), dt.date(2026, 11, 15)
ENV = {'GOOGLE_ANALYTICS_DATA_CLIENT_ID': 'test', 'GOOGLE_ANALYTICS_DATA_CLIENT_SECRET': 'test',
       'GOOGLE_ANALYTICS_DATA_REFRESH_TOKEN': 'test', 'POSTHOG_READ_KEY': 'secret-test',
       'POSTHOG_PROJECT_ID': '123', 'SENTRY_READ_TOKEN': 'secret-test', 'SENTRY_ORG': 'test',
       'SENTRY_PROJECT_ID': '456'}


class ReportingTests(unittest.TestCase):
    def response(self, request, timeout):
        url = request.full_url
        self.requests.append(request)
        if 'oauth2' in url:
            data = {'access_token': 'test-access'}
        elif 'analyticsdata' in url:
            body = json.loads(request.data)
            filters = {part['filter']['fieldName']: part['filter']
                       for part in body['dimensionFilter']['andGroup']['expressions'] if 'filter' in part}
            self.assertEqual(filters['hostName'], {'fieldName': 'hostName',
                             'inListFilter': {'values': ['invoicesnap.work', 'app.invoicesnap.work']}})
            self.assertEqual(filters['eventName'], {'fieldName': 'eventName',
                             'stringFilter': {'value': 'web_vital', 'matchType': 'EXACT'}})
            data = {'metadata': {'timeZone': 'UTC'}, 'rows': [
                {'dimensionValues': [{'value': 'LCP'}], 'metricValues': [{'value': '3'}]},
                {'dimensionValues': [{'value': 'CLS'}], 'metricValues': [{'value': '2'}]}]}
        elif 'posthog.com' in url:
            sql = json.loads(request.data)['query']['query']
            self.assertIn("properties.$host IN ('invoicesnap.work', 'app.invoicesnap.work')", sql)
            self.assertIn("timestamp >= toDateTime('2026-11-09 00:00:00', 'UTC')", sql)
            self.assertIn("timestamp < toDateTime('2026-11-16 00:00:00', 'UTC')", sql)
            self.assertIn("coalesce(properties.traffic_type, '') != 'internal'", sql)
            data = {'results': [[7]]}
        else:
            self.assertIn('project=456', url)
            self.assertIn('app.invoicesnap.work', url)
            data = {'data': [{'count()': self.sentry_count}]}
        return contextlib.closing(io.BytesIO(json.dumps(data).encode()))

    def setUp(self):
        self.requests = []
        self.sentry_count = 0

    def test_all_ga4_reports_exclude_only_marked_internal_traffic(self):
        calls = []
        def boundary(request, timeout):
            if 'oauth2' in request.full_url:
                data = {'access_token': 'test-access'}
            else:
                calls.append(json.loads(request.data))
                data = {'metadata': {'timeZone': 'UTC'}, 'rows': []}
            return contextlib.closing(io.BytesIO(json.dumps(data).encode()))
        host = {'filter': {'fieldName': 'hostName', 'stringFilter': {'value': report.SITE_HOST}}}
        event = {'filter': {'fieldName': 'eventName', 'stringFilter': {'value': 'tool_used'}}}
        original = {'dimensionFilter': host, 'metrics': [{'name': 'sessions'}]}
        with patch.dict(os.environ, ENV, clear=True), patch('urllib.request.urlopen', boundary):
            report.ga_report(original)
            report.ga_report({'dimensionFilter': {'andGroup': {'expressions': [host, event]}}})
            report.ga_report({'metrics': [{'name': 'eventCount'}]})
        self.assertEqual(original['dimensionFilter'], host)
        for query, expected in zip(calls, [[host], [host, event], []]):
            expressions = query['dimensionFilter']['andGroup']['expressions']
            self.assertEqual(expressions[:-1], expected)
            self.assertEqual(expressions[-1], {'notExpression': {'filter': {
                'fieldName': 'customEvent:traffic_type', 'stringFilter': {
                    'matchType': 'EXACT', 'value': 'internal'}}}})

    def test_provider_boundary_counts_and_missing_samples(self):
        with patch.dict(os.environ, ENV, clear=True), patch('urllib.request.urlopen', self.response):
            data = report.web_observability(START, END, False)
        self.assertEqual(data['posthog_events']['count'], 7)
        self.assertEqual(data['sentry_web_errors']['status'], 'unknown')
        self.assertNotIn('count', data['sentry_web_errors'])
        self.assertIn('delivery unverified', data['sentry_web_errors']['reason'])
        self.assertEqual(data['ga4_lcp_samples']['count'], 3)
        self.assertEqual(data['ga4_inp_samples']['status'], 'unknown')
        self.assertNotIn('count', data['ga4_inp_samples'])

    def test_positive_sentry_event_proves_delivery(self):
        self.sentry_count = 2
        with patch.dict(os.environ, ENV, clear=True), patch('urllib.request.urlopen', self.response):
            data = report.web_observability(START, END, False)
        self.assertEqual(data['sentry_web_errors']['status'], 'measured')
        self.assertEqual(data['sentry_web_errors']['count'], 2)

    def test_malformed_sentry_count_is_unknown(self):
        self.sentry_count = -1
        with patch.dict(os.environ, ENV, clear=True), patch('urllib.request.urlopen', self.response):
            data = report.web_observability(START, END, False)
        self.assertEqual(data['sentry_web_errors']['status'], 'unknown')
        self.assertIn('read failed', data['sentry_web_errors']['reason'])
        self.assertNotIn('count', data['sentry_web_errors'])

    def test_provider_failure_is_unknown_without_secrets(self):
        with patch.dict(os.environ, ENV, clear=True), patch('urllib.request.urlopen', side_effect=OSError('secret-test')):
            data = report.web_observability(START, END, False)
        for metric in data.values():
            self.assertEqual(metric['status'], 'unknown')
            self.assertTrue(metric['reason'].startswith('read failed:'))
            self.assertNotIn('count', metric)
            self.assertNotIn('secret-test', metric['reason'])

    def test_missing_access_never_calls_posthog_or_sentry(self):
        with patch.dict(os.environ, {k: v for k, v in ENV.items() if k.startswith('GOOGLE_')}, clear=True), patch('urllib.request.urlopen', self.response):
            data = report.web_observability(START, END, False)
        self.assertIn('POSTHOG_READ_KEY', data['posthog_events']['reason'])
        self.assertIn('SENTRY_READ_TOKEN', data['sentry_web_errors']['reason'])
        # NIK-686: unconfigured optional providers stay unknown without triggering systemd exit-3 read-failed alerts.
        self.assertFalse(data['posthog_events']['reason'].startswith('read failed'))
        self.assertFalse(data['sentry_web_errors']['reason'].startswith('read failed'))
        self.assertFalse(any('posthog.com' in r.full_url or 'sentry.io' in r.full_url for r in self.requests))

    def test_historical_and_offline_do_not_query(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('unexpected network')):
            for data in [report.web_observability(START, END, True),
                         report.web_observability(dt.date(2026, 11, 2), dt.date(2026, 11, 8), False)]:
                self.assertTrue(all(m['status'] == 'unknown' for m in data.values()))

    def test_real_cli_offline_artifact_has_each_source(self):
        with tempfile.TemporaryDirectory(dir=Path.home() / '.cache') as tmp:
            command = ['python3', str(Path(report.__file__)), 'invoicesnap', '--offline', '--no-sheet', '--output', tmp]
            run = subprocess.run(command, capture_output=True, text=True, check=True)
            self.assertIn('PostHog web events: unknown (offline check)', run.stdout)
            self.assertIn('Sentry web errors: unknown (offline check)', run.stdout)
            self.assertIn('GA4 INP samples: unknown (offline check)', run.stdout)
            artifact = json.loads(next(Path(tmp).glob('*.json')).read_text())
            self.assertEqual(artifact['metrics']['ga4_lcp_samples']['status'], 'unknown')
            self.assertEqual(tuple(artifact['locales']), report.REPORT_LOCALES)
            self.assertEqual(artifact['locales']['en-GB']['tool_download']['reason'], 'offline check')
            self.assertIn('Per-locale acquisition', run.stdout)

    def test_old_sheet_columns_stable_and_upsert_keeps_snapshot(self):
        names = [name for name, _ in report.SHEET_COLUMNS]
        self.assertEqual(names[18:20], ['unknown', 'generated_utc'])
        self.assertEqual(names[20:], ['posthog_events', 'sentry_web_errors', 'ga4_lcp_samples', 'ga4_inp_samples', 'ga4_cls_samples'])
        metrics = {ref[0]: {'status': 'unknown', 'reason': 'not ready'} for _, ref in report.SHEET_COLUMNS if ref}
        metrics['indexed_pages']['reason'] = 'backfill: current snapshot only'
        calls = []
        def cli(command, **kwargs):
            calls.append(command)
            output = {'values': [['week'], ['2026-W46']]} if 'get' in command else {}
            return subprocess.CompletedProcess(command, 0, json.dumps(output), '')
        with patch('subprocess.run', cli):
            row = report.write_sheet('2026-W46', START, END, metrics, 'now')
        self.assertEqual(row, 2)
        last = calls[-1]
        payload = json.loads(last[last.index('--json') + 1])['values'][0]
        self.assertIsNone(payload[17])
        self.assertEqual(payload[20:], ['', '', '', '', ''])
        self.assertIn('posthog_events: not ready', payload[18])
        self.assertEqual(json.loads(last[last.index('--params') + 1])['range'], 'weekly!A2')

    def test_locale_prefixes_and_provider_rows(self):
        # Real live prefixes from data/locales.json (lowercase), NIK-865: the old test used /en-GB/, which is not a live URL.
        self.assertEqual(report.locale_for_path('/en-gb/invoice-generator/'), 'en-GB')
        self.assertEqual(report.locale_for_path('https://invoicesnap.work/pt-br/estimate-generator/'), 'pt-BR')
        self.assertEqual(report.locale_for_path('/zh-hant/estimate-template/plumbing/'), 'zh-Hant')
        self.assertEqual(report.locale_for_path('/ja/'), 'ja')
        for loc in ('pl', 'tr', 'ar', 'he', 'sv', 'nb', 'da', 'fi', 'cs', 'hu', 'ro',
                    'hi', 'id', 'ms', 'th', 'vi', 'el', 'ru', 'uk', 'sk', 'hr', 'ca'):
            self.assertEqual(report.locale_for_path(f'/{loc}/'), loc)
            self.assertEqual(report.locale_for_path(f'/{loc}/estimate-generator/'), loc)
        self.assertEqual(report.locale_for_path('/de/'), 'de')
        self.assertEqual(report.locale_for_path('/invoice-generator/'), 'en')
        for path in ('/fr-CA/outils/', '/en-GB/quote/', 'https://app.invoicesnap.work/de/', '/zz/'):
            self.assertIsNone(report.locale_for_path(path))
        def boundary(request, timeout):
            body = json.loads(request.data) if 'oauth2' not in request.full_url else {}
            if 'oauth2' in request.full_url:
                data = {'access_token': 'test-access'}
            elif 'analyticsdata' in request.full_url:
                filters = body['dimensionFilter']['andGroup']['expressions']
                self.assertEqual(filters[0]['filter']['stringFilter']['value'], report.SITE_HOST)
                self.assertIn('notExpression', filters[-1])
                historic = body['dateRanges'][0]['startDate'] == str(report.FUNNEL_SINCE)
                rows = [('/en-gb/quote/', 'tool_used', '3'), ('/fr-CA/outils/', 'tool_used', '90')]
                if historic:
                    rows += [('/en-gb/quote/', 'tool_download', '1')]
                data = {'metadata': {'timeZone': 'UTC'}, 'rowCount': len(rows), 'rows': [
                    {'dimensionValues': [{'value': path}, {'value': event}],
                     'metricValues': [{'value': value}]} for path, event, value in rows]}
            else:
                self.assertEqual(body['dimensions'], ['page'])
                data = {'rows': [{'keys': ['https://invoicesnap.work/en-gb/quote/'], 'clicks': 2, 'impressions': 9},
                                 {'keys': ['https://app.invoicesnap.work/'], 'clicks': 100, 'impressions': 100}]}
            return contextlib.closing(io.BytesIO(json.dumps(data).encode()))
        locale_env = dict(ENV, GOOGLE_SEARCH_CONSOLE_CLIENT_ID='test',
                          GOOGLE_SEARCH_CONSOLE_CLIENT_SECRET='test', GOOGLE_SEARCH_CONSOLE_REFRESH_TOKEN='test')
        with patch.dict(os.environ, locale_env, clear=True), patch('urllib.request.urlopen', boundary):
            values = report.per_locale(dt.date(2026, 11, 23), dt.date(2026, 11, 29), False)
        self.assertEqual(len(values), 39)
        self.assertEqual(values['en-GB']['tool_used']['count'], 3)
        self.assertEqual(values['en-GB']['tool_download']['count'], 0)  # Actual historical delivery proved.
        self.assertEqual(values['en-GB']['search']['impressions'], 9)
        for metric in values['en'].values():
            self.assertEqual(metric['status'], 'unknown')
            self.assertNotIn('count', metric)
        self.assertIn('en-GB — search: 2 clicks, 9 impressions', '\n'.join(report.locale_lines(values)))

    def test_locale_source_failure_and_offline_never_become_zero(self):
        with patch.dict(os.environ, {}, clear=True), patch('urllib.request.urlopen', side_effect=OSError('secret-test')):
            values = report.per_locale(START, END, False)
        for metrics in values.values():
            for metric in metrics.values():
                self.assertEqual(metric['status'], 'unknown')
                self.assertTrue(metric['reason'].startswith('read failed:'))
                self.assertNotIn('count', metric)
                self.assertNotIn('secret-test', metric['reason'])
        with patch('urllib.request.urlopen', side_effect=AssertionError('unexpected network')):
            values = report.per_locale(START, END, True)
        self.assertEqual(values['de']['search']['reason'], 'offline check')


if __name__ == '__main__':
    unittest.main()
