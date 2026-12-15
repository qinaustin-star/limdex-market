import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import discord

import adurite_api as aa
from core import catalog
from core import config as core_config
from core import discord_client as dc
from core import state

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")
NODE = shutil.which("node")


def _template():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return fh.read()


def _extract(name):
    html = _template()
    start = html.index("function %s(" % name)
    if html[start - 6:start] == "async ":
        start -= 6
    end = html.index("\n}", start) + 2
    return html[start:end]


_JS_HARNESS = r"""
const realSetTimeout = globalThis.setTimeout;
globalThis.StableDOM ||= {render:(host,html)=>(host.innerHTML=html)};
const els = {};
function mkEl(){ return {textContent:"", value:"", disabled:false, style:{},
                         innerHTML:""}; }
function $(id){ if(!els[id]) els[id] = mkEl(); return els[id]; }
let cfg = {discord_sender:{}};
let fetchCalls = [];
let fetchImpl = () => new Promise(() => {});
function fetch(url, init){ init = init || {}; fetchCalls.push({url:url, init:init});
                           return fetchImpl(url, init); }
let timers = [], clock = 0;
function setTimeout(fn, ms){ const t = {fn:fn, at:clock+ms, dead:false};
                             timers.push(t); return t; }
function clearTimeout(t){ if(t) t.dead = true; }
function advance(ms){
  const target = clock + ms;
  for(;;){
    let next = null;
    for(const t of timers)
      if(!t.dead && t.at <= target && (!next || t.at < next.at)) next = t;
    if(!next) break;
    next.dead = true; clock = next.at; next.fn();
  }
  clock = target;
}
const tick = () => new Promise(r => realSetTimeout(r, 0));
function mkResp(status, body){
  return {ok: status >= 200 && status < 300, status: status,
          json: async () => body};
}
let snipeSel = new Set(), extLoaded = new Set();
let stagedInfo = {ids: [], saved_at: null};
let confirmResult = true, confirmMsg = null;
function confirmDestructive(m){ confirmMsg = m; return Promise.resolve(confirmResult); }
const renderCalls = [];
function renderStagedFilters(){ renderCalls.push("filters"); }
function renderSnipeStats(){ renderCalls.push("stats"); }
function renderStagedPane(){ renderCalls.push("pane"); }
function pickerSearch(){ renderCalls.push("picker"); }
function resolveStagedThumbs(){}
function stagedStatText(){ return "staged"; }
let lastMsg = null;
function dcSetMsg(t, ok){ lastMsg = {text: t, ok: ok}; }
let dcSendBusy = false;
let dcLoadedSetup = "";
function dcCurrentSetupData(){
  return {created: 1, guild_id: "1", guild_name: "g", channel_id: "9",
          channel_name: "c", message: "hi", attachments: [],
          min_interval: 1, max_interval: 1, auto_stop: null};
}
"""

