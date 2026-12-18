import copy
import unittest
from unittest.mock import patch
from tests import test_config_api as api_tests
from core import config
from services import trade_alerter as ta


def item(key, value, projected=False):
    return {'id': str(key), 'name': str(key), 'value': value, 'rap': value,
            'is_tag': False, 'is_projected': projected}


def trade(values):
    requested = [item(i + 1, v) for i, v in enumerate(values)]
    return {'id': 'ad', 'player_id': 'p', 'player_name': 'user',
            'offer_items': [item('offered', 100)], 'offer_value': 100,
            'offer_rap': 100, 'offer_robux': 0,
            'request_items': requested, 'request_value': sum(values),
            'request_rap': sum(values), 'request_tags': [], 'requesting_adds': False}


class AlternativesTest(unittest.TestCase):
    def match(self, ad, **options):
        return ta.matching_request_alternatives(ad, {'1', '2'}, set(), False, True,
            max_side_ratio=150, enabled=True, tolerance_pct=10, **options)

    def test_similar_owned_items_and_immutable_input(self):
        ad = trade([100, 110]); original = copy.deepcopy(ad)
        self.assertEqual(self.match(ad), ['1', '2'])
        self.assertEqual(ad, original)

    def test_all_requests_must_be_similar(self):
        self.assertEqual(self.match(trade([100, 105, 200])), [])
        self.assertEqual(self.match(trade([100, 111])), [])

    def test_unsafe_ads_rejected(self):
        ad = trade([100, 110]); ad['offer_items'][0]['is_projected'] = True
        self.assertEqual(self.match(ad), [])
        ad['offer_items'][0]['is_projected'] = False; ad['request_robux'] = 1
        self.assertEqual(self.match(ad), [])

    def test_require_all_and_disabled(self):
        ad = trade([100, 110])
        self.assertEqual(ta.matching_request_alternatives(ad, {'1'}, set(), True, False,
            max_side_ratio=150, enabled=True), [])
        self.assertEqual(ta.matching_request_alternatives(ad, {'1'}, set(), False, False,
            max_side_ratio=150), [])

    def test_range_checks_one_anchor_without_multi_filter_bypass(self):
        ad = trade([100, 110])
        self.assertEqual(self.match(ad, filters={'1': (200, None), '2': (90, 120)}), ['2'])

    def test_bad_values_duplicates_missing_and_tags(self):
        for values in ([0, 0], [-1, -1], [float('nan'), 100], [float('inf'), 100], [10 ** 1000, 100]):
            with self.subTest(values=values):
                self.assertEqual(self.match(trade(values)), [])
        ad = trade([100, 110]); ad['request_items'][1]['id'] = '1'
        self.assertEqual(self.match(ad), [])
        ad = trade([100, 110]); ad['incomplete_request'] = True
        self.assertEqual(self.match(ad), [])
        ad = trade([100, 110]); ad['request_items'].append(dict(item('10', 0), is_tag=True))
        self.assertEqual(self.match(ad), ['1', '2'])

    def test_parser_retains_missing_request_and_robux(self):
        raw = ['Normal', None, 100, None, None, None, None, None]
        ads = ta.process_trade_ads([['ad', 0, 123, 'test', {'items': [1001]},
                                    {'items': [1001, 1002, 1003], 'robux': 7}]],
                                  {'1001': raw, '1002': raw})
        self.assertTrue(ads[0]['incomplete_request'])
        self.assertEqual(ads[0]['request_robux'], 7)

    def test_incomplete_offer_never_passes_normal_or_fallback(self):
        ad = trade([100, 110]); ad['incomplete_offer'] = True
        self.assertFalse(ta.should_alert_trade(ad, {'1'}, set(), False, False))
        self.assertEqual(self.match(ad), [])

    def test_zero_fractional_tolerance_and_no_wanted_only_candidates(self):
        self.assertEqual(ta.matching_request_alternatives(trade([100, 100]), {'1'}, set(),
            False, False, enabled=True, tolerance_pct=0), ['1'])
        self.assertEqual(ta.matching_request_alternatives(trade([100, 101]), {'1'}, set(),
            False, False, enabled=True, tolerance_pct=.5), [])
        self.assertEqual(ta.matching_request_alternatives(trade([100, 100]), set(), {'offered'},
            False, False, enabled=True), [])


class AlternativesConfigTest(unittest.TestCase):
    setUp = api_tests.TestConfigMasking.setUp

    def test_defaults_and_partial_persistence(self):
        saved = self.app.get('/api/config').get_json()['trade_alerts']
        self.assertFalse(saved['request_alternatives_enabled'])
        self.assertEqual(saved['request_alternatives_tolerance_pct'], 10)
        for body in ({'request_alternatives_enabled': True}, {'request_alternatives_tolerance_pct': .5}):
            self.assertEqual(self.app.post('/api/config', json={'trade_alerts': body}).status_code, 200)
        saved = config.ensure_ready()['trade_alerts']
        self.assertTrue(saved['request_alternatives_enabled'])
        self.assertEqual(saved['request_alternatives_tolerance_pct'], .5)

    def test_invalid_input_is_rejected_atomically(self):
        for key, values in [('request_alternatives_enabled', ['false', 1, None]),
                            ('request_alternatives_tolerance_pct', [-1, True, '10', None, float('inf'), float('nan')])]:
            for value in values:
                with self.subTest(key=key, value=value):
                    response = self.app.post('/api/config', json={'trade_alerts': {key: value, 'channel_id': 'changed'}})
                    self.assertEqual(response.status_code, 400)
                    self.assertNotEqual(config.ensure_ready()['trade_alerts']['channel_id'], 'changed')


