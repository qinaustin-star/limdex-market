"""The simplified alert controls preserve cap semantics and manual saves."""
import json
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from services.trade_alerter import TradeAlertsService

HTML = Path(__file__).resolve().parents[1] / 'webui/templates/index.html'


class AlertControlsTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_other_tab_autosave_never_saves_settings_drafts(self):
        html = HTML.read_text(encoding='utf-8')
        start = html.index('async function saveCfg(')
        fn = html[start:html.index('\n}', start) + 2]
        script = '''
const assert = require('node:assert/strict');
let cfgLoaded=true, cfg={adurite:{cookies:{session:'saved'},blacklist_ids:[1]}};
const fields={a_min_value:{value:'1'},a_max_value:{value:'2'},a_max_rate:{value:'3'},a_poll_interval:{value:'4'},s_blacklist_ids:{value:'999'}};
const $=id=>fields[id];
fields.a_public_uaid_only={checked:true};
const snipeSel=new Set(), PAY_KEYS=[];
const parseCookies=()=>({session:'UNSAVED-DRAFT'});
const flashSaved=()=>{};
let sent;
const fetch=async(url,opts)=>{sent=JSON.parse(opts.body);return {ok:false,status:500};};
''' + fn + '''
saveCfg('adurite').then(()=>{
 assert.equal(sent.adurite.poll_interval,4);
 assert.equal(sent.adurite.public_uaid_only,true);
 assert.equal('cookies' in sent.adurite,false);
 assert.equal('blacklist_ids' in sent.adurite,false);
});
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_profit_setting_no_longer_restricts_alerts(self):
        ctx = TradeAlertsService()._build_ctx({'min_profit_percent': 999}, {})
        self.assertEqual(ctx['min_profit'], float('-inf'))

    def test_disabled_cap_preserves_configured_value(self):
        ctx = TradeAlertsService()._build_ctx({'max_side_ratio': 150, 'max_side_ratio_enabled': False}, {})
        self.assertEqual(ctx['max_side_ratio'], 0)

    def test_clean_headers_and_range_dialog(self):
        html = HTML.read_text(encoding='utf-8')
        self.assertNotIn('id="t_min_profit_percent"', html)
        self.assertNotIn('id="s_max_side_ratio"', html)
        self.assertNotIn('invPickCount', html)
        self.assertNotIn('wantPickCount', html)
        self.assertNotIn('blank = no limit', html)
        self.assertNotIn('2+ filtered items ignore ranges.', html)
        self.assertNotIn('id="alertsSave"', html)
        self.assertIn('id="settingsSave"', html)
        self.assertIn('class="secret-multiline"', html)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_extra_value_mapping_and_off_preserve_value(self):
        html = HTML.read_text(encoding='utf-8')
        functions = []
        for name in ('loadExtraLimit', 'updateExtraLimit', 'extraLimitConfig'):
            match = re.search(r'function ' + name + r'\([^\n]*\)\{.*?\n\}', html, re.S)
            self.assertIsNotNone(match, name)
            functions.append(match.group())
        script = '''
const assert = require('node:assert/strict');
const fields = {t_extra_value:{value:'',disabled:false},t_extra_enabled:{checked:false}};
const $ = id=>fields[id];
''' + '\n'.join(functions) + '''
loadExtraLimit({max_side_ratio:150});
assert.equal(Number(fields.t_extra_value.value),50);
assert.equal(extraLimitConfig().max_side_ratio,150);
fields.t_extra_value.value='0';
assert.equal(extraLimitConfig().max_side_ratio,100);
fields.t_extra_value.value='50'; fields.t_extra_enabled.checked=false; updateExtraLimit();
assert.equal(fields.t_extra_value.disabled,true);
assert.deepEqual(extraLimitConfig(),{max_side_ratio:150,max_side_ratio_enabled:false});
loadExtraLimit({max_side_ratio:0}); assert.equal(fields.t_extra_enabled.checked,false);
loadExtraLimit({max_side_ratio:150,max_side_ratio_enabled:false});
assert.equal(Number(fields.t_extra_value.value),50);
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
