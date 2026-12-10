"""
App actions for AI Manager 2.

For each request, ONE app is chosen from a fixed allowlist. The local model
writes the content, this module builds a real file (.pptx / .docx / .xlsx /
code file) in the Output folder and then opens it in that app.

Safety rules:
- Only apps in the allowlist below (plus apps you add in apps_config.json) can be opened.
- The AI never supplies a program path or a command. It only supplies content.
- Files are only ever created as NEW files in the Output folder (never overwritten).
- Generated code is saved and opened in the editor. It is never executed.
"""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from analyzer import _extract_json

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = Path(os.environ.get("AI_OUTPUT_DIR", BASE_DIR / "Output"))
CONFIG_FILE = BASE_DIR / "apps_config.json"

# ----------------------------------------------------------------------------
# App registry (allowlist)
# "loose" aliases are matched against the analyzer's requested_app field.
# "strict" aliases are matched against the raw user prompt (kept specific so an
# ordinary word like "word" or "code" does not trigger an app).
# ----------------------------------------------------------------------------
APPS = {
    "powerpoint": {
        "label": "PowerPoint", "kind": "pptx", "ext": ".pptx",
        "loose": ["powerpoint", "power point", "ppt", "pptx"],
        "strict": ["powerpoint", "power point", "pptx", "ppt"],
    },
    "word": {
        "label": "Word", "kind": "docx", "ext": ".docx",
        "loose": ["word", "microsoft word", "ms word", "docx"],
        "strict": ["microsoft word", "ms word", "word document", "word doc",
                   "word file", "docx", "in word", "using word", "with word", "to word"],
    },
    "excel": {
        "label": "Excel", "kind": "xlsx", "ext": ".xlsx",
        "loose": ["excel", "microsoft excel", "ms excel", "xlsx"],
        "strict": ["excel", "microsoft excel", "ms excel", "xlsx"],
    },
    "notepad": {
        "label": "Notepad", "kind": "text", "ext": ".txt",
        "loose": ["notepad"], "strict": ["notepad"],
        "exe_candidates": ["notepad"],
    },
    "vscode": {
        "label": "VS Code", "kind": "code", "ext": ".txt",
        "loose": ["vs code", "vscode", "visual studio code"],
        "strict": ["vs code", "vscode", "visual studio code"],
        "exe_candidates": [
            "code",
            r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
            r"%ProgramFiles%\Microsoft VS Code\Code.exe",
        ],
    },
}


CONFIG_WARNINGS = []


def _warn(msg):
    """Record and print a problem with apps_config.json so it is never silent."""
    CONFIG_WARNINGS.append(msg)
    print(f"[apps_config.json] WARNING: {msg}")


def _exe_exists(exe):
    exe = os.path.expandvars(str(exe))
    return os.path.exists(exe) or shutil.which(exe) is not None


def _load_config(path=None):
    """Optional apps_config.json: override exe paths or add launch-only apps."""
    path = Path(path) if path else CONFIG_FILE
    if not path.exists():
        return
    try:
        cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        _warn(f"Invalid JSON, file ignored ({e}).")
        return
    except OSError as e:
        _warn(f"Could not read the file ({e}).")
        return
    if not isinstance(cfg, dict):
        _warn("The top level must be a JSON object. File ignored.")
        return

    apps = cfg.get("apps") or {}
    if not isinstance(apps, dict):
        _warn('"apps" must be an object like {"vscode": {"exe": "C:\\\\path\\\\Code.exe"}}.')
        apps = {}
    for key, over in apps.items():
        if key not in APPS:
            _warn(f'Unknown app "{key}" in "apps". Known apps: {", ".join(APPS)}.')
        elif not isinstance(over, dict) or not over.get("exe"):
            _warn(f'"{key}" needs an "exe" path.')
        elif not _exe_exists(over["exe"]):
            _warn(f'"{key}": executable not found: {over["exe"]}. Using automatic detection instead.')
        else:
            APPS[key]["exe"] = str(over["exe"])

    extra = cfg.get("extra_apps") or {}
    if not isinstance(extra, dict):
        _warn('"extra_apps" must be an object.')
        extra = {}
    for key, spec in extra.items():
        k = str(key).lower()
        if not isinstance(spec, dict) or not spec.get("exe"):
            _warn(f'extra app "{key}" needs an "exe" path.')
        elif k in APPS:
            _warn(f'extra app "{key}" conflicts with a built-in app and was ignored.')
        elif not _exe_exists(spec["exe"]):
            _warn(f'extra app "{key}": executable not found: {spec["exe"]}. Not registered.')
        else:
            names = [str(a).lower() for a in spec.get("aliases", [k])]
            APPS[k] = {"label": spec.get("label", key), "kind": "launch",
                       "loose": names, "strict": names, "exe": str(spec["exe"])}


def _cfg_hint():
    return (" (apps_config.json problems: " + "; ".join(CONFIG_WARNINGS) + ")") if CONFIG_WARNINGS else ""


_load_config()

CREATE_VERBS = r"create|make|build|write|generate|draft|prepare|design|produce|compose|convert|turn|fill|add|put|save|open|launch|start"
OPEN_VERBS = r"open|launch|start|run"
CODE_VERBS = r"create|make|build|write|generate|draft|code|program|develop"
TEXT_VERBS = r"create|make|write|draft|save|generate|compose|put|add|note|list|type"


