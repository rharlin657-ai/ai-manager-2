import unittest
import urllib.error
from unittest import mock

import _setup  # noqa: F401
import analyzer


class ExtractJsonTests(unittest.TestCase):
    def test_strips_think_block_and_fences(self):
        raw = '<think>hmm</think>\n```json\n{"task_type": "coding"}\n```'
        self.assertEqual(analyzer._extract_json(raw), {"task_type": "coding"})

    def test_finds_object_inside_text(self):
        self.assertEqual(analyzer._extract_json('Sure! {"a": 1} done'), {"a": 1})

    def test_no_json_raises(self):
        with self.assertRaises(Exception):
            analyzer._extract_json("no json here")


class NormalizeTests(unittest.TestCase):
    def test_coerces_values(self):
        out = analyzer._normalize({"task_type": "Coding", "risk_level": "HIGH",
                                   "needs_clarification": "false"})
        self.assertEqual(out["task_type"], "coding")
        self.assertEqual(out["risk_level"], "high")
        self.assertIs(out["needs_clarification"], False)
        self.assertEqual(out["input_required"], [])

    def test_unknown_values_fall_back(self):
        out = analyzer._normalize({"task_type": "banana", "risk_level": "??"})
        self.assertEqual(out["task_type"], "other")
        self.assertEqual(out["risk_level"], "medium")


class AnalyzeTaskTests(unittest.TestCase):
    def test_ollama_down_returns_error_dict(self):
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("down")):
            self.assertIn("error", analyzer.analyze_task("hello"))


if __name__ == "__main__":
    unittest.main()
