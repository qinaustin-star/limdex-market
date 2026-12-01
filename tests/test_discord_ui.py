"""Discord Sender UI wiring.

Behaviour worth pinning down, because each of these was a reported fault:

- paste and drag-drop were bound to the message textarea, so clicking anywhere
  else in the window and pressing Ctrl+V did nothing
- they acted on any file, not just images
- deleting a setup had no confirmation and reported nothing on failure
- overwriting a setup was indistinguishable from creating one
- there was no way to view an attached image full size
- after connecting you landed on the server grid and had to click a server and
  a channel before seeing your own message

These assert on the template because the logic is inline script; the page's
whole <script> block is also syntax-checked so a stray brace cannot break every
handler on the page.
"""
import os
import re
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")
NODE = shutil.which("node")


def _html():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return fh.read()


def _fn(name):
    html = _html()
    start = html.index("function %s(" % name)
    return html[start:html.index("\n}", start)]


class PasteAndDropTest(unittest.TestCase):
    def test_bound_to_the_whole_section_not_the_textarea(self):
        wire = _fn("dcWire")
        self.assertIn('$("tab-dsender")', wire,
                      "paste/drop must work anywhere in the Discord Sender")
        self.assertIn('addEventListener("paste"', wire)
        self.assertIn('addEventListener("drop"', wire)
        self.assertNotIn('const msg = $("dcMessage")', wire,
                         "the old textarea-only handlers are still there")

    def test_only_images_are_attached(self):
        wire = _fn("dcWire")
        self.assertIn("imgsOf", wire)
        self.assertIn("dcLooksImage", wire)

    def test_text_paste_is_left_alone(self):
        """A paste with no files is ordinary text and must not be swallowed."""
        wire = _fn("dcWire")
        paste = wire[wire.index('addEventListener("paste"'):]
        self.assertRegex(paste, r"if\(!all\.length\)\s*return;")

    def test_drop_is_always_prevented_when_files_are_present(self):
        """Otherwise the browser navigates to the dropped file and you lose the
        app."""
        wire = _fn("dcWire")
        drop = wire[wire.index('addEventListener("drop"'):]
        self.assertIn("e.preventDefault()", drop)

    def test_looks_image_helper_survived(self):
        self.assertIn("function dcLooksImage(", _html())


class ViewerTest(unittest.TestCase):
    def test_thumbnails_open_the_viewer(self):
        html = _html()
        self.assertIn("dcViewAtt(", html)
        self.assertIn('id="attViewer"', html)
        self.assertIn('id="attViewerImg"', html)

    def test_only_images_are_clickable(self):
        self.assertIn("dcIsImageName(n)", _html())

    def test_viewer_steps_and_closes(self):
        for name in ("dcViewAtt", "dcStepViewer", "dcCloseViewer"):
            self.assertIn("function %s(" % name, _html())

    def test_escape_closes_the_viewer(self):
        html = _html()
        self.assertIn('else if(el.id === "attViewer") dcCloseViewer();', html)