def _find(text, which):
    """Return app keys mentioned in text, ordered by first position."""
    text = (text or "").lower()
    hits = []
    for key, app in APPS.items():
        positions = [m.start() for a in app[which]
                     for m in [re.search(r"(?<![a-z0-9])" + re.escape(a) + r"(?![a-z0-9])", text)] if m]
        if positions:
            hits.append((min(positions), key))
    return [k for _, k in sorted(hits)]


def choose_app(prompt, analysis):
    """Decide which ONE app to use for this prompt. Returns dict or None."""
    analysis = analysis or {}
    p = (prompt or "").lower()

    # Editing an existing file takes priority (always produces a new copy).
    if re.search(r"\b(" + EDIT_VERBS + r")\b", p):
        src, ext, strong = find_target_file(prompt)
        creating = re.search(r"\b(create|make|generate|build|draft|write|compose)\b", p)
        if ext and (strong or not creating):
            plan = {"app": EXT_APP[ext], "explicit": True, "ignored": [], "launch_only": False}
            if src:
                plan["edit"] = str(src)
            else:
                plan["edit_missing"] = ext
            return plan

    if not re.search(r"\b(" + CREATE_VERBS + r")\b", p):
        return None

    requested = _find(str(analysis.get("requested_app", "")), "loose")
    explicit = requested or _find(p, "strict")
    task_type = str(analysis.get("task_type", "")).lower()

    chosen, is_explicit = None, False
    if explicit:
        chosen, is_explicit = explicit[0], True
    else:
        by_type = {"presentation": "powerpoint", "spreadsheet": "excel", "document": "word"}
        if task_type in by_type:
            chosen = by_type[task_type]
        else:
            rec = _find(str(analysis.get("recommended_app", "")), "loose")
            if rec and APPS[rec[0]]["kind"] in ("pptx", "docx", "xlsx") and task_type in ("data",):
                chosen = rec[0]
    if not chosen:
        return None

    app = APPS[chosen]
    if app["kind"] == "launch" and not re.search(r"\b(" + OPEN_VERBS + r")\b", p):
        return None
    if app["kind"] == "code" and not (task_type == "coding" or re.search(r"\b(" + CODE_VERBS + r")\b", p)):
        app = None  # just open the editor
    if app is not None and app["kind"] == "text" and not re.search(r"\b(" + TEXT_VERBS + r")\b", p):
        app = None  # "open notepad" with nothing to write: just launch it
    ignored = [APPS[k]["label"] for k in (explicit[1:] if explicit else []) if k != chosen]
    return {"app": chosen, "explicit": is_explicit, "ignored": ignored,
            "launch_only": app is None}


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def _slug(text, default="output"):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", (text or "").strip())[:40].strip("_")
    return s or default


def _new_path(title, ext):
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    base = f"{time.strftime('%Y%m%d_%H%M%S')}_{_slug(title)}"
    path = OUTPUT_DIR / (base + ext)
    n = 1
    while path.exists():  # never overwrite
        path = OUTPUT_DIR / f"{base}_{n}{ext}"
        n += 1
    return path


def _resolve_exe(key):
    app = APPS[key]
    if app.get("exe"):
        exp = os.path.expandvars(app["exe"])
        return exp if (os.path.exists(exp) or shutil.which(exp)) else None
    for cand in app.get("exe_candidates", []):
        exp = os.path.expandvars(cand)
        found = shutil.which(exp)
        if found:
            return found
        if os.path.exists(exp):
            return exp
    return None


def open_in_app(key, path=None):
    """Open the file (or just the app) in the chosen app. Returns (ok, note)."""
    app = APPS[key]
    try:
        if app["kind"] in ("pptx", "docx", "xlsx"):
            if hasattr(os, "startfile"):
                os.startfile(str(path))  # opens with the Windows default app
                return True, ""
            return False, "Automatic opening works on Windows only."
        exe = _resolve_exe(key)
        if not exe:
            if path is not None and hasattr(os, "startfile"):
                os.startfile(str(path))
                return True, f"Could not find {app['label']}; opened with the default app instead."
            return False, (f"Could not find {app['label']}. Set its path in apps_config.json." + _cfg_hint())
        subprocess.Popen([exe] + ([str(path)] if path is not None else []))
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, f"Could not open {app['label']}: {e}"


# ----------------------------------------------------------------------------
# Content generation
# ----------------------------------------------------------------------------
def _ask_json(chat, model, system, prompt, retries=2):
    last = None
    for _ in range(retries):
        raw = chat(model, system, prompt, temperature=0.3, json_mode=True)
        try:
            data = _extract_json(raw)
            if isinstance(data, dict):
                return data
        except Exception as e:  # noqa: BLE001
            last = e
    raise ValueError(f"The model did not return usable content ({last}). Try again or simplify the request.")


def _as_list(v):
    if isinstance(v, str):
        return [x.strip(" -•\t") for x in v.split("\n") if x.strip()]
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _clip(s, n):
    s = str(s).strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---- PowerPoint -------------------------------------------------------------
def _p_text(slide, x, y, w, h, value, size, bold=False, color=None):
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame
    tf.word_wrap = True
    r = tf.paragraphs[0].add_run()
    r.text = value
    r.font.size, r.font.bold = Pt(size), bold
    r.font.color.rgb = color or RGBColor(0xFF, 0xFF, 0xFF)
    return tf


def _p_bar(slide, x, y, w, h):
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches
    shp = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid()
    shp.fill.fore_color.rgb = RGBColor(0x8A, 0x52, 0xFF)
    shp.line.fill.background()


