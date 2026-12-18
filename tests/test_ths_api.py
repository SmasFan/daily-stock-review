"""同花顺 REST 适配层离线回归，不访问用户凭据、真实行情或项目缓存。"""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from src import data_provider as dp, ths_api as ths


class TestHithink(unittest.TestCase):
    def test_credentials_priority_and_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            credentials = root / 'credentials.env'
            credentials.write_text('HITHINK_FINANCE_API_KEY=fixture')
            credentials.chmod(0o600)
            with patch.object(ths, '_credentials_path', return_value=credentials), \
                 patch.object(ths, '__file__', str(root / 'src/ths_api.py')), \
                 patch.dict(os.environ, {'HITHINK_FINANCE_API_KEY': ''}):
                self.assertEqual(ths.api_key(), 'fixture')
                if os.name != 'nt':
                    credentials.chmod(0o644)
                    self.assertFalse(ths.available())
                os.environ['HITHINK_FINANCE_API_KEY'] = 'override'
                self.assertEqual(ths.api_key(), 'override')

    @patch.object(ths.requests.utils, 'get_environ_proxies')
    @patch.object(ths.requests, 'Session')
    @patch.object(ths.requests, 'get', side_effect=ths.requests.exceptions.ProxyError())
    def test_only_local_proxy_failure_allows_direct_retry(self, get, session, proxies):
        proxies.return_value = {'https': 'http://127.0.0.1:7892'}
        ths._request(ths.BASE_URL + '/test', 'fixture')
        direct = session.return_value.__enter__.return_value
        self.assertFalse(direct.trust_env)
        direct.get.assert_called_once()
        proxies.return_value = {'https': 'https://proxy.example.org'}
        with self.assertRaises(ths.requests.exceptions.ProxyError):
            ths._request(ths.BASE_URL + '/test', 'fixture')
        session.assert_called_once()

    @patch.object(ths, 'api_key', return_value='fixture')
    @patch.object(ths.time, 'sleep')
    @patch.object(ths.requests, 'get')
    def test_retry_only_transient_errors(self, get, sleep, key):
        resp = Mock(status_code=200)
        get.return_value = resp
        resp.json.side_effect = [{'code': 4001}, {'code': 0, 'data': {'item': []}}, {'code': 2003}]
        self.assertEqual(ths._get('/test'), {'item': []})
        self.assertIsNone(ths._get('/test'))
        self.assertEqual(get.call_count, 3)
        self.assertFalse(get.call_args.kwargs['allow_redirects'])
        sleep.assert_called_once()

    @patch.object(ths, 'available', return_value=True)
    @patch.object(ths, '_get')
    @patch.object(dp, '_get', return_value='fixture')
    @patch.object(dp, 'parse_quote')
    def test_mixed_partial_and_turnover(self, parse, qq, api, available):
        api.side_effect = [
            {'item': [{'thscode': '600519.SH', 'last_price': 12, 'turnover': 123456,
                       'price_change_ratio_pct': 0}, {'thscode': '000001.SZ', 'last_price': None}]},
            {'item': [{'thscode': '515450.SH', 'name': 'ETF', 'last_price': 2,
                       'turnover_ratio_pct': 0, 'price_change_ratio_pct': -1.2}]}]
        parse.side_effect = [{'name': '股票', 'price': 10, 'change': 2, 'turnover': 3, 'amount': 1},
                             {'price': 9, 'turnover': 4}]
        result = dp.fetch_quotes(iter(['600519', '515450', '000001']))
        self.assertEqual(api.call_args_list[0].args[1], {'thscodes': '600519.SH,000001.SZ'})
        api.assert_called_with('/api/fund/market/snapshot', {'thscode': '515450.SH'})
        qq.assert_called_once_with('https://qt.gtimg.cn/q=sh600519,sz000001', encoding='gbk')
        self.assertEqual(result['000001']['price'], 9)
        self.assertEqual(result['515450']['turnover'], 0)
        self.assertEqual(result['515450']['change'], -1.2)
        self.assertEqual([result['600519'][k] for k in ('price', 'change', 'amount', 'turnover')],
                         [12, 0, 123456, 3])

    @patch.object(ths, 'available', return_value=True)
    @patch.object(ths, '_get')
    @patch.object(dp, '_get', side_effect=OSError('offline'))
    def test_failed_supplement_preserves_valid_quote(self, qq, api, available):
        api.return_value = {'item': [{'thscode': '515450.SH', 'last_price': 3}]}
        self.assertEqual(dp.fetch_quotes(['515450'])['515450']['price'], 3)

    @patch.object(ths, '_get', return_value={})
    def test_fund_batch_and_valuation_filter(self, get):
        ths.fetch_snapshot([str(i) for i in range(510000, 510101)])
        self.assertEqual([len(c.args[1]['thscode'].split(',')) for c in get.call_args_list], [100, 1])
        ths.fetch_valuations(['159915', '515450', '600519'])
        get.assert_called_with('/api/a-share/valuations/snapshot', {'thscodes': '600519.SH'})

    @patch.object(ths, '_get')
    def test_daily_window_and_fields(self, api):
        api.return_value = {'item': [dict(date_ms=1626624000000 + i * 86400000, open_price=i,
                                          close_price=i, high_price=i, low_price=i, volume=0)
                                     for i in reversed(range(330))]}
        k = ths.fetch_daily_kline('600519', days=320)
        params = api.call_args.args[1]
        self.assertGreater(params['end'] - params['start'], 320 * 86400000)
        self.assertEqual(params['adjust'], 'forward')
        self.assertEqual(k['closes'], list(range(10, 330)))
        k = ths.fetch_daily_kline('159915', days=5000)
        path, params = api.call_args.args
        self.assertEqual(path, '/api/fund/market/historical')
        self.assertLessEqual(params['end'] - params['start'], 5 * 365 * 86400000)
        self.assertNotIn('adjust', params)
        self.assertEqual(k['dates'][0], '2021-07-19')

    @patch.object(ths, 'available', return_value=True)
    @patch.object(ths, 'fetch_daily_kline')
    @patch.object(dp, '_tencent_daily_rows', return_value=None)
    def test_cache_request_length_and_short_history(self, qq, api, available):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dp, 'CACHE_DIR', tmp):
            api.return_value = {'dates': list(range(320)), 'closes': list(range(320))}
            Path(dp._cache_path('600519')).write_text(json.dumps({'dates': [1]}))
            self.assertEqual(len(dp.fetch_daily_kline('600519')['dates']), 320)
            self.assertEqual(dp.fetch_daily_kline('600519', 2)['closes'], [318, 319])
            api.assert_called_once_with('600519', days=320)
            qq.assert_not_called()
            api.return_value = {'dates': [1, 2]}
            self.assertEqual(dp.fetch_daily_kline('515450')['dates'], [1, 2])
            qq.assert_called_once_with('sh515450', 320)
