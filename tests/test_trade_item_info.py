"""Offline coverage for item details, dismissal, placement, and catalog text safety."""
import unittest

from playwright.sync_api import expect
from tests import test_thumbnail_stability as fixture


class TradeItemInfoTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixture.ThumbnailStabilityTests.setUp(self)
        self.page.wait_for_load_state('networkidle')
        self.page.evaluate("""() => {
          setPosterLoops({rolimons:[
            {kind:'custom',offering:[101,202],asking_ids:[303],offer_robux:100},
            {kind:'top4',asking_ids:[202,303]},
            {kind:'random4',asking_ids:[202,303]}],routility:[]});renderLoop();
        }""")
        self.item = self.page.locator('#loopList [data-loop-item="101"]').first
        self.tooltip = self.page.get_by_role('tooltip')

    def field(self, name):
        return self.page.locator(f'#loopItemTooltip [data-info="{name}"]')

    def test_catalog_names_are_plain_text(self):
        name = '<img src=x onerror="window.infoInjected=true"> & <script>bad()</script>'
        self.page.evaluate("""name=>{
          for(const card of [...customCards,...Object.values(outCache)]) if(String(card.id)==='101')card.name=name;
          renderLoop();
        }""", name)
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        expect(self.field('name')).to_have_text(name)
        self.assertEqual(self.tooltip.locator('img').count(),1)
        self.assertFalse(self.page.evaluate('Boolean(window.infoInjected)'))
        self.assertIsNone(self.item.get_attribute('title'))
        self.assertIsNone(self.item.locator('xpath=ancestor::*[@data-trade-key]').get_attribute('title'))

    def test_delayed_hover_shows_loaded_details_without_catalog_requests(self):
        self.page.evaluate("""() => {
          const original=window.fetch;window.infoFetches=[];
          window.fetch=(url,...args)=>{
            if(/api\\/(catalog|inventory)/.test(String(url)))infoFetches.push(String(url));
            return original(url,...args);
          };
        }""")
        self.item.hover()
        expect(self.tooltip).to_be_hidden()
        expect(self.tooltip).to_be_visible()
        expect(self.field('name')).to_have_text('Fixture crown 101')
        expect(self.field('source')).to_have_text('Rolimons')
        expect(self.field('value')).to_have_text('1,000')
        expect(self.field('rap')).to_have_text('900')
        expect(self.field('demand')).to_have_text('Low')
        expect(self.item).to_have_attribute('aria-describedby','loopItemTooltip')
        self.assertEqual(self.page.evaluate('infoFetches'),[])

    def test_quick_hover_leaving_escape_and_keyboard_focus(self):
        self.page.evaluate("document.addEventListener('keydown',event=>{if(event.key==='Escape')window.pendingEscapeReached=true;})")
        self.item.hover()
        self.page.keyboard.press('Escape')
        self.assertTrue(self.page.evaluate('window.pendingEscapeReached'))
        self.page.mouse.move(30,150)
        expect(self.tooltip).to_be_hidden()
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        self.tooltip.hover()
        expect(self.tooltip).to_be_visible()
        self.page.mouse.move(30,150)
        expect(self.tooltip).to_be_hidden()
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        self.page.keyboard.press('Escape')
        expect(self.tooltip).to_be_hidden()
        self.assertIsNone(self.item.get_attribute('aria-describedby'))
        expect(self.item).to_be_focused()
        self.page.get_by_role('button',name='Actions for trade 1',exact=True).focus()
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        self.page.get_by_role('button',name='Actions for trade 1',exact=True).focus()
        expect(self.tooltip).to_be_hidden()

    def test_details_use_selected_ro_utility_values_and_demand(self):
        self.page.evaluate("""() => {
          displayValueBasis='routility_value';
          adPrices['101']={routility_value:1400,routility_usd:25.5,demand:'amazing'};
        }""")
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        expect(self.field('source')).to_have_text('RoUtility')
        expect(self.field('value')).to_have_text('1,400')
        expect(self.field('rap')).to_have_text('900')
        expect(self.field('demand')).to_have_text('Amazing')
        self.page.mouse.move(30,150)
        expect(self.tooltip).to_be_hidden()
        self.page.evaluate("displayValueBasis='routility_usd'")
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        expect(self.field('valueLabel')).to_have_text('Value (USD)')
        expect(self.field('value')).to_have_text('$25.50')

    def test_missing_data_and_unvalued_items_have_explicit_fallbacks(self):
        self.page.evaluate("""() => {
          for(const card of [...customCards,...Object.values(outCache)]) if(String(card.id)==='101'){
            card.value=0;card.rap=null;card.demand=-1;
          }
          loopTrades.push({kind:'custom',offering:[999],asking_ids:[202]});renderLoop();
        }""")
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        expect(self.field('value')).to_have_text('Not valued')
        expect(self.field('rap')).to_have_text('Unavailable')
        expect(self.field('demand')).to_have_text('Unknown')
        unknown = self.page.locator('[data-loop-item="999"]')
        unknown.hover()
        expect(self.field('name')).to_have_text('Item 999')
        expect(self.field('value')).to_have_text('Unavailable')
        expect(self.field('rap')).to_have_text('Unavailable')

    def test_dragging_and_both_menu_opening_methods_dismiss_details(self):
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        box = self.item.bounding_box()
        self.page.mouse.move(box['x']+10,box['y']+10)
        self.page.mouse.down()
        self.page.mouse.move(box['x']+20,box['y']+20)
        expect(self.page.locator('.loop-drag-ghost')).to_have_count(1)
        expect(self.tooltip).to_be_hidden()
        self.page.keyboard.press('Escape')
        self.page.mouse.up()
        self.page.get_by_role('listitem',name='Trade 1',exact=True).focus()
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        self.item.press('Shift+F10')
        expect(self.page.get_by_role('menu',name='Trade actions')).to_be_visible()
        expect(self.tooltip).to_be_hidden()
        self.page.keyboard.press('Escape')
        self.page.mouse.move(30,150)
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        self.item.click(button='right')
        expect(self.page.get_by_role('menu',name='Trade actions')).to_be_visible()
        expect(self.tooltip).to_be_hidden()

    def test_tooltip_fits_the_viewport_and_hides_when_items_are_replaced(self):
        for width,height in ((1250,900),(360,640)):
            with self.subTest(width=width):
                self.page.set_viewport_size({'width':width,'height':height})
                last = self.page.locator('#loopList [data-loop-item]').last
                last.hover()
                expect(self.tooltip).to_be_visible()
                rect=self.tooltip.bounding_box()
                self.assertGreaterEqual(rect['x'],8)
                self.assertGreaterEqual(rect['y'],8)
                self.assertLessEqual(rect['x']+rect['width'],width-8)
                self.assertLessEqual(rect['y']+rect['height'],height-8)
                self.page.mouse.move(30,150)
                expect(self.tooltip).to_be_hidden()
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        self.page.evaluate('setPosterLoops({rolimons:[],routility:[]});renderLoop()')
        expect(self.tooltip).to_be_hidden()

    def test_random_and_tag_icons_do_not_show_misleading_item_details(self):
        row=self.page.get_by_role('listitem',name='Trade 3',exact=True)
        random=row.locator('.loop-items .mini').first
        random.hover()
        self.assertIsNone(random.get_attribute('data-loop-item'))
        expect(self.tooltip).to_be_hidden()
        self.page.evaluate("""() => {
          tagList=[{id:1,label:'Adds',icon:'/static/item-badges/rare.png'}];
          loopTrades[0].asking_tags=[1];renderLoop();
        }""")
        tag=self.page.get_by_role('listitem',name='Trade 1',exact=True).get_by_role('img',name='#Adds',exact=True)
        tag.hover()
        self.assertIsNone(tag.get_attribute('data-loop-item'))
        expect(self.tooltip).to_be_hidden()


if __name__ == '__main__':
    unittest.main()
