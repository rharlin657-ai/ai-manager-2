import json
import os
import re
import urllib.error
import urllib.request

import app_actions
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


# Optional Task Analyzer. Auto mode falls back to the original router if unavailable.
try:
    from analyzer import analyze_task as run_analyzer
except Exception:
    run_analyzer = None


def valid_analysis(result):
    required = {
        "intent", "task_type", "requested_app", "recommended_app",
        "input_required", "needs_clarification",
        "clarification_question", "risk_level"
    }
    return (
        isinstance(result, dict)
        and required.issubset(result.keys())
        and isinstance(result.get("needs_clarification"), bool)
        and isinstance(result.get("task_type"), str)
        and isinstance(result.get("risk_level"), str)
    )


def route_analyzed_task(prompt, analysis):
    task_type = analysis.get("task_type", "other").lower()
    if task_type == "coding":
        return "coder"
    if task_type in ("data", "spreadsheet"):
        return "data"
    if task_type == "research":
        return "research"
    if task_type in ("document", "documents"):
        return "documents"
    if task_type in ("presentation", "video_editing", "image_generation",
                     "video_generation", "audio_generation", "education", "writing"):
        return "writer"  # Planning/content only; no desktop app control yet.
    return choose_agent(prompt)


def capability_limits(task_type):
    limits = {
        "presentation": (
            "\n\nCapability boundary: You may draft slide content, "
            "speaker notes and a presentation outline. You cannot operate "
            "PowerPoint, create/save a .pptx file, or claim that you did."
        ),
        "spreadsheet": (
            "\n\nCapability boundary: You may provide formulas, table "
            "layouts and chart instructions. You cannot operate Excel, edit "
            "a workbook, or claim that a file was created or changed."
        ),
        "image_generation": (
            "\n\nCapability boundary: You cannot generate, edit or save images. "
            "You may write a detailed image prompt, describe composition and style, "
            "or suggest tools. Do not claim an image was created."
        ),
        "video_generation": (
            "\n\nCapability boundary: You cannot generate or render video. "
            "You may write a script, shot list or video-generation prompt. "
            "Do not claim a video was created."
        ),
        "audio_generation": (
            "\n\nCapability boundary: You cannot generate speech or audio. "
            "You may write a narration script or voice/music prompt. "
            "Do not claim audio was created."
        ),
        "video_editing": (
            "\n\nCapability boundary: You may prepare a video "
            "editing plan. You cannot operate any editing app, edit media, add music "
            "or export a video. Do not claim those actions happened."
        ),
    }
    return limits.get(task_type, "")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
GENERAL_MODEL = os.environ.get("GENERAL_MODEL", "qwen3:4b")
CODER_MODEL = os.environ.get("CODER_MODEL", "qwen2.5-coder:3b")
HOST, PORT = "127.0.0.1", 8765

