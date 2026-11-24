"""Offline browser coverage for every item-image surface in Rolimons App."""
from copy import deepcopy
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from flask import Flask, jsonify, render_template, request
from playwright.sync_api import sync_playwright
from core.config import _DEFAULTS

ROOT=Path(__file__).resolve().parents[1]
app=Flask(__name__,template_folder=str(ROOT/'webui/templates'),static_folder=str(ROOT/'webui/static'))
CARDS=[dict(id=str(n),name='Fixture crown '+str(n),acronym='FC',copies=3,held=0,
            value=1000,rap=900,image_url='/static/item-badges/rare.png',badges=[])
       for n in (101,202,303)]

@app.get('/')
def index():
    return render_template('index.html')

@app.route('/api/<path:path>',methods=['GET','POST','DELETE'])
def api(path):
    if path=='config':
        config=deepcopy(_DEFAULTS)
        config['poster']['player_id']='77'
        return jsonify(config)
    if path in ('inventory','poster/inventory'):
        return jsonify(cards=CARDS,revision=1,player_id='77')
    if path.startswith('catalog/'):
        return jsonify(rows=CARDS)
    if path.endswith('/start') or path.endswith('/send'):
        return jsonify(error='Offline fixture never sends'),403
    return jsonify(ok=True,running=False,connected=False,loops=[],setups=[],tags=[],ids=[])


class ThumbnailStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw=sync_playwright().start()
        cls.browser=cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.client=app.test_client()
        self.page=self.browser.new_page(viewport={'width':1250,'height':900})
        self.page.set_default_timeout(5000)
        def serve(route):
            url=urlsplit(route.request.url)
            if url.hostname!='rolimons.test':
                return route.abort()
            response=self.client.open(url.path+('?' + url.query if url.query else ''),
                method=route.request.method,data=route.request.post_data,
                content_type=route.request.headers.get('content-type'))
            route.fulfill(status=response.status_code,body=response.data,content_type=response.content_type)
            response.close()
        self.page.route('**/*',serve)
        self.page.goto('http://rolimons.test/')
        self.page.wait_for_function('cfgLoaded&&customCards.length===3')

    def tearDown(self):
        self.page.close()

    def remember(self,selector):
        self.page.wait_for_function("s=>document.querySelectorAll(s).length>0&&[...document.querySelectorAll(s)].every(i=>i.complete&&i.naturalWidth>0)",arg=selector)
        self.page.evaluate("s=>{window.before=[...document.querySelectorAll(s)];window.loads=0;before.forEach(i=>i.addEventListener('load',()=>loads++));}",selector)

    def unchanged(self,selector):
        self.page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        self.assertTrue(self.page.evaluate("s=>{const after=[...document.querySelectorAll(s)];return loads===0&&after.length===before.length&&after.every((img,n)=>img===before[n]&&img.isConnected&&img.complete&&img.naturalWidth>0&&getComputedStyle(img).display!=='none');}",selector))

    def test_poster_and_alert_slots_and_grids_do_not_reload(self):
        self.page.evaluate("posterFocus('offer')")
        self.remember('#customGrid .invimg>img')
        self.page.locator('#cc_101').click()
        self.page.locator('#cc_101').click()
        self.unchanged('#customGrid .invimg>img')
        self.assertEqual(self.page.evaluate('customSel'),['101','101'])
        self.remember('#offSlots .slot>img')
        self.page.locator('#loopRobux').fill('10')
        self.page.evaluate('renderBuilder();renderBuilder()')
        self.unchanged('#offSlots .slot>img')
        self.remember('#invGrid .invimg>img')
        self.page.evaluate('renderInvGrid();renderInvGrid()')
        self.unchanged('#invGrid .invimg>img')
        self.page.evaluate("toggleInv('101',{});toggleInv('101',{})")
        self.remember('#invCell img')
        self.page.evaluate('renderPickCells();renderPickCells()')
        self.unchanged('#invCell img')

    def test_catalogs_staged_items_and_loop_previews_do_not_reload(self):
        for load,selector in [('searchCatalog()','#wantList .invimg>img'),
                              ('searchCatalogLoop()','#loopWantList .invimg>img'),
                              ('pickerSearch()','#snipeList .invimg>img')]:
            self.page.evaluate(load)
            self.remember(selector)
            self.page.evaluate(load)
            self.unchanged(selector)
        self.page.evaluate("()=>{for(const c of customCards)snipeCache[c.id]=c;stagedInfo.ids=customCards.map(c=>c.id);renderStagedPane();}")
        self.remember('#stagedCell .invimg>img')
        self.page.evaluate('renderStagedPane();renderStagedPane()')
        self.unchanged('#stagedCell .invimg>img')
        self.page.evaluate("()=>{loopTrades=[{offering:['101'],asking_ids:['202'],asking_tags:[],offer_robux:0}];renderLoop();}")
        self.remember('#loopList img')
        self.page.evaluate('renderLoop();renderLoop()')
        self.unchanged('#loopList img')

    def test_value_and_demand_sorts_match_visible_item_data(self):
        self.page.evaluate("""() => {
            posterFocus('offer');
            Object.assign(customCards[0], {value: 1000, rap: 2000, demand: '0'});
            Object.assign(customCards[1], {value: 0, rap: 1500, demand: '4'});
            Object.assign(customCards[2], {value: 1100, demand: 2.5});
            renderCustomGrid();
        }""")
        cards = self.page.locator('#customGrid [id^="cc_"]:not(#cc___RANDOM__)')
        sort = self.page.locator('#customSort')
        for mode, order in (('value', ['cc_202', 'cc_303', 'cc_101']),
                            ('demand', ['cc_202', 'cc_101', 'cc_303'])):
            with self.subTest(mode=mode):
                sort.select_option(mode)
                self.assertEqual(cards.evaluate_all('cards => cards.map(card => card.id)'), order)
        self.assertIn('RAP 1.5k', self.page.locator('#cc_202 .invmeta').inner_text())
        self.assertEqual(self.page.locator('#cc_202 .demand').get_attribute('aria-label'),
                         'Demand: amazing')
        self.assertEqual(self.page.locator('#cc_303 .demand').count(), 0)

    def test_filter_badges_follow_saved_ranges_on_both_grids(self):
        self.page.evaluate("""async () => {
            await searchCatalog();
            openFilter('101', 'inv');
            $('fMin').value = '1000';
            await saveFilter();
            openFilter('202', 'want');
            $('fMax').value = '2000';
            await saveFilter();
        }""")
        inventory_badge = self.page.locator('#ic_101 .fbadge')
        wanted_badge = self.page.locator('#wl_202 .fbadge')
        for rerender in (False, True):
            if rerender:
                self.page.evaluate('async () => { renderInvGrid(); await searchCatalog(); }')
            self.assertEqual(inventory_badge.get_attribute('aria-label'), 'Range 1.0k–∞')
            self.assertEqual(wanted_badge.get_attribute('aria-label'), 'Range 0–2.0k')

        self.page.evaluate("openFilter('202', 'want'); clearFilter()")
        self.assertEqual(wanted_badge.count(), 0)
        self.assertEqual(inventory_badge.count(), 1)

    def test_settings_save_shows_api_validation_message(self):
        message = 'hold_scope must be off, all, or watched'
        self.page.route('**/api/config',
                        lambda route: route.fulfill(status=400, json={'error': message}))
        self.page.evaluate("openSettings(); saveCfg('settings')")
        status = self.page.locator('#settingsSaved')
        self.assertEqual(status.text_content(), 'Error: ' + message)
        self.assertEqual(status.get_attribute('role'), 'alert')
