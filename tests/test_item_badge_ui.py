"""Offline checks for the real inventory, search and custom item renderers."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEBUI = ROOT / "webui"
BADGES = WEBUI / "static/item-badges"
NODE = shutil.which("node")
HASHES = {
    "projected.png": "25488942db95e7d9a9652e720d62dc1c9b79e28008744debc14cf92d7f27d317",
    "hyped.png": "5aabccff157e53b4be8750509bc10c300d650d3cc7d30dd05f7b7499361abe78",
    "hoarded.png": "edf3af244b3e87ee101d98ddb6fd1e5ffbc3362e8db039191d512323c6cc282f",
    "rare.png": "64db9f4afccb634409106ed455c2b8338ab65e202ef6ae81741b3c9078f4c3f2",
    "ultra-rare.png": "4b11055b76a2b5b0f5eb0323e09a16fbd5b32698b490bff64657c516d0842968",
    "hold.png": "bceffd8b20218fba1843fcff830e29deb6005de5189acac1e410a1a9d877add7",
    "robux.png": "3a55addceef7e116a946f8ce2616eea5d7b9eabf1c0e8d7588e7ac1b7f35a6e2",
}


def rendered_cards():
    source = (WEBUI / "templates/index.html").read_text(encoding="utf-8")
    names = ("demLvl", "demandMark", "cardMarks", "itemBadges", "itemValueLabel",
             "renderInvGrid", "searchCard", "renderCustomGrid")
    functions = "\n".join(re.search(r"function " + name + r"\(.*?\n\}", source, re.S).group(0)
                          for name in names)
    icons = re.search(r"const IC_SVG = .*?\nconst IC = \{.*?\n\};", source, re.S).group(0)
    constants = re.search(r"const BADGE_LABELS = .*?\nconst BADGE_ORDER = .*?;", source, re.S).group(0)
    hold = re.search(r"const holdIcon = .*?;", source).group(0)
    market = (WEBUI / "static/item-market.js").read_text(encoding="utf-8")
    script = "\n".join((market, icons, constants, hold, functions)) + r"""
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const elements={};
const $=id=>elements[id]||(elements[id]={innerHTML:'',textContent:''});
const esc=x=>String(x), img=x=>x, invSlice=cards=>cards, valRap=c=>'Value '+c.value;
const gridBusy=()=>{}, setHint=()=>{}, renderCustomSlots=()=>{};
const DEMAND_NAMES=["terrible","low","normal","high","amazing"];
const displayValueBasis="rolimons_value";
const IMG_PH='', inventoryWarning='', invFilterQ='', invSortK='';
const customFilterQ='',customSortK='',invSel=new Set(),customSel=[];
const full={id:'101',name:'A deliberately long flagged fixture hat name',copies:2,held:1,value:100,
  badges:['projected','hyped','hoarded','rare'],demand:3};
const ultra={id:'202',name:'Ultra Hat',copies:1,held:0,value:50,
  badges:['rare','ultra-rare']};
const plain={id:'303',name:'Plain Hat',copies:1,held:0,value:10,badges:[]};
const invCards=[full,ultra],customCards=[full];
renderInvGrid();renderCustomGrid();
console.log(JSON.stringify([$('invGrid').innerHTML,
 searchCard(ultra,'void(0)',false,2),$('customGrid').innerHTML,searchCard(plain,'void(0)',false,0)]));
"""
    result = subprocess.run([NODE, "-e", script], capture_output=True,
                            text=True, timeout=15, check=True)
    return source, json.loads(result.stdout)


def rendered_builder():
    source = (WEBUI / "templates/index.html").read_text(encoding="utf-8")
    names = ("slotImg", "cardById", "emptySlotHTML", "itemBadges", "slotMarks",
             "shownAdValue", "setDisplayValueTotal", "renderBuilder")
    functions = []
    for name in names:
        match = re.search(r"function " + name + r"\(.*?\n\}", source, re.S)
        if match:
            functions.append(match.group(0))
    constants = re.search(r"const BADGE_LABELS = .*?\nconst BADGE_ORDER = .*?;", source, re.S).group(0)
    hold = re.search(r"const holdIcon = .*?;", source).group(0)
    script = "\n".join([constants, hold, *functions]) + r"""
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const elements={};
const $=id=>elements[id]||(elements[id]={innerHTML:'',textContent:''});
const esc=x=>String(x), img=x=>x, fmtVal=x=>String(x), effectiveValue=c=>c.value;
const displayValueBasis='rolimons_value';
const document={activeElement:null}, IC={plus:'+'}, IMG_PH='?';
const full={id:'101',name:'Fixture face',copies:2,held:1,value:100,rap:90,
  image_url:'/static/item-badges/rare.png',badges:['projected','hyped','hoarded','rare']};
