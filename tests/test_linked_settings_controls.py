"""Linked settings preserve values, manual-save isolation and non-clickable names."""
from pathlib import Path
from html.parser import HTMLParser
import json
import re
import shutil
import subprocess
import unittest

HTML = Path(__file__).resolve().parents[1] / 'webui/templates/index.html'


def body(html, name):
    m = re.search(r'(?:async )?function ' + name + r'\(', html)
    assert m, name + ' must exist'
    return html[m.start():html.index('\n}', m.start()) + 2]


class ControlsTest(unittest.TestCase):
    def test_linked_names_do_not_toggle_switches(self):
        class Parser(HTMLParser):
            def __init__(self):
                super().__init__(); self.stack = []; self.labels = {}
            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if attrs.get('id') in ('t_extra_enabled', 's_request_alternatives_enabled'):
                    self.labels[attrs['id']] = 'label' in self.stack
                if tag not in ('input', 'br', 'meta', 'link', 'img', 'hr'):
                    self.stack.append(tag)
            def handle_endtag(self, tag):
                if tag in self.stack:
                    self.stack = self.stack[:len(self.stack) - 1 - self.stack[::-1].index(tag)]
        parser = Parser(); parser.feed(HTML.read_text(encoding='utf-8'))
        self.assertEqual(parser.labels, {'t_extra_enabled': False, 's_request_alternatives_enabled': False})

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_disable_preserve_and_payload_isolation(self):
        html = HTML.read_text(encoding='utf-8')
        functions = '\n'.join(body(html, n) for n in (
            'updateRequestAlternatives', 'requestAlternativesConfig', 'saveCfg', 'saveFields', 'saveFieldValue'))
        script = '''
const assert=require('node:assert/strict');
const fields = {};
for(const id of IDS) fields[id]={value:'',checked:false,disabled:false,validity:{valid:true},reportValidity(){}};
const $=id=>fields[id];
const document={querySelectorAll:()=>[$('s_routility_manual_session'),$('s_roli_verification')]};
let cfgLoaded=true,cfg={},uiMode=false,dcAutoTried=false;
const PAY_KEYS=[],snipeSel=new Set(),saveBaselines={},posts=[],errors=[];
const parseCookies=()=>({}),updateSaveButton=()=>{},tickSaved=()=>{},renderRoliExpiry=()=>{};
const flashSaved=(s,ok,text)=>{if(!ok) errors.push(text);};
const extraLimitConfig=()=>({max_side_ratio:150,max_side_ratio_enabled:true});
let maskedSession='';
const fetch=async(url,opts)=>{
  if(opts){
    const body=JSON.parse(opts.body);
    posts.push(body);
    if(Object.hasOwn(body.poster || {}, 'routility_manual_session'))
      maskedSession=body.poster.routility_manual_session ? '••••••••' : '';
  }
  return {ok:true,json:async()=>({app:{},poster:{routility_manual_session:maskedSession}})};
};
''' .replace('IDS', json.dumps(re.findall(r'\bid="([^"]+)"', html))) + functions + '''
(async()=>{
$('s_request_alternatives_tolerance_pct').value='7.5';
updateRequestAlternatives();
assert.equal($('s_request_alternatives_tolerance_pct').disabled,true);
$('s_request_alternatives_enabled').checked=true; updateRequestAlternatives();
assert.equal($('s_request_alternatives_tolerance_pct').disabled,false);
$('s_require_all_requested').checked=true; updateRequestAlternatives();
assert.equal($('s_request_alternatives_enabled').disabled,true);
assert.equal($('s_request_alternatives_enabled').checked,true);
assert.equal($('s_request_alternatives_tolerance_pct').value,'7.5');
await saveCfg('settings');
assert.equal(posts[0].trade_alerts.request_alternatives_tolerance_pct,7.5);
assert.equal(posts[0].trade_alerts.request_alternatives_enabled,true);
assert.equal(Object.hasOwn(posts[0].poster,'routility_manual_session'),false);
await saveCfg('trade_alerts'); await saveCfg('adurite');
assert.deepEqual(posts[1],{trade_alerts:{max_side_ratio:150,max_side_ratio_enabled:true}});
assert.equal(JSON.stringify(posts[2]).includes('request_alternatives'),false);
$('s_request_alternatives_tolerance_pct').value=''; await saveCfg('settings');
assert.equal(posts.length,3); assert.equal(errors.length,1);
$('s_request_alternatives_tolerance_pct').value='7.5';
const session=$('s_routility_manual_session');
session.value='session=example';
await saveCfg('settings');
assert.equal(posts[3].poster.routility_manual_session,'session=example');
assert.equal(session.value,'••••••••');
await saveCfg('settings');
assert.equal(Object.hasOwn(posts[4].poster,'routility_manual_session'),false);
session.value='';
await saveCfg('settings');
assert.equal(posts[5].poster.routility_manual_session,null);
assert.equal(session.value,'');
})().catch(e=>{console.error(e);process.exit(1)});
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
