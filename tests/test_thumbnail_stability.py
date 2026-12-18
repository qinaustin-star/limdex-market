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
            value=1000,rap=900,demand=1,image_url='/static/item-badges/rare.png',badges=[])
       for n in (101,202,303)]

@app.get('/')
def index():
    return render_template('index.html')

@app.route('/api/<path:path>',methods=['GET','POST','DELETE'])
def api(path):
    if path == 'extensions':
        return jsonify(catalog=False, adurite=False, credentials=False, staged=False)
    if path=='config':
        config=deepcopy(_DEFAULTS)
        config['poster']['player_id']='77'
        return jsonify(config)
    if path in ('inventory','poster/inventory'):
        return jsonify(cards=CARDS,revision=1,player_id='77')
    if path == 'tags':
        return jsonify([])
    if path == 'catalog/prices':
        return jsonify(prices={str(item): {"routility_value": value, "demand": "high"}
                               for item, value in ((101, 1300), (202, 1900), (303, 1400))})
    if path.startswith('catalog/'):
        return jsonify(rows=CARDS)
    if path.endswith('/start') or path.endswith('/send'):
        return jsonify(error='Offline fixture never sends'),403
    if path == 'poster/status':
        return jsonify(running=False, daily_posted=8, routility_daily_posted=12, daily_cap=60)
    if path == 'loops' and request.method == 'POST':
        return jsonify(ok=True, name=request.json['name'])
    return jsonify(ok=True,running=False,connected=False,loops=[],setups=[],tags=[],ids=[])


