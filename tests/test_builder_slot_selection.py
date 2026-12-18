"""Builder slot arm/replace regression - extracted template JS run under node.

Skips if node is unavailable.
"""
import json
import os
import shutil
import subprocess
import tempfile
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")
NODE = shutil.which("node")


def _template():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return fh.read()


def _extract(fn_name):
    html = _template()
    start = html.index("function %s(" % fn_name)
    end = html.index("\n}", start) + 2
    return html[start:end]


_FNS = ("armSlot", "clearArmed", "filledCount", "fillSlot", "firstHole",
        "emptySlotHTML", "addCustomSlot", "removeBuilderSlot", "addOut", "requestTagAtSlot",
        "refreshOutCard", "toggleTag", "outCount", "outQty",
        "setDisplayValueTotal", "renderBuilder", "renderOutTags")

_STUBS = """
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const els = {};
const $ = id => els[id] || (els[id] = {textContent: '', innerHTML: '', children: []});
let armedOff = -1, armedReq = -1, presetKind = "";
let customSel = [], outOrder = [], outTags = new Set();
let outCache = {}, tagList = [], customCards = [];
let lastOfferRap = 0, lastOfferUnresolved = false, RES;
const lwEls = {};
function mkCard(id){
  const classes = new Set(['invcard']);
  const el = {
    _q: null,
    classList: {
      add: c => classes.add(c),
      remove: c => classes.delete(c),
      toggle: (c, v) => { v ? classes.add(c) : classes.delete(c); },
      contains: c => classes.has(c),
    },
    querySelector(s){ return s === '.qbadge' ? el._q : null; },
    appendChild(q){ el._q = q; return q; },
  };
  lwEls['lw_' + id] = el;
  return el;
}
const document = {getElementById: id => lwEls[id] || null, activeElement: null,
  createElement: () => ({className: '', textContent: '', _rm: false,
    remove(){ this._rm = true; }})};
const esc = String, fmtVal = String;
const IC = {x: 'X', plus: '+', dice: 'D', check: 'C'};
const slotImg = () => '', slotMarks = () => '', rankSVG = () => '', padRow = r => r.join('');
const cardById = id => customCards.find(c => c.id === String(id)) || outCache[String(id)] || null;
const previewTop4 = () => [], copyPool = () => [];
const effectiveValue = c => (c.value || 0) > 0 ? c.value : (c.rap || 0);
const shownAdValue = c => c ? effectiveValue(c) : 0;
const valRap = () => '';
const setHint = () => {}, reqCapMsg = () => {}, clearReqCap = () => {};
const clearPreset = () => {}, renderCustomGrid = () => {};
const renderCustomSlots = () => {};
const robuxCheck = () => ({ok: true});
const IN_CAP_MSG = "max 4 input slots";
const OUT_CAP_MSG = "output capped at 4 items + tags";
"""


