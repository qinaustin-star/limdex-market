"""Selection and search regressions from the user's native-app review."""
import json
import re
import subprocess
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / 'webui/templates/index.html').read_text(encoding='utf-8')


def function(name):
    return re.search(r'(?:async )?function '+name+r'\([^\n]*\)\{.*?\n\}', SOURCE, re.S).group(0)


class UserReviewTests(unittest.TestCase):
    def test_bottom_adds_owned_copies_and_top_removes_one_at_a_time(self):
        script = r'''
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const assert=require('node:assert/strict');
const elements={},$=id=>elements[id]||(elements[id]={textContent:'',innerHTML:''});
let invCounts={},invSel=new Set(),wantSel=new Set(),valueFilters={};
const alertValueBasis='rolimons_value', displayValueBasis='rolimons_value';
const invCards=[{id:'101',name:'Crown',copies:3,value:38000,rap:35000}],wantCache={};
const document={getElementById:()=>null};
const esc=String,fmtVal=String,effectiveValue=c=>c.value;
const padRow=items=>items.join(''),alertSlot=id=>'<div id="ai_'+id+'"></div>';
const schedulePickSave=()=>{},flashSaved=()=>{};
let picksWrite=Promise.resolve(),saved;
const fetch=async(url,options)=>{saved=JSON.parse(options.body);return {ok:true};};
''' + '\n'.join(function(n) for n in ('toggleInv','toggleWant','shownAdValue','setDisplayValueTotal',
                                      'renderPickCells','persistPicks')) + r'''
(async()=>{
 for(let n=0;n<4;n++) toggleInv('101',{});
 assert.equal(invCounts['101'],3);assert(invSel.has('101'));
 assert.equal($('invTotV').textContent,'114000');
 await persistPicks();assert.deepEqual(saved.trade_alerts.inventory_ids,['101','101','101']);
 toggleInv('101');assert.equal(invCounts['101'],2);
 toggleInv('101');toggleInv('101');assert(!invSel.has('101'));
 toggleWant('202',{});toggleWant('202',{});assert(wantSel.has('202'));
 toggleWant('202');assert(!wantSel.has('202'));
})().catch(e=>{console.error(e);process.exitCode=1});
'''
        result=subprocess.run(['node','-e',script],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_clear_search_reloads_default_results(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser=p.chromium.launch()
            try:
                page=browser.new_page()
                page.set_content('<input id="wantSearch" value="old"><div id="wantList"></div>')
                page.add_script_tag(path=str(Path(__file__).resolve().parents[1]/'webui/static/stable-dom.js'))
                page.add_script_tag(content=r'''
const $=id=>document.getElementById(id);let wantSeq=0,wantTimer=null,wantCache={};
const wantSel=new Set(),gridBusy=()=>{},esc=String;
const searchCard=c=>'<div class="invcard">'+c.name+'</div>';
let urls=[];
const fetch=async url=>{urls.push(url);return {ok:true,json:async()=>({rows:[{id:'1',name:'Default result'}]})};};
''' + function('clearSearch') + '\n' + function('searchCatalog'))
                page.evaluate("clearSearch('wantSearch','wantList')")
                page.locator('.invcard').wait_for()
                self.assertEqual(page.locator('#wantSearch').input_value(),'')
                self.assertEqual(page.locator('.invcard').inner_text(),'Default result')
                self.assertIn('q=&limit=21',page.evaluate('urls[0]'))
            finally:
                browser.close()

    def test_activity_and_settings_identity_do_not_open(self):
        self.assertNotIn('<summary class="hint">Activity</summary>',SOURCE)
        self.assertNotIn('if(g) g.open = true',function('openSettings'))
        self.assertIn('group.open=false',function('openSettings'))
        self.assertIn('class="btn btn-danger clear-targets"',SOURCE)



class PosterStartTests(unittest.TestCase):
    def test_start_publishes_current_loop_without_a_confirmation_dialog(self):
        script = r"""
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const assert=require('node:assert/strict');
const $=()=>({value:10,textContent:'0 / 60'});
let posterLoops={rolimons:[],routility:[{name:'Trade',offering:['101','101']}]},published=0,started=0;
const SVC_SECTION={poster:'poster'};
const setActiveLoop=async()=>{published++;return {ok:true};};
const askOk=()=>{throw Error('Unexpected confirmation');};
const flashSaved=()=>{throw Error('Unexpected failure');};
const fetch=async(url,opts)=>{assert.equal(url,'/api/poster/start');assert.equal(opts.method,'POST');started++;return {ok:true,json:async()=>({})};};
""" + function('allPosterTrades') + "\n" + function('svc') + r"""
(async()=>{await svc('poster','start');assert.equal(published,1);assert.equal(started,1);})().catch(e=>{console.error(e);process.exitCode=1});
"""
        result=subprocess.run(['node','-e',script],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