def _p_new_slide(prs, bg=None):
    from pptx.dml.color import RGBColor
    layouts = prs.slide_layouts
    s = prs.slides.add_slide(layouts[6] if len(layouts) > 6 else layouts[len(layouts) - 1])
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = bg or RGBColor(0x14, 0x1B, 0x33)
    return s


def _p_content_slide(prs, title, bullets, notes, number, bg=None):
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt
    LIGHT = RGBColor(0xDD, 0xE3, 0xF0)
    s = _p_new_slide(prs, bg)
    _p_text(s, 0.8, 0.5, 11.7, 1.0, _clip(title, 80), 34, True)
    _p_bar(s, 0.8, 1.5, 1.2, 0.08)
    bullets = [_clip(x, 160) for x in _as_list(bullets)][:6] or ["(no content)"]
    size = 24 if sum(len(x) for x in bullets) < 380 else 20
    tf = s.shapes.add_textbox(Inches(0.8), Inches(1.95), Inches(11.7), Inches(4.9)).text_frame
    tf.word_wrap = True
    for j, x in enumerate(bullets):
        p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
        p.space_after = Pt(12)
        r = p.add_run()
        r.text = "\u2022  " + x
        r.font.size, r.font.color.rgb = Pt(size), LIGHT
    _p_text(s, 12.0, 6.9, 1.0, 0.4, str(number), 12, False, LIGHT)
    notes = str(notes or "").strip()
    if notes:
        s.notes_slide.notes_text_frame.text = notes
    return s


def make_pptx(chat, model, prompt):
    m = re.search(r"(\d{1,2})\s*[- ]?\s*slides?", prompt.lower())
    total = max(2, min(int(m.group(1)), 30)) if m else 6
    system = (
        "You write presentation content. Return ONLY JSON in this exact shape:\n"
        '{"title": "deck title", "subtitle": "short subtitle", '
        '"slides": [{"title": "slide title", "bullets": ["point", "point", "point"], "notes": "speaker notes"}]}\n'
        f"The slides array must contain exactly {total - 1} content slides (the title slide is added automatically). "
        "Each slide has 3 to 5 short bullets (max 14 words each). Do not invent statistics or sources. "
        "Write in the language of the user's request."
    )
    data = _ask_json(chat, model, system, prompt)
    slides = [x for x in data.get("slides", []) if isinstance(x, dict)][: total - 1]
    if not slides:
        raise ValueError("The model returned no slides.")
    title = _clip(data.get("title") or "Presentation", 90)
    subtitle = _clip(data.get("subtitle") or "", 140)

    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches

    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    first = _p_new_slide(prs)
    _p_bar(first, 0.9, 2.3, 1.6, 0.12)
    _p_text(first, 0.9, 2.5, 11.5, 1.8, title, 46, True)
    if subtitle:
        _p_text(first, 0.9, 4.4, 11.5, 1.0, subtitle, 22, False, RGBColor(0xDD, 0xE3, 0xF0))

    titles = [title]
    for i, sd in enumerate(slides, start=2):
        stitle = _clip(sd.get("title") or f"Slide {i}", 80)
        titles.append(stitle)
        _p_content_slide(prs, stitle, sd.get("bullets"), sd.get("notes"), i)

    path = _new_path(title, ".pptx")
    prs.save(str(path))
    summary = "Slides:\n" + "\n".join(f"{n}. {t}" for n, t in enumerate(titles, 1))
    return path, summary


# ---- Word -------------------------------------------------------------------
def make_docx(chat, model, prompt):
    system = (
        "You write documents. Return ONLY JSON in this exact shape:\n"
        '{"title": "document title", "sections": [{"heading": "section heading", '
        '"paragraphs": ["paragraph text"], "bullets": ["optional bullet"]}]}\n'
        "Use clear sections with full paragraphs. Do not invent facts, statistics, quotations or sources; "
        "use placeholders like [DATE] where details are unknown. Write in the language of the user's request."
    )
    data = _ask_json(chat, model, system, prompt)
    sections = [s for s in data.get("sections", []) if isinstance(s, dict)][:30]
    if not sections:
        raise ValueError("The model returned no sections.")
    title = _clip(data.get("title") or "Document", 120)

    from docx import Document
    from docx.shared import Pt

    doc = Document()
    doc.styles["Normal"].font.name = "Calibri"
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading(title, 0)
    for sec in sections:
        if sec.get("heading"):
            doc.add_heading(_clip(sec["heading"], 120), 1)
        for para in _as_list(sec.get("paragraphs")):
            doc.add_paragraph(para)
        for b in _as_list(sec.get("bullets")):
            doc.add_paragraph(b, style="List Bullet")

    path = _new_path(title, ".docx")
    doc.save(str(path))
    heads = [str(s.get("heading", "")).strip() for s in sections if s.get("heading")]
    return path, "Sections:\n" + "\n".join(f"- {h}" for h in heads)


# ---- Excel ------------------------------------------------------------------
_SAFE_FORMULA = re.compile(r"^=[A-Za-z0-9_+\-*/^().,:$ <>=\"&%;!']+$")


def _cell(v):
    if isinstance(v, (int, float)) or v is None:
        return v
    s = str(v).strip()
    if s.startswith("="):
        if _SAFE_FORMULA.match(s) and "http" not in s.lower():
            return s
        return s.lstrip("=")  # store unsafe formulas as plain text
    try:
        return int(s) if re.fullmatch(r"-?\d+", s) else float(s) if re.fullmatch(r"-?\d+\.\d+", s) else s
    except ValueError:
        return s


