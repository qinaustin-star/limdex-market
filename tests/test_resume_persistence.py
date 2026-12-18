"""Resume service state across a normal shutdown and a fresh startup."""
from contextlib import contextmanager
import json
import re
import unittest
from unittest.mock import Mock, patch

import main
from core import config
from services.registry import registry
from webui.server import create_app


class ResumePersistenceTests(unittest.TestCase):
    def test_running_services_are_saved_and_rendered_next_start(self):
        settings = {"app": {"other": "unchanged", "resume_services": ["deals"]}}

        @contextmanager
        def edit():
            yield settings

        services = {
            "poster": Mock(status=Mock(return_value={"phase": "running"})),
            "alerts": Mock(status=Mock(return_value={"phase": "stopped"})),
            "deals": Mock(status=Mock(return_value={"phase": "stopping"})),
            "dsender": Mock(status=Mock(return_value={"phase": "running"})),
        }
        with patch.dict(registry, services, clear=True), patch.object(config, "config_edit", edit), \
             patch.object(config, "save_config") as save:
            main._remember_running_services()
        self.assertEqual(settings["app"], {"other": "unchanged", "resume_services": ["poster", "dsender"]})
        save.assert_called_once_with(settings)

        app = create_app(resume_services=settings["app"]["resume_services"])
        response = app.test_client().get("/")
        self.assertEqual(response.status_code, 200)
        match = re.search(r'<script id="startupResume" type="application/json">(.*?)</script>',
                          response.get_data(as_text=True), re.S)
        self.assertIsNotNone(match)
        self.assertEqual(json.loads(match.group(1))["services"], ["poster", "dsender"])

    def test_no_services_means_no_resume_prompt(self):
        app = create_app()
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn('<script id="startupResume" type="application/json">null</script>', html)

    def test_shutdown_does_not_rewrite_unchanged_running_list(self):
        settings = {"app": {"resume_services": ["alerts"]}}

        @contextmanager
        def edit():
            yield settings

        services = {"alerts": Mock(status=Mock(return_value={"phase": "running"}))}
        with patch.dict(registry, services, clear=True), patch.object(config, "config_edit", edit), \
             patch.object(config, "save_config") as save:
            main._remember_running_services()
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