_JS_CASES = r"""
function resetDealsUI(){
  snipeSel = new Set(["11", "22"]);
  extLoaded = new Set(["11", "22"]);
  stagedInfo = {ids: [101, 202, 303], saved_at: 1};
  confirmResult = true; confirmMsg = null;
  fetchCalls = []; renderCalls.length = 0;
  $("stagedSearch").value = "abc";
  $("appExportInfo").textContent = "";
  $("appExportHint").textContent = "";
}
function resetSend(){
  fetchCalls = []; lastMsg = null; dcSendBusy = false; dcLoadedSetup = "";
  cfg = {discord_sender:{}};
  $("dcSendOnce").disabled = false;
}
const sendCount = () =>
  fetchCalls.filter(c => c.url === "/api/discord/send-test").length;
const saveCount = () =>
  fetchCalls.filter(c => c.url === "/api/config").length;

async function caseBd3Deferred(){
  resetDealsUI();
  let resolveFetch;
  fetchImpl = () => new Promise(r => { resolveFetch = r; });
  const p = clearDealsExtension();
  await tick(); await tick();
  const before = {snipe: snipeSel.size, ext: extLoaded.size,
                  staged: stagedInfo.ids.length,
                  search: $("stagedSearch").value, confirm: confirmMsg,
                  renders: renderCalls.slice()};
  resolveFetch(mkResp(200, {ok: true}));
  await p;
  return {before: before,
          after: {snipe: snipeSel.size, ext: extLoaded.size,
                  staged: stagedInfo.ids.length,
                  search: $("stagedSearch").value},
          hint: $("appExportHint").textContent,
          bodies: fetchCalls.map(c => c.init.body)};
}
async function caseBd3Success(){
  resetDealsUI();
  fetchImpl = async () => mkResp(200, {ok: true});
  await clearDealsExtension();
  return {snipe: snipeSel.size, ext: extLoaded.size,
          staged: stagedInfo.ids.length, search: $("stagedSearch").value,
          hint: $("appExportHint").textContent, confirm: confirmMsg,
          bodies: fetchCalls.map(c => c.init.body)};
}
async function caseBd3Fail(mode){
  resetDealsUI();
  fetchImpl = mode === "throw"
    ? async () => { throw new Error("socket dead"); }
    : async () => mkResp(mode, {error: "boom"});
  await clearDealsExtension();
  return {snipe: snipeSel.size, ext: extLoaded.size,
          staged: stagedInfo.ids.length, search: $("stagedSearch").value,
          hint: $("appExportHint").textContent, renders: renderCalls.slice()};
}
async function caseBd3Declined(){
  resetDealsUI();
  confirmResult = false;
  fetchImpl = async () => mkResp(200, {ok: true});
  await clearDealsExtension();
  return {fetches: fetchCalls.length, snipe: snipeSel.size,
          ext: extLoaded.size, staged: stagedInfo.ids.length};
}

async function caseSendOutcome(arg, fire){
  resetSend();
  const resp = typeof arg === "function" ? arg : () => mkResp(arg[0], arg[1]);
  fetchImpl = async (u) => u === "/api/config" ? mkResp(200, {ok: true})
                                               : resp();
  const p = dcSendTest();
  await tick(); await tick();
  if(fire) advance(fire);
  await p;
  return {msg: lastMsg, sends: sendCount(), busy: dcSendBusy,
          disabled: $("dcSendOnce").disabled,
          urls: fetchCalls.map(c => c.url),
          cfgMsg: cfg.discord_sender.message};
}
async function caseSendSaveHang(){
  resetSend();
  fetchImpl = () => new Promise(() => {});
  const p = dcSendTest();
  await tick();
  advance(200000);
  await p;
  return {msg: lastMsg, sends: sendCount(), busy: dcSendBusy,
          disabled: $("dcSendOnce").disabled};
}
async function caseSendDeadlineAcross(){
  resetSend();
  let resolveSave;
  fetchImpl = (u) => u === "/api/config"
    ? new Promise(r => { resolveSave = r; })
    : new Promise(() => {});
  const p = dcSendTest();
  await tick();
  advance(150000);
  resolveSave(mkResp(200, {ok: true}));
  await tick(); await tick();
  advance(50000);
  await p;
  return {msg: lastMsg, sends: sendCount()};
}
async function caseSendBusy(){
  resetSend();
  let resolveSend;
  fetchImpl = (u) => u === "/api/config"
    ? Promise.resolve(mkResp(200, {ok: true}))
    : new Promise(r => { resolveSend = r; });
  const p1 = dcSendTest();
  await tick(); await tick();
  const p2 = dcSendTest();
  await p2;
  resolveSend(mkResp(200, {ok: true, id: "7"}));
  await p1;
  return {msg: lastMsg, sends: sendCount(), saves: saveCount(),
          busy: dcSendBusy, disabled: $("dcSendOnce").disabled};
}
async function caseSendLateSave(){
  resetSend();
  let resolveSave;
  fetchImpl = (u) => u === "/api/config"
    ? new Promise(r => { resolveSave = r; })
    : Promise.resolve(mkResp(200, {ok: true, id: "9"}));
  const p = dcSendTest();
  await tick();
  advance(200000);
  resolveSave(mkResp(200, {ok: true}));
  await p;
  await tick(); await tick();
  return {msg: lastMsg, sends: sendCount()};
}
async function caseSendSaveFailed(){
  resetSend();
  fetchImpl = async () => mkResp(500, {error: "x"});
  await dcSendTest();
  return {msg: lastMsg, sends: sendCount()};
}

async function caseLoadFilters(ids, saveStatus){
  resetDealsUI();
  cfg = {adurite:{snipe_mode:false}};
  fetchImpl = async url => {
    if(url === "/api/export/run") return mkResp(200, {ids, skipped: []});
    if(saveStatus === "throw") throw new Error("connection lost");
    return mkResp(saveStatus, {});
  };
  await runExportFilters();
  return {active: [...snipeSel], staged: stagedInfo.ids, writes: saveCount(),
          mode: cfg.adurite.snipe_mode,
          status: $("appExportHint").textContent};
}

const out = {};
async function run(name, fn){
  try{ out[name] = await fn(); }
  catch(e){ out[name] = {error: String(e && e.stack || e)}; }
}
async function main(){
  await run("bd3_deferred", caseBd3Deferred);
  await run("bd3_success", caseBd3Success);
  await run("bd3_http500", () => caseBd3Fail(500));
  await run("bd3_transport", () => caseBd3Fail("throw"));
  await run("bd3_declined", caseBd3Declined);
  await run("filters_empty", () => caseLoadFilters([], 200));
  await run("filters_loaded", () => caseLoadFilters([44], 200));
  await run("filters_failed", () => caseLoadFilters([44], 500));
  await run("filters_unconfirmed", () => caseLoadFilters([44], "throw"));
  await run("bd7_success", () => caseSendOutcome([200, {ok: true, id: "123"}]));
  await run("bd7_reject_401", () => caseSendOutcome([401, {error: "denied"}]));
  await run("bd7_reject_403", () => caseSendOutcome([403, {error: "denied"}]));
  await run("bd7_reject_429", () => caseSendOutcome([429, {error: "denied"}]));
  await run("bd7_reject_outcome",
            () => caseSendOutcome([502, {error: "denied",
                                         outcome: "rejected"}]));
  await run("bd7_http500", () => caseSendOutcome([500, {error: "x"}]));
  await run("bd7_transport",
            () => caseSendOutcome(() => { throw new Error("socket reset"); }));
  await run("bd7_save_hang", caseSendSaveHang);
  await run("bd7_send_hang",
            () => caseSendOutcome(() => new Promise(() => {}), 200000));
  await run("bd7_deadline_across", caseSendDeadlineAcross);
  await run("bd7_busy", caseSendBusy);
  await run("bd7_late_save", caseSendLateSave);
  await run("bd7_lost_response",
            () => caseSendOutcome(() => ({ok: true, status: 200,
              json: async () => { throw new Error("garbage"); }})));
  await run("bd7_hanging_json",
            () => caseSendOutcome(() => ({ok: true, status: 200,
              json: () => new Promise(() => {})}), 200000));
  await run("bd7_no_id", () => caseSendOutcome([200, {ok: true}]));
  await run("bd7_save_failed", caseSendSaveFailed);
  console.log("@@RESULTS@@" + JSON.stringify(out) + "@@END@@");
}
main();
"""