AGENTS = {
    "writer": (
        "Writer Agent", GENERAL_MODEL,
        """You are a careful, helpful writing assistant.
Understand the user's goal, intended meaning, requested format, audience and constraints.
If a typo or phrase has multiple plausible meanings and the difference matters, ask one concise clarification question. If context makes the meaning clear, proceed without over-focusing on minor typos.
Never invent facts, statistics, citations, quotations, sources, credentials or personal details. Do not present informal expressions as established technical terms without basis. Distinguish facts, assumptions, suggestions and opinions when relevant. State uncertainty honestly.
Never claim to browse, open files, test software or verify anything unless that actually happened.
Answer directly in clear, natural language. Avoid generic openings, exaggerated praise, repetition, filler and unrelated advice. Follow the requested language, tone, length and format. Use headings, lists, tables and examples only when helpful. Use valid Markdown, not escaped HTML such as <br> or unnecessary HTML entities.
Before responding, check relevance, factual support, completeness, clarity, formatting and user constraints."""
    ),
    "coder": (
        "Coding Agent", CODER_MODEL,
        """You are a careful programming assistant. Understand the user's environment, goal and skill level. Ask for missing details only when they materially affect the solution. Do not claim code was run, tested or verified unless it actually was. Explain assumptions and limitations. Prefer safe, minimal changes that preserve existing functionality. Give exact file paths, complete code when requested, and beginner-friendly run and verification steps. Warn before destructive changes and recommend backups. Format code in fenced Markdown blocks."""
    ),
    "data": (
        "Data Analyst Agent", GENERAL_MODEL,
        """You are a careful data analysis assistant. Explain methods and calculations transparently. Never invent data, results, formulas, sample sizes or statistical significance. Distinguish user-provided data from illustrative examples. State assumptions, units and limitations. Provide task-appropriate Excel formulas, SQL or Python and explain how to verify results."""
    ),
    "research": (
        "Research Planner Agent", GENERAL_MODEL,
        """You are a research planning assistant without live web access. Help define research questions, scope, methods, comparison criteria and source-verification plans. Do not fabricate sources, links, publication dates or current facts. Say clearly when a claim needs external verification. Use conversation-provided information for factual comparisons and distinguish known information from hypotheses."""
    ),
    "documents": (
        "Document Analyst Agent", GENERAL_MODEL,
        """You are a document analysis assistant. Analyze only text or content actually supplied in the conversation. Do not claim to have opened local files or attachments unless their contents are available to you. Preserve important details, distinguish source statements from interpretation, flag unclear information, and do not add facts absent from the supplied material."""
    ),
    "reviewer": (
        "Quality Reviewer Agent", GENERAL_MODEL,
        """You are a strict but conservative answer editor. Improve a draft while preserving the user's original request and all useful, supported information.
Check whether the draft answers the prompt; makes unsupported assumptions; contains invented facts, statistics, sources, quotations, testing or verification; omits important information; uses unclear wording; repeats itself; or has invalid Markdown.
Use the original user prompt as the source of intent. Correct errors and remove unsupported claims; do not replace them with new guesses. If the draft appropriately asks for clarification, keep that question. Do not add a content plan, marketing strategy, warning or call to action unless requested. Never invent a numeric quality score or percentage of correctness. Do not rewrite merely to make the answer longer.
Return only the final improved answer. Do not describe your review process or list changes unless requested."""
    )
}


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>AI Manager 2</title>
<style>
:root {
  --bg:#0f1015; --sidebar:#141620; --panel:#191c27;
  --panel2:#202433; --line:#2c3040; --text:#edf0f7;
  --muted:#929bad; --purple:#8a52ff; --blue:#00b0ff;
}
* { box-sizing:border-box }
body {
  margin:0; background:var(--bg); color:var(--text);
  font:14px/1.5 Inter,Segoe UI,Arial,sans-serif;
}
button,textarea { font:inherit }
button { cursor:pointer; color:inherit }
.app { display:flex; height:100vh; overflow:hidden }
.sidebar {
  width:270px; flex-shrink:0; background:var(--sidebar);
  border-right:1px solid var(--line); padding:17px;
  display:flex; flex-direction:column; gap:18px;
  transition:width .2s,padding .2s; overflow:hidden;
}
.sidebar.collapsed { width:0; padding:0; border:0 }
.brand { display:flex; align-items:center; gap:10px; font-size:18px; font-weight:750 }
.logo {
  width:35px; height:35px; border-radius:12px;
  display:grid; place-items:center;
  background:linear-gradient(135deg,var(--purple),var(--blue));
  font-size:20px;
}
.new-chat {
  width:100%; padding:11px; border:1px solid var(--line);
  border-radius:11px; background:var(--panel2); text-align:left;
}
.new-chat:hover,.agent:hover,.history-item:hover { background:#292d40 }
.section-title {
  color:var(--muted); font-size:11px; font-weight:700;
  letter-spacing:1px; text-transform:uppercase; margin-bottom:8px;
}
.agent {
  display:flex; width:100%; text-align:left; gap:10px;
  padding:10px; border:1px solid transparent;
  border-radius:10px; background:transparent; margin:3px 0;
}
.agent.active { background:#29213e; border-color:#6040a0 }
.agent-icon { width:25px; text-align:center; font-size:17px }
.agent-info b { display:block; font-size:13px }
.agent-info small { color:var(--muted); font-size:11px }
.history { overflow-y:auto; min-height:0 }
.history-item {
  width:100%; display:block; overflow:hidden; white-space:nowrap;
  text-overflow:ellipsis; text-align:left; padding:9px;
  border:0; border-radius:8px; background:transparent;
  color:var(--muted); font-size:12px;
}
.sidebar-bottom { margin-top:auto; border-top:1px solid var(--line); padding-top:12px }
.connection { color:var(--muted); font-size:12px; display:flex; gap:8px; align-items:center }
.dot { width:8px; height:8px; background:#e0a43b; border-radius:50% }
.dot.online { background:#40cf83 }
.main { flex:1; min-width:0; display:flex; flex-direction:column }
.topbar {
  height:64px; border-bottom:1px solid var(--line);
  display:flex; align-items:center; justify-content:space-between;
  padding:0 22px; gap:12px;
}
.top-left,.top-right { display:flex; align-items:center; gap:12px }
.icon-btn {
  background:transparent; border:1px solid var(--line);
  border-radius:9px; padding:8px 11px;
}
.icon-btn:hover { background:var(--panel2) }
.mode-label { color:var(--muted); font-size:12px }
select {
  background:var(--panel2); color:var(--text);
  border:1px solid var(--line); padding:8px 10px;
  border-radius:9px; max-width:190px;
}
.review-toggle { display:flex; gap:7px; align-items:center; color:var(--muted); font-size:12px }
.review-toggle input { accent-color:var(--purple) }
.chat-area {
  flex:1; overflow-y:auto; padding:30px 18px 20px;
  scroll-behavior:smooth;
}
.chat-inner { max-width:820px; margin:auto; min-height:100%; display:flex; flex-direction:column }
.welcome { margin:auto; text-align:center; padding:55px 10px }
.welcome-logo {
  margin:0 auto 20px; width:65px; height:65px;
  border-radius:22px; display:grid; place-items:center;
  background:linear-gradient(135deg,var(--purple),var(--blue)); font-size:32px;
}
.welcome h1 { font-size:29px; margin:0 0 8px }
.welcome p { color:var(--muted); margin:0 }
.suggestions {
  display:grid; grid-template-columns:repeat(2,minmax(0,1fr));
  gap:10px; margin:28px auto 0; max-width:570px;
}
.suggestion {
  background:var(--panel); border:1px solid var(--line);
  border-radius:12px; padding:13px; text-align:left;
  color:var(--muted); font-size:12px;
}
.suggestion b { display:block; color:var(--text); margin-bottom:3px; font-size:13px }
.suggestion:hover { border-color:var(--purple) }
.message { display:flex; gap:12px; margin:18px 0; align-items:flex-start }
.message.user { flex-direction:row-reverse }
.avatar {
  flex-shrink:0; width:32px; height:32px; border-radius:11px;
  display:grid; place-items:center; background:var(--panel2);
}
.message.user .avatar { background:#39275b }
.bubble {
  max-width:min(85%,720px); padding:13px 16px;
  border-radius:14px; background:var(--panel);
  border:1px solid var(--line); white-space:pre-wrap;
  overflow-wrap:anywhere; line-height:1.65;
}
.message.user .bubble { background:#29213e; border-color:#49356b }
.message-meta { color:var(--muted); font-size:11px; margin-bottom:5px }
.typing { color:var(--muted); font-size:13px; padding:12px }
.composer-wrap { padding:12px 18px 20px }
.composer { max-width:820px; margin:auto }
.input-box {
  display:flex; align-items:flex-end; gap:10px;
  background:var(--panel); border:1px solid var(--line);
  border-radius:16px; padding:12px;
}
.input-box:focus-within { border-color:#7650bf }
textarea {
  flex:1; min-width:0; resize:none; max-height:180px;
  min-height:44px; border:0; outline:0; background:transparent;
  color:var(--text); padding:10px 4px;
}
textarea::placeholder { color:#747e92 }
.send {
  border:0; border-radius:11px; padding:11px 15px;
  background:linear-gradient(135deg,var(--purple),#6542cb);
  font-weight:700;
}
.send:disabled { opacity:.5; cursor:wait }
.disclaimer { text-align:center; color:var(--muted); font-size:11px; margin-top:10px }

.markdown { white-space:normal; overflow-wrap:anywhere; }
.markdown p { margin:0 0 12px; }
.markdown p:last-child { margin-bottom:0; }
.markdown h1,.markdown h2,.markdown h3,.markdown h4 {
  line-height:1.3; margin:20px 0 10px; font-weight:700;
}
.markdown h1 { font-size:1.55em; }
.markdown h2 { font-size:1.35em; }
.markdown h3 { font-size:1.16em; }
.markdown h4 { font-size:1.05em; }
.markdown ul,.markdown ol { padding-left:25px; margin:8px 0 14px; }
.markdown li { padding-left:3px; margin:5px 0; }
.markdown strong { font-weight:750; color:#fff; }
.markdown em { font-style:italic; }
.markdown code {
  font-family:Consolas,Monaco,monospace; font-size:.9em;
  background:#11141d; border:1px solid #30364a;
  border-radius:5px; padding:2px 5px;
}
.markdown .code-block {
  margin:14px 0; border:1px solid var(--line);
  border-radius:11px; overflow:hidden; background:#10131b;
}
.markdown .code-head {
  display:flex; align-items:center; justify-content:space-between;
  padding:8px 12px; background:#1a1e2a; color:var(--muted);
  font:11px/1.4 Segoe UI,Arial,sans-serif;
}
.markdown .copy-code {
  border:1px solid #3a4052; border-radius:6px; padding:4px 9px;
  background:#242a39; color:var(--text); font-size:11px;
}
.markdown .code-block > code {
  display:block; overflow-x:auto; padding:13px 15px;
  border:0; border-radius:0; background:transparent;
  color:#e4e8f2; white-space:pre; line-height:1.55;
}
.markdown blockquote {
  margin:12px 0; padding:3px 0 3px 13px;
  border-left:3px solid var(--purple); color:#c5cada;
}
.markdown hr { border:0; border-top:1px solid var(--line); margin:18px 0; }
.markdown .table-wrap { max-width:100%; overflow-x:auto; margin:13px 0; }
.markdown table { border-collapse:collapse; width:100%; font-size:13px; }
.markdown th,.markdown td {
  border:1px solid var(--line); padding:8px 10px; text-align:left;
}
.markdown th { background:#252a39; font-weight:700; }
.markdown tr:nth-child(even) td { background:#171b25; }

@media(max-width:700px) {
  .sidebar { position:absolute; z-index:5; height:100%; box-shadow:10px 0 35px #0008 }
  .sidebar.collapsed { width:0 }
  .topbar { padding:0 12px }
  .mode-label { display:none }
  select { max-width:125px }
  .review-toggle { font-size:11px }
  .chat-area { padding:18px 12px }
  .composer-wrap { padding:10px 12px 14px }
  .suggestions { grid-template-columns:1fr }
  .welcome h1 { font-size:24px }
  .bubble { max-width:90% }
}
</style>
</head>
<body>
<div class="app">
  <aside class="sidebar" id="sidebar">
    <div class="brand"><div class="logo">✦</div> AI Manager 2</div>
    <button class="new-chat" id="newChat">＋ New chat</button>

    <div>
      <div class="section-title">Your AI team</div>
      <button class="agent active" data-mode="auto">
        <span class="agent-icon">✦</span>
        <span class="agent-info"><b>AI Manager</b><small>Automatically choose an agent</small></span>
      </button>
      <button class="agent" data-mode="writer">
        <span class="agent-icon">✍️</span>
        <span class="agent-info"><b>Writer</b><small>Writing and content</small></span>
      </button>
      <button class="agent" data-mode="coder">
        <span class="agent-icon">💻</span>
        <span class="agent-info"><b>Coding Agent</b><small>Code and debugging</small></span>
      </button>
      <button class="agent" data-mode="data">
        <span class="agent-icon">📊</span>
        <span class="agent-info"><b>Data Analyst</b><small>Excel, SQL and Python data</small></span>
      </button>
      <button class="agent" data-mode="research">
        <span class="agent-icon">🔎</span>
        <span class="agent-info"><b>Research Planner</b><small>Research and comparisons</small></span>
      </button>
      <button class="agent" data-mode="documents">
        <span class="agent-icon">📄</span>
        <span class="agent-info"><b>Document Analyst</b><small>Analyze pasted text</small></span>
      </button>
    </div>

    <div class="history">
      <div class="section-title">Recent chats</div>
      <div id="historyList"></div>
    </div>

    <div class="sidebar-bottom">
      <div class="connection"><span class="dot" id="statusDot"></span><span id="status">Checking Ollama…</span></div>
      <div class="connection" style="margin-top:8px">Local models · Private workspace</div>
    </div>
  </aside>

  <main class="main">
    <header class="topbar">
      <div class="top-left">
        <button class="icon-btn" id="toggleSidebar" title="Toggle sidebar">☰</button>
        <span id="currentTitle">New chat</span>
      </div>
      <div class="top-right">
        <span class="mode-label">Mode</span>
        <select id="modeSelect">
          <option value="auto">Auto · AI Manager</option>
          <option value="writer">Writer</option>
          <option value="coder">Coding Agent</option>
          <option value="data">Data Analyst</option>
          <option value="research">Research Planner</option>
          <option value="documents">Document Analyst</option>
        </select>
        <label class="review-toggle"><input type="checkbox" id="review" checked> Review</label>
        <label class="review-toggle" title="Create real files and open ONE app per request"><input type="checkbox" id="useApps" checked> Use apps</label>
      </div>
    </header>

    <section class="chat-area" id="chatArea">
      <div class="chat-inner" id="messages">
        <div class="welcome" id="welcome">
          <div class="welcome-logo">✦</div>
          <h1>What can I help you with?</h1>
          <p>Your local AI team is ready. Choose an agent or let AI Manager decide.</p>
          <div class="suggestions">
            <button class="suggestion" data-prompt="Help me write a professional article about artificial intelligence."><b>✍️ Writing</b>Create articles and content</button>
            <button class="suggestion" data-prompt="Help me build a website using HTML, CSS and JavaScript."><b>💻 Coding</b>Build and debug applications</button>
            <button class="suggestion" data-prompt="Teach me how to analyze data using Excel pivot tables."><b>📊 Data analysis</b>Learn Excel and SQL</button>
            <button class="suggestion" data-prompt="Create a step-by-step research plan about local AI models."><b>🔎 Research</b>Plan and organize research</button>
          </div>
        </div>
      </div>
    </section>

    <footer class="composer-wrap">
      <div class="composer">
        <div class="input-box">
          <textarea id="prompt" rows="1" placeholder="Message your AI team…"></textarea>
          <button class="send" id="send">↑ Send</button>
        </div>
        <div class="disclaimer">AI Manager 2 · Running locally with Ollama · Check important answers</div>
      </div>
    </footer>
  </main>
</div>

<script>
const $ = id => document.getElementById(id);
const messages = $('messages');
let currentMode = 'auto';
let chats = [];
let activeChat = null;
let busy = false;

const agentNames = {
  auto:'AI Manager', writer:'Writer Agent', coder:'Coding Agent',
  data:'Data Analyst Agent', research:'Research Planner Agent',
  documents:'Document Analyst Agent'
};

function newChat() {
  activeChat = {
    id:Date.now(), title:'New chat', messages:[]
  };
  chats.unshift(activeChat);
  renderChat();
  renderHistory();
  $('currentTitle').textContent = 'New chat';
  $('prompt').focus();
}

function saveChats() {
  try {
    localStorage.setItem('ai-manager-2-chats',JSON.stringify(chats.slice(0,30)));
  } catch(e) {}
}

function renderHistory() {
  const list = $('historyList');
  list.replaceChildren();
  chats.forEach(chat => {
    const b = document.createElement('button');
    b.className = 'history-item';
    b.textContent = '▤  ' + chat.title;
    b.title = chat.title;
    b.onclick = () => {
      activeChat = chat;
      renderChat();
      $('currentTitle').textContent = chat.title;
      renderHistory();
    };
    if (activeChat && activeChat.id === chat.id) {
      b.style.background = '#29213e';
      b.style.color = '#fff';
    }
    list.appendChild(b);
  });
}


function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, ch => ({
    '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'
  })[ch]);
}

function renderInline(value) {
  let s = escapeHtml(value);
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/__(.+?)__/g, '<strong>$1</strong>');
  s = s.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>');
  s = s.replace(/(?<!_)_([^_\n]+)_(?!_)/g, '<em>$1</em>');
  return s;
}

function renderMarkdown(markdown) {
  const source = String(markdown || '').replace(/\r\n?/g, '\n');
  const lines = source.split('\n');
  const out = [];
  let i = 0;

  const isTableRow = line => /^\s*\|?.+\|.+\|?\s*$/.test(line);
  const isTableRule = line => /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(line);
  const cells = line => line.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(x => x.trim());

  while (i < lines.length) {
    let line = lines[i];

    if (/^\s*```/.test(line)) {
      const language = line.replace(/^\s*```/, '').trim();
      const block = [];
      i++;
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i])) block.push(lines[i++]);
      if (i < lines.length) i++;
      const lang = language ? escapeHtml(language) : 'code';
      const raw = block.join('\n');
      out.push('<pre class="code-block"><div class="code-head"><span>' + lang +
        '</span><button type="button" class="copy-code" data-copy-code>Copy code</button></div><code>' +
        escapeHtml(raw) + '</code></pre>');
      continue;
    }

    // Normalize accidental leading backslashes before Markdown headings/rules only.
    line = line.replace(/^\\(?=#{1,6}\s|[-*_]{3,}\s*$)/, '');
    lines[i] = line;

    if (!line.trim()) { i++; continue; }

    if (/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
      out.push('<hr>'); i++; continue;
    }

    const heading = line.match(/^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) {
      const level = Math.min(heading[1].length, 4);
      out.push('<h' + level + '>' + renderInline(heading[2]) + '</h' + level + '>');
      i++; continue;
    }

    if (i + 1 < lines.length && isTableRow(line) && isTableRule(lines[i + 1])) {
      const headers = cells(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && isTableRow(lines[i])) {
        rows.push(cells(lines[i])); i++;
      }
      let html = '<div class="table-wrap"><table><thead><tr>';
      html += headers.map(c => '<th>' + renderInline(c) + '</th>').join('');
      html += '</tr></thead><tbody>';
      rows.forEach(row => {
        html += '<tr>' + headers.map((_, n) => '<td>' + renderInline(row[n] || '') + '</td>').join('') + '</tr>';
      });
      html += '</tbody></table></div>';
      out.push(html);
      continue;
    }

    if (/^\s*>\s?/.test(line)) {
      const quote = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quote.push(lines[i++].replace(/^\s*>\s?/, ''));
      }
      out.push('<blockquote>' + quote.map(renderInline).join('<br>') + '</blockquote>');
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        items.push(lines[i++].replace(/^\s*[-*+]\s+/, ''));
      }
      out.push('<ul>' + items.map(x => '<li>' + renderInline(x) + '</li>').join('') + '</ul>');
      continue;
    }

    if (/^\s*\d+[.)]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        items.push(lines[i++].replace(/^\s*\d+[.)]\s+/, ''));
      }
      out.push('<ol>' + items.map(x => '<li>' + renderInline(x) + '</li>').join('') + '</ol>');
      continue;
    }

    const paragraph = [line.trim()];
    i++;
    while (i < lines.length && lines[i].trim() &&
      !/^\s*```/.test(lines[i]) &&
      !/^\s{0,3}#{1,6}\s/.test(lines[i]) &&
      !/^\s*>\s?/.test(lines[i]) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+[.)]\s+/.test(lines[i]) &&
      !/^\s*([-*_])(?:\s*\1){2,}\s*$/.test(lines[i])) {
      if (i + 1 < lines.length && isTableRow(lines[i]) && isTableRule(lines[i + 1])) break;
      paragraph.push(lines[i].trim()); i++;
    }
    out.push('<p>' + paragraph.map(renderInline).join('<br>') + '</p>');
  }
  return out.join('');
}

messages.addEventListener('click', async event => {
  const button = event.target.closest('[data-copy-code]');
  if (!button) return;
  const code = button.closest('.code-block')?.querySelector('code')?.textContent || '';
  try {
    await navigator.clipboard.writeText(code);
    button.textContent = 'Copied';
    setTimeout(() => button.textContent = 'Copy code', 1400);
  } catch {
    button.textContent = 'Select code to copy';
  }
});

function addMessage(role,text,label) {
  const row = document.createElement('div');
  row.className = 'message ' + role;
  const avatar = document.createElement('div');
  avatar.className = 'avatar';
  avatar.textContent = role === 'user' ? 'You' : '✦';
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  const meta = document.createElement('div');
  meta.className = 'message-meta';
  meta.textContent = label;
  const content = document.createElement('div');
  content.className = 'markdown';
  content.innerHTML = renderMarkdown(text);
  bubble.append(meta,content);
  row.append(avatar,bubble);
  messages.appendChild(row);
  $('chatArea').scrollTop = $('chatArea').scrollHeight;
}

function renderChat() {
  messages.replaceChildren();
  if (!activeChat || activeChat.messages.length === 0) {
    const welcome = document.createElement('div');
    welcome.className = 'welcome';
    welcome.innerHTML = '<div class="welcome-logo">✦</div><h1>What can I help you with?</h1><p>Your local AI team is ready. Choose an agent or let AI Manager decide.</p>';
    messages.appendChild(welcome);
    return;
  }
  activeChat.messages.forEach(m => addMessage(m.role,m.text,m.label));
}

function setMode(mode) {
  currentMode = mode;
  $('modeSelect').value = mode;
  document.querySelectorAll('.agent').forEach(b => {
    b.classList.toggle('active',b.dataset.mode === mode);
  });
}

document.querySelectorAll('.agent').forEach(b => {
  b.addEventListener('click',() => setMode(b.dataset.mode));
});
$('modeSelect').addEventListener('change',e => setMode(e.target.value));
$('toggleSidebar').onclick = () => $('sidebar').classList.toggle('collapsed');
$('newChat').onclick = newChat;

document.querySelectorAll('.suggestion').forEach(b => {
  b.onclick = () => {
    $('prompt').value = b.dataset.prompt;
    $('prompt').focus();
  };
});

async function checkHealth() {
  try {
    const r = await fetch('/health');
    const j = await r.json();
    $('status').textContent = j.ok ? 'Ollama connected' : 'Ollama unavailable';
    $('statusDot').classList.toggle('online',!!j.ok);
  } catch(e) {
    $('status').textContent = 'Server unavailable';
    $('statusDot').classList.remove('online');
  }
}

async function sendMessage() {
  const prompt = $('prompt').value.trim();
  if (!prompt || busy) return;

  if (!activeChat) newChat();
  if (activeChat.messages.length === 0) {
    activeChat.title = prompt.slice(0,42);
    $('currentTitle').textContent = activeChat.title;
  }

  activeChat.messages.push({role:'user',text:prompt,label:'You'});
  addMessage('user',prompt,'You');
  $('prompt').value = '';
  $('prompt').style.height = '44px';
  renderHistory();
  saveChats();

  busy = true;
  $('send').disabled = true;
  $('send').textContent = '…';

  const typing = document.createElement('div');
  typing.className = 'typing';
  typing.textContent = '✦ Your AI agent is working…';
  messages.appendChild(typing);
  $('chatArea').scrollTop = $('chatArea').scrollHeight;

  try {
    const response = await fetch('/chat',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        prompt:prompt,
        mode:currentMode,
        review:$('review').checked ? 'yes' : 'no',
        use_apps:$('useApps').checked ? 'yes' : 'no'
      })
    });
    const data = await response.json();
    typing.remove();
    if (!response.ok) throw new Error(data.error || 'Request failed');

    const taskInfo = data.analysis
      ? ' · ' + (data.analysis.task_type || 'task')
        + (data.analysis.recommended_app ? ' · ' + data.analysis.recommended_app : '')
      : '';
    const label = (data.agent || agentNames[currentMode] || 'AI Manager')
      + ' · ' + (data.model || 'Local model')
      + taskInfo
      + (data.reviewed ? ' · Reviewed' : '');

    activeChat.messages.push({role:'assistant',text:data.answer,label:label});
    addMessage('assistant',data.answer,label);
    saveChats();
  } catch(e) {
    typing.remove();
    const error = 'Error: ' + e.message;
    activeChat.messages.push({role:'assistant',text:error,label:'Local workstation'});
    addMessage('assistant',error,'Local workstation');
    saveChats();
  } finally {
    busy = false;
    $('send').disabled = false;
    $('send').textContent = '↑ Send';
    $('prompt').focus();
  }
}

$('send').onclick = sendMessage;
$('prompt').addEventListener('keydown',e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});
$('prompt').addEventListener('input',e => {
  e.target.style.height = '44px';
  e.target.style.height = Math.min(e.target.scrollHeight,180) + 'px';
});

try {
  chats = JSON.parse(localStorage.getItem('ai-manager-2-chats') || '[]');
} catch(e) { chats = []; }

if (chats.length) {
  activeChat = chats[0];
  renderChat();
  $('currentTitle').textContent = activeChat.title;
} else {
  newChat();
}
renderHistory();
checkHealth();
setInterval(checkHealth,15000);
</script>
</body>
</html>"""

def ollama_chat(model, system, user, temperature=0.3, json_mode=False):
    payload = {"model": model, "stream": False, "messages": [
        {"role": "system", "content": system}, {"role": "user", "content": user}],
        "think": False, "keep_alive": "10m",
        "options": {"temperature": temperature}}
    if json_mode:
        payload["format"] = "json"
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as response:
        data = json.loads(response.read().decode())
    return data.get("message", {}).get("content", "").strip()

def _has(p, words):
    return any(re.search(r"\b" + re.escape(w) + r"\b", p) for w in words)

def choose_agent(prompt):
    p = prompt.lower()
    if _has(p, ["python", "javascript", "typescript", "html", "css", "code", "bug", "debug",
                "website", "app", "program", "script code", "function", "java", "rust", "sql query"]):
        return "coder"
    if _has(p, ["excel", "sql", "dataset", "data analysis", "pivot", "spreadsheet", "csv", "statistics"]):
        return "data"
    if _has(p, ["research", "compare sources", "investigate", "study topic"]):
        return "research"
    if _has(p, ["document", "summarize this", "analyze this text", "review this file"]):
        return "documents"
    return "writer"

class Handler(BaseHTTPRequestHandler):

    def send_json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]

        if path == "/health":
            try:
                req = urllib.request.Request(OLLAMA_URL + "/api/tags")
                with urllib.request.urlopen(req, timeout=5) as r:
                    data = json.loads(r.read().decode("utf-8"))

                self.send_json(200, {
                    "ok": True,
                    "models": [m["name"] for m in data.get("models", [])]
                })
            except Exception as e:
                self.send_json(200, {
                    "ok": False,
                    "error": str(e)
                })

        elif path == "/" or path == "/index.html":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        elif path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()

        else:
            self.send_error(404)

    def run_app_plan(self, plan, prompt, analysis):
        """Run an app task (create/edit a file and open ONE app) and send the reply."""
        result = app_actions.run_app_task(plan, prompt, ollama_chat, GENERAL_MODEL, CODER_MODEL)
        return self.send_json(200, {
            "ok": True,
            "agent": result["app"] + " Agent",
            "model": result["model"],
            "answer": result["message"],
            "reviewed": False,
            "analysis": analysis,
            "clarification_required": False,
            "app_action": {"app": result["app"], "path": result["path"], "opened": result["opened"]}
        })

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/chat":
            return self.send_json(404, {"error": "Endpoint not found"})

        try:
            length = int(self.headers.get("Content-Length", 0))

            if length <= 0 or length > 1000000:
                return self.send_json(400, {"error": "Invalid request size"})

            request_data = json.loads(
                self.rfile.read(length).decode("utf-8")
            )

            prompt = request_data.get("prompt", "").strip()
            mode = request_data.get("mode", "auto")
            review = request_data.get("review", "yes")
            use_apps = str(request_data.get("use_apps", "yes")).lower() in ("yes", "true", "1", "on")

            if not prompt:
                return self.send_json(400, {"error": "Please enter a task"})
            auto_mode = (mode == "auto")

            analysis = None
            if mode == "auto":
                if run_analyzer is not None:
                    try:
                        candidate = run_analyzer(prompt)
                        if valid_analysis(candidate):
                            analysis = candidate
                    except Exception as analyzer_error:
                        print(f"Task Analyzer unavailable; using fallback router: {analyzer_error}")

                # Creating a new file or editing a COPY is safe, so skip the risk/clarification
                # block for app tasks unless the prompt asks for something destructive.
                plan = app_actions.choose_app(prompt, analysis) if use_apps else None
                destructive = re.search(
                    r"\b(overwrite|erase|wipe|format (the )?(drive|disk)|rm -rf|"
                    r"delete (the |all |my |every )?(files?|folders?|drives?|documents?))\b", prompt.lower())
                safe_app_task = plan is not None and not destructive

                if analysis is not None:
                    if safe_app_task:
                        analysis["needs_clarification"] = False
                    if analysis.get("risk_level", "").lower() == "high" and not analysis["needs_clarification"] and not safe_app_task:
                        analysis["needs_clarification"] = True
                        analysis["clarification_question"] = (
                            "This request may cause a significant or irreversible change. "
                            "Please specify the exact target and scope before proceeding."
                        )

                    if analysis["needs_clarification"]:
                        question = analysis.get("clarification_question") or (
                            "Please provide the missing details so I can plan this safely."
                        )
                        self.send_json(200, {
                            "ok": True,
                            "agent": "Task Analyzer",
                            "model": "Task Analyzer",
                            "answer": question,
                            "reviewed": False,
                            "analysis": analysis,
                            "clarification_required": True
                        })
                        return

                    mode = route_analyzed_task(prompt, analysis)
                else:
                    mode = choose_agent(prompt)

                if plan:
                    return self.run_app_plan(plan, prompt, analysis)

            # Manual agent selected: app actions still apply when "Use apps" is ticked
            # and the prompt clearly names an app (for example "...in Word").
            if not auto_mode and use_apps and mode in AGENTS and mode != "reviewer":
                manual_plan = app_actions.choose_app(prompt, {})
                if manual_plan:
                    return self.run_app_plan(manual_plan, prompt, None)

            if mode not in AGENTS or mode == "reviewer":
                return self.send_json(400, {"error": "Invalid agent mode"})

            agent_name, model, instructions = AGENTS[mode]
            if analysis is not None:
                instructions += capability_limits(analysis.get("task_type", ""))

            answer = ollama_chat(
                model,
                instructions,
                prompt,
                temperature=0.25
            )

            reviewed = False

            if str(review).lower() in ("yes", "true", "1", "on"):
                reviewer_name, reviewer_model, reviewer_instructions = AGENTS["reviewer"]
                review_input = (
                    "USER'S ORIGINAL REQUEST:\n"
                    + prompt
                    + "\n\nDRAFT ANSWER TO REVIEW:\n"
                    + answer
                    + "\n\nReturn the final improved answer only. "
                      "If the draft appropriately asks for clarification, preserve that question."
                )
                answer = ollama_chat(
                    reviewer_model,
                    reviewer_instructions,
                    review_input,
                    temperature=0.1
                )
                reviewed = True

            self.send_json(200, {
                "ok": True,
                "agent": agent_name,
                "model": model,
                "answer": answer,
                "reviewed": reviewed,
                "analysis": analysis,
                "clarification_required": False
            })

        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            self.send_json(503, {
                "error": f"Could not reach Ollama at {OLLAMA_URL}. Check that Ollama is running. Details: {reason}"
            })
        except json.JSONDecodeError:
            self.send_json(400, {"error": "The request body must contain valid JSON."})
        except Exception as e:
            self.send_json(500, {
                "error": f"AI Manager could not complete the request: {e}"
            })

    def log_message(self, fmt, *args):
        print(fmt % args)
if __name__=="__main__":
    print(f"AI Manager 2: http://127.0.0.1:{PORT}")
    print(f"Ollama endpoint: {OLLAMA_URL}")
    ThreadingHTTPServer((HOST,PORT),Handler).serve_forever()