def make_xlsx(chat, model, prompt):
    system = (
        "You design spreadsheets. Return ONLY JSON in this exact shape:\n"
        '{"title": "workbook title", "sheets": [{"name": "Sheet name", "headers": ["Col A", "Col B"], '
        '"rows": [["text", 10], ["text", "=B2*2"]]}]}\n'
        "Use real Excel formulas (strings starting with =) for totals and calculations, with correct cell references "
        "(row 1 is the header row, data starts in row 2). Use at most 3 sheets and 200 rows. "
        "Do not invent real-world data unless the user supplied it; label sample data as sample."
    )
    data = _ask_json(chat, model, system, prompt)
    sheets = [s for s in data.get("sheets", []) if isinstance(s, dict)][:3]
    if not sheets:
        raise ValueError("The model returned no sheets.")
    title = _clip(data.get("title") or "Workbook", 90)

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    names = []
    for n, sd in enumerate(sheets, 1):
        name = re.sub(r"[\\/*?:\[\]]", "", str(sd.get("name") or f"Sheet{n}"))[:31] or f"Sheet{n}"
        while name in wb.sheetnames:
            name = f"{name[:28]}_{n}"
        ws = wb.create_sheet(name)
        names.append(name)
        headers = [str(h) for h in (sd.get("headers") or [])]
        if headers:
            ws.append(headers)
            for c in ws[1]:
                c.font = Font(bold=True, color="FFFFFF")
                c.fill = PatternFill("solid", fgColor="4B3FA0")
                c.alignment = Alignment(horizontal="center")
            ws.freeze_panes = "A2"
        for row in (sd.get("rows") or [])[:200]:
            if isinstance(row, list):
                ws.append([_cell(v) for v in row])
        for col in ws.columns:
            width = max((len(str(c.value)) for c in col if c.value is not None), default=8)
            ws.column_dimensions[get_column_letter(col[0].column)].width = min(max(width + 2, 10), 50)

    path = _new_path(title, ".xlsx")
    wb.save(str(path))
    return path, "Sheets: " + ", ".join(names)


# ---- Code -------------------------------------------------------------------
LANG_EXT = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js", "typescript": ".ts",
    "html": ".html", "css": ".css", "java": ".java", "c": ".c", "cpp": ".cpp", "c++": ".cpp",
    "csharp": ".cs", "c#": ".cs", "rust": ".rs", "go": ".go", "powershell": ".ps1",
    "bat": ".bat", "batch": ".bat", "sql": ".sql", "json": ".json", "bash": ".sh", "sh": ".sh",
    "php": ".php", "ruby": ".rb", "kotlin": ".kt", "swift": ".swift", "lua": ".lua",
}


def make_code(chat, model, prompt):
    system = (
        "You are a careful programming assistant. Write the complete program or script the user asked for. "
        "Reply with exactly ONE fenced Markdown code block whose info string is the language name, "
        "and nothing outside the block. Add short comments. Do not claim the code was run or tested."
    )
    raw = chat(model, system, prompt, temperature=0.2, json_mode=False)
    m = re.search(r"```([\w+#-]*)\s*\n(.*?)```", raw, flags=re.DOTALL)
    lang, code = (m.group(1).lower(), m.group(2)) if m else ("", raw)
    ext = LANG_EXT.get(lang, ".txt")
    path = _new_path(prompt[:30], ext)
    path.write_text(code.strip() + "\n", encoding="utf-8")
    return path, f"```{lang}\n{code.strip()}\n```"


# ----------------------------------------------------------------------------
# Editing existing files (always saved as a NEW copy; the original is untouched)
# ----------------------------------------------------------------------------
EDITABLE = (".pptx", ".docx", ".xlsx")
EXT_APP = {".pptx": "powerpoint", ".docx": "word", ".xlsx": "excel"}
EDIT_VERBS = (r"edit|update|modify|change|revise|fix|improve|rewrite|translate|replace|rename|add|remove|delete|"
              r"append|insert|correct|shorten|expand|proofread|reword|extend|reorder|move|fill")
KIND_EXT = {
    "presentation": ".pptx", "deck": ".pptx", "slide": ".pptx", "slides": ".pptx",
    "powerpoint": ".pptx", "pptx": ".pptx", "ppt": ".pptx",
    "document": ".docx", "doc": ".docx", "letter": ".docx", "report": ".docx",
    "word": ".docx", "docx": ".docx",
    "spreadsheet": ".xlsx", "sheet": ".xlsx", "workbook": ".xlsx", "excel": ".xlsx",
    "xlsx": ".xlsx", "budget": ".xlsx",
}
STRONG_REF = {"last", "latest", "previous", "recent", "that", "same", "current", "existing", "my"}


def _editable_files():
    if not OUTPUT_DIR.exists():
        return []
    files = [f for f in OUTPUT_DIR.iterdir()
             if f.is_file() and f.suffix.lower() in EDITABLE and not f.name.startswith("~$")]
    return sorted(files, key=lambda f: f.stat().st_mtime, reverse=True)


