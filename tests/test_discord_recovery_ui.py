"""Exercise actual recovery controls offline; reconnect must never resend."""
import os
from pathlib import Path
import re
import unittest

from playwright.sync_api import sync_playwright

TEMPLATE = Path(__file__).resolve().parents[1] / "webui/templates/index.html"


class DiscordRecoveryUiTest(unittest.TestCase):
    def test_manual_reconnect_respects_retry_delay_and_never_sends(self):
        source = TEMPLATE.read_text(encoding="utf-8")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content(re.sub(r"<script\b[^>]*>.*?</script>", "", source, flags=re.S))
                # This fixture omits the startup script that normally reveals main.
                page.evaluate("delete document.documentElement.dataset.booting")
                page.add_style_tag(content="#tab-dsender{display:block!important}")
                button = page.locator("#dcReconnect")
                self.assertEqual(button.count(), 1, "recovery needs a visible manual action")
                functions = "\n".join(re.search(
                    rf"(?:async )?function {name}\([^)]*\)\{{.*?\n\}}",
                    source, re.S).group(0)
                    for name in ("dcSetMsg", "pollDiscordState", "dcConnect", "dcReconnect"))
                page.add_script_tag(content="""
                  const $=id=>document.getElementById(id);
                  let dcGuilds=[{id:"1"}],dcAutoTried=true,dcReconnectBusy=false;
                  const dcSection=()=>({token:"fixture"}),dcLoadGuilds=()=>{};
                  const emptyState=()=>"",calls=[];
                  let failedDisconnect=false,senderRunning=false,stopPending=false;
                  let discordState={connected:false,connecting:false,
                    recovery_required:true,error:"Discord request timed out",retry_after:30};
                  const fetch=async(url)=>{
                    calls.push(url);
                    if(url.endsWith("/dsender/stop")&&!stopPending)senderRunning=false;
                    const ok=!(url.endsWith("/disconnect")&&failedDisconnect);
                    return {ok,status:ok?200:409,json:async()=>url.endsWith("/state")
                      ?discordState:url.endsWith("/dsender/status")?{running:senderRunning}
                      :ok?{ok:true}:{error:"cleanup is still running"}};
                  };
                """ + functions)
                page.evaluate("pollDiscordState()")
                self.assertTrue(button.is_visible())
                self.assertTrue(button.is_disabled())
                self.assertIn("30", button.inner_text())
                page.evaluate("discordState.retry_after=0;pollDiscordState()")
                self.assertFalse(button.is_disabled())
                folder = os.environ.get("DISCORD_RECOVERY_SCREENSHOTS")
                for width in (1440, 375):
                    for theme in ("dark", "light"):
                        page.set_viewport_size({"width": width, "height": 900})
                        page.evaluate("(t)=>document.documentElement.dataset.theme=t", theme)
                        self.assertLessEqual(button.bounding_box()["x"] +
                                             button.bounding_box()["width"], width)
                        if folder:
                            Path(folder).mkdir(parents=True, exist_ok=True)
                            page.locator("#tab-dsender").screenshot(
                                path=str(Path(folder) / f"discord-{width}-{theme}.png"))
                page.evaluate("calls.length=0")
                button.click()
                page.wait_for_function("!dcReconnectBusy")
                calls = page.evaluate("calls")
                self.assertEqual(calls[:3], [
                    "/api/dsender/status", "/api/discord/disconnect", "/api/discord/connect"])
                self.assertFalse(any("/start" in x or "/send" in x for x in calls))
                self.assertIn("sending remains stopped", page.locator("#dcMsg").inner_text())
                page.evaluate("calls.length=0;failedDisconnect=true;pollDiscordState()")
                button.click()
                page.wait_for_function("!dcReconnectBusy")
                self.assertNotIn("/api/discord/connect", page.evaluate("calls"))
                self.assertIn("cleanup", page.locator("#dcMsg").inner_text())
                page.evaluate("""
                  calls.length=0;failedDisconnect=false;senderRunning=true;stopPending=true;
                  discordState.sender_running=true;pollDiscordState();
                """)
                self.assertIn("Stop", button.inner_text())
                button.click()
                page.wait_for_function("!dcReconnectBusy")
                self.assertIn("/api/dsender/stop", page.evaluate("calls"))
                self.assertNotIn("/api/discord/disconnect", page.evaluate("calls"))
                page.evaluate("calls.length=0;stopPending=false")
                button.click()
                page.wait_for_function("!dcReconnectBusy")
                calls = page.evaluate("calls")
                self.assertLess(calls.index("/api/dsender/stop"),
                                calls.index("/api/discord/disconnect"))
                self.assertFalse(any("/start" in x or "/send-test" in x for x in calls))
            finally:
                browser.close()
