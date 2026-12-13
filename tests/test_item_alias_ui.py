import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "Node required")
class ItemAliasUiTest(unittest.TestCase):
    def test_inventory_filter_matches_alias_without_changing_name_or_id(self):
        template = (ROOT / "webui/templates/index.html").read_text(encoding="utf-8")
        alias = re.search(r"function aliasMatch\(aliases,q\)\{.*?\n\}", template, re.S).group(0)
        matcher = re.search(r"function invMatch\(c, q\)\{.*?\n\}", template, re.S).group(0)
        script = "const assert=require('node:assert/strict');\n" + alias + "\n" + matcher + "\n"
        script += "const c={id:'101',name:'First Hat',search_aliases:['fh','xyz']};"
        script += "assert.equal(invMatch(c,'XYZ'),true);assert.equal(invMatch(c,'first'),true);"
        script += "assert.equal(invMatch(c,'missing'),false);"
        script += "assert.equal(invMatch({id:'101',name:'First Hat'},'XYZ'),false);"
        script += "assert.equal(invMatch({id:'101',name:'First Hat',acronym:'CAN'},'can'),true);"
        staged = template[template.index("function stagedMatches()"):template.index("function renderStagedPane()")]
        self.assertIn("invMatch(c||{id},q)", staged)
        result = subprocess.run([NODE, "-e", script], cwd=ROOT, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