def find_target_file(prompt):
    """Locate the file to edit. Returns (Path or None, extension or None, strong_reference)."""
    pattern = (r'([A-Za-z]:[\\/][^"\'<>|?*\r\n]*?\.(?:pptx|docx|xlsx))(?![A-Za-z])'
               r'|(/[^\s"\'<>|?*]+\.(?:pptx|docx|xlsx))(?![A-Za-z])')
    missing_ext = None
    for m in re.finditer(pattern, prompt, flags=re.IGNORECASE):
        cand = Path(m.group(1) or m.group(2))
        try:
            if cand.is_file() and not cand.name.startswith("~$"):
                return cand, cand.suffix.lower(), True
        except OSError:
            pass
        missing_ext = cand.suffix.lower()
    if missing_ext:  # a path was given but does not exist: do not silently edit another file
        return None, missing_ext, True
    low = prompt.lower()
    files = _editable_files()
    for f in files:
        if f.name.lower() in low:
            return f, f.suffix.lower(), True
    m = re.search(r"\b(the|my|last|latest|previous|recent|that|this|same|current|existing)\s+(?:\w+\s+){0,2}"
                  r"(" + "|".join(KIND_EXT) + r")\b", low)
    if m:
        ext = KIND_EXT[m.group(2)]
        for f in files:
            if f.suffix.lower() == ext:
                return f, ext, m.group(1) in STRONG_REF
        return None, ext, m.group(1) in STRONG_REF
    return None, None, False


def _copy_path(src):
    stem = re.sub(r"^\d{8}_\d{6}_", "", src.stem)
    stem = re.sub(r"_edited$", "", stem)
    return _new_path(stem + "_edited", src.suffix.lower())


def _ops_from_model(chat, model, system, outline, prompt):
    data = _ask_json(chat, model, system, f"FILE CONTENT:\n{outline[:7000]}\n\nREQUEST:\n{prompt}")
    ops = data.get("ops")
    if not isinstance(ops, list):
        raise ValueError("The model did not return a list of edit operations.")
    return [o for o in ops if isinstance(o, dict)][:200], _clip(data.get("summary") or "", 200)


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _replace_in_paragraph(p, find, repl):
    text = p.text
    if not find or find not in text:
        return 0
    n = text.count(find)
    done = False
    for r in p.runs:
        if find in r.text:
            r.text = r.text.replace(find, repl)
            done = True
    if not done and p.runs:
        p.runs[0].text = text.replace(find, repl)
        for r in p.runs[1:]:
            r.text = ""
    return n


def _set_par_text(p, text):
    runs = p.runs
    if runs:
        runs[0].text = text
        for r in runs[1:]:
            r._r.getparent().remove(r._r)
    else:
        p.add_run().text = text


# ---- PowerPoint edit --------------------------------------------------------
def _slide_parts(slide):
    shapes = [sh for sh in slide.shapes if sh.has_text_frame
              and sh.text_frame.text.strip() and not sh.text_frame.text.strip().isdigit()]
    title = None
    try:
        t = slide.shapes.title
        if t is not None and t.has_text_frame and t.text_frame.text.strip():
            title = t
    except Exception:  # noqa: BLE001
        pass
    if title is None and shapes:
        title = shapes[0]
    rest = [x for x in shapes if title is None or x.shape_id != title.shape_id]
    body = max(rest, key=lambda x: len(x.text_frame.text)) if rest else None
    return title, body


def _set_lines(shape, lines):
    import copy
    lines = [str(x).strip() for x in lines if str(x).strip()]
    if not lines:
        return
    tf = shape.text_frame
    if not tf.paragraphs:
        tf.text = "\n".join(lines)
        return
    prefix = "\u2022  " if tf.paragraphs[0].text.startswith("\u2022") else ""
    for i, line in enumerate(lines):
        paras = tf.paragraphs
        if i >= len(paras):
            clone = copy.deepcopy(paras[-1]._p)
            paras[-1]._p.addnext(clone)
            paras = tf.paragraphs
        _set_par_text(paras[i], (prefix if len(lines) > 1 or prefix else "") + line.lstrip("\u2022- ").strip())
    for p in tf.paragraphs[len(lines):]:
        p._p.getparent().remove(p._p)


def _pptx_outline(prs):
    out = []
    for i, sl in enumerate(prs.slides, 1):
        t, b = _slide_parts(sl)
        tt = t.text_frame.text.strip().replace("\n", " ") if t else ""
        bt = " / ".join(x.strip(" \u2022") for x in b.text_frame.text.split("\n") if x.strip()) if b else ""
        line = f'Slide {i}: title="{_clip(tt, 100)}" body="{_clip(bt, 450)}"'
        if sl.has_notes_slide and sl.notes_slide.notes_text_frame.text.strip():
            line += f' notes="{_clip(sl.notes_slide.notes_text_frame.text, 120)}"'
        out.append(line)
    return "\n".join(out)