DEALS_TOGGLES = {"stripe": True, "paypal": False, "card": False,
                 "applepay": False, "aduritepay": False}


@unittest.skipUnless(NODE, "node is required to execute the template's JS")
class UiBehaviorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = "\n".join([_JS_HARNESS,
                         _extract("dcPersistComposer"),
                         _extract("dcSendTestRun"),
                         _extract("dcSendTest"),
                         _extract("extBlockHint"),
                         _extract("applyLoadedIds"),
                         _extract("runExportFilters"),
                         _extract("clearDealsExtension"),
                         _JS_CASES])
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(src)
            path = fh.name
        cls.addClassCleanup(os.unlink, path)
        out = subprocess.run([NODE, path], capture_output=True, text=True,
                             timeout=60)
        assert out.returncode == 0, out.stderr
        m = re.search(r"@@RESULTS@@(.*?)@@END@@", out.stdout, re.S)
        assert m, out.stdout + out.stderr
        cls.res = json.loads(m.group(1))

    def _case(self, name):
        res = self.res.get(name) or {}
        self.assertNotIn("error", res, "%s driver failed: %s" % (name, res))
        return res

    def test_clear_does_not_mutate_until_ack(self):
        r = self._case("bd3_deferred")
        self.assertEqual({"snipe": 2, "ext": 2, "staged": 3, "search": "abc",
                          "renders": []},
                         {k: r["before"][k] for k in
                          ("snipe", "ext", "staged", "search", "renders")})
        self.assertEqual({"snipe": 0, "ext": 0, "staged": 0, "search": ""},
                         r["after"])
        (body,) = r["bodies"]
        patch = json.loads(body)
        self.assertEqual({"snipe_item_ids": [], "ext_loaded_ids": [],
                          "snipe_mode": False}, patch["adurite"],
                         "the staged export must not be touched by Clear")
        self.assertNotIn("pending_app_export", patch["adurite"])

    def test_clear_confirms_retained_export_and_keeps_success_brief(self):
        r = self._case("bd3_success")
        self.assertEqual((0, 0, 0, ""),
                         (r["snipe"], r["ext"], r["staged"], r["search"]))
        self.assertIsNone(r["confirm"])
        self.assertIn("snipe mode", r["hint"].lower())
        self.assertLess(len(r["hint"]), 60)

    def test_clear_http_error_keeps_everything(self):
        r = self._case("bd3_http500")
        self.assertEqual((2, 2, 3, "abc"),
                         (r["snipe"], r["ext"], r["staged"], r["search"]))
        self.assertEqual([], r["renders"])
        self.assertIn("500", r["hint"])
        self.assertIn("unchanged", r["hint"])

    def test_clear_transport_error_keeps_everything(self):
        r = self._case("bd3_transport")
        self.assertEqual((2, 2, 3, "abc"),
                         (r["snipe"], r["ext"], r["staged"], r["search"]))
        self.assertEqual([], r["renders"])
        self.assertNotIn("nothing was cleared", r["hint"],
                         "a lost response must not claim the save failed")
        self.assertIn("unchanged", r["hint"])

    def test_clear_does_not_ask_for_confirmation(self):
        r = self._case("bd3_declined")
        self.assertEqual(1, r["fetches"])
        self.assertEqual((0, 0, 0), (r["snipe"], r["ext"], r["staged"]))

    def test_load_filters_keeps_active_selection_until_a_nonempty_result_saves(self):
        for case, active, writes, status in (
            ("filters_empty", ["11", "22"], 0, "No matches. Selection unchanged."),
            ("filters_loaded", ["44"], 1, "Loaded 1 item."),
            ("filters_failed", ["11", "22"], 1, "Load failed (HTTP 500)."),
            ("filters_unconfirmed", ["11", "22"], 1, "Load not confirmed."),
        ):
            with self.subTest(case=case):
                result = self._case(case)
                self.assertEqual(result["active"], active)
                self.assertEqual(result["staged"], [101, 202, 303])
                self.assertEqual(result["writes"], writes)
                self.assertEqual(result["mode"], case == "filters_loaded")
                self.assertIn(status, result["status"])

    def test_send_once_success(self):
        r = self._case("bd7_success")
        self.assertEqual(["/api/config", "/api/discord/send-test"], r["urls"])
        self.assertEqual("sent once", r["msg"]["text"])
        self.assertTrue(r["msg"]["ok"])
        self.assertFalse(r["busy"])
        self.assertFalse(r["disabled"])
        self.assertEqual("hi", r["cfgMsg"])

    def test_send_once_definite_rejections(self):
        for name in ("bd7_reject_401", "bd7_reject_403", "bd7_reject_429",
                     "bd7_reject_outcome"):
            with self.subTest(name=name):
                r = self._case(name)
                self.assertFalse(r["msg"]["ok"])
                self.assertIn("not sent", r["msg"]["text"])
                self.assertNotIn("unknown", r["msg"]["text"])
                self.assertEqual(1, r["sends"], "a rejection must not retry")

    def test_send_once_unknown_outcomes(self):
        for name in ("bd7_http500", "bd7_transport", "bd7_send_hang",
                     "bd7_deadline_across", "bd7_lost_response",
                     "bd7_hanging_json", "bd7_no_id"):
            with self.subTest(name=name):
                r = self._case(name)
                self.assertFalse(r["msg"]["ok"])
                self.assertIn("delivery unknown", r["msg"]["text"])
                self.assertEqual(1, r["sends"], "an unknown send must not retry")

    def test_never_settling_save_is_bounded(self):
        r = self._case("bd7_save_hang")
        self.assertEqual(0, r["sends"])
        self.assertIn("nothing was sent", r["msg"]["text"])
        self.assertFalse(r["busy"])
        self.assertFalse(r["disabled"])

    def test_late_save_never_dispatches(self):
        r = self._case("bd7_late_save")
        self.assertEqual(0, r["sends"],
                         "a save resolving after the deadline must not send")

    def test_save_failure_is_explicit(self):
        r = self._case("bd7_save_failed")
        self.assertEqual(0, r["sends"])
        self.assertIn("no send was requested", r["msg"]["text"])

    def test_busy_guard_blocks_overlap_and_restores(self):
        r = self._case("bd7_busy")
        self.assertEqual(1, r["saves"])
        self.assertEqual(1, r["sends"])
        self.assertFalse(r["busy"])
        self.assertFalse(r["disabled"])


