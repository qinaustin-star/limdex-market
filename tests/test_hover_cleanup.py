"""Hover help is limited to image-slot identities and two approved exceptions."""
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

HTML = (Path(__file__).resolve().parents[1] / 'webui/templates/index.html').read_text(encoding='utf-8')


class Tags(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def function(name):
    start = re.search(r'(?:async )?function ' + name + r'\(', HTML).start()
    return HTML[start:HTML.index('\n}', start) + 2]


class HoverCleanupTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_tag_previews_keep_accessible_identity_without_hover(self):
        script = '''
const esc=s=>String(s??''), img=x=>x, IMG_PH='?', ROBUX_ICON='';
const tagList=[{id:1,label:'Adds',icon:'adds.png'},{id:2,label:'Upgrade'}];
''' + '\n'.join(function(n) for n in ('miniIcon', 'robuxPreview', 'loopUsdPreview', 'loopPreview')) + '''
console.log(JSON.stringify(loopPreview({kind:'custom',offering:[],asking_tags:[1,2]})));
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        tags = Tags(json.loads(result.stdout)).tags
        identities = [attrs.get('alt') or attrs.get('aria-label') for _, attrs in tags]
        self.assertIn('#Adds', identities)
        self.assertIn('#Upgrade', identities)
        self.assertFalse(any(attrs.get('title') for _, attrs in tags))

    def test_static_controls_have_no_hover_instructions(self):
        titles = [(tag, attrs.get('id'), attrs['title']) for tag, attrs in Tags(HTML).tags if attrs.get('title')]
        self.assertEqual([], titles)
        controls = {attrs.get('id'): attrs for _, attrs in Tags(HTML).tags}
        self.assertEqual('Maximize', controls['winMaxBtn'].get('aria-label'))
        reveal = [attrs for _, attrs in Tags(HTML).tags if attrs.get('data-secret-for') == 'dcToken']
        self.assertEqual('Show Discord token', reveal[0]['aria-label'])

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_generated_slots_keep_names_not_instructions(self):
        script = '''
const esc=s=>String(s??'').replaceAll('&','&amp;').replaceAll('"','&quot;');
const img=x=>x, IMG_PH='?', IC={filter:'f'};
const valueFilters={'7':{min:10,max:20}};
const alertValueBasis='rolimons_value', AD_BASIS_LABELS={rolimons_value:'Rolimons'};
const AD_BASIS_ICONS={rolimons_value:'rolimons.svg'};
const fmtVal=String;
''' + '\n'.join(function(n) for n in ('slotImg', 'adBasisIcon', 'filterRangeText', 'filterBadge', 'alertSlot')) + '''
console.log(JSON.stringify([alertSlot('7',{name:'Test Hat',image_url:'hat.png'},'toggleInv'),alertSlot('8',null,'toggleInv')]));
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        for html, expected in zip(json.loads(result.stdout), ('Test Hat', 'ID:8')):
            tags = Tags(html).tags
            self.assertEqual(expected, tags[0][1].get('title'))
            self.assertTrue(all(attrs.get('title', expected) == expected for _, attrs in tags))
            self.assertIn('oncontextmenu', tags[0][1])
            self.assertIn('onkeydown', tags[0][1])

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_error_dismissal_and_disabled_reason(self):
        script = '''
const fields={};
const $=id=>fields[id];
const make=()=>({textContent:'',style:{},attrs:{},setAttribute(k,v){this.attrs[k]=v},getAttribute(k){return this.attrs[k]||''}});
fields.alertStatus=make();
const flashTimers={};
''' + function('flashSaved') + '''
flashSaved('trade_alerts',false,'No connection');
const error={text:fields.alertStatus.textContent,title:fields.alertStatus.title||'',role:fields.alertStatus.attrs.role};
fields.alertStatus.onclick();
fields.s_require_all_requested={checked:true};
fields.s_request_alternatives_enabled={checked:true};
fields.s_request_alternatives_tolerance_pct={value:'12.5'};
fields.requestAlternativesReason=make();fields.requestAlternativesRow=make();
''' + function('updateRequestAlternatives') + '''
updateRequestAlternatives();
const disabled={title:fields.requestAlternativesRow.title,off:fields.s_request_alternatives_enabled.disabled,value:fields.s_request_alternatives_tolerance_pct.value};
fields.s_require_all_requested.checked=false;updateRequestAlternatives();
console.log(JSON.stringify({error,cleared:fields.alertStatus.textContent,disabled,enabledTitle:fields.requestAlternativesRow.title}));
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        actual = json.loads(result.stdout)
        self.assertEqual({'text':'Error: No connection','title':'','role':'alert'}, actual['error'])
        self.assertEqual('', actual['cleared'])
        self.assertEqual({'title':'Disabled while Require All Requested Items Owned is on','off':True,'value':'12.5'}, actual['disabled'])
        self.assertEqual('', actual['enabledTitle'])
