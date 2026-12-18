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
        self.tooltip = self.page.locator('#loopItemTooltip')

    def field(self, name):
        return self.page.locator(f'#loopItemTooltip [data-info="{name}"]')

    def test_ro_utility_usd_and_real_demand_labels_are_consistent(self):
        self.item.hover();expect(self.tooltip).to_be_visible()
        expect(self.field('usd')).to_be_visible()
        self.page.evaluate("displayValueBasis='routility_value';adPrices['101']={routility_value:1400,routility_usd:25.5,demand:'Very High'};loopItemInfo.refresh()")
        expect(self.field('usd')).to_have_text('$25.50')
        expect(self.field('usd')).to_be_visible()
        for label in ('Very Low','Low','Normal','High','Very High','Rare','Demand Rare','Low Demand Rare'):
            self.page.evaluate("label=>{adPrices['101'].demand=label;loopItemInfo.refresh()}",label)
            expect(self.field('demand')).to_have_text(label)
        self.page.evaluate("displayValueBasis='rolimons_value';loopItemInfo.refresh()")
        expect(self.field('usd')).to_have_text('$25.50')
        expect(self.field('usd')).to_be_visible()
        self.page.evaluate("adPrices['101'].routility_usd=null;loopItemInfo.refresh()")
        expect(self.field('usd')).to_have_text('Unavailable')

    def test_repeated_provider_switches_use_cached_prices_and_preserve_images(self):
        self.item.hover();expect(self.tooltip).to_be_visible()
        requests=[]
        self.page.on('request',lambda req:requests.append(req.url) if '/api/catalog/prices' in req.url else None)
        self.page.evaluate('window.loopImages=[...document.querySelectorAll("#loopList img")]')
        for _ in range(4):
            self.page.locator('#tradeItemSource').click()
            self.page.wait_for_function('!basisSaving')
            expect(self.tooltip).to_be_visible()
            self.assertTrue(self.page.evaluate('loopImages.every(image=>image.isConnected&&image.complete)'))
        self.assertEqual(requests,[])

    def test_catalog_names_are_plain_text(self):
        name = '<img src=x onerror="window.infoInjected=true"> & <script>bad()</script>'
        self.page.evaluate("""name=>{
          for(const card of [...customCards,...Object.values(outCache)]) if(String(card.id)==='101')card.name=name;
          renderLoop();
        }""", name)
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        expect(self.field('name')).to_have_text(name)
        expect(self.tooltip.locator('img')).to_have_count(1)
        expect(self.tooltip.locator('#tradeItemSource img')).to_be_visible()
        expect(self.field('name').locator('*')).to_have_count(0)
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
        expect(self.field('valueLabel')).to_have_text('Value')
        expect(self.field('usd')).to_have_text('$25.50')

    def test_source_icon_switches_the_shared_source_and_spins_without_closing(self):
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        button=self.page.get_by_role('button',name='Show values and demand from RoUtility',exact=True)
        with self.page.expect_request(lambda request: request.url.endswith('/api/config') and request.method=='POST') as request:
            button.click()
        self.assertEqual(request.value.post_data_json,{'trade_alerts':{'display_value_basis':'routility_value'}})
        expect(self.tooltip).to_be_visible()
        expect(self.field('source')).to_have_text('RoUtility')
        expect(self.field('value')).to_have_text('1,300')
        expect(self.field('demand')).to_have_text('High')
        expect(self.field('icon')).to_have_css('animation-name','sourceSpin')
        expect(self.page.locator('#alertDisplayBasis')).to_have_attribute('aria-label','Show values and demand from RoUtility')
        self.page.get_by_role('button',name='Show values and demand from Rolimons',exact=True).click()
        expect(self.field('source')).to_have_text('Rolimons')
        expect(self.field('value')).to_have_text('1,000')
        expect(self.field('demand')).to_have_text('Low')

    def test_source_button_is_keyboard_accessible_and_respects_reduced_motion(self):
        self.page.emulate_media(reduced_motion='reduce')
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        self.page.keyboard.press('Tab')
        button=self.page.locator('#tradeItemSource')
        expect(button).to_be_focused()
        self.page.keyboard.press('Enter')
        expect(self.field('source')).to_have_text('RoUtility')
        expect(self.field('icon')).to_have_css('animation-name','none')
        self.page.keyboard.press('Escape')
        expect(self.tooltip).to_be_hidden()
        expect(self.item).to_be_focused()

    def test_failed_source_save_keeps_the_current_source_and_shows_the_error(self):
        self.page.route('**/api/config',lambda route:route.fulfill(status=503,json={'error':'offline'}))
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        self.page.locator('#tradeItemSource').click()
        expect(self.field('error')).to_be_visible()
        expect(self.tooltip).to_be_visible()
        expect(self.field('source')).to_have_text('Rolimons')
        self.assertFalse(self.page.evaluate('basisSaving'))
        self.assertIsNone(self.page.locator('#tradeItemSource').get_attribute('aria-disabled'))

    def test_resize_keeps_keyboard_focused_details_on_screen(self):
        self.item.focus()
        expect(self.tooltip).to_be_visible()
        for width in (360, 1250):
            self.page.set_viewport_size({"width": width, "height": 900})
            self.page.evaluate("()=>new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
            expect(self.item).to_be_focused()
            expect(self.tooltip).to_be_visible()
            box = self.tooltip.bounding_box()
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], width)

    def test_badges_match_existing_order_and_appear_to_the_right_of_the_name(self):
        self.page.evaluate("""() => {
          for(const card of [...customCards,...Object.values(outCache)])if(String(card.id)==='101')
            card.badges=['rare','projected','ultra-rare','hoarded','hyped','<img src=x onerror=alert(1)>'];
        }""")
        self.item.hover()
        expect(self.tooltip).to_be_visible()
        self.assertEqual(self.field('badges').locator('[data-badge]').evaluate_all('els=>els.map(el=>el.dataset.badge)'),
                         ['projected','hyped','hoarded','ultra-rare'])
        for width in (1250,360):
            self.page.set_viewport_size({'width':width,'height':900})
            self.page.get_by_role('button',name='Actions for trade 1',exact=True).focus()
            self.item.focus()
            expect(self.tooltip).to_be_visible()
            name=self.field('name').bounding_box();badges=self.field('badges').bounding_box()
            self.assertGreaterEqual(badges['x'],name['x']+name['width'])
            self.assertTrue(self.tooltip.evaluate('el=>el.scrollWidth<=el.clientWidth'))
        self.page.evaluate("""() => {
          for(const card of [...customCards,...Object.values(outCache)])if(String(card.id)==='101')card.badges=['rare'];
          renderLoop();
        }""")
        expect(self.field('badges').get_by_role('img',name='Rare: Very few copies exist.',exact=True)).to_be_visible()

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
