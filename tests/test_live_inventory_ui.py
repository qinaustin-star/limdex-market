from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import re
import shutil
import subprocess
import unittest
from services.ad_poster import AdPosterService

ROOT = Path(__file__).resolve().parents[1]


class LiveInventoryTest(TestCase):
    def test_older_refresh_cannot_replace_newer_inventory(self):
        service = AdPosterService()
        older = service._begin_inventory_refresh()
        newer = service._begin_inventory_refresh()
        self.assertGreater(newer, older)
        new = [{'asset_id': '2', 'is_on_hold': False}]
        old = [{'asset_id': '1', 'is_on_hold': False}]
        service._publish_inventory(new, {}, 123, newer)
        result = service._publish_inventory(old, {}, 123, older)
        self.assertEqual(result['cards'][0]['id'], '2')
        self.assertEqual(service._stats['inventory_revision'], newer)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_stale_manual_response_never_replaces_newer_preview(self):
        html = (ROOT / 'webui/templates/index.html').read_text(encoding='utf-8')
        start = html.index('async function getInventory(')
        fn = html[start:html.index('\n}', start) + 2]
        script = '''
const assert=require('node:assert/strict');
let _invFlight=null,inventoryRevision=0,customCards=[],cfg={poster:{player_id:123}};
let finish;
const fetch=()=>new Promise(resolve=>{finish=resolve;});
const afterInventoryRefresh=cards=>{customCards=cards;};
''' + fn + '''
(async()=>{
 const pending=getInventory();
 inventoryRevision=2; customCards=[{id:'new'}];
 finish({ok:true,json:async()=>({revision:1,player_id:'123',cards:[{id:'old'}]})});
 const result=await pending;
 assert.equal(inventoryRevision,2); assert.equal(customCards[0].id,'new');
 assert.equal(result.cards[0].id,'new');
})();
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_received_snapshot_replaces_preview_without_inventory_request(self):
        html = (ROOT / 'webui/templates/index.html').read_text(encoding='utf-8')
        names = ('afterInventoryRefresh', 'syncPosterInventory')
        functions = []
        for name in names:
            start = html.index('function ' + name + '(')
            if name == 'syncPosterInventory': start -= 6
            functions.append(html[start:html.index('\n}', start) + 2])
        script = '''
const assert=require('node:assert/strict');
let cfgLoaded=true,cfg={poster:{player_id:123}},inventoryRevision='',inventorySyncBusy=false;
let customCards=[{id:'old'}], invCards=[],invSel=new Set(),loopTrades=[],stalePickIds,staleLoopIds;
const allPosterTrades=()=>loopTrades;
const renderPickCells=()=>{},renderCustomGrid=()=>{},renderInvGrid=()=>{};
let shown; const renderLoop=()=>{shown=customCards.map(c=>c.id);};
let requests=[];
const fetch=async url=>{requests.push(url);return {ok:true,json:async()=>({player_id:'123',revision:'2',cards:[{id:'new'}]})};};
''' + '\n'.join(functions) + '''
(async()=>{
 await syncPosterInventory('2');
 assert.deepEqual(shown,['new']); assert.equal(invCards[0].id,'new');
 assert.deepEqual(requests,['/api/poster/inventory']);
 await syncPosterInventory('2'); assert.equal(requests.length,1);
})();
'''
        result = subprocess.run([shutil.which('node'), '-e', script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_snapshot_uses_supplied_inventory_without_fetching_again(self):
        service = AdPosterService()
        with patch('core.inventory.fetch_collectibles') as fetch:
            service._publish_inventory([{'asset_id': '1', 'name': 'Hat', 'is_on_hold': False}], {}, 123)
            snapshot = service._inventory_snapshot
            self.assertEqual(snapshot['player_id'], '123')
            self.assertEqual(snapshot['cards'][0]['id'], '1')
            self.assertEqual(snapshot['revision'], service._stats['inventory_revision'])
            fetch.assert_not_called()

    def test_live_control_and_shared_snapshot_wiring(self):
        html = (ROOT / 'webui/templates/index.html').read_text(encoding='utf-8')
        self.assertNotIn('id="alertsSave"', html)
        self.assertIn('wireLiveExtraLimit()', html)
        self.assertIn('syncPosterInventory(st.inventory_revision)', html)
        self.assertIn('fetch("/api/poster/inventory")', html)
        start = html.index('function afterInventoryRefresh(')
        fn = html[start:html.index('\n}', start)]
        self.assertIn('customCards = cards', fn)
        self.assertIn('invCards = cards', fn)
        self.assertLess(fn.index('customCards = cards'), fn.index('renderLoop()'))