class SaveSystemTest(unittest.TestCase):
    def test_save_controls_live_in_the_row_not_a_modal(self):
        """Setup name, Save and the named picker sit in the main row."""
        html = _html()
        self.assertIn('class="ddsel combo" id="dcSaveDD"', html)
        self.assertIn("dcLoadSetup($('dcSetupSel').value)", html)
        self.assertIn('id="dcSetupSel"', html)
        self.assertIn('id="dcSaveName"', html)
        self.assertIn('onclick="dcSaveSetup()"', html)
        self.assertNotIn('id="saveOverlay"', html)

    def test_connected_state_is_an_identity_chip(self):
        """Dot + avatar + name replaces the 'connected as X' text."""
        html = _html()
        self.assertIn('id="dcWhoAvatar"', html)
        self.assertIn('id="dcWhoDot"', html)
        self.assertIn("st.avatar", _fn("pollDiscordState"))
        self.assertNotIn('"connected as "', html)

    def test_profile_and_saves_share_a_row_above_servers(self):
        """Profile cell left, saves cell right of it, server list below."""
        html = _html()
        self.assertIn('class="dcrow"', html)
        self.assertIn('dcprof-cell', html)
        self.assertIn('dcsaves-cell', html)
        self.assertIn('class="dcprof"', html)
        order = (html.index('id="dcWhoName"'),
                 html.index('id="dcSaveDD"'),
                 html.index('id="dcServers"'))
        self.assertEqual(order, tuple(sorted(order)))

    def test_profile_card_fields_are_wired(self):
        """poll fills display name, handle sub-line, badge + accent ring."""
        body = _fn("pollDiscordState")
        for bit in ("st.display_name", "st.user_id", "st.created",
                    "st.premium", "st.accent", "dcWhoSub", "dcWhoBadge"):
            self.assertIn(bit, body)

    def test_hover_swaps_handle_for_account_details(self):
        """Hovering the card crossfades the @handle line into ID, join date
        and server count — CSS-only transition, no JS animation state."""
        html = _html()
        self.assertIn('id="dcWhoAlt"', html)
        self.assertNotIn("dcWhoAltTop", html)
        self.assertIn(".dcprof-sub{display:grid}", html)
        self.assertIn("transition:opacity .18s", html)
        self.assertIn(".dcprof-cell.has-alt:hover .dcprof-sub-rest{opacity:0", html)
        self.assertIn(".dcprof-cell.has-alt:hover .dcprof-sub-alt{opacity:1", html)
        body = _fn("pollDiscordState")
        self.assertIn("dcWhoAlt", body)
        self.assertIn("has-alt", body)

    def test_setup_options_are_name_only(self):
        """No channel/file-count suffix on saved setup labels."""
        body = _fn("dcRenderSetups")
        self.assertNotIn("channel_name", body)
        self.assertNotIn("file(s)", body)

    def test_replace_is_an_explicit_confirm(self):
        """Overwriting a picked setup confirms first; the submit still sends
        the explicit overwrite flag."""
        self.assertIn("await askOk(", _fn("dcSaveSetup"))
        self.assertIn("overwrite: replacing", _fn("dcSubmitSave"))

    def test_delete_asks_first(self):
        self.assertIn("await askOk(", _fn("dcDeleteSetup"))

    def test_delete_reports_failure(self):
        """The old delete ignored the response entirely."""
        body = _fn("dcDeleteSetup")
        self.assertIn("if(!r.ok)", body)
        self.assertIn("fail(msg)", body)
        self.assertIn("fail || dcProfileMsg", body)

    def test_saves_dropdown_manages_setups(self):
        """Rename/Delete live inside the setups selector, on each item."""
        html = _html()
        self.assertIn('id="dcSaveDD"', html)
        self.assertIn('makeSavePicker("dcSaveDD"', html)
        self.assertIn("dcSubmitRename", html)
        self.assertIn("dcDeleteSetup", html)

    def test_delete_clears_the_loaded_setup(self):
        body = _fn("dcDeleteSetup")
        self.assertIn("dcLoadedSetup", body)
        self.assertIn("dcPersistComposer", body)
        # deleting a preset must not blank the live composer (message, guild,
        # channel, attachments) - only the "which save is loaded" marker clears
        self.assertNotIn("dcGuild = null", body)
        self.assertNotIn('dcMessage").value = ""', body)

    def test_uses_the_file_routes(self):
        html = _html()
        for route in ("/api/discord/saves", "/api/discord/saves/rename"):
            self.assertIn(route, html)

    def test_no_longer_writes_setups_into_config(self):
        html = _html()
        self.assertNotIn("discord_sender:{profiles:", html,
                         "setups must not go back into config.json")


class AutoConnectTest(unittest.TestCase):
    def test_no_connect_or_disconnect_buttons(self):
        """Connection is automatic from the saved token; the card has no
        connect or disconnect buttons, just the status + token box."""
        html = _html()
        self.assertNotIn("dcConnectBtn", html)
        self.assertNotIn("dcDisconnect", html)

    def test_poll_autoconnects_when_a_token_exists(self):
        body = _fn("pollDiscordState")
        self.assertIn("dcAutoTried", body)
        self.assertIn("dcConnect()", body)

    def test_token_box_shows_whenever_disconnected(self):
        html = _html()
        self.assertIn('id="dcTokenRow"', html)
        body = _fn("pollDiscordState")
        self.assertIn('$("dcTokenRow").style.display', body)

    def test_token_save_goes_through_config_then_connects(self):
        body = _fn("dcSaveToken")
        self.assertIn("/api/config", body)
        self.assertIn("dcConnect()", body)


class AutoRestoreTest(unittest.TestCase):
    def test_no_jump_back_to_a_remembered_target(self):
        """The old restore made 'where you left off' indistinguishable from a
        saved setup - reload now starts at the server grid."""
        html = _html()
        self.assertNotIn("dcJumpToSavedTarget", html)
        self.assertNotIn("dcSaveNow", html)
        self.assertNotIn("dcSaveSoon", html)

    def test_only_intervals_persist_outside_saves(self):
        body = _fn("dcPersistIntervals")
        for field in ("min_interval", "max_interval", "auto_stop"):
            self.assertIn(field, body)
        for gone in ("guild_id", "channel_id", "message", "attachments"):
            self.assertNotIn(gone, body)

    def test_loading_a_setup_does_not_double_jump(self):
        """dcApplySetup drives the stages itself, so it asks not to be moved."""
        self.assertIn("dcLoadGuilds(true)", _fn("dcApplySetup"))


class NoNativeConfirmTest(unittest.TestCase):
    def test_native_confirm_is_not_used(self):
        """It never resolves in the pywebview embedded browser, so every
        confirm silently cancels."""
        code = re.sub(r"/\*.*?\*/", "", _html(), flags=re.S)
        code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
        self.assertNotIn("window.confirm", code)
        self.assertIn("function appConfirm(", code)


@unittest.skipUnless(NODE, "node is required to syntax-check the inline script")
class InlineScriptTest(unittest.TestCase):
    def test_inline_script_parses(self):
        script = re.search(r"<script>(.*?)</script>", _html(), re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(script)
            path = fh.name
        self.addCleanup(os.unlink, path)
        out = subprocess.run([NODE, "--check", path], capture_output=True, text=True)
        self.assertEqual(0, out.returncode, out.stderr)


if __name__ == "__main__":
    unittest.main()
