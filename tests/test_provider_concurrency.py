"""Events prove overlap and independent scheduling without posting real ads."""
from copy import deepcopy
from types import SimpleNamespace
import threading
import time
import unittest
from unittest import mock

from core import rate_limits
from services import ad_poster as ap
from services.trade_alerter import TradeAlertsService


class ProviderConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.svc = ap.AdPosterService()
        self.cfg = {'player_id': 272, 'delay_minutes': 15, 'routility_delay_minutes': 46,
                    'trade_loops': {'rolimons': [{'offering': [101]}],
                                    'routility': [{'offering': [102]}]}}
        self.saved = []
        for patch in (
            mock.patch.object(self.svc, '_cfg', side_effect=lambda: deepcopy(self.cfg)),
            mock.patch('core.config.ensure_ready', return_value={}),
            mock.patch('core.catalog.get_catalog', return_value={}),
            mock.patch('core.routility_ads.load_session', return_value={'fixture': 'session'}),
            mock.patch.object(ap, 'load_item_names_cache'),
            mock.patch.object(ap, 'fetch_item_names', return_value=(0, 0)),
            mock.patch.object(ap, 'read_daily_count', return_value=0),
            mock.patch.object(ap, '_load_state', return_value={}),
            mock.patch.object(ap, '_save_state', side_effect=lambda patch: self.saved.append(deepcopy(patch))),
            mock.patch.dict(rate_limits._deadlines, {}, clear=True),
            mock.patch('socket.socket.connect', side_effect=AssertionError('network in concurrency test')),
        ):
            patch.start(); self.addCleanup(patch.stop)

    def stop(self, *releases):
        self.svc.stop()
        for release in releases:
            release.set()
        if self.svc._thread:
            self.svc._thread.join(5)
        self.assertFalse(self.svc.is_running())

    def test_both_requests_overlap_and_stop_tracks_the_remaining_request(self):
        entered = {site: threading.Event() for site in self.cfg['trade_loops']}
        release = {site: threading.Event() for site in entered}
        roli_finished = threading.Event()
        self.addCleanup(self.stop, *release.values())

        def post(_trade, cfg, *_args, **_kwargs):
            site = cfg['_provider']
            with self.svc._send_boundary() as admitted:
                self.assertTrue(admitted)
                entered[site].set()
                self.assertTrue(release[site].wait(5))
            if site == 'rolimons':
                roli_finished.set()
            return 'posted'

        with mock.patch.object(self.svc, '_post_one', side_effect=post):
            self.assertTrue(self.svc.start())
            self.assertTrue(entered['rolimons'].wait(3))
            self.assertTrue(entered['routility'].wait(3))
            self.assertEqual(self.svc._send_count, 2)
            release['rolimons'].set()
            self.assertTrue(roli_finished.wait(3))
            self.svc.stop()
            self.assertTrue(self.svc.status()['request_in_flight'])
            self.assertEqual(self.svc.status()['phase'], 'stopping')
            self.assertFalse(self.svc.start())
            release['routility'].set()
            self.svc._thread.join(5)
        self.assertFalse(self.svc.is_running())
        self.assertFalse(self.svc.status()['request_in_flight'])
        self.assertEqual(self.svc.status()['posted_by_provider'], {'rolimons': 1, 'routility': 1})
        self.assertEqual(self.saved[-1]['rolimons_position'], 1)
        self.assertEqual(self.saved[-1]['routility_position'], 1)

    def test_fast_provider_can_post_again_while_other_provider_is_blocked(self):
        rt_entered, release_rt, second_roli = threading.Event(), threading.Event(), threading.Event()
        attempts = {'rolimons': 0, 'routility': 0}
        clock = [1000.0]
        self.addCleanup(self.stop, release_rt)

        def save(patch):
            self.saved.append(deepcopy(patch))
            if patch['rolimons_position'] == 1:
                clock[0] = 2001.0  # Rolimons' own 15-minute interval has elapsed.

        def post(_trade, cfg, *_args, **_kwargs):
            site = cfg['_provider']; attempts[site] += 1
            if site == 'routility':
                rt_entered.set(); self.assertTrue(release_rt.wait(5))
            elif attempts[site] == 1:
                self.assertTrue(rt_entered.wait(3))
            else:
                second_roli.set(); self.svc._stop_event.set()
            return 'posted'

        with mock.patch.object(ap, 'time', SimpleNamespace(time=lambda: clock[0], gmtime=time.gmtime, strftime=time.strftime)), \
             mock.patch.object(ap, '_save_state', side_effect=save), \
             mock.patch.object(self.svc, '_post_one', side_effect=post):
            self.assertTrue(self.svc.start())
            self.assertTrue(second_roli.wait(3))
            self.assertFalse(release_rt.is_set())
            release_rt.set(); self.svc._thread.join(5)
        self.assertEqual(attempts, {'rolimons': 2, 'routility': 1})
        self.assertEqual(self.svc.status()['posted_by_provider'], attempts)

    def test_due_time_is_respected_for_each_provider(self):
        attempted = []
        def post(_trade, cfg, *_args, **_kwargs):
            attempted.append(cfg['_provider']); self.svc._stop_event.set(); return 'posted'
        with mock.patch.object(ap, '_load_state', return_value={'routility_next_post_at': time.time() + 3600}), \
             mock.patch.object(self.svc, '_post_one', side_effect=post):
            self.svc.run()
        self.assertEqual(attempted, ['rolimons'])

    def test_one_provider_failure_does_not_cancel_the_other_post(self):
        barrier = threading.Barrier(2)
        def post(_trade, cfg, *_args, **_kwargs):
            barrier.wait(timeout=3)
            if cfg['_provider'] == 'rolimons':
                raise RuntimeError('fixture timeout')
            self.svc._stop_event.set()
            return 'posted'
        with mock.patch.object(self.svc, '_post_one', side_effect=post):
            self.svc.run()
        self.assertEqual(self.svc.status()['posted_by_provider'], {'rolimons': 0, 'routility': 1})
        self.assertEqual(self.svc.status()['errors'], 1)
        self.assertEqual(self.saved[-1]['rolimons_position'], 1)
        self.assertEqual(self.saved[-1]['routility_position'], 1)

    def test_editing_a_loop_in_flight_does_not_skip_its_new_first_trade(self):
        roli_entered, changed_read, release_roli = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(self.stop, release_roli)
        def config():
            value = deepcopy(self.cfg)
            if value['trade_loops']['rolimons'][0]['offering'] == [103]:
                changed_read.set()
            return value
        def post(_trade, cfg, *_args, **_kwargs):
            if cfg['_provider'] == 'rolimons':
                roli_entered.set()
                self.assertTrue(release_roli.wait(5))
                self.svc._stop_event.set()
            else:
                self.assertTrue(roli_entered.wait(3))
                self.cfg['trade_loops']['rolimons'] = [{'offering': [103]}, {'offering': [104]}]
            return 'posted'
        with mock.patch.object(self.svc, '_cfg', side_effect=config), \
             mock.patch.object(self.svc, '_post_one', side_effect=post):
            self.assertTrue(self.svc.start())
            self.assertTrue(changed_read.wait(3))
            release_roli.set(); self.svc._thread.join(5)
        self.assertFalse(self.svc.is_running())
        self.assertEqual(self.saved[-1]['rolimons_position'], 0)
        self.assertEqual(self.saved[-1]['routility_position'], 1)

    def test_alert_feeds_start_together_and_keep_source_order(self):
        service = TradeAlertsService()
        barrier = threading.Barrier(2)
        def scrape(site):
            barrier.wait(timeout=3)
            return [{'source': site}]
        with mock.patch.object(service, 'scrape', side_effect=lambda: scrape('rolimons')), \
             mock.patch.object(service, '_scrape_routility', side_effect=lambda: scrape('routility')):
            rows, error = service._scan_feeds({'routility_enabled': True})
        self.assertEqual(rows, [{'source': 'rolimons'}, {'source': 'routility'}])
        self.assertEqual(error, '')

    def test_alert_cooldown_skips_only_the_affected_source(self):
        service = TradeAlertsService()
        with mock.patch.object(rate_limits, 'remaining', side_effect=lambda scope: 60 if scope == ('rolimons_web',) else 0), \
             mock.patch.object(service, 'scrape') as roli, \
             mock.patch.object(service, '_scrape_routility', return_value=[{'source': 'routility'}]):
            rows, error = service._scan_feeds({'routility_enabled': True})
        self.assertEqual(rows, [{'source': 'routility'}])
        self.assertEqual(error, 'Rolimons cooling down')
        roli.assert_not_called()
