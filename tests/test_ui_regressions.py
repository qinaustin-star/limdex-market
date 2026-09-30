"""Guards for two bugs found while reviewing the beta UI.

Both were invisible to the unit suite: the first is a missing call in inline
JavaScript, the second a token used for the wrong meaning. Both are cheap to
assert on the template, so they are asserted here rather than rediscovered.
"""

import os
import re
import unittest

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


class ReservedColourTest(unittest.TestCase):
    def test_danger_does_not_use_the_reserved_filter_magenta(self):
        """Magenta means "a human deliberately filtered a copy"."""
        html = _html()
        for match in re.finditer(r"\.btn-danger[^{]*\{[^}]*\}", html):
            self.assertNotIn(
                "--filtration",
                match.group(0),
                "danger buttons use the reserved filtration magenta: %s"
                % " ".join(match.group(0).split()),
            )


class DestructiveActionGuardTest(unittest.TestCase):
    """Clears that destroy persisted data or a credential must confirm first."""

    def test_guarded_clears_call_the_shared_helper(self):
        for name in ("clearSnipeSel", "clearDealsExtension", "clearWebhook"):
            self.assertIn(
                "confirmDestructive",
                _function_body(name),
                "%s destroys data but never asks" % name,
            )

    def test_guard_actually_stops_the_action(self):
        """The confirm must gate the work, not merely appear in the source."""
        for name in ("clearSnipeSel", "clearDealsExtension", "clearWebhook"):
            body = _function_body(name)
            self.assertIn(
                "return",
                body.split("confirmDestructive", 1)[1][:200],
                "%s calls the guard but does not bail when it is declined" % name,
            )

    def test_guard_is_awaited(self):
        """A promise is always truthy, so an un-awaited guard never blocks and
        the Clear silently does nothing."""
        for name in ("clearSnipeSel", "clearDealsExtension", "clearWebhook"):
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


if __name__ == "__main__":
    unittest.main()