@unittest.skipUnless(NODE, "node is required to execute the template's JS")
class BuilderSlotTest(unittest.TestCase):
    def test_cancelling_select_does_not_activate_its_parent(self):
        from playwright.sync_api import sync_playwright
        html = _template()
        css = "\n".join(re.findall(r"<style\b[^>]*>(.*?)</style>", html, re.S))
        script = "const $=id=>document.getElementById(id);const IC={plus:'+'};let armedOff=-1,armedReq=-1;\n"
        script += "\n".join(_extract(n) for n in ("armSlot", "emptySlotHTML", "_cellFocus", "posterFocus"))
        script += """
function renderBuilder(){
  for(const [side,id,armed] of [['off','offSlots',armedOff],['req','reqSlots',armedReq]]){
    $(id).innerHTML=Array.from({length:4},(_,i)=>emptySlotHTML(
      `onclick="armSlot('${side}',${i},event)"`,armed===i?'SELECT':'+')).join('');
  }
}
renderBuilder();
"""
        markup = """<div id="posterComposer"><div class="offreq">
<div class="offcell pick" id="pOffCell" onclick="posterFocus('offer',event)"><h2>Offer</h2><div class="slots" id="offSlots"></div></div>
<div class="offcell pick" id="pReqCell" onclick="posterFocus('request',event)"><h2>Request</h2><div class="slots" id="reqSlots"></div></div></div>
<div class="subtab" data-subpane="input"></div><div class="subtab" data-subpane="output"></div></div>"""
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page(viewport={"width":1247,"height":787})
                page.set_default_timeout(3000)
                page.set_content("<style>"+css+"</style>"+markup)
                page.add_script_tag(content=script)
                for side, cell, slots in (("off","pOffCell","offSlots"),("req","pReqCell","reqSlots")):
                    page.evaluate("""side=>{
                      armedOff=side==='off'?0:-1;armedReq=side==='req'?0:-1;
                      $('pOffCell').classList.remove('active');$('pReqCell').classList.remove('active');renderBuilder();
                    }""",side)
                    page.locator("#"+slots).get_by_text("SELECT",exact=True).click()
                    self.assertFalse(page.locator("#"+cell).evaluate("e=>e.classList.contains('active')"))
                    self.assertEqual(page.evaluate("armedOff" if side=="off" else "armedReq"),-1)
                    page.locator("#"+slots+" .slot").first.click()
                    self.assertTrue(page.locator("#"+cell).evaluate("e=>e.classList.contains('active')"))
                    # Removing a filled tile must also leave an inactive panel closed.
                    page.evaluate("""id=>{
                      $(id).classList.remove('active');
                      $(id).querySelector('.slot').classList.remove('empty');
                      $(id).querySelector('.slot').onclick=()=>{};
                    }""",cell)
                    page.locator("#"+slots+" .slot").first.click()
                    self.assertFalse(page.locator("#"+cell).evaluate("e=>e.classList.contains('active')"))
                for width,height in ((1247,787),(960,600)):
                    page.set_viewport_size({"width":width,"height":height})
                    slot=page.locator("#offSlots .slot").first.bounding_box()
                    grid=page.locator("#offSlots").bounding_box()
                    self.assertAlmostEqual(slot['width'],(grid['width']-24)/4,delta=1)
            finally:
                browser.close()

    def _run(self, body):
        src = "\n".join(
            [_STUBS] + [_extract(f) for f in _FNS]
            + [body, "console.log(JSON.stringify(RES));"])
        with tempfile.NamedTemporaryFile("w", suffix=".mjs",
                                         delete=False, encoding="utf-8") as fh:
            fh.write(src)
            path = fh.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([NODE, path], capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stderr)
        return json.loads(out.stdout)

    def test_arm_empty_slot_then_fill_at_index(self):
        res = self._run(
            "customCards=[{id:'A',copies:1}];customSel = []; armSlot('off', 2); addCustomSlot('A');"
            " RES = {sel: customSel, armed: armedOff};")
        self.assertEqual(res["sel"], [None, None, "A"])
        self.assertEqual(res["armed"], -1)

    def test_replace_filled_slot_at_full_capacity(self):
        res = self._run(
            "customCards=[{id:'X',copies:1}];customSel = ['A','B','C','D']; armSlot('off', 1);"
            " addCustomSlot('X');"
            " RES = {sel: customSel, armed: armedOff};")
        self.assertEqual(res["sel"], ["A", "X", "C", "D"])
        self.assertEqual(res["armed"], -1)

    def test_no_arm_fifth_item_rejected(self):
        res = self._run(
            "customSel = ['A','B','C','D']; addCustomSlot('X');"
            " RES = {sel: customSel};")
        self.assertEqual(res["sel"], ["A", "B", "C", "D"])

    def test_poster_repeated_bottom_clicks_add_up_to_owned_copies(self):
        res = self._run(
            "customCards=[{id:'A',copies:3}];"
            " addCustomSlot('A');addCustomSlot('A');addCustomSlot('A');addCustomSlot('A');"
            " RES={sel:customSel};")
        self.assertEqual(res["sel"], ["A", "A", "A"])

    def test_removing_top_copy_keeps_bottom_selected_until_last_copy(self):
        res = self._run(
            "const card=mkCard('A');lwEls.cc_A=card;card.classList.add('sel');"
            " customSel=['A','A'];removeBuilderSlot(0);"
            " const stillSelected=card.classList.contains('sel');removeBuilderSlot(1);"
            " RES={stillSelected,selected:card.classList.contains('sel'),count:filledCount(customSel)};")
        self.assertTrue(res["stillSelected"])
        self.assertFalse(res["selected"])
        self.assertEqual(res["count"], 0)

    def test_poster_replacing_slot_does_not_count_that_slot_twice(self):
        res = self._run(
            "customCards=[{id:'A',copies:2},{id:'B',copies:1}];customSel=['A','B','A'];"
            " armSlot('off',0);addCustomSlot('A');"
            " armSlot('off',1);addCustomSlot('A');"
            " RES={sel:customSel};")
        self.assertEqual(res["sel"], ["A", "B", "A"])

    def test_request_replace_item_keeps_duplicate_qty(self):
        res = self._run(
            "outOrder = ['A','B','C','D']; armSlot('req', 1); addOut('D');"
            " RES = {o: outOrder, qty: outQty('D'), n: outCount()};")
        self.assertEqual(res["o"], ["A", "D", "C", "D"])
        self.assertEqual(res["qty"], 2)
        self.assertEqual(res["n"], 4)

    def test_request_replace_displayed_tag_only(self):
        res = self._run(
            "outOrder = ['A','B']; outTags = new Set([7, 9]);"
            " armSlot('req', 2); addOut('X');"
            " RES = {o: outOrder, tags: [...outTags], n: outCount()};")
        self.assertEqual(res["o"], ["A", "B", "X"])
        self.assertEqual(res["tags"], [9])
        self.assertEqual(res["n"], 4)

    def test_rearm_same_slot_cancels_and_preserves(self):
        res = self._run(
            "outOrder = ['A','B']; outTags = new Set([7]);"
            " armSlot('req', 2); armSlot('req', 2);"
            " RES = {armed: armedReq, o: outOrder, tags: [...outTags]};")
        self.assertEqual(res["armed"], -1)
        self.assertEqual(res["o"], ["A", "B"])
        self.assertEqual(res["tags"], [7])

    def test_armed_slots_keep_totals_unchanged(self):
        res = self._run(
            "customSel = ['A','B','C','D'];"
            " customCards = ['A','B','C','D'].map((id, i) => ({id, value: (i+1)*100, rap: (i+1)*10, copies: 1, held: 0}));"
            " outOrder = ['A','B']; outCache = {A: customCards[0], B: customCards[1]};"
            " renderBuilder();"
            " const before = {ov: els.offVal.textContent, or: els.offRap.textContent,"
            " rv: els.reqVal.textContent, rr: els.reqRap.textContent, rap: lastOfferRap};"
            " armSlot('off', 1); armSlot('req', 1);"
            " RES = {before, after: {ov: els.offVal.textContent, or: els.offRap.textContent,"
            " rv: els.reqVal.textContent, rr: els.reqRap.textContent, rap: lastOfferRap}};")
        self.assertEqual(res["before"], res["after"])

    def test_replace_updates_old_and_new_dom_badges(self):
        res = self._run(
            "const cB = mkCard('B');"
            " const lwC = mkCard('C'); lwC.classList.add('sel');"
            " lwC._q = {textContent: 'x1', _rm: false, remove(){ this._rm = true; lwC._q = null; }};"
            " outOrder = ['A','B','C','D']; armSlot('req', 2); addOut('B', cB);"
            " RES = {o: outOrder, sel: lwC.classList.contains('sel'), qgone: lwC._q === null,"
            " nsel: cB.classList.contains('sel'), nq: cB._q ? cB._q.textContent : null};")
        self.assertEqual(res["o"], ["A", "B", "B", "D"])
        self.assertFalse(res["sel"])
        self.assertTrue(res["qgone"])
        self.assertTrue(res["nsel"])
        self.assertEqual(res["nq"], "x2")

    def test_toggle_tag_replacement_preserves_order(self):
        res = self._run(
            "outOrder = ['A','B']; outTags = new Set([7, 9]);"
            " armSlot('req', 2); toggleTag(11);"
            " RES = {o: outOrder, tags: [...outTags], n: outCount()};")
        self.assertEqual(res["o"], ["A", "B"])
        self.assertEqual(res["tags"], [11, 9])
        self.assertEqual(res["n"], 4)

    def test_item_to_tag_inserts_at_slot_ordinal(self):
        res = self._run(
            "outOrder = ['A','B']; outTags = new Set([7, 9]);"
            " armSlot('req', 1); toggleTag(11);"
            " RES = {o: outOrder, tags: [...outTags], n: outCount()};")
        self.assertEqual(res["o"], ["A", None])
        self.assertEqual(res["tags"], [11, 7, 9])
        self.assertEqual(res["n"], 4)

    def test_keyboard_markup_on_filled_and_select_slots(self):
        res = self._run(
            "customSel = ['A']; renderBuilder();"
            " RES = {filled: els.offSlots.innerHTML,"
            " sel: emptySlotHTML(\"onclick=\\\"armSlot('off',0)\\\"\", 'SELECT'),"
            " bare: emptySlotHTML('', '+')};")
        self.assertIn("event.target===this", res["filled"])
        self.assertIn("event.preventDefault();event.stopPropagation();this.click()",
                      res["filled"])
        self.assertIn('role="button"', res["sel"])
        self.assertIn('tabindex="0"', res["sel"])
        self.assertNotIn('role="button"', res["bare"])

    def test_focus_survives_rerender_and_arming(self):
        res = self._run(
            "const off = $('offSlots');"
            " const mk = () => ({focus(){ document.activeElement = this; },"
            " parentElement: off, classList: {contains: () => true}});"
            " let saved = '';"
            " Object.defineProperty(off, 'innerHTML', {"
            "   set(v){ saved = v; document.activeElement = null;"
            "           off.children = [mk(), mk(), mk(), mk()]; },"
            "   get(){ return saved; }});"
            " off.children = [mk(), mk(), mk(), mk()];"
            " document.activeElement = off.children[1];"
            " renderBuilder();"
            " const kept1 = document.activeElement === off.children[1];"
            " armSlot('off', 1);"
            " const kept2 = document.activeElement === off.children[1];"
            " RES = {kept1, kept2};")
        self.assertTrue(res["kept1"])
        self.assertTrue(res["kept2"])

    def test_armed_slots_render_select_and_filled_slots_remove_direct(self):
        res = self._run(
            "customSel = ['A','B','C','D']; outOrder = ['A','B'];"
            " outTags = new Set([7]); armSlot('off', 1); armSlot('req', 2);"
            " renderBuilder();"
            " RES = {off: els.offSlots.innerHTML, req: els.reqSlots.innerHTML};")
        self.assertIn(">SELECT<", res["off"])
        self.assertIn(">SELECT<", res["req"])
        # Filled slots remove directly and stop the click from activating the parent.
        self.assertIn("event.stopPropagation();removeBuilderSlot", res["off"])
        self.assertIn("event.stopPropagation();removeOutAt", res["req"])
        self.assertIn('onclick="event.stopPropagation();removeBuilderSlot(0)"', res["off"])
        self.assertIn('onclick="event.stopPropagation();removeOutAt(0)"', res["req"])
        self.assertNotIn('class="rx"', res["off"])
        self.assertNotIn('class="rx"', res["req"])


if __name__ == "__main__":
    unittest.main()
