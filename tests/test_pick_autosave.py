"""Alert picks persist on their own, silently, and ghosts are pruned at refresh.

Picks used to save only through the filter modal or Start, so any tick/untick
was screen-only (the "Unsaved changes" marker never cleared on its own) and
sold items kept re-seeding into the picker every run. Now every pick change
auto-persists after a short debounce, success stays quiet, and missing picks
are removed from the saved list when the inventory refreshes.
"""
import re
import shutil
import subprocess
import unittest

from pathlib import Path

HTML = Path(__file__).resolve().parents[1] / 'webui/templates/index.html'


def _body(html, name):
    m = re.search(r'(?:async )?function %s\(' % re.escape(name), html)
    return html[m.start():html.index('\n}', m.start()) + 2]


class PickAutoSaveSourceTest(unittest.TestCase):
    def test_no_unsaved_marker_or_manual_prune_left(self):
        html = HTML.read_text(encoding='utf-8')
        self.assertNotIn('Unsaved changes', html)
        self.assertNotIn('pruneSoldPicks', html)
        self.assertNotIn('picksDirty', html)
        self.assertNotIn('stalePickIds', html)
        self.assertNotIn('invStaleNote', html)

    def test_toggle_picks_schedule_a_save(self):
        html = HTML.read_text(encoding='utf-8')
        for name in ('toggleInv', 'toggleWant', 'afterInventoryRefresh'):
            with self.subTest(name=name):
                self.assertIn('schedulePickSave()', _body(html, name))

    def test_persist_success_is_silent_errors_stay_visible(self):
        html = HTML.read_text(encoding='utf-8')
        persist = _body(html, 'persistPicks')
        self.assertNotIn('flashSaved("trade_alerts", true)', persist)
        self.assertIn('flashSaved("trade_alerts", false', persist)

    def test_refresh_prunes_missing_picks_from_screen_and_saved_list(self):
        html = HTML.read_text(encoding='utf-8')
        refresh = _body(html, 'afterInventoryRefresh')
        self.assertIn('invSel.delete', refresh)
        self.assertIn('schedulePickSave()', refresh)

    def test_empty_plus_hidden_until_hover_or_focus(self):
        html = HTML.read_text(encoding='utf-8')
        css = html[html.index('<style>') + len('<style>'):html.index('</style>')]
        self.assertIn('.slot.empty .pp', css)
        self.assertIn('.slot.empty:hover .pp', css)
        self.assertIn('.slot.empty:focus-visible .pp', css)
        slot = _body(html, 'emptySlotHTML')
        self.assertIn('class="pp"', slot)

    def test_clickable_empty_slots_support_keyboard(self):
        slot = _body(HTML.read_text(encoding='utf-8'), 'emptySlotHTML')
        self.assertIn('tabindex="0"', slot)
        self.assertIn('onkeydown=', slot)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_pick_writes_do_not_overlap(self):
        html = HTML.read_text(encoding='utf-8')
        script = '''
const assert = require('node:assert/strict');
let invCounts={},invSel=new Set(['old']), wantSel=new Set(), valueFilters={}, picksWrite=Promise.resolve();
const alertValueBasis='rolimons_value';
const flashSaved=()=>{};
let requests=[], release;
const fetch=async (url, opts)=>{
  requests.push(JSON.parse(opts.body).trade_alerts);
  if(requests.length===1) await new Promise(r=>release=r);
  return {ok:true};
};
''' + _body(html, 'persistPicks') + '''
(async()=>{
  const first=persistPicks();
  await new Promise(r=>setImmediate(r));
  const second=persistPicks(new Set(['new']));
  await new Promise(r=>setImmediate(r));
  assert.equal(requests.length, 1, 'second write must wait for first');
  release(); await Promise.all([first,second]);
  assert.deepEqual(requests.map(r=>r.inventory_ids), [['old'],['new']]);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_autosave_waits_for_filter_save(self):
        html = HTML.read_text(encoding='utf-8')
        script = '''