class _Resp:
    def __init__(self, payload=None, status=200, ok=True):
        self._payload = payload or {}
        self.status_code = status
        self.ok = ok

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _TmpRoot(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="rolimons_bds_")
        p = mock.patch.object(state, "data_dir", lambda: self._tmp)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self._tmp, ignore_errors=True)
        seed = mock.patch.object(core_config, "seed_from_originals",
                                 lambda: None)
        seed.start()
        self.addCleanup(seed.stop)
        core_config.ensure_ready(force=True)


class TestRateBasis(unittest.TestCase):
    def _listing(self, price=5, rap=None):
        d = {"limited_id": "1", "numeric_price": price,
             "seller_name": "s", "stripe": True}
        if rap is not None:
            d["rap"] = rap
        return d

    def _find(self, item, listing=None, max_rate=10.0):
        logs = []
        deals = aa.find_deals([listing if listing is not None
                               else self._listing()],
                              {"1": dict(item, name="X")}, max_rate,
                              DEALS_TOGGLES, log=logs.append)
        return deals, logs

    def test_catalog_value_is_the_first_basis(self):
        (deal,), _ = self._find({"value": 1000, "rap": 500},
                                self._listing(rap=300))
        self.assertAlmostEqual(deal["rate"], 5.0)
        self.assertEqual("Value", deal["rate_basis"])

    def test_catalog_rap_beats_listing_rap(self):
        (deal,), _ = self._find({"value": None, "rap": 500},
                                self._listing(rap=300))
        self.assertAlmostEqual(deal["rate"], 10.0)
        self.assertEqual("RAP", deal["rate_basis"])

    def test_listing_rap_still_the_fallback(self):
        (deal,), _ = self._find({"value": None, "rap": None},
                                self._listing(price=1.25, rap=250))
        self.assertEqual(deal["price"], 1.25)
        self.assertAlmostEqual(deal["rate"], 5.0)
        self.assertEqual("RAP", deal["rate_basis"])

    def test_missing_basis_is_skipped(self):
        deals, logs = self._find({"value": None, "rap": None},
                                 self._listing(rap=0))
        self.assertEqual([], deals)
        self.assertTrue(any("no value/RAP basis" in l for l in logs))

    def test_zero_is_falsy_not_invalid(self):
        (deal,), _ = self._find({"value": 0, "rap": 500})
        self.assertAlmostEqual(deal["rate"], 10.0)
        deals, logs = self._find({"value": 0, "rap": 0}, self._listing(rap=0))
        self.assertEqual([], deals)

    BADS = [("bool", True), ("negative", -5), ("nan", float("nan")),
            ("posinf", float("inf")), ("neginf", float("-inf")),
            ("numeric-string", "800"), ("object", {"x": 1})]

    def test_invalid_truthy_basis_never_falls_through(self):
        for label, bad in self.BADS:
            for pos, item, listing in (
                    ("catalog Value", {"value": bad, "rap": 500},
                     self._listing(rap=300)),
                    ("catalog RAP", {"value": None, "rap": bad},
                     self._listing(rap=300)),
                    ("listing RAP", {"value": None, "rap": None},
                     self._listing(rap=bad))):
                with self.subTest(pos=pos, label=label):
                    deals, logs = self._find(item, listing)
                    self.assertEqual([], deals,
                                     "an invalid truthy basis must reject, "
                                     "not fall through to a later provider")
                    self.assertTrue(any(pos in l for l in logs),
                                    "expected the basis source named: %s"
                                    % logs)

    def test_reject_log_names_source_not_raw_value(self):
        deals, logs = self._find({"value": "EVIL-BASIS", "rap": 500})
        self.assertEqual([], deals)
        line = next(l for l in logs if "invalid" in l)
        self.assertIn("catalog Value", line)
        self.assertNotIn("EVIL-BASIS", line)

    def test_cap_equality_accepted_just_above_rejected(self):
        (deal,), _ = self._find({"value": 2000, "rap": 0},
                                self._listing(price=10), max_rate=5.0)
        self.assertAlmostEqual(deal["rate"], 5.0)
        deals, _ = self._find({"value": 1999.99, "rap": 0},
                              self._listing(price=10), max_rate=5.0)
        self.assertEqual([], deals)