def _pptx_add(prs, op, orig):
    from pptx.enum.dml import MSO_FILL
    ref = prs.slides[len(prs.slides) - 1]
    title, bullets, notes = op.get("title") or "New slide", op.get("bullets"), op.get("notes")
    has_ph = any(ph.placeholder_format.idx in (0, 1) for ph in ref.slide_layout.placeholders)
    if not has_ph:
        bg = None
        try:
            if ref.background.fill.type == MSO_FILL.SOLID:
                bg = ref.background.fill.fore_color.rgb
        except Exception:  # noqa: BLE001
            pass
        _p_content_slide(prs, title, bullets, notes, len(prs.slides) + 1, bg)
    else:
        layouts = prs.slide_layouts
        lay = layouts[1] if len(layouts) > 1 else ref.slide_layout
        sl = prs.slides.add_slide(lay)
        if sl.shapes.title is not None:
            sl.shapes.title.text = str(title)
        for ph in sl.placeholders:
            if ph.placeholder_format.idx == 1 and ph.has_text_frame:
                ph.text_frame.text = "\n".join(_as_list(bullets))
        if notes:
            sl.notes_slide.notes_text_frame.text = str(notes)
    lst = prs.slides._sldIdLst
    new_el = lst[len(lst) - 1]
    after = _int(op.get("after"))
    if after is not None and 1 <= after <= len(orig):
        target = orig[after - 1]
        ids = [int(e.get("id")) for e in lst]
        if target.slide_id in ids:
            pos = ids.index(target.slide_id) + 1
            lst.remove(new_el)
            lst.insert(pos, new_el)
    return f"Added slide: {_clip(title, 60)}"


def edit_pptx(chat, model, src, prompt):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation(str(src))
    orig = list(prs.slides)
    system = (
        "You edit an existing PowerPoint by returning edit operations as JSON. Return ONLY:\n"
        '{"summary": "one sentence describing the change", "ops": [ ... ]}\n'
        "Allowed ops (slide numbers refer to the numbered slides in FILE CONTENT):\n"
        '{"op":"replace_text","find":"old text","replace":"new text"}\n'
        '{"op":"set_title","slide":2,"text":"New title"}\n'
        '{"op":"set_bullets","slide":2,"bullets":["point","point","point"]}\n'
        '{"op":"set_notes","slide":2,"text":"speaker notes"}\n'
        '{"op":"add_slide","after":3,"title":"Title","bullets":["point","point"],"notes":"optional"}  (omit "after" to add at the end)\n'
        '{"op":"delete_slide","slide":5}\n'
        "Include only the ops needed for the request. Never invent statistics or sources. "
        "Write new text in the language of the existing slides unless asked to translate."
    )
    ops, summary = _ops_from_model(chat, model, system, _pptx_outline(prs), prompt)
    done, skipped, deleted = [], 0, set()

    def slide_of(op):
        n = _int(op.get("slide"))
        if n is None or not 1 <= n <= len(orig) or n in deleted:
            return None
        return orig[n - 1]

    for op in ops:
        kind = op.get("op")
        try:
            if kind == "replace_text":
                f, r = str(op.get("find", "")), str(op.get("replace", ""))
                cnt = 0
                for sl in prs.slides:
                    for sh in sl.shapes:
                        if sh.has_text_frame:
                            for p in sh.text_frame.paragraphs:
                                cnt += _replace_in_paragraph(p, f, r)
                if cnt:
                    done.append(f'Replaced "{_clip(f, 40)}" with "{_clip(r, 40)}" ({cnt}x)')
                else:
                    skipped += 1
            elif kind in ("set_title", "set_bullets"):
                sl = slide_of(op)
                t, b = _slide_parts(sl) if sl else (None, None)
                if kind == "set_title" and t is not None and op.get("text"):
                    _set_lines(t, [str(op["text"])])
                    done.append(f"Slide {op.get('slide')}: new title")
                elif kind == "set_bullets" and b is not None and _as_list(op.get("bullets")):
                    _set_lines(b, _as_list(op["bullets"]))
                    done.append(f"Slide {op.get('slide')}: updated bullets")
                else:
                    skipped += 1
            elif kind == "set_notes":
                sl = slide_of(op)
                if sl and op.get("text"):
                    sl.notes_slide.notes_text_frame.text = str(op["text"])
                    done.append(f"Slide {op.get('slide')}: updated notes")
                else:
                    skipped += 1
            elif kind == "add_slide":
                done.append(_pptx_add(prs, op, orig))
            elif kind == "delete_slide":
                sl = slide_of(op)
                if sl is not None and len(prs.slides) > 1:
                    lst = prs.slides._sldIdLst
                    for el in list(lst):
                        if int(el.get("id")) == sl.slide_id:
                            prs.part.drop_rel(el.rId)
                            lst.remove(el)
                    deleted.add(_int(op.get("slide")))
                    done.append(f"Deleted slide {op.get('slide')}")
                else:
                    skipped += 1
            else:
                skipped += 1
        except Exception:  # noqa: BLE001
            skipped += 1

    if not done:
        return None, "No changes could be applied. Try describing the change more specifically.", skipped
    for i, sl in enumerate(prs.slides, 1):  # keep small page numbers in order
        if i > 1:
            for sh in sl.shapes:
                if sh.has_text_frame and sh.text_frame.text.strip().isdigit() and sh.left and sh.left > Inches(11):
                    _set_par_text(sh.text_frame.paragraphs[0], str(i))
    out = _copy_path(src)
    prs.save(str(out))
    return out, _edit_summary(summary, done, skipped), skipped


# ---- Word edit --------------------------------------------------------------
_DOCX_STYLES = {"normal": "Normal", "title": "Title", "heading 1": "Heading 1", "heading 2": "Heading 2",
                "heading 3": "Heading 3", "list bullet": "List Bullet", "list number": "List Number"}