const assert = require('node:assert/strict');
let picksSaveTmr=null, picksSaveBusy=false, picksSaveAgain=false, filterSaving=true, calls=0;
const persistPicks=async()=>{calls++};
''' + _body(html, 'flushPickSave') + '''
(async()=>{await flushPickSave(); assert.equal(calls,0); assert.equal(picksSaveAgain,true);
filterSaving=false; await flushPickSave(); assert.equal(calls,1);})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_inflight_autosave_does_not_repeat_during_filter_save(self):
        html = HTML.read_text(encoding='utf-8')
        script = '''
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const assert=require('node:assert/strict');
let picksSaveTmr=null, picksSaveBusy=false, picksSaveAgain=false, filterSaving=false, calls=0, release;
const persistPicks=async()=>{calls++; if(calls===1) await new Promise(r=>release=r)};
''' + _body(html, 'flushPickSave') + '''
(async()=>{let first=flushPickSave(); await new Promise(r=>setImmediate(r));
filterSaving=true; await flushPickSave(); release(); await first;
assert.equal(calls,1); assert.equal(picksSaveAgain,true);
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_refresh_prunes_missing_picks_executes(self):
        html = HTML.read_text(encoding='utf-8')
        script = '''
const assert = require('node:assert/strict');
let customCards=[{id:'7'}], invCards=[], loopTrades=[],
    invSel=new Set(['7','9']), wantSel=new Set(['7']),
    valueFilters={'9':{min:1,max:2}}, staleLoopIds=new Set();
let scheduleCalls=0;
const allPosterTrades=()=>loopTrades;
const renderPickCells=()=>{}, renderCustomGrid=()=>{},
      renderInvGrid=()=>{}, renderLoop=()=>{};
const schedulePickSave=()=>{scheduleCalls++;};
''' + _body(html, 'afterInventoryRefresh') + '''
afterInventoryRefresh([{id:'7'}]);
assert.deepEqual([...invSel], ['7']);
assert.deepEqual(valueFilters, {});
assert.equal(scheduleCalls, 1);
afterInventoryRefresh([{id:'7'}]);
assert.equal(scheduleCalls, 1);  // nothing to prune, no extra save
'''
        result = subprocess.run([shutil.which('node'), '-e', script],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_debounced_auto_save_merges_bursts_and_stays_silent(self):
        html = HTML.read_text(encoding='utf-8')
        script = '''
const assert = require('node:assert/strict');
let invCounts={},customCards=[], invCards=[], loopTrades=[], staleLoopIds=new Set(),
    invSel=new Set(['1']), wantSel=new Set(), valueFilters={},
    picksSaveTmr=null, picksSaveBusy=false, picksSaveAgain=false,
    flashTimers={}, picksWrite=Promise.resolve(), filterSaving=false;
const alertValueBasis='rolimons_value';
const allPosterTrades=()=>loopTrades;
const renderPickCells=()=>{}, renderCustomGrid=()=>{},
      renderInvGrid=()=>{}, renderLoop=()=>{};
const flashes=[];
const flashSaved=(section, ok, text)=>{ flashes.push([section, ok]); };
const bodies=[];
const fetch=async(url, opts)=>{
  bodies.push(JSON.parse(opts.body).trade_alerts);
  return {ok:true};
};
(async()=>{
''' + '\n'.join(_body(html, n) for n in
                ('afterInventoryRefresh', 'schedulePickSave',
                 'flushPickSave', 'persistPicks')) + '''
schedulePickSave(); schedulePickSave();   // burst merges into one save
await new Promise(r=>setTimeout(r, 1000));
assert.equal(bodies.length, 1);
assert.deepEqual(bodies[0].inventory_ids, ['1']);
assert.deepEqual(flashes, []);            // success is spoken for, not shown
})();
'''
        result = subprocess.run([shutil.which('node'), '-e', script],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