class AlternativesServiceTest(unittest.TestCase):
    def context(self):
        service = ta.TradeAlertsService()
        ctx = service._build_ctx({'inventory_ids': ['1'], 'max_side_ratio': 150,
            'request_alternatives_enabled': True, 'request_alternatives_tolerance_pct': 10,
            'channel_id': 'c'}, {'app': {'bot_token': 't'}})
        return service, ctx

    def test_one_original_ad_once_and_failed_send_retry(self):
        service, ctx = self.context(); ad = trade([100, 110]); before = copy.deepcopy(ad)
        with patch.object(ta, 'send_trade_alert', side_effect=[False, True]) as send:
            self.assertFalse(service._handle_trade(ad, ctx))
            self.assertTrue(service._handle_trade(ad, ctx))
            self.assertFalse(service._handle_trade(ad, ctx))
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.kwargs['alternative_ids'], ['1'])
        self.assertEqual(ad, before)
        self.assertIn(ta.get_trade_signature(ad), service.processed_ads)

    def test_normal_match_first_and_hold_guards(self):
        service, ctx = self.context(); ad = trade([100, 110]); ctx['max_side_ratio'] = 0
        with patch.object(ta, 'matching_request_alternatives', side_effect=AssertionError('fallback called')), \
             patch.object(ta, 'send_trade_alert', return_value=True) as send:
            self.assertTrue(service._handle_trade(ad, ctx))
            self.assertFalse(send.call_args.kwargs.get('alternative_ids'))
            self.assertIn('alerted user (-52.4%)', '\n'.join(service.log_tail()))
        service, ctx = self.context()
        with patch.object(service, '_hold_blocked', return_value=True), \
             patch.object(ta, 'send_trade_alert') as send:
            self.assertFalse(service._handle_trade(ad, ctx))
            send.assert_not_called()

    def test_two_candidates_still_send_one_full_ad(self):
        service, ctx = self.context(); ctx['inventory'] = {'1', '2'}
        ad = trade([100, 105, 109]); original = copy.deepcopy(ad)
        with patch.object(ta, 'send_trade_alert', return_value=True) as send:
            self.assertTrue(service._handle_trade(ad, ctx))
            self.assertFalse(service._handle_trade(ad, ctx))
        send.assert_called_once()
        self.assertEqual(send.call_args.kwargs['alternative_ids'], ['1', '2'])
        self.assertEqual(send.call_args.args[2], original)

    def test_fallback_uses_generic_ping_and_current_safety_gates(self):
        for gate in ['require_all', 'projected', 'adds']:
            service, ctx = self.context(); ad = trade([100, 110])
            if gate == 'require_all': ctx['require_all'] = True
            if gate == 'projected': ad['offer_items'][0]['is_projected'] = True
            if gate == 'adds': ad['requesting_adds'] = True; ctx['include_requesting_adds'] = False
            with self.subTest(gate=gate), patch.object(ta, 'send_trade_alert') as send:
                self.assertFalse(service._handle_trade(ad, ctx)); send.assert_not_called()
        service, ctx = self.context()
        ctx.update(wanted={'offered'}, user_id='123', ping_wanted=True, ping_generic=False)
        with patch.object(ta, 'send_trade_alert', return_value=True) as send:
            self.assertTrue(service._handle_trade(trade([100, 110]), ctx))
            self.assertEqual(send.call_args.args[1], '')

    def test_invalid_manual_config_disables_fallback(self):
        service, ctx = self.context()
        for value in [-1, '10', True, float('nan')]:
            result = service._build_ctx({'request_alternatives_enabled': True,
                'request_alternatives_tolerance_pct': value}, {})
            self.assertFalse(result['request_alternatives_enabled'])

    def test_fallback_log_distinguishes_original_totals_from_alternative_price(self):
        service, ctx = self.context()
        with patch.object(ta, 'send_trade_alert', return_value=True), patch.object(service, 'log') as log:
            self.assertTrue(service._handle_trade(trade([100, 110]), ctx))
        text = ' '.join(call.args[0] for call in log.call_args_list)
        self.assertIn('1 qualified alternative', text)
        self.assertIn('original full-ad value change -52.4%', text)

    def test_payload_normal_accent_and_alternative_names(self):
        ad = trade([100, 110]); ad['offer_items'][0]['is_projected'] = True
        ad['request_items'][0]['name'] = '@everyone *item*'
        payload = ta._cv2_trade(ad, {}, {'1'}, set(), float('-inf'), False,
                                '', 'trade.png', alternative_ids=['1'])
        self.assertEqual(payload['components'][0]['accent_color'], 3066993)
        text = ' '.join(c.get('content', '') for c in payload['components'][0]['components'])
        self.assertIn('Possible alternatives:', text)
        self.assertNotIn('@everyone', text)
