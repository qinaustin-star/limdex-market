"""Capture this UI offline with synthetic examples; no live actions."""
from pathlib import Path
from copy import deepcopy
from urllib.parse import urlsplit
import io
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from PIL import Image, ImageDraw, ImageFont
ROOT=Path(__file__).resolve().parents[1]
OUT=Path(os.environ.get('SCREENSHOT_OUTPUT',str(ROOT/'docs/screenshots')))
OUT.mkdir(parents=True,exist_ok=True)

def save(page,name,clip=None):
    page.evaluate('document.fonts.ready')
    page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    png=page.screenshot(animations='disabled',**({'clip':clip} if clip else {}))
    im=Image.open(io.BytesIO(png)).convert('RGB')
    width=max(im.width,680)
    result=Image.new('RGB',(width,im.height+44),'#1a1a1c')
    result.paste(im,((width-im.width)//2,0))
    draw=ImageDraw.Draw(result)
    try: font=ImageFont.truetype('C:/Windows/Fonts/segoeui.ttf',14)
    except OSError: font=ImageFont.load_default()
    draw.text((16,im.height+12),'Example data | Offline UI preview | Captured '+date.today().isoformat(),fill='#c6c6cc',font=font)
    result.save(OUT/name,optimize=True)
    print(name,result.size,flush=True)

def mock_art(page):
    # Original geometric illustration, solely for screenshot fixture thumbnails.
    svg='''<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><rect width="128" height="128" rx="24" fill="#182338"/><path d="M22 40L43 57L64 30L85 57L106 40L94 91H34Z" fill="#9abdfa"/><path d="M34 91H94V100H34Z" fill="#e8c871"/><circle cx="64" cy="67" r="8" fill="#e8c871"/></svg>'''
    page.route('**/static/item-badges/rare.png',lambda r:r.fulfill(body=svg,content_type='image/svg+xml'))


def rolimons():
    from tests import test_thumbnail_stability as fixture
    names=['Example Azure Crown','Example Silver Hat','Example Golden Crown']
    for row,name in zip(fixture.CARDS,names):row.update(name=name,acronym='EX')
    case=fixture.ThumbnailStabilityTests();case.setUpClass()
    try:
        case.setUp();p=case.page;p.set_viewport_size({'width':1280,'height':900});p.emulate_media(reduced_motion='reduce')
        mock_art(p)
        p.evaluate("""()=>{window.pywebview={api:{}};window.dispatchEvent(new Event('pywebviewready'));setPosterLoops({rolimons:[{kind:'custom',offering:[101,202],asking_ids:[303],offer_robux:100},{kind:'top4',asking_ids:[202,303]}],routility:[]});renderLoop();}""")
        p.evaluate("()=>{customSel=['101','202'];outOrder=['303'];outCache['303']=customCards.find(c=>c.id==='303');$('loopRobux').value='100';renderBuilder()}")
        p.mouse.move(1,850);save(p,'ad-poster.png')
        p.locator('[data-tab="alerts"]').click()
        p.evaluate("toggleInv('101',{});wantSel.add('202');wantCache['202']=customCards.find(c=>c.id==='202');renderPickCells()")
        save(p,'trade-alerts.png')
    finally:
        case.tearDown();case.tearDownClass()


if '--worker' in sys.argv:
    sys.path.insert(0,str(Path.cwd()))
    rolimons()
else:
    with tempfile.TemporaryDirectory(prefix='offline-ui-') as tmp:
        target=Path(tmp)/ROOT.name
        shutil.copytree(ROOT,target,ignore=shutil.ignore_patterns('.git','data','build','dist','.venv','__pycache__'))
        env=os.environ.copy()
        env.pop('GH_TOKEN',None);env.pop('GITHUB_TOKEN',None)
        env['SCREENSHOT_OUTPUT']=str(OUT)
        subprocess.run([sys.executable,str(target/'tools/capture_screenshots.py'),'--worker'],cwd=target,env=env,check=True)