def edit_docx(chat, model, src, prompt):
    from docx import Document
    doc = Document(str(src))
    paras = list(doc.paragraphs)
    outline = "\n".join(f"[{i}] ({p.style.name}) {_clip(p.text, 220)}" for i, p in enumerate(paras) if p.text.strip())
    system = (
        "You edit an existing Word document by returning edit operations as JSON. Return ONLY:\n"
        '{"summary": "one sentence describing the change", "ops": [ ... ]}\n'
        "Allowed ops (paragraph numbers are the [n] values in FILE CONTENT):\n"
        '{"op":"replace_text","find":"old text","replace":"new text"}\n'
        '{"op":"set_paragraph","index":4,"text":"new full paragraph text"}\n'
        '{"op":"insert_after","index":4,"text":"new paragraph","style":"Normal"}  '
        '(style: Normal, Heading 1, Heading 2, Heading 3, List Bullet, List Number; use index -1 to insert at the very start)\n'
        '{"op":"delete_paragraph","index":7}\n'
        "Include only the ops needed. Never invent facts, statistics or quotations; use placeholders like [DATE] if unknown. "
        "Write in the language of the document unless asked to translate."
    )
    ops, summary = _ops_from_model(chat, model, system, outline, prompt)
    done, skipped, last_after = [], 0, {}
    deleted = set()
    for op in ops:
        kind = op.get("op")
        idx = _int(op.get("index"))
        try:
            if kind == "replace_text":
                f, r = str(op.get("find", "")), str(op.get("replace", ""))
                cnt = sum(_replace_in_paragraph(p, f, r) for p in doc.paragraphs)
                for t in doc.tables:
                    for row in t.rows:
                        for cell in row.cells:
                            cnt += sum(_replace_in_paragraph(p, f, r) for p in cell.paragraphs)
                if cnt:
                    done.append(f'Replaced "{_clip(f, 40)}" with "{_clip(r, 40)}" ({cnt}x)')
                else:
                    skipped += 1
            elif kind == "set_paragraph" and idx is not None and 0 <= idx < len(paras) and idx not in deleted and op.get("text"):
                _set_par_text(paras[idx], str(op["text"]))
                done.append(f"Paragraph {idx}: rewritten")
            elif kind == "insert_after" and idx is not None and idx < len(paras) and op.get("text"):
                style = _DOCX_STYLES.get(str(op.get("style", "Normal")).lower(), "Normal")
                try:
                    newp = doc.add_paragraph(str(op["text"]), style=style)
                except KeyError:
                    newp = doc.add_paragraph(str(op["text"]))
                el = newp._p
                el.getparent().remove(el)
                if idx < 0:
                    anchor = last_after.get(-1, None)
                    if anchor is None:
                        paras[0]._p.addprevious(el)
                    else:
                        anchor.addnext(el)
                    last_after[-1] = el
                else:
                    (last_after.get(idx) if last_after.get(idx) is not None else paras[idx]._p).addnext(el)
                    last_after[idx] = el
                done.append(f"Inserted paragraph: {_clip(str(op['text']), 50)}")
            elif kind == "delete_paragraph" and idx is not None and 0 <= idx < len(paras) and idx not in deleted:
                paras[idx]._p.getparent().remove(paras[idx]._p)
                deleted.add(idx)
                done.append(f"Deleted paragraph {idx}")
            else:
                skipped += 1
        except Exception:  # noqa: BLE001
            skipped += 1
    if not done:
        return None, "No changes could be applied. Try describing the change more specifically.", skipped
    out = _copy_path(src)
    doc.save(str(out))
    return out, _edit_summary(summary, done, skipped), skipped


# ---- Excel edit -------------------------------------------------------------
_CELL = re.compile(r"^[A-Za-z]{1,3}[1-9]\d{0,5}$")


def edit_xlsx(chat, model, src, prompt):
    from openpyxl import load_workbook
    wb = load_workbook(str(src))
    lines, warn = [], ""
    for ws in wb.worksheets:
        if getattr(ws, "_charts", None) or getattr(ws, "_images", None):
            warn = "Note: charts or images in this workbook may not be preserved in the edited copy."
        lines.append(f'Sheet "{ws.title}" (used range {ws.dimensions}):')
        for r, row in enumerate(ws.iter_rows(min_row=1, max_row=min(ws.max_row, 40),
                                             max_col=min(ws.max_column, 12)), 1):
            cells = [f"{c.coordinate}={_clip(c.value, 40)}" for c in row if c.value is not None]
            if cells:
                lines.append("  " + "; ".join(cells))
    system = (
        "You edit an existing Excel workbook by returning edit operations as JSON. Return ONLY:\n"
        '{"summary": "one sentence describing the change", "ops": [ ... ]}\n'
        "Allowed ops (use sheet names and cell references exactly as shown in FILE CONTENT):\n"
        '{"op":"set_cell","sheet":"Sheet1","cell":"B2","value":"text, number or =FORMULA"}\n'
        '{"op":"append_row","sheet":"Sheet1","values":["a",1,"=B5*2"]}\n'
        '{"op":"clear_cell","sheet":"Sheet1","cell":"C4"}\n'
        "Use real Excel formulas (strings starting with =) for calculations. Include only the ops needed. "
        "Do not invent real-world data."
    )
    ops, summary = _ops_from_model(chat, model, system, "\n".join(lines), prompt)
    done, skipped = [], 0
    for op in ops:
        kind = op.get("op")
        try:
            name = str(op.get("sheet", wb.worksheets[0].title)).strip().lower()
            ws = next((w for w in wb.worksheets if w.title.lower() == name), None)
            if ws is None:
                skipped += 1
            elif kind == "set_cell" and _CELL.match(str(op.get("cell", ""))) and "value" in op:
                ws[str(op["cell"]).upper()] = _cell(op["value"])
                done.append(f"{ws.title}!{str(op['cell']).upper()} = {_clip(op['value'], 40)}")
            elif kind == "clear_cell" and _CELL.match(str(op.get("cell", ""))):
                ws[str(op["cell"]).upper()] = None
                done.append(f"{ws.title}!{str(op['cell']).upper()} cleared")
            elif kind == "append_row" and isinstance(op.get("values"), list):
                ws.append([_cell(v) for v in op["values"]])
                done.append(f"{ws.title}: added row")
            else:
                skipped += 1
        except Exception:  # noqa: BLE001
            skipped += 1
    if not done:
        return None, "No changes could be applied. Try describing the change more specifically.", skipped
    out = _copy_path(src)
    wb.save(str(out))
    return out, _edit_summary(summary, done, skipped) + (f"\n\n{warn}" if warn else ""), skipped


