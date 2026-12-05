"""Exercise directional focus against the app's real controls and layouts."""
import unittest

from playwright.sync_api import expect
from tests import test_thumbnail_stability as fixture


class DirectionalNavigationTests(unittest.TestCase):
    setUpClass = classmethod(fixture.ThumbnailStabilityTests.setUpClass.__func__)
    tearDownClass = classmethod(fixture.ThumbnailStabilityTests.tearDownClass.__func__)
    tearDown = fixture.ThumbnailStabilityTests.tearDown

    def setUp(self):
        fixture.ThumbnailStabilityTests.setUp(self)
        self.page.emulate_media(reduced_motion="reduce")

    def test_header_arrows_move_focus_without_activating_buttons(self):
        source = self.page.locator("#alertDisplayBasis")
        settings = self.page.locator("#settingsBtn")
        theme = self.page.locator("#themeBtn")
        previous = theme.get_attribute("aria-label")
        source.focus()
        source.press("ArrowRight")
        expect(settings).to_be_focused()
        settings.press("ArrowRight")
        expect(theme).to_be_focused()
        self.assertEqual(theme.get_attribute("aria-label"), previous)
        expect(self.page.locator("#settingsOverlay")).to_be_hidden()
        theme.press("ArrowLeft")
        expect(settings).to_be_focused()
        self.assertTrue(settings.evaluate("el=>el.matches(':focus-visible')"))

    def test_tab_arrows_still_switch_tabs_and_down_enters_the_panel(self):
        poster = self.page.locator('button[data-tab="poster"]')
        poster.focus()
        poster.press("ArrowRight")
        expect(self.page.locator('button[data-tab="alerts"]')).to_be_focused()
        expect(self.page.locator("#tab-alerts")).to_be_visible()
        self.page.keyboard.press("ArrowLeft")
        expect(poster).to_be_focused()
        poster.press("ArrowDown")
        expect(self.page.locator("#posterTabRolimons")).to_be_focused()

    def test_card_grid_moves_by_row_and_column_without_selecting_items(self):
        self.page.evaluate("""() => {
            customCards=Array.from({length:15},(_,n)=>({...customCards[0],id:String(60000+n)}));
            posterFocus('offer');renderCustomGrid();
        }""")
        cards = self.page.locator("#customGrid .invcard")
        first = cards.nth(0)
        first.focus()
        first.press("ArrowRight")
        expect(cards.nth(1)).to_be_focused()
        self.page.keyboard.press("ArrowLeft")
        expect(first).to_be_focused()
        first_y = first.bounding_box()["y"]
        columns = next(index for index in range(1, cards.count())
                       if cards.nth(index).bounding_box()["y"] > first_y + 1)
        first.press("ArrowDown")
        expect(cards.nth(columns)).to_be_focused()
        self.page.keyboard.press("ArrowUp")
        expect(first).to_be_focused()
        self.assertEqual(self.page.evaluate("customSel"), [])
        first.press("Enter")
        self.assertEqual(self.page.evaluate("customSel"), ["60000"])

    def test_header_navigation_skips_disabled_and_hidden_buttons(self):
        source = self.page.locator("#alertDisplayBasis")
        self.page.locator("#settingsBtn").evaluate("el=>el.disabled=true")
        self.page.locator("#themeBtn").evaluate("el=>el.hidden=true")
        source.focus()
        source.press("ArrowRight")
        expect(self.page.get_by_role("button", name="Minimize", exact=True)).to_be_focused()

    def test_open_save_picker_keeps_arrows_inside_its_options(self):
        self.page.evaluate("""() => {
            loopSaves.rolimons=[{name:'First'},{name:'Second'}];
            renderLoopSel();
        }""")
        picker = self.page.locator("#loopSaveDD")
        picker.get_by_role("button", name="Saved loops").click()
        self.page.keyboard.press("ArrowDown")
        first = picker.get_by_role("option").nth(0)
        expect(first).to_be_focused()
        first.press("ArrowDown")
        second = picker.get_by_role("option").nth(1)
        expect(second).to_be_focused()
        second.press("ArrowDown")
        expect(second).to_be_focused()

    def test_resume_arrows_stay_inside_the_dialog_and_skip_disabled_controls(self):
        self.page.evaluate("""() => {
            appConfirm(['Ad Poster'], [
                {label:'Keep stopped',value:false},
                {label:'Resume',value:true}
            ], 'Resume services?');
        }""")
        dialog = self.page.get_by_role("dialog", name="Resume services?")
        expect(dialog).to_be_focused()
        self.page.keyboard.press("ArrowDown")
        keep = dialog.get_by_role("button", name="Keep stopped")
        resume = dialog.get_by_role("button", name="Resume", exact=True)
        expect(keep).to_be_focused()
        keep.press("ArrowRight")
        expect(resume).to_be_focused()
        resume.press("ArrowDown")
        expect(resume).to_be_focused()
        resume.press("ArrowLeft")
        expect(keep).to_be_focused()
        resume.evaluate("el=>el.disabled=true")
        keep.press("ArrowRight")
        expect(keep).to_be_focused()
        keep.press("Escape")
        expect(dialog).to_have_count(0)

    def test_text_and_number_fields_keep_their_native_arrows(self):
        self.page.locator('[data-tab="dsender"]').click()
        self.page.evaluate("""() => {
            dcGuilds=[{id:'1'}];dcChannel={id:'2',name:'fixture'};
            $('dcCrumb').hidden=false;
            dcFillComposer({message:'hello',min_interval:25,max_interval:35});
            dcShowStage('composer');
        }""")
        message = self.page.locator("#dcMessage")
        message.focus()
        message.evaluate("el=>el.setSelectionRange(3,3)")
        message.press("ArrowLeft")
        expect(message).to_be_focused()
        self.assertEqual(message.evaluate("el=>el.selectionStart"), 2)
        interval = self.page.locator("#dcMinInterval")
        interval.focus()
        interval.press("ArrowUp")
        expect(interval).to_be_focused()
        expect(interval).to_have_value("25.5")


if __name__ == "__main__":
    unittest.main()
