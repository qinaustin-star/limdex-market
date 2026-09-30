"""CSS regression guard for the beta stylesheet rewrite.

A wholesale stylesheet rewrite once dropped 120 of 197 selectors. The deleted
rules included the sub-tab show/hide pair, the item-grid and slot components,
and every :focus-visible rule, so panels rendered on top of each other and
keyboard focus rings disappeared. None of it threw an error and the test suite
passed, so the only defence is a mechanical check.

The baseline is the current fully-restored selector set: a superset of the
58dbd64 stylesheet plus the intentional redesign. Anything a future rewrite
drops fails here instead of shipping.
"""

import collections
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "webui", "templates", "index.html")
BASELINE = os.path.join(HERE, "css_baseline.txt")

# Selector -> why it is intentionally gone. A removal with no reason here is a
# bug, not a decision. Currently empty: every baseline selector is live.
ALLOWED_REMOVED = {}


def _style_block():
    with open(TEMPLATE, encoding="utf-8") as fh:
        html = fh.read()
    return html[html.index("<style>") + len("<style>"):html.index("</style>")]


def _selectors(css):
    """Every selector in the sheet, ignoring comments and @keyframes bodies."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    css = re.sub(
        r"@(?:-webkit-)?keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css, flags=re.S
    )
    found = set()
    for match in re.finditer(r"([^{}]+)\{", css):
        head = match.group(1).strip()
        if not head or head.startswith("@") or "<" in head or ">" in head:
            continue
        for part in head.split(","):
            part = " ".join(part.split())
            if part and not part.startswith("@") and "<" not in part:
                found.add(part)
    return found


def _expected():
    with open(BASELINE, encoding="utf-8") as fh:
        return {line.strip() for line in fh if line.strip()}


def _rule_list():
    """Every (selector, declarations) pair, in source order.

    _selectors() returns a set, so a selector declared more than once collapses
    to a single entry and the duplicate becomes invisible. That blindness is
    exactly how the bugs below survived: only the cascade can show them.
    """
    css = re.sub(r"/\*.*?\*/", "", _style_block(), flags=re.S)
    css = re.sub(
        r"@(?:-webkit-)?keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css, flags=re.S
    )
    out = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        head = match.group(1).strip()
        if not head or head.startswith("@") or "<" in head:
            continue
        for part in head.split(","):
            part = " ".join(part.split())
            if part and not part.startswith("@") and "<" not in part:
                out.append((part, match.group(2).strip()))
    return out


def _props(decls):
    out = {}
    for match in re.finditer(r"([-a-z]+)\s*:\s*([^;]+)", decls):
        out.setdefault(match.group(1), match.group(2).strip())
    return out


def _px(value):
    match = re.match(r"^(\d+(?:\.\d+)?)px$", value.strip()) if value else None
    return float(match.group(1)) if match else None


_CENTRING = re.compile(r"translate[XY]?\(\s*-50%", re.I)

class CssRegressionTest(unittest.TestCase):
    def test_no_baseline_selector_dropped(self):
        missing = sorted(_expected() - _selectors(_style_block()))
        allowed = [s for s in missing if s in ALLOWED_REMOVED]
        broken = [s for s in missing if s not in ALLOWED_REMOVED]
        self.assertEqual([], broken, "CSS selectors dropped from the stylesheet")
        self.assertEqual(
            [], [s for s in allowed if not ALLOWED_REMOVED[s]],
            "ALLOWED_REMOVED entries need a non-empty reason",
        )

    def test_no_var_references_undefined_token(self):
        """A restored rule using a token nobody defines dies silently."""
        css = _style_block()
        defined = set(re.findall(r"(--[\w-]+)\s*:", css))
        used = set(re.findall(r"var\(\s*(--[\w-]+)\s*(?=[,)])", css))
        undeclared = sorted(
            v for v in used - defined
            if not re.search(r"var\(\s*%s\s*," % re.escape(v), css)
        )
        self.assertEqual([], undeclared, "var() references an undefined token")


    def test_no_reanchored_box_keeps_a_centring_transform(self):
        """A centring transform must not outlive the anchor it was written for.

        translateY(-50%) only centres a box that is pinned with top:50%. If a
        later rule for the same selector re-pins the box to top:0 (or a pixel
        value) and never resets transform, the translate now offsets the box by
        half its own height instead of half its parent, and the element lands
        outside the window.

        The bug this catches: .winbtns was declared twice. The base rule used
        top:50% with translateY(-50%), and a later rule re-pinned it to top:0
        with height:100% without resetting transform. The minimise, maximise and
        close buttons ended up at y=-29, half of each clipped off the top.

        Checked on the merged result of all rules for a selector, so it does not
        depend on rule order and does not fire on rules that merely sit in
        between without touching the anchor.
        """
        merged = collections.defaultdict(dict)
        for selector, decls in _rule_list():
            merged[selector].update(_props(decls))

        broken = []
        for selector, final in merged.items():
            if not _CENTRING.search(final.get("transform", "")):
                continue
            anchors = [k for k in ("top", "left") if k in final]
            if not anchors:
                continue
            wrong = [k for k in anchors if not final[k].endswith("%")]
            if wrong:
                broken.append(
                    "%s: %s with %s"
                    % (selector, final["transform"],
                       ", ".join("%s:%s" % (k, final[k]) for k in wrong))
                )
        self.assertEqual(
            [], broken,
            "a centring transform is still applied to a box that is no longer "
            "pinned with a percentage offset",
        )

if __name__ == "__main__":
    unittest.main()
