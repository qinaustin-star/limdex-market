"""Export diagnostics stay available without filling the normal Deals view."""
import re
import unittest
from pathlib import Path

from playwright.sync_api import sync_playwright


class StagedDetailsUiTests(unittest.TestCase):
    def test_staged_count_is_brief_and_timestamp_and_filters_are_disclosed(self):
        source = (Path(__file__).resolve().parents[1] /
                  "webui/templates/index.html").read_text(encoding="utf-8")
        functions = "\n".join(re.search(
            rf"function {name}\([^)]*\)\{{.*?\n\}}", source, re.S).group(0)
            for name in ("stagedAgeText", "stagedStatText", "stagedFiltersText", "renderStagedFilters"))
        with sync_playwright() as p:
            browser = p.chromium.launch()
            try:
                page = browser.new_page()
                page.route("**/*", lambda route: route.abort())
                page.set_content(re.sub(r"<script\b[^>]*>.*?</script>", "", source, flags=re.S))
                page.add_style_tag(content='#tab-deals,.subtab[data-subpane="extension"]{display:block!important}')
                page.add_script_tag(content="""
                  const $=id=>document.getElementById(id),fmtVal=v=>String(v);
                  const stagedInfo={ids:[101,202],saved_at:1700000000,
                    filters:{rcf_drop_enabled:"true"}};
                """ + functions + """
                  $("appExportInfo").textContent=stagedStatText();renderStagedFilters();
                """)
                self.assertFalse(page.locator("#appExportInfo").is_visible())
                self.assertFalse(page.locator("#stagedDetails").is_visible())
                self.assertFalse(page.locator("#stagedTabCount").is_visible())
                self.assertFalse(page.get_by_text("Export details",exact=True).is_visible())
            finally:
                browser.close()
