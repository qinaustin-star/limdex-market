"""Editable slots use the slot itself to remove, not a separate x."""
from pathlib import Path
import unittest

HTML = Path(__file__).resolve().parents[1] / 'webui/templates/index.html'

class SlotFeedbackTests(unittest.TestCase):
    def test_builder_and_alert_slots_expose_minus(self):
        html = HTML.read_text(encoding='utf-8')
        builder = html[html.index('function renderBuilder('):html.index('function robuxCheck(')]
        self.assertIn('slot-remove', builder)
        self.assertNotIn('click to choose replacement', builder)
        self.assertNotIn('class="rx"', builder)
        start = html.index('function alertSlot(')
        self.assertIn('slot-remove', html[start:html.index('\n}', start)])
