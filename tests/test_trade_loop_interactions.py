"""Offline mouse, keyboard, editing, and persistence checks for Ad Poster trades."""
import unittest

from playwright.sync_api import expect
from tests import test_thumbnail_stability as fixture


class TradeLoopInteractions(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixture.ThumbnailStabilityTests.setUp(self)
        self.page.evaluate("""() => {
          setPosterLoops({rolimons:[10,20,30].map((n,i)=>({kind:'custom',
            offering:[101],asking_ids:[202],asking_tags:[],offer_robux:n})),routility:[]});
          renderLoop();
        }""")
        self.page.locator('#loopList').scroll_into_view_if_needed()
        self.writes = []
        self.page.on('request', lambda request: self.writes.append(request.post_data_json)
                     if request.url.endswith('/api/config') and request.method == 'POST'
                     and 'trade_loops' in request.post_data_json.get('poster', {}) else None)

    def order(self):
        return self.page.evaluate('loopTrades.map(trade=>trade.offer_robux)')

    def start_drag(self, index=0):
        row = self.page.locator('#loopList .loop-row').nth(index)
        row.scroll_into_view_if_needed()
        box = row.locator('.loop-grip').bounding_box()
        x, y = box['x'] + box['width']/2, box['y'] + box['height']/2
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + 7, y)
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(1)
        return x, y

    def drag_after(self, source, target, copy=False):
        if copy:
            self.page.keyboard.down('Control')
        self.start_drag(source)
        rows = self.page.locator('#loopList .loop-row')
        box = rows.nth(target).bounding_box()
        grid = rows.nth(0).bounding_box()['y'] == rows.nth(1).bounding_box()['y']
        x = box['x'] + box['width'] - 5 if grid else box['x'] + box['width']/2
        y = box['y'] + box['height']/2 if grid else box['y'] + box['height'] - 5
        self.page.mouse.move(x, y, steps=5)
        expect(self.page.locator('.loop-drop-marker')).to_be_visible()
        self.page.mouse.up()
        if copy:
            self.page.keyboard.up('Control')
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(0)

    def test_enter_saves_loop_and_f2_opens_alert_item_filters(self):
        field = self.page.get_by_label('Save name', exact=True)
        field.fill('Fixture loop')
        with self.page.expect_request(lambda r: '/api/loops' in r.url and r.method == 'POST') as save:
            field.press('Enter')
        self.assertEqual(save.value.post_data_json['name'], 'Fixture loop')
        self.assertEqual(len(save.value.post_data_json['trades']), 3)
        self.page.locator('[data-tab="alerts"]').click()
        self.page.locator('#aInvCell').click()
        self.page.locator('#ic_101').press('F2')
        expect(self.page.locator('#filterModal')).to_be_visible()
        self.page.keyboard.press('Escape')
        expect(self.page.locator('#filterModal')).to_be_hidden()

    def test_small_drift_and_button_presses_do_not_drag_or_publish(self):
        row = self.page.locator('#loopList .loop-row').first
        box = row.locator('.loop-grip').bounding_box()
        x, y = box['x'] + 20, box['y'] + 5
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + 3, y + 2)
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(0)
        self.page.mouse.up()
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])

        button = self.page.get_by_role('button', name='Actions for trade 1', exact=True)
        box = button.bounding_box()
        self.page.mouse.move(box['x'] + 10, box['y'] + 10)
        self.page.mouse.down()
        self.page.mouse.move(box['x'] + 17, box['y'] + 10)
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(0)
        self.page.mouse.up()
        expect(self.page.get_by_role('menu', name='Trade actions')).to_be_visible()
        self.page.get_by_role('menuitem', name='Edit', exact=True).click()
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])

    def test_whole_card_can_drag_with_a_normal_cursor_before_the_threshold(self):
        row = self.page.locator('#loopList .loop-row').first
        expect(row).to_have_css('cursor', 'default')
        expect(row.locator('.loop-grip')).to_have_css('cursor', 'grab')
        box = row.locator('.loop-preview').bounding_box()
        self.page.mouse.move(box['x'] + box['width']/2, box['y'] + 10)
        self.page.mouse.down()
        self.page.mouse.move(box['x'] + box['width']/2 + 25, box['y'] + 30)
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(1)
        expect(self.page.locator('body')).to_have_css('cursor', 'grabbing')
        self.page.keyboard.press('Escape')
        self.page.mouse.up()
        self.assertEqual(self.order(), [10,20,30])
        self.assertEqual(self.writes, [])
        self.start_drag()
        self.page.keyboard.press('Escape')
        self.page.mouse.up()

    def test_drag_commits_only_on_release_and_publishes_the_order(self):
        self.start_drag()
        # Catalog/thumbnail refreshes may land after the gesture has started.
        self.page.evaluate('renderLoop();renderLoop()')
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(1)
        box = self.page.locator('#loopList .loop-row').nth(2).bounding_box()
        self.page.mouse.move(box['x'] + box['width'] - 5, box['y'] + box['height']/2)
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])
        with self.page.expect_request(lambda request: request.url.endswith('/api/config')
                                     and 'trade_loops' in (request.post_data_json or {}).get('poster', {})):
            self.page.mouse.up()
        self.assertEqual(self.order(), [20, 30, 10])
        self.assertEqual([trade['offer_robux'] for trade in self.writes[-1]['poster']['trade_loops']['rolimons']],
                         [20, 30, 10])

    def test_escape_and_outside_release_cancel_and_noop_drops_do_not_publish(self):
        self.start_drag()
        self.page.keyboard.press('Escape')
        self.page.mouse.up()
        self.assertEqual(self.order(), [10, 20, 30])
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(0)
        self.start_drag()
        self.page.mouse.move(3, 5)
        self.page.mouse.up()
        self.assertEqual(self.order(), [10, 20, 30])
        self.drag_after(0, 0)
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])

    def test_ctrl_drag_duplicates_an_independent_trade(self):
        self.drag_after(0, 1, copy=True)
        self.assertEqual(self.order(), [10, 20, 10, 30])
        self.assertTrue(self.page.evaluate('loopTrades[0] !== loopTrades[2] && loopTrades[0].offering !== loopTrades[2].offering'))
        self.page.evaluate('loopTrades[2].offering.push(303)')
        self.assertEqual(self.page.evaluate('loopTrades[0].offering'), [101])

    def test_modifier_can_change_during_drag_and_long_loops_auto_scroll(self):
        self.start_drag()
        self.page.keyboard.down('Control')
        expect(self.page.locator('.loop-drag-ghost')).to_have_class('loop-row loop-drag-ghost is-copy')
        self.page.keyboard.up('Control')
        expect(self.page.locator('.loop-drag-ghost')).not_to_have_class('loop-row loop-drag-ghost is-copy')
        self.page.keyboard.press('Escape')
        self.page.mouse.up()
        self.page.evaluate("""() => {
          setPosterLoops({...posterLoops,rolimons:Array.from({length:40},(_,i)=>({
            kind:'custom',offering:[101],asking_ids:[202],offer_robux:i}))});renderLoop();
        }""")
        self.start_drag()
        initial = self.page.locator('main').evaluate('el=>el.scrollTop')
        self.page.mouse.move(400, 890)
        self.page.wait_for_function('initial=>document.querySelector("main").scrollTop>initial+40', arg=initial)
        self.page.keyboard.press('Escape')
        self.page.mouse.up()
        self.assertEqual(self.order(), list(range(40)))
        self.assertEqual(self.writes, [])

    def test_keyboard_reorder_and_duplicate_leave_button_shortcuts_alone(self):
        row = self.page.locator('#loopList .loop-row').first
        row.focus()
        row.press('Alt+ArrowDown')
        self.assertEqual(self.order(), [20, 10, 30])
        self.page.locator('#loopList .loop-row').nth(1).press('Control+d')
        self.assertEqual(self.order(), [20, 10, 10, 30])
        self.page.get_by_role('button', name='Actions for trade 1', exact=True).focus()
        self.page.keyboard.press('Alt+ArrowDown')
        self.assertEqual(self.order(), [20, 10, 10, 30])

    def test_edit_save_follows_the_trade_after_reorder_and_restores_creation_draft(self):
        self.page.evaluate("customSel=['303'];outOrder=['101'];$('loopRobux').value='7';renderBuilder()")
        fixture.edit_trade(self.page, 2)
        expect(self.page.locator('#tradeEditTitle')).to_have_text('Edit trade 2')
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])
        self.page.evaluate("moveTrade(1,1)")
        expect(self.page.locator('#tradeEditTitle')).to_have_text('Edit trade 3')
        self.page.locator('#loopRobux').fill('99')
        self.page.get_by_role('button', name='Save changes', exact=True).click()
        self.assertEqual(self.order(), [10, 30, 99])
        expect(self.page.locator('#tradeEditOverlay')).to_be_hidden()
        self.assertEqual(self.page.evaluate('[customSel,outOrder]'), [['303'], ['101']])
        self.assertEqual(self.page.locator('#loopRobux').input_value(), '7')

    def test_cancel_keeps_original_and_delete_during_edit_does_not_resurrect_it(self):
        fixture.edit_trade(self.page, 2)
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.page.locator('#loopRobux').fill('999')
        self.page.locator('#tradeEditOverlay').get_by_role('button', name='Cancel').click()
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])
        fixture.edit_trade(self.page, 2)
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.page.evaluate('removeTrade(1)')
        self.assertEqual(self.order(), [10, 30])
        expect(self.page.locator('#tradeEditOverlay')).to_be_hidden()
        expect(self.page.locator('#genTradeBtn')).to_have_text('Generate trade')

    def test_external_provider_switch_and_loading_cancel_the_dialog_safely(self):
        fixture.edit_trade(self.page, 2)
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.page.locator('#loopRobux').fill('88')
        self.page.evaluate("showPosterProvider('routility')")
        expect(self.page.locator('#tradeEditOverlay')).to_be_hidden()
        self.page.locator('#posterTabRolimons').click()
        self.assertEqual(self.page.locator('#loopRobux').input_value(), '0')
        self.assertEqual(self.order(), [10, 20, 30])
        fixture.edit_trade(self.page, 2)
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.page.evaluate("setPosterLoops({...posterLoops,rolimons:[{kind:'custom',offering:[303],asking_ids:[101],offer_robux:55}]});renderLoop()")
        expect(self.page.locator('#tradeEditOverlay')).to_be_hidden()
        self.assertEqual(self.order(), [55])
        self.assertEqual(self.page.locator('#loopRobux').input_value(), '0')

    def test_unavailable_edit_anyway_keeps_the_row_until_saved(self):
        self.page.route('**/api/inventory', lambda route: route.fulfill(json={'cards':[]}))
        fixture.edit_trade(self.page, 2)
        self.page.locator('#unavailLoadBtn').click()
        expect(self.page.locator('#tradeEditOverlay')).to_be_visible()
        self.assertEqual(self.order(), [10, 20, 30])
        self.assertEqual(self.writes, [])

    def test_delayed_inventory_check_cannot_reopen_a_deleted_trade(self):
        held = []
        self.page.route('**/api/inventory', lambda route: held.append(route))
        with self.page.expect_request('**/api/inventory'):
            fixture.edit_trade(self.page, 2)
        self.page.get_by_role('listitem', name='Trade 2', exact=True).click(button='right')
        self.page.get_by_role('menuitem', name='Remove', exact=True).click()
        with self.page.expect_response('**/api/inventory'):
            held[0].fulfill(json={'cards':fixture.CARDS})
        self.page.evaluate('()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
        self.assertEqual(self.order(), [10, 30])
        expect(self.page.locator('#tradeEditOverlay')).to_be_hidden()

    def test_one_column_reorders_and_dense_previews_fit_both_themes(self):
        self.page.set_viewport_size({'width':700,'height':900})
        # Resizing turns two columns into one. The original scroll position
        # can leave the last drop target below the viewport.
        self.page.locator('#loopList').scroll_into_view_if_needed()
        self.drag_after(0, 2)
        self.assertEqual(self.order(), [20, 30, 10])
        self.page.evaluate("""() => {
          loopTrades.forEach(t=>{t.offering=[101,202,303,101];t.asking_ids=[303,202,101,303];});
          renderLoop();
        }""")
        for theme in ('dark', 'light'):
            for width in (1250,960,700,480,360):
                with self.subTest(theme=theme,width=width):
                    self.page.set_viewport_size({'width':width,'height':900})
                    self.page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
                    self.page.locator('#loopList').scroll_into_view_if_needed()
                    self.assertTrue(self.page.locator('#loopList .loop-row').evaluate_all("""rows=>rows.every(row=>{
                      const box=row.getBoundingClientRect();
                      return row.scrollWidth<=row.clientWidth && [...row.querySelectorAll('img,.mini,.loop-menu-trigger')].every(el=>{
                        const rect=el.getBoundingClientRect();return rect.left>=box.left && rect.right<=box.right;
                      });
                    })"""))


if __name__ == '__main__':
    unittest.main()