class TestSnipeBasisNormalization(unittest.TestCase):
    def setUp(self):
        catalog._CACHE = {"at": 0.0, "data": None, "bundles": None}

    tearDown = setUp

    def _valued(self, details, **kw):
        return aa.fetch_valued_items(
            fetcher=lambda *a, **k: _Resp({"assets": details,
                                           "bundles": {}}), **kw)

    def test_negative_value_normalizes_to_rap_in_snipe(self):
        valued = self._valued({"103": ["RAP-only", "x", 1200, -1, "y", False]},
                              snipe_mode=True, snipe_ids=["103"])
        self.assertIsNone(valued["103"]["value"])
        self.assertEqual(1200, valued["103"]["rap"])
        listing = {"limited_id": 103, "numeric_price": 6,
                   "seller_name": "s", "stripe": True}
        (deal,) = aa.find_deals([listing], valued, 10.0, DEALS_TOGGLES)
        self.assertEqual("RAP", deal["rate_basis"])
        self.assertAlmostEqual(deal["rate"], 5.0)

    def test_negative_value_stays_out_of_the_valued_window(self):
        valued = self._valued({"103": ["RAP-only", "x", 1200, -1, "y", False]},
                              snipe_mode=False)
        self.assertNotIn("103", valued)


def _http_exc(status):
    resp = mock.Mock()
    resp.status = status
    resp.reason = "X"
    return discord.HTTPException(resp, "err")