def edit_trade(page, number):
    page.get_by_role('button', name=f'Actions for trade {number}', exact=True).click()
    page.get_by_role('menuitem', name='Edit', exact=True).click()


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

    def test_inventory_counts_stay_separate_in_narrow_windows(self):
        page = self.page
        page.locator('[data-tab="alerts"]').click()
        page.evaluate("toggleInv('101',{});renderPickCells()")
        page.locator('#aInvCell').click()
        tile = page.locator('#ic_101')
        tile.wait_for()
        for count in (100, 1000, 10000):
            page.evaluate("""x => {
                Object.assign(invCards.find(c=>c.id==='101'),{held:x,copies:x});
                renderInvGrid();
            }""", count)
            for width in (320, 700, 701, 740, 800, 850, 900, 901, 959, 960, 1140):
                page.set_viewport_size({'width':width,'height':750})
                self.assertTrue(tile.evaluate("""card => {
                    const copies=card.querySelector('.invcopies').getBoundingClientRect();
                    const held=card.querySelector('.cbadge').getBoundingClientRect();
                    return copies.width>0 && held.width>0 && copies.right+2<=held.left;
                }"""), (count, width))

    def test_both_trade_sides_and_held_offer_badges_fit_in_compact_windows(self):
        self.page.evaluate("""() => {
            Object.assign(customCards.find(c=>c.id==='101'), {
              held:10000, badges:['projected','hyped','hoarded','rare']
            });
            customSel=['101'];
            armedReq=0;
            renderBuilder();
        }""")
        tile = self.page.locator('#offSlots .slot').first
        for width in (320, 367, 368, 375, 376, 390, 480, 599, 600, 620, 621, 680, 768, 900, 901, 960):
            self.page.set_viewport_size({'width':width,'height':600})
            self.assertTrue(self.page.evaluate("""() => {
                const offer=$('pOffCell').getBoundingClientRect();
                const request=$('pReqCell').getBoundingClientRect();
                const slot=$('reqSlots').firstElementChild;
                return offer.top===request.top && offer.left>=0 && offer.right<request.left &&
                  request.right<=innerWidth && Math.max(offer.bottom,request.bottom)<=innerHeight &&
                  slot.textContent.trim()==='SELECT' && slot.scrollWidth<=slot.clientWidth;
            }"""), width)
            self.assertTrue(tile.evaluate("""slot => {
                const area=slot.getBoundingClientRect();
                const count=slot.querySelector('.cbadge').getBoundingClientRect();
                const icons=[...slot.querySelectorAll('.item-badge img')].map(e=>e.getBoundingClientRect());
                return count.left>=area.left && count.right<=area.right &&
                  icons.length===4 && icons.every(b=>b.width>0 && b.left>=area.left &&
                  b.right<=area.right && b.top>count.bottom && b.bottom<=area.bottom);
            }"""), width)

    def test_public_uaid_filter_saves_and_reloads_without_an_extension(self):
        page = self.page
        saved = deepcopy(_DEFAULTS)

        def config(route):
            if route.request.method == "POST":
                patch = route.request.post_data_json.get("adurite", {})
                self.assertFalse({"helper_auto", "cookies", "blacklist_ids"} & patch.keys())
                saved["adurite"].update(patch)
                return route.fulfill(json={"ok": True})
            return route.fulfill(json=saved)

        page.route("**/api/config*", config)
        page.locator('[data-tab="deals"]').click()
        toggle = page.get_by_role("checkbox", name="Public UAID only")
        self.assertFalse(toggle.is_checked())
        for enabled in (True, False):
            with page.expect_response(lambda r: r.request.method == "POST" and
                                      urlsplit(r.url).path == "/api/config" and
                                      "adurite" in r.request.post_data_json):
                toggle.press("Space")
            self.assertIs(saved["adurite"]["public_uaid_only"], enabled)
            page.reload()
            page.wait_for_function("cfgLoaded")
            page.locator('[data-tab="deals"]').click()
            self.assertIs(toggle.is_checked(), enabled)

    def test_adurite_helper_opt_out_requires_an_explicit_save(self):
        page = self.page
        page.evaluate("openSettings()")
        page.locator("#tab-settings summary").filter(has_text="Extensions").click()
        setting = page.get_by_label("Use Adurite Helper when connected")
        self.assertTrue(setting.is_checked())
        save = page.locator("#settingsSave")
        self.assertTrue(save.is_disabled())
        setting.uncheck()
        self.assertTrue(save.is_enabled())
        with page.expect_request(lambda req: req.method == "POST" and
                                 urlsplit(req.url).path == "/api/config") as request:
            save.click()
        self.assertEqual(request.value.post_data_json, {"adurite": {"helper_auto": False}})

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
        self.page.evaluate("()=>{loopTrades.push({offering:['101'],asking_ids:['202'],asking_tags:[],offer_robux:0});renderLoop();}")
        self.remember('#loopList img')
        self.page.evaluate('renderLoop();renderLoop()')
        self.unchanged('#loopList img')

    def test_filter_badges_appear_on_tracked_items_but_not_in_pickers(self):
        self.page.locator('[data-tab="alerts"]').click()
        cases = (
            ("#aInvCell", "#ic_101", "#ai_101_0", "renderInvGrid()"),
            ("#aWantCell", "#wl_202", "#aw_202", "searchCatalog()"),
        )
        for cell, picker, tracked, refresh in cases:
            with self.subTest(picker=picker):
                self.page.locator(cell).click()
                self.page.evaluate(refresh)
                self.page.locator(picker).click(button="right")
                self.page.locator("#alertFilterBasis").click()
                self.page.locator("#fMin").fill("100")
                self.page.locator("#filterSave").click()
                self.page.locator(picker + ".sel").wait_for()
                badge = self.page.locator(tracked + " .fbadge")
                self.assertTrue(badge.is_visible())
                self.assertEqual(badge.locator(".source-icon").get_attribute("src"), "/static/routility.png")
                self.assertEqual(self.page.locator(picker + " .fbadge").count(), 0)
                self.page.evaluate(refresh)
                self.assertEqual(self.page.locator(picker + " .fbadge").count(), 0)

    def test_filter_source_button_keeps_width_and_icon_alignment(self):
        self.page.emulate_media(reduced_motion="reduce")
        self.page.evaluate("openFilter('101')")
        self.page.locator("#filterModal .modal").evaluate(
            "el => Promise.all(el.getAnimations().map(animation => animation.finished))")
        button = self.page.locator("#alertFilterBasis")
        widths = []
        for basis, label in (("rolimons_value", "Rolimons"), ("routility_value", "RoUtility"),
                             ("routility_usd", "USD")):
            with self.subTest(basis=basis):
                size = button.evaluate("""button => {
                  const box=button.getBoundingClientRect();
                  const icon=button.querySelector('img').getBoundingClientRect();
                  const text=button.querySelector('span');
                  const label=text.getBoundingClientRect();
                  const range=document.createRange();
                  range.selectNodeContents(text);
                  return {width:box.width, iconSize:[icon.width,icon.height],
                    verticalOffset:(icon.top+icon.bottom-box.top-box.bottom)/2,
                    groupOffset:(icon.left+label.right-box.left-box.right)/2,
                    leftInset:icon.left-box.left, rightInset:box.right-label.right,
                    lines:range.getClientRects().length};
                }""")
                self.assertIn(label, button.inner_text())
                self.assertEqual(size["iconSize"], [18, 18])
                self.assertAlmostEqual(size["verticalOffset"], 0, delta=0.5)
                self.assertAlmostEqual(size["groupOffset"], 0, delta=0.5)
                self.assertGreaterEqual(size["leftInset"], 8)
                self.assertGreaterEqual(size["rightInset"], 8)
                self.assertEqual(size["lines"], 1)
                widths.append(size["width"])
                button.click()
        self.assertEqual(len(set(widths)), 1)

    def test_switch_labels_both_rap_fallbacks_as_rap(self):
        self.page.locator("#posterTabRoutility").click()
        self.page.route("**/api/catalog/prices", lambda route: route.fulfill(json={
            "prices": {"101": {"routility_value": 800, "routility_uses_rap": True},
                       "202": {"routility_value": 1200, "routility_uses_rap": False}},
        }))
        self.page.evaluate("""() => {
          posterFocus('offer');adPriceLoadedAt=0;
          for(const card of customCards) card.value=0;
          renderCustomGrid();
        }""")
        rap_label = self.page.locator("#cc_101 [data-valuation-item]")
        valued_label = self.page.locator("#cc_202 [data-valuation-item]")
        self.assertEqual(rap_label.text_content(), "RAP 900")
        self.assertEqual(valued_label.text_content(), "RAP 900")
        self.page.locator("#alertDisplayBasis").click()
        self.page.wait_for_function("displayValueBasis === 'routility_value' && !basisSaving")
        self.assertEqual(rap_label.text_content(), "RAP 800")
        self.assertEqual(valued_label.text_content(), "Value 1.2k")

    def test_valuation_switch_preserves_cards_and_catalog_results(self):
        self.page.locator("#posterTabRoutility").click()
        self.page.evaluate("posterFocus('offer'); addCustomSlot('101');")
        for load, selector in [('searchCatalog()', '#wantList .invcard'),
                               ('pickerSearch()', '#snipeList .invcard')]:
            self.page.evaluate(load)
            self.page.locator(selector).first.wait_for(state='attached')
        with self.page.expect_response(lambda response: "q=poster-fixture" in response.url):
            self.page.evaluate('$("loopSearch").value = "poster-fixture"; searchCatalogLoop()')
        self.page.locator('#loopWantList .invcard').first.wait_for(state='attached')
        self.remember('#customGrid .invimg>img')
        searches = []
        self.page.on('request', lambda req: searches.append(req.url)
                     if '/api/catalog/search?' in req.url else None)
        self.page.locator('#alertDisplayBasis').click()
        self.page.wait_for_function("displayValueBasis === 'routility_value' && !basisSaving")
        self.unchanged('#customGrid .invimg>img')
        self.assertEqual(self.page.locator('#cc_101 [data-valuation-item]').text_content(), 'Value 1.3k')
        self.assertEqual(self.page.locator('#cc_101 .demand').get_attribute('aria-label'), 'Demand: high')
        self.assertEqual(self.page.locator('#offVal').text_content(), '1.3k')
        self.assertEqual(self.page.locator('#offRap').text_content(), '900')
        self.assertEqual(searches, [])

        self.page.locator('#alertDisplayBasis').click()
        self.page.wait_for_function("displayValueBasis === 'rolimons_value' && !basisSaving")
        self.assertEqual(self.page.locator('#cc_101 .demand').get_attribute('aria-label'), 'Demand: low')
        self.page.locator('#customSort').select_option('value')
        self.page.evaluate("""window.cardsById = Object.fromEntries(
            [...document.querySelectorAll('#customGrid [id^="cc_"]')].map(card=>[card.id,card]));""")
        self.page.locator('#alertDisplayBasis').click()
        self.page.wait_for_function("displayValueBasis === 'routility_value' && !basisSaving")
        self.assertEqual(self.page.evaluate("""[...document.querySelectorAll('#customGrid [id^="cc_"]')]
                                             .map(card=>card.id)"""),
                         ['cc_202', 'cc_303', 'cc_101', 'cc___RANDOM__'])
        self.assertTrue(self.page.evaluate("Object.values(cardsById).every(card=>document.getElementById(card.id)===card)"))
        self.assertEqual(searches, [])

        self.page.locator("#posterTabRolimons").click()
        self.assertTrue(self.page.locator("#alertDisplayBasis").is_visible())
        self.assertEqual(self.page.locator("#offVal").text_content(), "0")
        self.page.locator("#alertDisplayBasis").click()
        self.page.wait_for_function("displayValueBasis === 'rolimons_value' && !basisSaving")
        self.assertEqual(self.page.locator("#offVal").text_content(), "0")
        self.assertTrue(self.page.evaluate("Object.values(cardsById).every(card=>document.getElementById(card.id)===card)"))
        self.assertEqual(searches, [])

    def test_poster_formats_keep_separate_drafts_and_saves(self):
        rolimons = self.page.get_by_role("tab", name="Rolimons", exact=True)
        routility = self.page.get_by_role("tab", name="RoUtility", exact=True)
        cash = self.page.locator("#loopOfferUsd")
        generate = self.page.get_by_role("button", name="Generate trade", exact=True)
        self.assertEqual(rolimons.get_attribute("aria-selected"), "true")
        self.page.wait_for_function("document.querySelector('#adsUsed').textContent === '8 / 60'")
        self.assertTrue(self.page.locator("#adsUsed").is_visible())
        self.assertTrue(self.page.locator("#routilityAdsUsed").is_hidden())
        self.assertTrue(self.page.locator("#posterDailyAds #p_delay_minutes").is_visible())
        self.assertTrue(cash.is_hidden())
        self.page.locator("#loopRobux").fill("12")

        rolimons.press("ArrowRight")
        self.assertEqual(routility.get_attribute("aria-selected"), "true")
        self.assertTrue(self.page.locator("#adsUsed").is_hidden())
        self.assertTrue(self.page.locator("#routilityAdsUsed").is_visible())
        self.assertEqual(self.page.locator("#routilityAdsUsed").text_content(), "12 / 60")
        self.assertTrue(self.page.locator("#posterDailyAds #p_routility_delay_minutes").is_visible())
        self.assertEqual(self.page.locator("#posterOfferCurrency #loopRobux").input_value(), "0")
        self.assertTrue(self.page.locator(".poster-controls #posterOfferCurrency #loopOfferUsd").is_visible())
        self.assertTrue(self.page.locator(".poster-controls #posterRequestCurrency #loopRequestUsd").is_visible())
        cash.fill("15")
        self.assertEqual(self.page.get_by_text("Posts to RoUtility only", exact=True).count(), 0)
        rolimons.click()
        self.assertTrue(cash.is_hidden())
        self.assertEqual(self.page.locator(".poster-controls #posterOfferCurrency #loopRobux").input_value(), "12")
        self.page.evaluate("addCustomSlot('101'); addOut('202')")
        generate.click()
        self.assertNotIn("offer_usd", self.page.evaluate("loopTrades[0]"))
        self.assertEqual(self.page.locator("#routilityLoopCount").text_content(), "0")
        self.assertEqual(self.page.get_by_role("button", name="Copy trade 1 to RoUtility", exact=True).count(), 0)

        routility.click()
        self.assertEqual(cash.input_value(), "15")
        cash.fill("0")
        self.page.locator("#loopRobux").fill("12")
        self.page.evaluate("addCustomSlot('101'); addOut('202')")
        generate.click()
        cash.fill("15")
        self.page.locator("#loopRequestUsd").fill("5")
        self.page.evaluate("addOut('202')")
        generate.click()
        self.assertEqual(self.page.evaluate("loopTrades[1].offer_usd"), 15)
        self.assertEqual(self.page.locator("#loopList").get_by_text("Copy to Rolimons", exact=True).count(), 0)
        self.page.get_by_role("listitem", name="Trade 2", exact=True).press("Alt+ArrowUp")
        rolimons.click()
        self.page.locator("#loopSaveName").fill("Rolimons offers")
        save = self.page.locator(".poster-queue").get_by_role("button", name="Save", exact=True)
        with self.page.expect_request(lambda req: req.url.endswith("/api/loops?provider=rolimons")
                                      and req.method == "POST") as request:
            save.click()
        saved = request.value.post_data_json
        self.assertEqual(saved["name"], "Rolimons offers")
        self.assertEqual(len(saved["trades"]), 1)
        self.page.wait_for_function("activeSaves.rolimons === 'Rolimons offers'")
        self.assertTrue(self.page.locator("#loopMsg").is_hidden())

        routility.click()
        self.assertEqual(self.page.locator("#loopSaveName").input_value(), "")
        self.page.locator("#loopSaveName").fill("RoUtility offers")
        with self.page.expect_request(lambda req: req.url.endswith("/api/loops?provider=routility")
                                      and req.method == "POST") as request:
            save.click()
        other = request.value.post_data_json
        self.assertEqual(other["name"], "RoUtility offers")
        self.assertEqual(len(other["trades"]), 2)
        self.assertEqual(other["trades"][0]["offer_usd"], 15)
        self.assertEqual(other["trades"][0]["request_usd"], 5)
        self.assertEqual(saved["trades"][0], other["trades"][1])
        self.page.wait_for_function("activeSaves.routility === 'RoUtility offers'")
        self.assertTrue(self.page.locator("#loopMsg").is_hidden())
        edit_trade(self.page, 1)
        self.page.wait_for_function("document.querySelector('#loopOfferUsd').value === '15'")
        self.assertEqual(cash.input_value(), "15")
        self.assertEqual(self.page.get_by_text("Posts to RoUtility only", exact=True).count(), 0)

        self.page.locator('#tradeEditOverlay').get_by_role('button', name='Cancel', exact=True).click()
        self.page.locator('[data-tab="alerts"]').click()
        self.assertTrue(self.page.locator("#alertDisplayBasis").is_visible())
        self.assertEqual(self.page.get_by_role("tablist", name="Trade ad formats").count(), 0)

    def test_poster_saves_and_restores_an_exact_robux_request(self):
        requested = self.page.locator("#loopRequestRobux")
        generate = self.page.get_by_role("button", name="Generate trade", exact=True)
        self.assertTrue(requested.is_hidden())
        self.page.locator("#posterTabRoutility").click()
        self.assertTrue(requested.is_visible())
        self.page.evaluate("addCustomSlot('101')")

        requested.fill("1500.5")
        generate.click()
        self.assertEqual(self.page.evaluate("loopTrades.length"), 0)
        requested.fill("1500")
        self.assertEqual(self.page.get_by_text("Posts to RoUtility only", exact=True).count(), 0)
        generate.click()
        self.assertEqual(self.page.evaluate("loopTrades[0].request_robux"), 1500)
        self.assertEqual(self.page.evaluate("loopTrades[0].asking_tags"), [])
        self.assertIn("1,500", self.page.locator("#loopList .arr + .loop-side .rbxwrap").text_content())
        self.assertNotIn("asks for nothing", self.page.locator("#loopList").text_content())
        self.assertEqual(requested.input_value(), "")

        self.page.locator("#posterTabRolimons").click()
        self.assertEqual(self.page.get_by_role("listitem", name="Trade 1", exact=True).count(), 0)
        self.page.locator("#posterTabRoutility").click()
        edit_trade(self.page, 1)
        self.page.wait_for_function("document.querySelector('#loopRequestRobux').value === '1500'")
        self.assertEqual(requested.input_value(), "1500")

    def test_rolimons_credential_warning_only_appears_for_eligible_ads(self):
        self.page.evaluate("""() => {
            cfg.poster.roli_verification = "";
            setPosterLoops({rolimons: [], routility: [{kind: 'custom', offering: [101], request_robux: 1500}]});
            renderLoop();
        }""")
        warning = self.page.locator("#posterCredWarn")
        self.assertTrue(warning.is_hidden())
        self.page.evaluate("loopTrades.push({kind: 'custom', offering: [101], asking_ids: [202]}); renderLoop()")
        self.assertIn("Missing Rolimons JWT", warning.inner_text())
        self.page.evaluate("cfg.poster.rolimons_enabled = false; renderLoop()")
        self.assertTrue(warning.is_hidden())

    def test_poster_delays_are_saved_independently_without_a_success_message(self):
        def set_delay(minutes):
            delay = self.page.locator("#posterDailyAds input:visible")
            with self.page.expect_request(lambda req: req.url.endswith("/api/config")
                                          and req.method == "POST") as request:
                delay.fill(str(minutes))
                delay.press("Tab")
            self.page.evaluate("posterDelayWrites")
            return request.value.post_data_json

        self.assertEqual(set_delay(27), {"poster": {"delay_minutes": 27}})
        self.page.get_by_role("tab", name="RoUtility", exact=True).click()
        self.assertEqual(self.page.locator("#p_routility_delay_minutes").input_value(), "24")
        self.assertEqual(set_delay(43), {"poster": {"routility_delay_minutes": 43}})
        self.page.get_by_role("tab", name="Rolimons", exact=True).click()
        self.assertEqual(self.page.locator("#p_delay_minutes").input_value(), "27")
        self.assertEqual(self.page.locator("#posterDailyAds .autotick").count(), 0)
        self.assertEqual(self.page.locator("#posterSaved").text_content(), "")

    def test_alert_status_counts_down_and_formats_the_alert_total(self):
        self.page.evaluate("Date.now = () => 1_700_000_000_000")
        status = {"running": True, "alerts": 0, "next_scan_at": 1_700_000_030}
        self.page.route("**/api/alerts/status", lambda route: route.fulfill(json=status))
        phase = self.page.locator("#alertsStat .service-phase")
        self.page.evaluate("pollSvc('alerts')")
        self.assertEqual(phase.text_content(), "Next Scan: 0:30 · 0 alerts")
        self.page.evaluate("Date.now = () => 1_700_000_007_000")
        status["alerts"] = 1
        self.page.evaluate("pollSvc('alerts')")
        self.assertEqual(phase.text_content(), "Next Scan: 0:23 · 1 alert")
        status.pop("next_scan_at")
        status["activity"] = "Scanning"
        self.page.evaluate("pollSvc('alerts')")
        self.assertEqual(phase.text_content(), "Scanning · 1 alert")

    def test_poster_status_shows_separate_clocks_and_confirmed_posts(self):
        self.page.set_viewport_size({"width": 480, "height": 900})
        self.page.evaluate("Date.now = () => 1_700_000_000_000")
        status = {
            "running": True,
            "provider_timers": {"rolimons": 1_700_000_120, "routility": 1_700_000_245},
            "posted_by_provider": {"rolimons": 0, "routility": 1},
        }
        self.page.route("**/api/poster/status", lambda route: route.fulfill(json=status))
        self.page.evaluate("pollSvc('poster')")
        phase = self.page.locator("#posterStat .service-phase")
        self.assertEqual(phase.locator(".poster-clock").all_text_contents(), [
            "Rolimons 2:00 · 0 posted", "RoUtility 4:05 · 1 posted",
        ])
        self.assertTrue(phase.evaluate("el => el.scrollHeight === el.clientHeight"))
        status["provider_timers"]["routility"] = None
        status["provider_status"] = "RoUtility sign-in needed"
        self.page.evaluate("pollSvc('poster')")
        self.assertIn("RoUtility Sign in · 1 posted", phase.text_content())

    def test_loading_a_site_keeps_the_other_loop_and_start_uses_it(self):
        ordinary = {"offering": [101], "asking_ids": [202]}
        exclusive = {"offering": [101], "request_robux": 1500}
        self.page.route("**/api/loops/legacy?provider=rolimons", lambda route: route.fulfill(
            json={"trades": [ordinary], "legacy": True}))
        self.page.route("**/api/loops/legacy?provider=routility", lambda route: route.fulfill(
            json={"trades": [ordinary, exclusive], "legacy": True}))
        self.page.evaluate("loadLoop('legacy', 'routility')")
        self.assertEqual(self.page.evaluate("posterLoops"), {
            "rolimons": [], "routility": [ordinary, exclusive],
        })
        self.page.evaluate("loadLoop('legacy')")
        self.assertEqual(self.page.evaluate("posterLoops"), {
            "rolimons": [ordinary], "routility": [ordinary, exclusive],
        })
        self.page.evaluate("loopTrades.splice(0); renderLoop()")
        with self.page.expect_request(lambda req: req.url.endswith("/api/poster/start")), \
             self.page.expect_request(lambda req: req.url.endswith("/api/config")
                                      and req.method == "POST") as publish:
            self.page.locator("#posterStart").click()
        self.assertEqual(publish.value.post_data_json["poster"]["trade_loops"], {
            "rolimons": [], "routility": [ordinary, exclusive],
        })