const customCards=[full],customSel=['101'],outCache={'101':full},outOrder=['101'],outTags=[];
const armedOff=-1,armedReq=-1,previewTop4=()=>['101'],rankSVG=()=>'',robuxCheck=()=>({ok:true});
let presetKind='',lastOfferRap=0,lastOfferUnresolved=false;
const result={};
for(const mode of ['', 'top4', 'custom']){
  presetKind=mode;renderBuilder();
  result[mode||'manual']=[$('offSlots').innerHTML,$('reqSlots').innerHTML];
}
console.log(JSON.stringify(result));
"""
    result = subprocess.run([NODE, "-e", script], capture_output=True,
                            text=True, timeout=15, check=True)
    return json.loads(result.stdout)


class BadgeAssetTest(unittest.TestCase):
    def test_bundled_artwork_matches_verified_transparent_routility_files(self):
        for name, digest in HASHES.items():
            with self.subTest(asset=name):
                self.assertEqual(hashlib.sha256((BADGES / name).read_bytes()).hexdigest(), digest)
        self.assertIn('--add-data "webui\\static;webui\\static"',
                      (ROOT / "build.bat").read_text(encoding="utf-8"))

    def test_app_serves_the_bundled_artwork_without_remote_requests(self):
        from webui.server import create_app
        client = create_app().test_client()
        for name in HASHES:
            with self.subTest(asset=name):
                response = client.get(f"/static/item-badges/{name}")
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "image/png")
                self.assertEqual(response.data, (BADGES / name).read_bytes())
                response.close()


@unittest.skipUnless(NODE, "Node required")
class BadgeRendererTest(unittest.TestCase):
    def test_builder_displays_item_badges_on_both_sides_and_hold_only_on_offer(self):
        for mode, (offer, request) in rendered_builder().items():
            with self.subTest(mode=mode):
                for markup in (offer, request):
                    for key in ("projected", "hyped", "hoarded", "rare"):
                        self.assertIn(f'data-badge="{key}"', markup)
                self.assertIn('class="cbadge"', offer)
                self.assertNotIn('class="cbadge"', request)

    def test_all_item_views_render_ordered_badges_and_hold_art(self):
        _, cards = rendered_cards()
        inventory, search, custom, plain = cards
        for markup in (inventory, custom):
            with self.subTest(view=markup[:60]):
                self.assertIn('src="/static/item-badges/projected.png"', markup)
                self.assertIn('src="/static/item-badges/hyped.png"', markup)
                self.assertIn('src="/static/item-badges/hoarded.png"', markup)
                self.assertIn('src="/static/item-badges/rare.png"', markup)
                self.assertIn('src="/static/item-badges/hold.png"', markup)
                self.assertIn('On Hold: Roblox holds limiteds for 2 days after a trade and 7 days after a catalog buy.', markup)
                self.assertIn('2x', markup)
                order = [markup.index(f'data-badge="{key}"')
                         for key in ("projected", "hyped", "hoarded", "rare")]
                self.assertEqual(order, sorted(order))
        self.assertIn('src="/static/item-badges/ultra-rare.png"', search)
        self.assertNotIn('src="/static/item-badges/rare.png"', search)
        self.assertIn('aria-label="Ultra Rare: One of the rarest limiteds, very few copies exist."', search)
        self.assertNotIn("item-badge", plain)
        self.assertNotIn('class="cbadge rare"', inventory)
        self.assertIn('class="badge-overlay top-left card-badges', search)
        self.assertLess(search.index('class="badge-overlay top-left card-badges'),
                        search.index('<div class="invmeta">'))

    def test_badges_have_exact_accessible_tooltips_and_corner_containers(self):
        source, cards = rendered_cards()
        inventory, search, custom, _ = cards
        self.assertIn('title="Rare\nVery few copies exist."', inventory)
        self.assertIn('aria-label="Rare: Very few copies exist."', inventory)
        self.assertIn('badge-overlay top-left', search)
        self.assertIn("below-count", custom)
        self.assertIn('On Hold: Roblox holds limiteds for 2 days after a trade and 7 days after a catalog buy.', source)

    def test_badge_artwork_is_transparent_in_both_themes(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.skipTest("Playwright not installed")
        source, cards = rendered_cards()
        offer, request = rendered_builder()["manual"]
        css = "\n".join(re.findall(r"<style\b[^>]*>(.*?)</style>", source, re.S))
        with sync_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).exists():
                self.skipTest("Chromium not installed")
            browser = playwright.chromium.launch()
            try:
                for theme in ("dark", "light"):
                    for width in (1440, 375):
                        with self.subTest(theme=theme, width=width):
                            page = browser.new_page(viewport={"width": width, "height": 700})
                            errors = []
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            html = (f'<html data-theme="{theme}"><style>{css}</style>'
                                    '<div class="invgrid">' + "".join(cards[:3]) + '</div>'
                                    '<div class="offcell"><div class="slots" id="offer">' + offer + '</div>'
                                    '<div class="slots" id="request">' + request + '</div></div></html>')

                            def serve(route):
                                url = route.request.url
                                if url == "http://badge.test/":
                                    route.fulfill(body=html, content_type="text/html")
                                elif url.startswith("http://badge.test/static/item-badges/"):
                                    name = url.rsplit("/", 1)[-1]
                                    asset = BADGES / name
                                    if name in HASHES and asset.is_file():
                                        route.fulfill(body=asset.read_bytes(), content_type="image/png")
                                        return
                                    route.abort()
                                else:
                                    route.abort()

                            page.route("**/*", serve)
                            page.goto("http://badge.test/")
                            with self.subTest(check="quantity matches hold typography"):
                                metrics = page.locator(".invgrid").evaluate("""grid => {
                                  const hold=getComputedStyle(grid.querySelector(".cbadge"));
                                  return [...grid.querySelectorAll(".invcopies,.qbadge")].map(e=>{
                                    const q=getComputedStyle(e);
                                    return {size:q.fontSize,line:q.lineHeight,padding:q.padding,top:q.top,
                                      sameFont:q.fontFamily===hold.fontFamily,sameColor:q.color===hold.color};
                                  });
                                }""")
                                self.assertTrue(metrics)
                                for metric in metrics:
                                    self.assertEqual(metric, dict(size="12px", line="12px",
                                        padding="1px 3px", top="6px", sameFont=True, sameColor=True))
                            badges = page.locator(".item-badge img")
                            self.assertEqual(badges.count(), 18)
                            for badge in badges.all():
                                self.assertTrue(badge.evaluate("e=>e.complete && e.naturalWidth===64"))
                                self.assertEqual(badge.evaluate("e=>getComputedStyle(e).backgroundColor"),
                                                 "rgba(0, 0, 0, 0)")
                                self.assertEqual(badge.evaluate("e=>getComputedStyle(e).borderTopWidth"), "0px")
                            for selector in (".item-badge", ".cbadge", ".invcopies", ".qbadge"):
                                with self.subTest(selector=selector):
                                    self.assertEqual(page.locator(selector).first.evaluate(
                                        "e=>getComputedStyle(e).backgroundColor"), "rgba(0, 0, 0, 0)")
                            self.assertEqual(errors, [])
                            problems = page.locator(".badge-overlay").evaluate_all("""rails => {
                               const bad=[], box=e=>e.getBoundingClientRect();
                               const overlap=(a,b)=>a.left<b.right&&b.left<a.right&&a.top<b.bottom&&b.top<a.bottom;
                               for(const rail of rails){
                                  const art=box(rail.closest(".invcard,.slot")), r=box(rail);
                                 if(r.left<art.left-1||r.right>art.right+1||r.top<art.top-1||r.bottom>art.bottom+1) bad.push("outside cell");
                                  const card=rail.closest(".invcard,.slot");
                                 for(const badge of rail.querySelectorAll(".item-badge")){
                                   const a=box(badge);
                                   for(const control of card.querySelectorAll(".cbadge,.qbadge,.invcopies,.invname,.invmeta")){
                                     if(overlap(a,box(control))) bad.push("overlap "+control.className);
                                   }
                                 }
                               }
                               return bad;
                            }""")
                            self.assertEqual(problems, [])
                            anchors = page.locator(".invgrid .card-badges")
                            measure = "es=>es.map(e=>{const a=e.getBoundingClientRect(),c=e.closest('.invcard').getBoundingClientRect();return [a.left-c.left,a.top-c.top]})"
                            before = anchors.evaluate_all(measure)
                            self.assertTrue(before)
                            self.assertTrue(anchors.evaluate_all("es=>es.every(e=>e.parentElement.matches('.invcard'))"))
                            page.locator(".invgrid .invimg").evaluate_all("es=>es.forEach(e=>{e.style.width='36px';e.style.marginLeft='20px'})")
                            self.assertEqual(anchors.evaluate_all(measure), before)
                            if os.environ.get("BADGE_SCREENSHOT_DIR"):
                                page.screenshot(animations="disabled", path=str(Path(os.environ["BADGE_SCREENSHOT_DIR"]) /
                                                        f"rolimons-{width}-{theme}.png"))
                            page.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