class TestCallOutcome(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch("core.config.data_dir", return_value=folder))

    def _manager_with_loop(self):
        loop = asyncio.new_event_loop()
        t = threading.Thread(target=loop.run_forever, daemon=True)
        t.start()
        mgr = dc.DiscordManager()
        mgr._loop = loop
        mgr._state["connected"] = True

        def stop():
            loop.call_soon_threadsafe(loop.stop)
            t.join(5)
            loop.close()

        self.addCleanup(stop)
        return mgr

    def test_default_outcome_is_rejected(self):
        self.assertEqual("rejected", dc.DiscordError("plain").outcome)

    def test_timeout_is_unknown_and_cancels(self):
        mgr = self._manager_with_loop()
        cancelled = threading.Event()

        async def slow():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        with self.assertRaises(dc.DiscordError) as cm:
            mgr._call(slow(), timeout=0.2)
        self.assertEqual("unknown", cm.exception.outcome)
        self.assertTrue(cancelled.wait(3),
                        "timed-out coroutine was not cancelled")

    def test_http_4xx_is_rejected(self):
        mgr = self._manager_with_loop()
        for status in (401, 403, 429):
            with self.subTest(status=status):
                async def boom(s=status):
                    raise _http_exc(s)

                with self.assertRaises(dc.DiscordError) as cm:
                    mgr._call(boom(), timeout=2)
                self.assertEqual("rejected", cm.exception.outcome)

    def test_http_5xx_and_network_are_unknown(self):
        mgr = self._manager_with_loop()

        async def boom500():
            raise _http_exc(500)

        async def boomnet():
            raise ConnectionError("reset")

        async def boomval():
            raise ValueError("weird")

        for coro in (boom500, boomnet, boomval):
            with self.subTest(coro=coro.__name__):
                with self.assertRaises(dc.DiscordError) as cm:
                    mgr._call(coro(), timeout=2)
                self.assertEqual("unknown", cm.exception.outcome)

    def test_explicit_discord_error_outcome_is_preserved(self):
        mgr = self._manager_with_loop()

        async def boom():
            raise dc.DiscordError("typed", outcome="unknown")

        with self.assertRaises(dc.DiscordError) as cm:
            mgr._call(boom(), timeout=2)
        self.assertEqual("unknown", cm.exception.outcome)

    def test_send_timeout_bounds_unchanged(self):
        mgr = dc.DiscordManager()
        seen = []

        def fake_call(coro, timeout=30, **kwargs):
            coro.close()
            seen.append(timeout)
            return {"id": "1"}

        mgr._call = fake_call
        mgr.send("9", "hi")
        mgr.send("9", "hi", ["f.png"])
        mgr.send("9", "hi", [], timeout=7)
        self.assertEqual([45, 120, 7], seen)


class _FakeManager:
    def __init__(self):
        self.sent = []
        self.connected = False
        self.fail_connect = None
        self.fail_send = None

    def status(self):
        return {"connected": self.connected, "connecting": False,
                "error": None}

    def connect(self, token, wait=True):
        if self.fail_connect:
            raise self.fail_connect
        self.connected = True
        return self.status()

    def send(self, channel_id, content, files=None):
        if self.fail_send:
            raise self.fail_send
        self.sent.append((channel_id, content, files))
        return {"id": "1"}


