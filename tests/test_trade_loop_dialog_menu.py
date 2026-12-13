"""Trade menu, provider-copy, popup isolation, and equal-height card coverage."""
import unittest

from playwright.sync_api import expect
from tests import test_thumbnail_stability as fixture


class TradeLoopDialogMenu(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixture.ThumbnailStabilityTests.setUp(self)
        self.page.evaluate("""() => {
          setPosterLoops({rolimons:[
            {kind:'custom',offering:[101,202,303,101],asking_ids:[202,303,101,202],offer_robux:100},
            {kind:'custom',offering:[101],asking_ids:[303],offer_robux:0},
            {kind:'random4',asking_ids:[202,303,101,202],offer_robux:300}],routility:[]});
          activeSaves={rolimons:'source save',routility:'destination save'};
          renderLoop();
        }""")
        self.page.locator('#loopList').scroll_into_view_if_needed()
        self.menu = self.page.get_by_role('menu', name='Trade actions')
        self.dialog = self.page.get_by_role('dialog', name='Edit trade 2', exact=True)

    def open_menu(self, index=0):
        self.page.locator('#loopList .loop-row').nth(index).click(button='right')
        expect(self.menu).to_be_visible()

    def test_one_actions_button_replaces_edit_and_remove_and_toggles_the_menu(self):
        row = self.page.get_by_role('listitem', name='Trade 1', exact=True)
        self.assertEqual(row.get_by_role('button').count(), 1)
        button = row.get_by_role('button', name='Actions for trade 1', exact=True)
        button.click()
        expect(self.menu).to_be_visible()
        expect(button).to_have_attribute('aria-expanded', 'true')
        button.click()
        expect(self.menu).to_be_hidden()
        expect(button).to_have_attribute('aria-expanded', 'false')
        button.press('Enter')
        expect(self.menu).to_be_visible()
        self.page.keyboard.press('Escape')
        expect(button).to_be_focused()
        self.assertGreaterEqual(row.locator('.loop-items img').first.evaluate('el=>el.getBoundingClientRect().width'), 48)

    def test_copy_both_directions_preserves_original_and_publishes_destination(self):
        self.open_menu()
        with self.page.expect_request(lambda req: req.url.endswith('/api/config') and req.method == 'POST'
                                      and 'trade_loops' in req.post_data_json.get('poster', {})) as request:
            self.menu.get_by_role('menuitem', name='Copy to RoUtility', exact=True).click()
        saved = request.value.post_data_json['poster']
        self.assertEqual(len(saved['trade_loops']['rolimons']), 3)
        self.assertEqual(len(saved['trade_loops']['routility']), 1)
        self.assertEqual(saved['active_saves'], {'rolimons':'source save','routility':''})
        self.assertTrue(self.page.evaluate('posterLoops.rolimons[0].offering !== posterLoops.routility[0].offering'))
        expect(self.page.locator('#loopNoticeText')).to_have_text('Copied to RoUtility')
        self.page.get_by_role('button', name='View loop', exact=True).click()
        self.assertEqual(self.page.evaluate('posterProvider'), 'routility')
        self.open_menu()
        self.menu.get_by_role('menuitem', name='Copy to Rolimons', exact=True).click()
        self.assertEqual(self.page.evaluate('posterLoops.rolimons.length'), 4)
        self.assertEqual(self.page.evaluate('posterLoops.routility.length'), 1)

    def test_ro_utility_only_fields_cannot_be_silently_lost_in_a_copy(self):
        for field in ('offer_usd','request_usd','request_robux'):
            with self.subTest(field=field):
                self.page.evaluate("""field=>{
                  setPosterLoops({rolimons:[],routility:[{kind:'custom',offering:[101],asking_ids:[202],[field]:10}]});
                  showPosterProvider('routility');renderLoop();
                }""", field)
                self.open_menu()
                expect(self.menu.get_by_role('menuitem', name='Copy to Rolimons', exact=True)).to_be_disabled()
                expect(self.page.locator('#loopCopyReason')).to_be_visible()
                self.page.evaluate('copyLoopTradeToProvider(loopTrades[0],posterProvider,loopTrades)')
                self.assertEqual(self.page.evaluate('posterLoops.rolimons.length'), 0)
                self.page.keyboard.press('Escape')

    def test_keyboard_menu_navigation_and_edge_placement(self):
        row = self.page.get_by_role('listitem', name='Trade 2', exact=True)
        row.focus()
        row.press('Shift+F10')
        expect(self.menu.get_by_role('menuitem', name='Edit', exact=True)).to_be_focused()
        self.assertLess(self.menu.get_by_role('menuitem', name='Edit', exact=True).evaluate(
            "el=>el.querySelector('svg').getBoundingClientRect().left-el.getBoundingClientRect().left"), 16)
        self.page.keyboard.press('ArrowDown')
        expect(self.menu.get_by_role('menuitem', name='Copy to RoUtility', exact=True)).to_be_focused()
        self.page.keyboard.press('End')
        expect(self.menu.get_by_role('menuitem', name='Remove', exact=True)).to_be_focused()
        self.page.keyboard.press('Escape')
        expect(self.menu).to_be_hidden()
        expect(row).to_be_focused()
        row.dispatch_event('contextmenu', {'clientX':1249,'clientY':899})
        bounds = self.menu.bounding_box()
        self.assertGreaterEqual(bounds['x'], 8)
        self.assertLessEqual(bounds['x'] + bounds['width'], 1242)
        self.assertLessEqual(bounds['y'] + bounds['height'], 892)
        self.page.locator('#posterLoopTitle').click()
        expect(self.menu).to_be_hidden()

    def test_remove_from_menu_has_undo_in_the_original_position(self):
        self.page.evaluate('window.originalTrade=loopTrades[1]')
        self.open_menu(1)
        self.menu.get_by_role('menuitem', name='Remove', exact=True).click()
        self.assertEqual(self.page.evaluate('loopTrades.map(t=>t.offer_robux)'), [100,300])
        self.page.get_by_role('button', name='Undo', exact=True).click()
        self.assertEqual(self.page.evaluate('loopTrades.map(t=>t.offer_robux)'), [100,0,300])
        self.assertTrue(self.page.evaluate('loopTrades[1]===originalTrade'))

    def test_popup_reuses_builder_nodes_and_restores_the_whole_creation_draft(self):
        self.page.evaluate("""() => {
          window.savedOffer=$('offSlots');window.savedRequest=$('reqSlots');
          customSel=['303'];outOrder=['101'];$('loopRobux').value='7';
          customFilterQ='crown';$('customFilter').value='crown';
          $('loopSearch').value='saved search';setPosterPane('output');renderBuilder();
        }""")
        self.open_menu(1)
        self.menu.get_by_role('menuitem', name='Edit', exact=True).click()
        expect(self.dialog).to_be_visible()
        expect(self.dialog).to_be_focused()
        self.assertTrue(self.page.evaluate("$('offSlots')===savedOffer && $('reqSlots')===savedRequest && document.querySelectorAll('#offSlots').length===1"))
        self.assertTrue(self.page.locator('#tab-poster').evaluate('el=>el.inert'))
        self.page.locator('#pOffCell').click()
        self.page.locator('#cc_303').click()
        self.page.locator('#pReqCell').click()
        self.page.locator('#lw_202').wait_for()
        self.page.locator('#lw_202').click()
        self.page.locator('#loopRobux').fill('99')
        self.dialog.get_by_role('button', name='Save changes', exact=True).click()
        expect(self.dialog).to_be_hidden()
        self.assertEqual(self.page.evaluate('loopTrades[1].offering'), [101,303])
        self.assertEqual(self.page.evaluate('loopTrades[1].asking_ids'), [303,202])
        self.assertEqual(self.page.evaluate('loopTrades.length'), 3)
        self.assertEqual(self.page.evaluate('[customSel,outOrder]'), [['303'],['101']])
        self.assertEqual(self.page.locator('#loopRobux').input_value(), '7')
        self.assertEqual(self.page.locator('#customFilter').input_value(), 'crown')
        self.assertEqual(self.page.locator('#loopSearch').input_value(), 'saved search')
        self.assertTrue(self.page.locator('#subtab-output').evaluate("el=>el.classList.contains('on')"))
        self.assertFalse(self.page.locator('#tab-poster').evaluate('el=>el.inert'))
        self.assertEqual(self.page.locator('#posterComposer').evaluate('el=>el.parentElement.id'), 'posterComposerHome')

    def test_popup_cancel_close_escape_and_backdrop_leave_the_loop_unchanged(self):
        for close in ('cancel','close','escape','backdrop'):
            with self.subTest(close=close):
                opener = self.page.get_by_role('button', name='Actions for trade 2', exact=True)
                opener.click()
                self.menu.get_by_role('menuitem', name='Edit', exact=True).click()
                expect(self.dialog).to_be_visible()
                self.page.locator('#loopRobux').fill('77')
                if close == 'cancel':
                    self.dialog.get_by_role('button', name='Cancel', exact=True).click()
                elif close == 'close':
                    self.dialog.get_by_role('button', name='Close trade editor', exact=True).click()
                elif close == 'escape':
                    self.page.keyboard.press('Escape')
                else:
                    self.page.mouse.click(30,150)
                expect(self.dialog).to_be_hidden()
                self.assertEqual(self.page.evaluate('loopTrades.map(t=>t.offer_robux)'), [100,0,300])
                self.assertEqual(self.page.locator('#loopRobux').input_value(), '0')
                expect(opener).to_be_focused()

    def test_popup_focus_trap_and_narrow_footer_remain_usable(self):
        fixture.edit_trade(self.page, 2)
        expect(self.dialog).to_be_visible()
        self.page.keyboard.press('Tab')
        expect(self.dialog.get_by_role('button', name='Close trade editor')).to_be_focused()
        self.page.keyboard.press('Shift+Tab')
        expect(self.dialog.get_by_role('button', name='Save changes', exact=True)).to_be_focused()
        self.page.keyboard.press('Tab')
        expect(self.dialog.get_by_role('button', name='Close trade editor')).to_be_focused()
        self.page.set_viewport_size({'width':360,'height':640})
        self.page.locator('#pReqCell').click()
        footer = self.page.locator('.trade-edit-footer').bounding_box()
        self.assertGreaterEqual(footer['y'], 0)
        self.assertLessEqual(footer['y'] + footer['height'], 640)
        self.assertTrue(self.dialog.evaluate('el=>el.scrollWidth<=el.clientWidth'))
        self.dialog.get_by_role('button', name='Cancel', exact=True).click()

    def test_invalid_robux_keeps_popup_open_and_reveals_the_error(self):
        self.page.set_viewport_size({'width':480,'height':680})
        fixture.edit_trade(self.page, 2)
        expect(self.dialog).to_be_visible()
        self.page.locator('#pOffCell').click()
        self.page.locator('#loopRobux').fill('900')
        self.dialog.get_by_role('button', name='Save changes', exact=True).click()
        expect(self.dialog).to_be_visible()
        expect(self.page.locator('#genMsg')).to_contain_text('half the offered RAP')
        self.page.wait_for_function("""() => {
          const error=$('genMsg').getBoundingClientRect(),body=$('tradeEditContent').getBoundingClientRect();
          return error.top>=body.top && error.bottom<=body.bottom;
        }""")
        self.assertEqual(self.page.evaluate('loopTrades[1].offer_robux'), 0)

    def test_uniform_cards_keep_full_item_rows_and_large_currency_values_in_bounds(self):
        self.page.evaluate("""() => {
          setPosterLoops({rolimons:[],routility:[
            {kind:'custom',offering:[101,202,303,101],asking_ids:[202,303,101,202],offer_robux:0},
            {kind:'custom',offering:[101,202,303,101],asking_ids:[202,303,101,202],offer_robux:1000000000,offer_usd:1000000000,request_robux:1000000000,request_usd:1000000000},
            {kind:'random4',asking_ids:[202,303,101,202],offer_robux:300},
            {kind:'custom',offering:[],asking_ids:[],offer_usd:15,request_usd:25}]});
          showPosterProvider('routility');renderLoop();
        }""")
        for theme in ('dark','light'):
            for width in (1250,1050,960,480,360):
                with self.subTest(theme=theme,width=width):
                    self.page.set_viewport_size({'width':width,'height':900})
                    self.page.evaluate('theme=>document.documentElement.dataset.theme=theme', theme)
                    sizes = self.page.locator('#loopList .loop-row').evaluate_all("""rows=>rows.map(row=>{
                      const box=row.getBoundingClientRect();
                      return {height:box.height,fits:row.scrollWidth<=row.clientWidth &&
                        [...row.querySelectorAll('.loop-items>*')].every(el=>{
                          const r=el.getBoundingClientRect(),p=el.closest('.loop-side').getBoundingClientRect();
                          return r.left>=p.left-.5 && r.right<=p.right+.5;
                        })};
                    })""")
                    self.assertTrue(all(size['fits'] for size in sizes), sizes)
                    self.assertLess(max(size['height'] for size in sizes)-min(size['height'] for size in sizes),1)
        self.assertEqual(self.page.locator('.loop-money [title="1,000,000,000 Robux"]').count(),2)

    def test_robux_is_centered_under_the_visible_items_on_each_side(self):
        self.page.evaluate("""() => {
          setPosterLoops({rolimons:[],routility:[1,2,3,4].map(count=>({kind:'custom',
            offering:Array(count).fill(101),asking_ids:Array(count).fill(202),
            offer_robux:100,request_robux:200}))});
          showPosterProvider('routility');renderLoop();
        }""")
        for width in (1250,1050,480,360):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width':width,'height':900})
                offsets = self.page.locator('#loopList .loop-side').evaluate_all("""sides=>sides.map(side=>{
                  const items=[...side.querySelectorAll('.loop-items>img')];
                  const left=items[0].getBoundingClientRect().left;
                  const right=items[items.length-1].getBoundingClientRect().right;
                  const money=side.querySelector('.rbxwrap').getBoundingClientRect();
                  return Math.abs((left+right-money.left-money.right)/2);
                })""")
                self.assertTrue(all(offset<.6 for offset in offsets), offsets)


if __name__ == '__main__':
    unittest.main()
