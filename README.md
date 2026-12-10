# AI Manager 2

[![tests](https://github.com/rharlin657-ai/ai-manager-2/actions/workflows/tests.yml/badge.svg)](https://github.com/rharlin657-ai/ai-manager-2/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> One sentence in, a real PowerPoint out. 100% local.

[![tests](https://github.com/rharlin657-ai/ai-manager-2/actions/workflows/tests.yml/badge.svg)](https://github.com/rharlin657-ai/ai-manager-2/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

> One sentence in, a real PowerPoint out. 100% local.

A free, fully local AI assistant for Windows that turns a plain-English prompt into a **real PowerPoint, Word, Excel or code file** and opens it in the right app. It runs on your own machine with [Ollama](https://ollama.com), so your prompts and files never leave your PC.

> "Create a PowerPoint about Artificial Intelligence with 8 slides" → a finished `.pptx` opens in PowerPoint.

## Features

- **Task Analyzer**: a small local model classifies each request (task type, app, risk) and routes it to the right specialist.
- **Create files from a prompt**: `.pptx` (python-pptx), `.docx` (python-docx), `.xlsx` with real formulas (openpyxl), and code files opened in VS Code.
- **Edit existing files**: change slides, paragraphs or cells. Your original is never modified; the result is saved as a new `_edited` copy.
- **One app per request**: the app is chosen from an allowlist. You can add more in `apps_config.json`.
- **Optional quality reviewer** pass and a simple local web dashboard.
- Runs sequentially to keep RAM/VRAM use low on small GPUs.

## Requirements

- Windows 10/11
- Python 3.10+ (added to PATH)
- [Ollama](https://ollama.com) running locally
- Models (change them at the top of `server.py` if you prefer others):
  ```
  ollama pull qwen3:4b
  ollama pull qwen2.5-coder:3b
  ```
- Microsoft Office and VS Code are optional and only needed to open files in those apps.

## Quick start

```powershell
git clone https://github.com/rharlin657-ai/ai-manager-2.git
cd ai-manager-2
py -m pip install -r requirements.txt
py server.py
```

Then open <http://127.0.0.1:8765>. Or double-click `START-AI-MANAGER.bat`.

## Example prompts

| Goal | Prompt |
|---|---|
| Presentation | `Create a PowerPoint about healthy eating habits with 6 slides` |
| Document | `Write a leave application letter in Word for 2 days of sick leave` |
| Spreadsheet | `Make a monthly budget in Excel with rent, food, transport and a total row` |
| Code | `Create a Python script that prints the first 20 Fibonacci numbers and open it in VS Code` |
| Edit | `Update the last presentation: change the title of slide 2 to "Why AI Matters" and add a slide about risks` |
| Edit by path | `Edit "C:\Docs\report.docx" and add a conclusion section` |
| Text file | `Write a shopping list in Notepad` |
| Launch | `Open Notepad` |

Keep **Use apps** ticked. In Auto mode the analyzer picks the app; in a manual agent mode the prompt must name the app (for example "in Word"). Untick **Use apps** for chat-only answers.

## How it works

1. The browser talks only to the local Python server (`127.0.0.1`).
2. `analyzer.py` asks the general model for a JSON classification of the request.
3. `app_actions.py` picks **one** allowlisted app, asks the model for structured content (JSON), builds the file with Python libraries, saves it to `Output/` and opens it.
4. If no app applies, a specialist agent (writer, coder, data, research, documents) answers in chat, optionally followed by a reviewer pass.

## Safety

- The model only supplies content. It never supplies a program path or command.
- Only apps on the allowlist can be opened.
- Files are created as new files and never overwritten. Edits always write a copy.
- Generated code is saved and opened, **never executed**.
- Unsafe Excel formulas (for example ones containing links) are stored as plain text.
- The server binds to `127.0.0.1`. Do not expose it to the internet.

## Configuration

`apps_config.json` lets you set the executable path of an app (such as VS Code) or add launch-only apps. Problems in this file (bad JSON, unknown app, missing `.exe`) are printed in the server window at startup instead of being ignored:

```json
{
  "apps": { "vscode": { "exe": "C:\\Users\\you\\AppData\\Local\\Programs\\Microsoft VS Code\\Code.exe" } },
  "extra_apps": { "calculator": { "label": "Calculator", "aliases": ["calculator", "calc"], "exe": "calc.exe" } }
}
```

Set `AI_OUTPUT_DIR` to change where files are saved (default: `./Output`).

## Limitations

- Small local models write plain content. Expect to polish slides and documents yourself.
- By design it creates and edits files and then opens the app. It does not type into or control app windows (no UI automation), which keeps it predictable and safe. It also cannot generate images, video or audio.
- Excel charts and images may not survive an edit; tables in Word files can only have text replaced.
- No live web browsing and no saved server-side chat history.

## Tests

```powershell
py -m unittest discover -s tests -v
```

The tests use a fake model, so they run without Ollama or Office. They cover app routing, file creation, all edit operations, config warnings and the HTTP handler (including manual agent mode).

## Troubleshooting

- **`No module named 'pptx'`**: run `py -m pip install -r requirements.txt` with the same Python you use to start the server.
- **Ollama not reachable**: start Ollama and check `ollama list`.
- **App not found**: set its `.exe` path in `apps_config.json`.

## Project layout

```
server.py          Local web server and dashboard
analyzer.py        Task Analyzer (request classification)
app_actions.py     File creation, editing and app launching
apps_config.json   Optional app paths and extra apps
requirements.txt   python-pptx, python-docx, openpyxl
tests/             Unit tests and end-to-end server tests (no Ollama needed)
.github/workflows  CI that runs the tests
```

## Roadmap ideas

- Image-aware slides and charts
- More apps (Notepad++, Photoshop launcher, LibreOffice)
- Streaming responses and saved chat history

## License

MIT. See [LICENSE](LICENSE).
