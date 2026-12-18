"""Skipped ads stay visible; browser and export measure actual hoarded copies."""
import copy
import json
from pathlib import Path
import re
import shutil
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from core import filter_export as fx
from services import trade_alerter as ta

ROOT = Path(__file__).resolve().parents[1]


def row(total=100, deleted=20, hoarded=8):
    data = [None] * 26
    data[11:15] = [total, deleted, 35, hoarded]
    data[24:26] = [1, 123]
    return data


class HoardedTest(unittest.TestCase):
    def test_actual_hoarded_copies_over_available_copies(self):
        data = row()
        snapshot = {'rcf_custom_hoarded_min': '10', 'rcf_custom_hoarded_max': '10'}
        before = copy.deepcopy(snapshot)
        self.assertEqual(fx.evaluate_filters(snapshot, {'1:123': data})[0], [123])
        self.assertEqual(snapshot, before)
        # Public Tri-Laser page:84 hoarded / (2952 total -1263 deleted) ->5.0% displayed.
        self.assertAlmostEqual(fx._custom_value(row(2952, 1263, 84), 'hoarded'), 4.97335701598579)

    def test_unknown_or_impossible_counts_never_pass_an_active_range(self):
        for data in [row(0, 0, 0), row(100, 100, 0), row(100, -1, 8),
                     row(100, 20, None), row(100, 20, 90), row(100, 20, -1),
                     row(100, 20, True), row(100, 20, float('nan'))]:
            with self.subTest(data=data[11:15]):
                self.assertEqual(fx.evaluate_filters({'rcf_custom_hoarded_min': '0'}, {'1:123': data})[0], [])
        self.assertEqual(fx._custom_value(row(100, 20, 0), 'hoarded'), 0)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_paired_browser_filter_agrees_with_export(self):
        extension = ROOT.parent / 'Rolimons Extension/content.js'
        if not extension.is_file():
            self.skipTest('paired extension checkout is not present')
        source = extension.read_text(encoding='utf-8')
        bodies = []
        for name in ('customNumericValue', 'numInRange', 'passesExtendedCustomFilters'):
            start = source.index('  function ' + name + '(')
            bodies.append(source[start:source.index('\n  }', start) + 4])
        cases = [row(), row(100, 20, 0), row(100, 100, 0), row(100, 20, None), row(100, 20, 90)]
        script = '\n'.join(bodies) + '''
const EXT_NUMERIC_FILTERS = [{id:'hoarded'}];
const state = {ranges:{hoarded:{min:5,max:15}},drop:false};
const rows = ''' + json.dumps(cases) + ''';
console.log(JSON.stringify(rows.map(r=>[customNumericValue(r,'hoarded'),passesExtendedCustomFilters(r,state)])));
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[10, True], [0, False], [None, False], [None, False], [None, False]])


class DataWarningTest(unittest.TestCase):
    def scan(self, service, ads, details):
        response = SimpleNamespace(text=json.dumps({"trade_ads": ads}), status_code=200, headers={})
        with (patch.object(service, '_public_get', return_value=response),
              patch.object(service, '_catalog', return_value=(details, set()))):
            return service.scrape()

    def test_warning_names_affected_ad_items_and_reasons_then_clears(self):
        service = ta.TradeAlertsService()
        valid = ['Valid', None, 100, None, None, 3, 1, None]
        bad_flag = ['Invalid', None, 100, None, None, 3, 1, 'unexpected']
        self.scan(service, [{"id": 87001, "created_at": 1797544878, "player_id": 123, "player_name": "user",
                            "offer": {"items": [{"item_id": 1001, "item_type": 1}]},
                            "request": {"items": [{"item_id": 1002, "item_type": 1},
                                                  {"item_id": 9999, "item_type": 1}]}}],
                  {'1001':valid, '1002':bad_flag})
        warning = service.status().get('data_warning', '')
        self.assertIn('WARNING', warning)
        self.assertIn('1 trade ad', warning)
        self.assertIn('alerts may be missed', warning.lower())
        lines = '\n'.join(service.log_tail())
        for token in ('87001', '1002', '9999', 'projected', 'missing'):
            self.assertIn(token, lines)
        self.scan(service, [], {})
        self.assertFalse(service.status().get('data_warning'))
        self.assertIn('87001', '\n'.join(service.log_tail()))

    def test_short_item_row_explains_missing_classification(self):
        stats = {}
        ta.process_trade_ads([['AD-SHORT',0,123,'user',{'items':[1001]},{'items':[1001]}]],
                             {'1001':['Short',None,100,None]}, stats)
        self.assertIn('projected', json.dumps(stats).lower())

    def test_unreadable_source_data_also_warns_instead_of_looking_healthy(self):
        service = ta.TradeAlertsService()
        try:
            self.scan(service, [None], {})
        except RuntimeError as error:
            self.assertEqual(error.stage, 'extraction')
        self.assertIn('WARNING', service.status().get('data_warning', ''))
        self.scan(service, [], {})
        self.assertFalse(service.status().get('data_warning'))

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_poll_shows_warning_in_both_modes_and_clears_it_safely(self):
        html = (ROOT / 'webui/templates/index.html').read_text(encoding='utf-8')
        self.assertIn('id="alertsDataWarning"', html)
        bodies = []
        for name in ('renderAlertDataWarning', 'pollSvc'):
            match = re.search(r'(?:async )?function ' + name + r'\(', html)
            self.assertIsNotNone(match, 'warning renderer must be connected to service polling')
            bodies.append(html[match.start():html.index('\n}', match.start()) + 2])
        script = '''
const assert=require('node:assert/strict');
const esc=s=>String(s??'').replaceAll('<','&lt;');
let st={running:true,data_warning:'WARNING: <img src=x> missing item data'},uiMode=true;
const els={};const $=id=>els[id]||(els[id]={style:{},dataset:{},hidden:true,textContent:'',scrollHeight:0,scrollTop:0,clientHeight:0});
Object.defineProperty($('alertsDataWarning'),'innerHTML',{set(){throw Error('unsafe warning HTML')}});
const document={querySelector:()=>null};
let statusOk=true, logOk=true;
const fetch=async url=>{
  const status=url.endsWith('/status');
  return {ok:status?statusOk:logOk,json:async()=>status?st:{lines:[]}};
};
const renderSvcUI=()=>{};
''' + '\n'.join(bodies) + '''
(async()=>{
for(const mode of [true,false]){
  uiMode=mode;assert.equal(await pollSvc('alerts'),true);
  assert.equal($('alertsDataWarning').hidden,false);
  assert.equal($('alertsDataWarning').textContent,st.data_warning);
}
st={running:true};await pollSvc('alerts');
assert.equal($('alertsDataWarning').hidden,true);
assert.equal($('alertsDataWarning').textContent,'');
logOk=false;assert.equal(await pollSvc('alerts'),true);
assert.match($('alertsStat').innerHTML,/Running/);
assert.equal($('alertsLog').innerHTML,undefined);
statusOk=false;assert.equal(await pollSvc('alerts'),false);
assert.equal($('alertsStat').textContent,'Status unavailable');
statusOk=logOk=true;st={running:false};
assert.equal(await pollSvc('alerts'),true);
assert.match($('alertsStat').innerHTML,/Stopped/);
assert.equal($('alertsLog').innerHTML,undefined);
})();
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
