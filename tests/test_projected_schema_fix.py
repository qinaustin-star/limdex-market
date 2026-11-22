import unittest
import io
from unittest.mock import patch
from PIL import Image, ImageChops

from services.trade_alerter import _item_entry, should_alert_trade


class ProjectedSchemaTest(unittest.TestCase):
    def test_trade_page_projected_field(self):
        raw = ['Tri-Laser 333', None, 38374, None, None, 1, None, None,
               'https://tr.rbxcdn.com/example', 1, 139578207]
        item = _item_entry('139578207', {'139578207': raw})
        self.assertTrue(item['is_projected'])
        self.assertEqual(item['value'], 38374)

    def test_trade_page_other_flag_is_not_projected(self):
        raw = ['Normal', None, 100, None, None, None, None, 1, '', 1, 1]
        self.assertFalse(_item_entry('1', {'1': raw})['is_projected'])

    def test_projected_offer_is_blocked(self):
        offer = _item_entry('1', {'1': ['Projected', None, 100, None, None, 1, None, None]})
        request = _item_entry('2', {'2': ['Wanted', None, 100, None, None, None, None, None]})
        trade = {'offer_items': [offer], 'request_items': [request], 'offer_value': 100, 'request_value': 100}
        self.assertFalse(should_alert_trade(trade, {'2'}, set(), False, True))
        self.assertTrue(should_alert_trade(trade, {'2'}, set(), False, False))

    def test_icons_on_either_side_stay_in_the_badge_rail(self):
        from services import trade_alerter as ta
        from tests.test_request_alternatives import trade
        ad = trade([100, 110])
        def render():
            return Image.open(io.BytesIO(ta.render_trade_card(ad, set(), set(), header=False))).convert('RGB')
        with patch.object(ta, '_img_for', side_effect=lambda _: Image.new('RGBA', (40, 40), (100, 100, 100, 255))):
            normal = render()
            ad['offer_items'][0]['is_projected'] = True
            left = render()
            ad['offer_items'][0]['is_projected'] = False
            ad['request_items'][0]['is_projected'] = True
            right = render()
            rail_top = 18 + 34 + 120
            art_bounds = (0, 0, normal.width, rail_top)
            for marked in (left, right):
                self.assertEqual(marked.height - normal.height, ta._badge_rail_height(1))
                self.assertIsNone(ImageChops.difference(
                    normal.crop(art_bounds), marked.crop(art_bounds)).getbbox())
            middle = normal.width // 2
            rail_bottom = rail_top + ta._badge_rail_height(1)
            for start, end in ((0, middle), (middle, normal.width)):
                bounds = (start, rail_top, end, rail_bottom)
                diff = ImageChops.difference(left.crop(bounds), right.crop(bounds)).getbbox()
                self.assertIsNotNone(diff)
                self.assertLessEqual(diff[2] - diff[0], 18)
                self.assertLessEqual(diff[3] - diff[1], 18)

    def test_projected_asset_is_local_packaged_and_rgba(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        with Image.open(root / 'webui/projected_icon.png') as image:
            self.assertEqual(image.mode, 'RGBA')
            self.assertGreater(sum(r > 200 and g > 140 and b < 100 and a > 200
                                   for r, g, b, a in image.getdata()), 2000)
        self.assertIn('webui\\projected_icon.png;webui', (root / 'build.bat').read_text())

    def test_bundle_art_uses_canonical_identity_and_actual_target(self):
        from services import trade_alerter as ta
        row = ['Bundle', None, 100, None, None, None, None, None, '', 2, 939596]
        entry = ta._item_entry(16413496, {'16413496': row})
        self.assertEqual(entry['id'], 939596)
        self.assertEqual(entry['source_id'], 16413496)
        self.assertTrue(entry['is_bundle'])
        self.assertEqual(entry['thumbnail_id'], 939596)
        from pathlib import Path
        path = str(Path(__file__).resolve().parents[1] / 'webui/projected_icon.png')
        with patch('core.thumbs.fetch_thumbnails', return_value={'939596': 'test'}) as fetch, \
             patch('core.imgcache.get', return_value=path):
            self.assertIsNotNone(ta._img_for(939596, is_bundle=True))
        self.assertEqual(fetch.call_args.kwargs['bundle_ids'], {'939596'})


if __name__ == '__main__':
    unittest.main()
