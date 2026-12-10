import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import _setup  # noqa: F401
import app_actions as a


def fake_chat(model, system, user, temperature=0.3, json_mode=False):
    if "no-op" in user:
        return json.dumps({"ops": [{"op": "set_title", "slide": 99, "text": "x"}]})
    if "presentation content" in system:
        n = 4
        return json.dumps({"title": "AI", "subtitle": "Overview", "slides": [
            {"title": f"Topic {i}", "bullets": ["Alpha point", "Beta point"], "notes": "n"}
            for i in range(1, n + 1)]})
    if "existing PowerPoint" in system:
        return json.dumps({"summary": "Updated.", "ops": [
            {"op": "replace_text", "find": "Alpha", "replace": "ALPHA"},
            {"op": "set_title", "slide": 2, "text": "Brand New Title"},
            {"op": "add_slide", "after": 2, "title": "Inserted", "bullets": ["i1", "i2"]},
            {"op": "delete_slide", "slide": 5},
            {"op": "set_title", "slide": 99, "text": "bad"}]})
    if "existing Word document" in system:
        return json.dumps({"summary": "Edited.", "ops": [
            {"op": "replace_text", "find": "Dear", "replace": "Hello"},
            {"op": "insert_after", "index": 0, "text": "Inserted A", "style": "Heading 1"},
            {"op": "delete_paragraph", "index": 99}]})
    if "existing Excel workbook" in system:
        return json.dumps({"summary": "Edited.", "ops": [
            {"op": "set_cell", "sheet": "budget", "cell": "B3", "value": 999},
            {"op": "append_row", "sheet": "Budget", "values": ["Total", "=SUM(B2:B3)"]},
            {"op": "set_cell", "sheet": "Nope", "cell": "A1", "value": 1}]})
    if "write documents" in system or "You write documents" in system:
        return json.dumps({"title": "Letter", "sections": [
            {"heading": "Body", "paragraphs": ["Dear Sir,", "Body text"], "bullets": ["a"]}]})
    if "design spreadsheets" in system:
        return json.dumps({"title": "Budget", "sheets": [{"name": "Budget", "headers": ["Item", "Cost"],
            "rows": [["Rent", "1000"], ["Food", 300], ["Total", "=SUM(B2:B3)"],
                     ["Bad", '=HYPERLINK("http://x")']]}]})
    if "plain text" in system:
        return "Buy milk\nCall mom"
    return "```python\nprint('hi')\n```"


def run(prompt, analysis=None):
    plan = a.choose_app(prompt, analysis or {})
    assert plan, f"no plan for {prompt!r}"
    return a.run_app_task(plan, prompt, fake_chat, "general", "coder")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ChooseAppTests(unittest.TestCase):
    def test_explicit_apps(self):
        self.assertEqual(a.choose_app("create a PowerPoint about AI", {})["app"], "powerpoint")
        self.assertEqual(a.choose_app("write a letter in Word", {})["app"], "word")
        self.assertEqual(a.choose_app("make a budget in Excel", {})["app"], "excel")

    def test_questions_do_not_trigger_apps(self):
        self.assertIsNone(a.choose_app("explain Excel formulas", {}))
        self.assertIsNone(a.choose_app("what is a word in grammar", {}))

    def test_only_one_app_used(self):
        plan = a.choose_app("create a PowerPoint and a Word doc", {})
        self.assertEqual(plan["app"], "powerpoint")
        self.assertEqual(plan["ignored"], ["Word"])

    def test_notepad_text_vs_launch(self):
        self.assertTrue(a.choose_app("open notepad", {})["launch_only"])
        self.assertFalse(a.choose_app("write a shopping list in notepad", {})["launch_only"])

    def test_task_type_implies_app(self):
        plan = a.choose_app("create a deck about cats", {"task_type": "presentation"})
        self.assertEqual(plan["app"], "powerpoint")


class CreateTests(unittest.TestCase):
    def test_pptx_honors_slide_count(self):
        from pptx import Presentation
        r = run("Create a PowerPoint about AI with 5 slides")
        self.assertTrue(r["path"].endswith(".pptx"))
        self.assertEqual(len(Presentation(r["path"]).slides), 5)

    def test_docx(self):
        from docx import Document
        r = run("write a letter in Word")
        texts = [p.text for p in Document(r["path"]).paragraphs]
        self.assertIn("Dear Sir,", texts)

    def test_xlsx_formulas_and_safety(self):
        import openpyxl
        r = run("make a budget in excel")
        ws = openpyxl.load_workbook(r["path"]).active
        self.assertEqual(ws["B2"].value, 1000)               # numeric string converted
        self.assertEqual(ws["B4"].value, "=SUM(B2:B3)")      # safe formula kept
        self.assertFalse(str(ws["B5"].value).startswith("="))  # unsafe formula neutralised

    def test_notepad_creates_text_file(self):
        r = run("write a shopping list in notepad")
        self.assertTrue(r["path"].endswith(".txt"))
        self.assertIn("Buy milk", Path(r["path"]).read_text(encoding="utf-8"))

    def test_code_file_is_saved_not_run(self):
        r = run("create a python script that prints hi in VS Code")
        self.assertTrue(r["path"].endswith(".py"))
        self.assertIn("print('hi')", Path(r["path"]).read_text(encoding="utf-8"))

    def test_files_never_overwritten(self):
        p1 = a._new_path("same", ".txt")
        p1.write_text("x")
        p2 = a._new_path("same", ".txt")
        self.assertNotEqual(p1, p2)


