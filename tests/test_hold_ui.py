"""Settings wiring and executable show/hide behaviour, without real secrets."""
import json
from pathlib import Path
import shutil
import subprocess
import unittest

HTML = Path(__file__).resolve().parents[1] / "webui/templates/index.html"


class HoldSettingsUI(unittest.TestCase):
    def test_scope_is_loaded_and_saved(self):
        html = HTML.read_text(encoding="utf-8")
        self.assertIn('id="s_hold_scope"', html)
        self.assertIn('T.hold_scope || "off"', html)
        self.assertIn('hold_scope: $("s_hold_scope").value', html)

    def test_eye_buttons_cover_existing_secret_fields(self):
        html = HTML.read_text(encoding="utf-8")
        for field in ("s_bot_token", "s_discord_token", "s_roli_verification", "s_cookies", "dcToken"):
            self.assertIn('data-secret-for="' + field + '"', html)

    @unittest.skipUnless(shutil.which("node"), "Node required for inline JS behaviour")
    def test_eye_reveals_and_hides_without_changing_value(self):
        html = HTML.read_text(encoding="utf-8")
        start = html.index("function toggleSecret(")
        fn = html[start:html.index("\n}", start) + 2]
        script = '''
const assert = require('node:assert/strict');
let hidden = true;
const field = {type:'password', tagName:'INPUT', value:'test-secret',
 classList:{toggle:(cls, on)=>{hidden=on;}}};
const attrs = {'aria-pressed':'false'};
const button = {getAttribute:k=>attrs[k], setAttribute:(k,v)=>attrs[k]=v};
const $ = id=>field;
''' + fn + '''
toggleSecret('sample', button);
assert.equal(field.type,'text'); assert.equal(attrs['aria-pressed'],'true');
assert.equal(field.value,'test-secret');
toggleSecret('sample', button);
assert.equal(field.type,'password'); assert.equal(attrs['aria-pressed'],'false');
field.tagName='TEXTAREA';
toggleSecret('sample', button); assert.equal(hidden,false);
toggleSecret('sample', button); assert.equal(hidden,true);
assert.equal(field.value,'test-secret');
'''
        result = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