def _edit_summary(summary, done, skipped):
    parts = []
    if summary:
        parts.append(summary)
    parts.append("Changes made:\n" + "\n".join(f"- {d}" for d in done[:25]) +
                 (f"\n- ...and {len(done) - 25} more" if len(done) > 25 else ""))
    if skipped:
        parts.append(f"{skipped} suggested change(s) could not be applied and were skipped.")
    return "\n\n".join(parts)


EDITORS = {".pptx": edit_pptx, ".docx": edit_docx, ".xlsx": edit_xlsx}


def make_text(chat, model, prompt):
    system = (
        "You write plain text for a .txt file. Reply with ONLY the text itself: no Markdown, "
        "no code fences, no introduction. Do not invent facts."
    )
    raw = chat(model, system, prompt, temperature=0.4, json_mode=False).strip()
    raw = re.sub(r"^```[\w]*\n", "", raw)
    raw = re.sub(r"\n```$", "", raw).strip()
    if not raw:
        raise ValueError("The model returned empty text.")
    path = _new_path(prompt[:30], ".txt")
    path.write_text(raw + "\n", encoding="utf-8")
    return path, "Preview:\n\n" + _clip(raw, 800)


BUILDERS = {"pptx": make_pptx, "docx": make_docx, "xlsx": make_xlsx, "code": make_code, "text": make_text}


# ----------------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------------
def run_app_task(plan, prompt, chat, general_model, coder_model):
    """Create the file (if any), open the single chosen app, return a result dict."""
    try:
        return _run_app_task(plan, prompt, chat, general_model, coder_model)
    except ImportError as e:
        pkg = getattr(e, "name", None) or "a required package"
        return {"app": APPS[plan["app"]]["label"], "path": None, "opened": False, "model": general_model,
                "message": (f"The Python package `{pkg}` is not installed, so I cannot create or edit this file.\n\n"
                            "Close the server window, then run in PowerShell:\n\n"
                            "`py -m pip install python-pptx python-docx openpyxl`\n\n"
                            "and start AI Manager again with START-AI-MANAGER.bat.")}


def _run_app_task(plan, prompt, chat, general_model, coder_model):
    key = plan["app"]
    app = APPS[key]
    notes = []
    if plan.get("ignored"):
        notes.append("Only one app is used per request, so I ignored: " + ", ".join(plan["ignored"]) + ".")

    if plan.get("edit_missing"):
        return {"app": app["label"], "path": None, "opened": False, "model": general_model,
                "message": (f"I could not find a {plan['edit_missing']} file to edit in `{OUTPUT_DIR}`. "
                            "Give the full path in your request, for example: "
                            f"`Update \"E:\\Docs\\report{plan['edit_missing']}\" and add a conclusion`.")}

    if plan.get("edit"):
        src = Path(plan["edit"])
        out, summary, _skipped = EDITORS[src.suffix.lower()](chat, general_model, src, prompt)
        if out is None:
            return {"app": app["label"], "path": None, "opened": False, "model": general_model,
                    "message": f"Checked `{src}`, but " + summary[0].lower() + summary[1:]}
        ok, note = open_in_app(key, out)
        head = f"Edited a copy of `{src}` (the original is unchanged). New file: `{out}`"
        head += f" - opened in **{app['label']}**." if ok else "."
        parts = [head] + ([note] if note else []) + [summary] + notes
        return {"app": app["label"], "path": str(out), "opened": ok, "model": general_model,
                "message": "\n\n".join(parts)}

    if plan.get("launch_only") or app["kind"] == "launch":
        ok, note = open_in_app(key, None)
        msg = f"Opened **{app['label']}**." if ok else (note or f"Could not open {app['label']}.")
        if ok and app["kind"] == "launch":
            msg += " I can open the app, but I cannot control its editing or export."
        elif ok:
            msg += " (No file was created.)"
        return {"app": app["label"], "path": None, "opened": ok,
                "model": coder_model if key == "vscode" else general_model,
                "message": "\n\n".join([msg] + ([note] if note and not ok else []) + notes)}

    model = coder_model if app["kind"] == "code" else general_model
    path, summary = BUILDERS[app["kind"]](chat, model, prompt)
    ok, note = open_in_app(key, path)
    head = f"Created `{path}`"
    head += f" and opened it in **{app['label']}**." if ok else "."
    parts = [head]
    if note:
        parts.append(note)
    parts.append(summary)
    parts += notes
    return {"app": app["label"], "path": str(path), "opened": ok, "model": model,
            "message": "\n\n".join(parts)}