class EditTests(unittest.TestCase):
    def test_pptx_edit_makes_copy_and_applies_ops(self):
        from pptx import Presentation
        src = run("create a PowerPoint about AI")["path"]
        before = sha(src)
        r = run(f'edit "{src}" and change slide 2 title')
        self.assertEqual(sha(src), before, "original must not change")
        self.assertNotEqual(r["path"], src)
        slides = list(Presentation(r["path"]).slides)
        self.assertEqual(len(slides), 5)  # 5 + inserted - deleted slide 5 -> still 5
        all_text = " ".join(sh.text_frame.text for s in slides for sh in s.shapes if sh.has_text_frame)
        self.assertIn("Brand New Title", all_text)
        self.assertIn("Inserted", all_text)
        self.assertIn("ALPHA", all_text)
        self.assertIn("1 suggested change", r["message"])  # bad slide number skipped

    def test_docx_edit(self):
        from docx import Document
        src = run("write a letter in Word")["path"]
        before = sha(src)
        r = run(f'update "{src}" replace Dear with Hello')
        self.assertEqual(sha(src), before)
        texts = [p.text for p in Document(r["path"]).paragraphs]
        self.assertIn("Hello Sir,", texts)
        self.assertIn("Inserted A", texts)

    def test_xlsx_edit(self):
        import openpyxl
        src = run("make a budget in excel")["path"]
        r = run(f'edit "{src}" set B3 to 999')
        ws = openpyxl.load_workbook(r["path"]).active
        self.assertEqual(ws["B3"].value, 999)
        self.assertEqual([c.value for c in ws[ws.max_row]][:2], ["Total", "=SUM(B2:B3)"])

    def test_edit_with_no_applicable_ops_saves_nothing(self):
        src = run("create a PowerPoint about AI")["path"]
        n_before = len(list(Path(os.environ["AI_OUTPUT_DIR"]).glob("*_edited*")))
        plan = a.choose_app(f'update "{src}" no-op please', {})
        r = a.run_app_task(plan, f'update "{src}" no-op please', fake_chat, "g", "c")
        self.assertIsNone(r["path"])
        self.assertEqual(len(list(Path(os.environ["AI_OUTPUT_DIR"]).glob("*_edited*"))), n_before)


class FindTargetTests(unittest.TestCase):
    def test_missing_path_is_not_silently_replaced(self):
        run("create a PowerPoint about AI")  # make sure some pptx exists
        path, ext, strong = a.find_target_file("update /nonexistent/x.pptx")
        self.assertIsNone(path)
        self.assertEqual(ext, ".pptx")
        self.assertTrue(strong)

    def test_last_reference_picks_newest(self):
        first = Path(run("create a PowerPoint about AI")["path"])
        os.utime(first, (time.time() - 100, time.time() - 100))
        newest = Path(run("create a PowerPoint about cats")["path"])
        path, ext, _ = a.find_target_file("update the last presentation")
        self.assertEqual(path, newest)

    def test_plain_creation_is_not_an_edit(self):
        plan = a.choose_app("create a presentation about the document, add 5 slides", {})
        self.assertNotIn("edit", plan or {})


class ConfigWarningTests(unittest.TestCase):
    def setUp(self):
        self.saved = dict(a.APPS)
        a.CONFIG_WARNINGS.clear()

    def tearDown(self):
        a.APPS.clear()
        a.APPS.update(self.saved)
        a.CONFIG_WARNINGS.clear()

    def load(self, content):
        f = Path(tempfile.mkdtemp()) / "apps_config.json"
        f.write_text(content, encoding="utf-8")
        a._load_config(f)
        return " | ".join(a.CONFIG_WARNINGS)

    def test_invalid_json_is_reported(self):
        self.assertIn("Invalid JSON", self.load("{ not json"))

    def test_unknown_app_and_missing_exe_reported(self):
        msg = self.load(json.dumps({"apps": {"photoshop": {"exe": "x"}, "vscode": {"exe": "C:/no/such.exe"}}}))
        self.assertIn("Unknown app", msg)
        self.assertIn("not found", msg)

    def test_extra_app_conflict_reported(self):
        msg = self.load(json.dumps({"extra_apps": {"notepad": {"exe": "notepad.exe"}}}))
        self.assertIn("conflicts with a built-in app", msg)

    def test_valid_extra_app_registered(self):
        exe = str(Path(tempfile.mkdtemp()) / "tool.exe")
        Path(exe).write_text("x")
        self.load(json.dumps({"extra_apps": {"mytool": {"label": "My Tool", "aliases": ["mytool"], "exe": exe}}}))
        self.assertIn("mytool", a.APPS)
        self.assertEqual(a.CONFIG_WARNINGS, [])


if __name__ == "__main__":
    unittest.main()
