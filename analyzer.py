
import json
import re
import urllib.request
import urllib.error

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MODEL = "qwen3:4b"

ALLOWED_TASK_TYPES = {
    "writing", "coding", "data", "research", "document", "presentation",
    "spreadsheet", "image_generation", "video_generation", "video_editing",
    "audio_generation", "education", "other",
}
ALLOWED_RISK = {"low", "medium", "high"}


def _extract_json(text):
    """Remove <think> blocks and code fences, then parse the first JSON object."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        text = text.rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise json.JSONDecodeError("No JSON object found", text, 0)
    return json.loads(text[start:end + 1])


def _normalize(result):
    """Coerce model output to allowed values so routing is predictable."""
    if not isinstance(result, dict):
        return result
    tt = str(result.get("task_type", "other")).strip().lower()
    result["task_type"] = tt if tt in ALLOWED_TASK_TYPES else "other"
    rl = str(result.get("risk_level", "low")).strip().lower()
    result["risk_level"] = rl if rl in ALLOWED_RISK else "medium"
    if not isinstance(result.get("needs_clarification"), bool):
        result["needs_clarification"] = str(result.get("needs_clarification")).lower() == "true"
    if not isinstance(result.get("input_required"), list):
        result["input_required"] = []
    for key in ("intent", "requested_app", "recommended_app", "clarification_question"):
        result.setdefault(key, "")
    return result


def analyze_task(user_prompt):
    system_prompt = """
You are the Task Analyzer for a local AI workstation.

Analyze the user's request and return ONLY valid JSON.

Use this exact structure:
{
  "intent": "short description",
  "task_type": "writing | coding | data | research | document | presentation | spreadsheet | image_generation | video_generation | video_editing | audio_generation | education | other",
  "requested_app": "application explicitly requested by the user, or none",
  "recommended_app": "best application for the task, or unknown",
  "input_required": [],
  "needs_clarification": false,
  "clarification_question": "",
  "risk_level": "low | medium | high"
}


RULES:

1. Identify the user's actual goal.
2. If the user explicitly requests PowerPoint, Word, Excel, or another app, preserve that in requested_app.
3. Recommend an appropriate app based on the task.
4. Never claim that an application is installed. Installation will be checked by another component.
5. Do not ask unnecessary questions.
6. Use reasonable defaults when details are missing.
7. Ask for clarification only when essential information is missing.
8. Do not execute tasks or open applications.
9. Flag file deletion, overwriting, and sensitive actions as high risk.
10. Return valid JSON only. No Markdown code fences.
11. Distinguish programming languages from applications.
12. For coding tasks, identify the programming language separately in input_required.
13. Recommend a suitable code editor, such as VS Code, only as a recommendation.
14. Never treat Python, Java, Rust, or JavaScript as desktop applications.
15. Do not assume VS Code or another editor is installed.
16. Research is a separate task_type from document creation.
17. If the user asks to investigate, find information, compare facts, or research a topic, use task_type "research".
18. If the user asks to write or format a report using supplied information, use task_type "document".
19. If the user asks for research AND a report, use task_type "research" because research is the primary task.
20. Do not claim live research has been performed.

ADDITIONAL CLASSIFICATION RULES:

21. Image creation or generation requests must use "image_generation".
22. Creating a new video from a prompt must use "video_generation".
23. Editing an existing video must use "video_editing".
24. Generating voices, speech, narration, or audio must use "audio_generation".
25. Explaining concepts, teaching subjects, and answering educational questions must use "education".
26. Writing emails, articles, stories, and other text must use "writing".
27. Analyzing datasets and numerical information must use "data" or "spreadsheet", depending on the requested output.
28. Do not classify image generation as research.
29. Do not classify video generation as video editing.
30. Do not classify educational explanations as writing.
31. Recommend suitable applications only when appropriate. Do not claim they are installed.
32. Use "other" only when no specific category applies.

EXAMPLE:

User: Create a PowerPoint about Artificial Intelligence with 10 slides.

Output:
{
  "intent": "Create a 10-slide presentation about Artificial Intelligence",
  "task_type": "presentation",
  "requested_app": "PowerPoint",
  "recommended_app": "PowerPoint",
  "input_required": [],
  "needs_clarification": false,
  "clarification_question": "",
  "risk_level": "low"
}
"""

    payload = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": "10m",
        "options": {"temperature": 0.1}
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )

    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            result = json.loads(response.read().decode("utf-8"))

        answer = result["message"]["content"].strip()

        return _normalize(_extract_json(answer))

    except urllib.error.URLError as error:
        return {"error": f"Cannot connect to Ollama: {error}"}
    except (json.JSONDecodeError, KeyError, TimeoutError, OSError) as error:
        return {"error": f"Analyzer response error: {error}"}


if __name__ == "__main__":
    prompt = input("Enter your task: ")
    result = analyze_task(prompt)

    print("\n--- AI ANALYZER RESULT ---")
    print(json.dumps(result, indent=4, ensure_ascii=False))
