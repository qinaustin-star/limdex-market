"""Guards for UI bugs found while reviewing the beta UI.

Both were invisible to the unit suite: the first is a missing call in inline
JavaScript, the second a guard that must be awaited to work at all. Both are
cheap to assert on the template, so they are asserted here rather than
rediscovered.
"""

import os
import re
import unittest

from jinja2 import Environment

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")


def _html():
    with open(TEMPLATE, encoding="utf-8") as fh:
        return fh.read()


def _function_body(name):
    """Crude but sufficient: the source of one top-level function."""
    html = _html()
    start = html.index("function %s(" % name)
    end = html.index("\n}", start)
    return html[start:end]


class AlertRangeUiTest(unittest.TestCase):
    def test_opening_from_grid_does_not_select_item(self):
        self.assertNotIn(".add(", _function_body("filterFromGrid"))

    def test_numeric_validity_is_checked_before_blank_handling(self):
        body = _function_body("saveFilter")
        self.assertLess(body.index(".validity"), body.index("Number(mn)"))

    def test_filter_is_committed_only_after_successful_persistence(self):
        body = _function_body("saveFilter")
        self.assertLess(body.index("await persistPicks"), body.index("valueFilters ="))
        self.assertIn("catch", body)
        self.assertIn("filterErr", body)

    def test_removing_picks_refreshes_result_badges(self):
        for name in ("toggleWant", "toggleInv", "afterInventoryRefresh"):
            with self.subTest(name=name):
                self.assertIn("refreshFilterBadges", _function_body(name))

    def test_filter_dialog_supports_keyboard_and_announces_errors(self):
        html = _html()
        self.assertIn('aria-keyshortcuts="F2 Shift+F10"', html)
        self.assertIn('id="filterErr" role="status" aria-live="polite"', html)
        self.assertIn("filterReturnFocus", _function_body("closeFilter"))
        self.assertIn('e.key === "Tab"', _function_body("filterDialogKey"))


class SnipeTotalsTest(unittest.TestCase):
    def test_picker_refreshes_totals_after_async_cache_fill(self):
        """Extension-loaded ids land in snipeCache asynchronously.

        renderSnipeStats() sums from that cache, so if the totals are not
        recomputed once it resolves, a 490-item load reports "Value 0 /
        RAP 0" next to cards showing real values.
        """
        body = _function_body("pickerSearch")
        self.assertIn(
            "snipeCache", body, "pickerSearch no longer hydrates the cache"
        )
        self.assertIn(
            "renderSnipeStats",
            body,
            "pickerSearch fills snipeCache but never recomputes the totals",
        )

    def test_staged_thumb_hydration_refreshes_totals(self):
        html = _html()
        start = html.index("async function resolveStagedThumbs(")
        body = html[start:html.index("\n}", start)]
        self.assertIn(
            "renderSnipeStats",
            body,
            "resolveStagedThumbs fills snipeCache but never recomputes totals",
        )


class DestructiveActionGuardTest(unittest.TestCase):
    """Clears that destroy persisted data or a credential must confirm first."""

    def test_guarded_clears_call_the_shared_helper(self):
        for name in ("clearSnipeSel", "clearDealsExtension"):
            self.assertIn(
                "confirmDestructive",
                _function_body(name),
                "%s destroys data but never asks" % name,
            )

    def test_guard_actually_stops_the_action(self):
        """The confirm must gate the work, not merely appear in the source."""
        for name in ("clearSnipeSel", "clearDealsExtension"):
            body = _function_body(name)
            self.assertIn(
                "return",
                body.split("confirmDestructive", 1)[1][:200],
                "%s calls the guard but does not bail when it is declined" % name,
            )

    def test_guard_is_awaited(self):
        """A promise is always truthy, so an un-awaited guard never blocks and
        the Clear silently does nothing."""
        for name in ("clearSnipeSel", "clearDealsExtension"):
            self.assertIn(
                "await confirmDestructive", _function_body(name),
                "%s does not await the confirm, so it can never cancel" % name,
            )

    def test_does_not_use_native_confirm(self):
        """window.confirm never resolves in the pywebview embedded browser, so
        every guarded action was silently cancelled. The Trade Bot hit this and
        built its own in-app dialog; same here."""
        code = re.sub(r"/\*.*?\*/", "", _html(), flags=re.S)
        code = re.sub(r"^\s*//.*$", "", code, flags=re.M)
        self.assertNotIn(
            "window.confirm", code,
            "native confirm is dead in the embedded browser - use appConfirm",
        )
        self.assertIn("function appConfirm", code)


class TemplateRenderTest(unittest.TestCase):
    def test_index_template_renders_with_tab_sections(self):
        out = Environment().from_string(_html()).render()
        for tab in ("tab-poster", "tab-alerts", "tab-deals", "tab-dsender"):
            self.assertIn('id="%s"' % tab, out)


if __name__ == "__main__":
    unittest.main()