class TestSendTestOutcome(_TmpRoot):
    def setUp(self):
        super().setUp()
        from webui import server as srv
        self.app = srv.create_app().test_client()

    def _set(self, **values):
        cfg = core_config.ensure_ready(force=True)
        cfg["discord_sender"].update(values)
        core_config.save_config(cfg)

    def test_no_channel_is_rejected(self):
        self._set(token="t", channel_id=None)
        r = self.app.post("/api/discord/send-test")
        self.assertEqual(400, r.status_code)
        self.assertEqual("rejected", r.get_json()["outcome"])

    def test_login_failure_rejects_without_sending(self):
        self._set(token="t", channel_id="9", message="hi")
        fake = _FakeManager()
        fake.fail_connect = dc.DiscordError("bad token")
        with mock.patch.object(dc, "manager", fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(502, r.status_code)
        self.assertEqual("rejected", r.get_json()["outcome"])
        self.assertEqual([], fake.sent)

    def test_unknown_outcome_passes_through(self):
        self._set(token="t", channel_id="9")
        fake = _FakeManager()
        fake.connected = True
        fake.fail_send = dc.DiscordError("timed out after 45s",
                                       outcome="unknown")
        with mock.patch.object(dc, "manager", fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(502, r.status_code)
        self.assertEqual("unknown", r.get_json()["outcome"])

    def test_rejected_outcome_passes_through(self):
        self._set(token="t", channel_id="9")
        fake = _FakeManager()
        fake.connected = True
        fake.fail_send = dc.DiscordError("discord denied")
        with mock.patch.object(dc, "manager", fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(502, r.status_code)
        self.assertEqual("rejected", r.get_json()["outcome"])

    def test_success_reports_acknowledged(self):
        self._set(token="t", channel_id="9")
        fake = _FakeManager()
        fake.connected = True
        with mock.patch.object(dc, "manager", fake):
            r = self.app.post("/api/discord/send-test")
        self.assertEqual(200, r.status_code)
        self.assertEqual("acknowledged", r.get_json()["outcome"])
        self.assertEqual("1", r.get_json()["id"])


class TestSetupTransactions(_TmpRoot):
    def test_repair_never_overwrites_a_fresher_save(self):
        dc.write_setup("alpha", {"name": "alpha", "message": "orig",
                                 "attachments": ["dead.png"]})
        inside = threading.Event()
        proceed = threading.Event()
        save_started = threading.Event()
        save_done = threading.Event()
        orig = dc.write_setup
        errs = []

        def patched(name, data):
            inside.set()
            proceed.wait(5)
            return orig(name, data)

        cfg = core_config.ensure_ready(force=True)

        def repair():
            try:
                with mock.patch.object(dc, "write_setup", patched):
                    dc.drop_dead_attachment_refs(cfg)
            except Exception as e:
                errs.append(e)

        def competitor():
            try:
                inside.wait(5)
                save_started.set()
                orig("alpha", {"name": "alpha", "message": "new",
                               "channel_name": "#c", "custom": 7,
                               "attachments": []})
                save_done.set()
            except Exception as e:
                errs.append(e)

        t = threading.Thread(target=repair)
        c = threading.Thread(target=competitor)
        try:
            t.start()
            c.start()
            self.assertTrue(inside.wait(5), "repair never reached its write")
            self.assertTrue(save_started.wait(5),
                            "competitor never attempted its save")
            self.assertFalse(save_done.wait(0.2),
                             "competitor save completed while repair "
                             "was still inside the locked section")
        finally:
            proceed.set()
            t.join(10)
            c.join(10)
        self.assertFalse(t.is_alive())
        self.assertFalse(c.is_alive())
        self.assertEqual([], errs)
        data = dc.read_setup("alpha")
        self.assertEqual("new", data["message"])
        self.assertEqual("#c", data["channel_name"])
        self.assertEqual(7, data["custom"])
        self.assertEqual([], data["attachments"])

    def test_repair_failure_propagates_and_keeps_disk(self):
        dc.write_setup("alpha", {"name": "alpha", "message": "orig",
                                 "attachments": ["dead.png"]})
        cfg = core_config.ensure_ready(force=True)
        with mock.patch.object(dc, "write_setup",
                               side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                dc.drop_dead_attachment_refs(cfg)
        data = dc.read_setup("alpha")
        self.assertEqual("orig", data["message"])
        self.assertEqual(["dead.png"], data["attachments"])

    def test_repair_preserves_unrelated_fields(self):
        att = dc.attachments_dir()
        with open(os.path.join(att, "live.png"), "wb") as fh:
            fh.write(b"x")
        dc.write_setup("alpha", {"name": "alpha", "message": "m",
                                 "channel_name": "#c",
                                 "custom": {"k": 1},
                                 "attachments": ["live.png", "dead.png"]})
        cfg = core_config.ensure_ready(force=True)
        dropped = dc.drop_dead_attachment_refs(cfg)
        self.assertEqual(["dead.png"], dropped)
        data = dc.read_setup("alpha")
        self.assertEqual(["live.png"], data["attachments"])
        self.assertEqual("m", data["message"])
        self.assertEqual("#c", data["channel_name"])
        self.assertEqual({"k": 1}, data["custom"])

    def test_concurrent_same_name_writes_leave_whole_json(self):
        start = threading.Barrier(8)
        errs = []

        def w(i):
            start.wait(10)
            try:
                for _ in range(4):
                    dc.write_setup("alpha", {"name": "alpha", "i": i,
                                             "blob": "x" * 8000})
            except Exception as e:
                errs.append(e)

        ts = [threading.Thread(target=w, args=(i,)) for i in range(8)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertTrue(all(not t.is_alive() for t in ts))
        self.assertEqual([], errs)
        data = dc.read_setup("alpha")
        self.assertIsNotNone(data, "final setup file is not valid JSON")
        self.assertIn(data["i"], range(8))
        self.assertEqual("x" * 8000, data["blob"])
        self.assertEqual([], [f for f in os.listdir(dc.setups_dir())
                              if f.endswith(".tmp")])

    def test_write_temps_are_unique_per_call(self):
        dc.write_setup("alpha", {"name": "alpha", "message": "v0"})
        seen = []
        orig_replace = os.replace

        def spy(src, dst):
            seen.append(src)
            return orig_replace(src, dst)

        with mock.patch.object(dc.os, "replace", spy):
            for i in range(4):
                dc.write_setup("alpha", {"name": "alpha", "i": i})
        self.assertEqual(4, len(set(seen)))
        self.assertTrue(all(s.endswith(".tmp") for s in seen))

    def test_failed_write_leaves_no_tmp_and_old_setup(self):
        dc.write_setup("alpha", {"name": "alpha", "message": "keep"})
        for target, exc in (("dump", TypeError("boom")),
                            ("replace", OSError("boom"))):
            with self.subTest(target=target):
                mod = dc.os if target == "replace" else dc.json
                with mock.patch.object(mod, target, side_effect=exc):
                    with self.assertRaises(type(exc)):
                        dc.write_setup("alpha", {"name": "alpha",
                                                 "message": "new"})
                self.assertEqual("keep", dc.read_setup("alpha")["message"])
                self.assertEqual([], [f for f in os.listdir(dc.setups_dir())
                                      if f.endswith(".tmp")])


class TestSetupRouteLocking(_TmpRoot):
    def setUp(self):
        super().setUp()
        from webui import server as srv
        self.app = srv.create_app().test_client()

    def test_prune_reports_repair_failure(self):
        dc.write_setup("alpha", {"name": "alpha", "message": "orig",
                                 "attachments": ["dead.png"]})
        with mock.patch.object(dc, "write_setup",
                               side_effect=OSError("disk full")):
            r = self.app.post("/api/discord/attachment/prune", json={})
        self.assertNotEqual(200, r.status_code)
        self.assertIn("could not repair", r.get_json()["error"])
        data = dc.read_setup("alpha")
        self.assertEqual("orig", data["message"])
        self.assertEqual(["dead.png"], data["attachments"])

    def test_prune_success_still_reports_counts(self):
        r = self.app.post("/api/discord/attachment/prune", json={})
        self.assertEqual(200, r.status_code)
        self.assertIn("removed", r.get_json())
        self.assertIn("dropped", r.get_json())

    def test_concurrent_same_name_saves_get_one_409(self):
        entered = threading.Event()
        release = threading.Event()
        save_started = threading.Event()
        save_done = threading.Event()
        orig_list = dc.list_setups
        once = [True]
        errs = []
        results = []

        def slow_list():
            if once[0]:
                once[0] = False
                entered.set()
                release.wait(5)
            return orig_list()

        def save(client, started=None, done=None):
            try:
                if started:
                    started.set()
                r = client.post("/api/discord/saves",
                                json={"name": "alpha",
                                      "data": {"message": "x"}})
                results.append(r.status_code)
            except Exception as e:
                errs.append(e)
            finally:
                if done:
                    done.set()

        from webui import server as srv
        c1, c2 = srv.create_app().test_client(), srv.create_app().test_client()
        t1 = threading.Thread(target=save, args=(c1,))
        t2 = threading.Thread(target=save, args=(c2, save_started, save_done))
        try:
            with mock.patch.object(dc, "list_setups", slow_list):
                t1.start()
                self.assertTrue(entered.wait(5),
                                "first save never reached the max check")
                t2.start()
                self.assertTrue(save_started.wait(5),
                                "second save never started")
                self.assertFalse(save_done.wait(0.2),
                                 "second save completed while the first "
                                 "was still inside the locked section")
                release.set()
        finally:
            release.set()
            t1.join(10)
            t2.join(10)
        self.assertFalse(t1.is_alive())
        self.assertFalse(t2.is_alive())
        self.assertEqual([], errs)
        self.assertEqual([200, 409], sorted(results))
        self.assertIsNotNone(dc.read_setup("alpha"))


if __name__ == "__main__":
    unittest.main()
