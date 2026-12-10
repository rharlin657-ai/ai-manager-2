import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest import mock

import _setup  # noqa: F401
import server
from test_app_actions import fake_chat


class RouterTests(unittest.TestCase):
    def test_word_boundaries(self):
        self.assertEqual(server.choose_agent("Write a happy birthday message"), "writer")
        self.assertEqual(server.choose_agent("Decode this paragraph"), "writer")
        self.assertEqual(server.choose_agent("fix my python bug"), "coder")
        self.assertEqual(server.choose_agent("Create an Excel pivot"), "data")

    def test_valid_analysis(self):
        good = {"intent": "", "task_type": "x", "requested_app": "", "recommended_app": "",
                "input_required": [], "needs_clarification": False,
                "clarification_question": "", "risk_level": "low"}
        self.assertTrue(server.valid_analysis(good))
        self.assertFalse(server.valid_analysis({"intent": "x"}))


class EndToEndTests(unittest.TestCase):
    """Starts the real HTTP handler with a fake model (no Ollama needed)."""

    @classmethod
    def setUpClass(cls):
        cls.patches = [
            mock.patch.object(server, "ollama_chat", fake_chat),
            mock.patch.object(server, "run_analyzer", None),
        ]
        for p in cls.patches:
            p.start()
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        for p in cls.patches:
            p.stop()

    def post(self, body):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/chat",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def test_auto_mode_runs_app_action(self):
        out = self.post({"prompt": "Create a PowerPoint about AI", "mode": "auto", "use_apps": "yes"})
        self.assertTrue(out["app_action"]["path"].endswith(".pptx"))

    def test_manual_agent_mode_still_runs_app_action(self):
        out = self.post({"prompt": "Write a leave letter in Word", "mode": "writer", "use_apps": "yes"})
        self.assertEqual(out["app_action"]["app"], "Word")
        self.assertTrue(out["app_action"]["path"].endswith(".docx"))

    def test_use_apps_off_skips_app_action(self):
        out = self.post({"prompt": "Write a leave letter in Word", "mode": "writer",
                         "use_apps": "no", "review": "no"})
        self.assertNotIn("app_action", out)


if __name__ == "__main__":
    unittest.main()
