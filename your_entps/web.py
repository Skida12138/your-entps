from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import parse_qs, urlparse

from your_entps.config import AppConfig, RoleConfig, load_config
from your_entps.engine import DebateEngine, DebateSession
from your_entps.export import export_session
from your_entps.llm import LLMClient, make_llm_client
from your_entps.memory import MemoryStore
from your_entps.tavily import TavilySearchClient


SESSIONS: dict[str, DebateSession] = {}
MAX_RESUME_BYTES = 2 * 1024 * 1024


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="your-entps-web", description="你的ENTP们网页版")
    parser.add_argument("--config", default="config.json", help="配置文件路径")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)

    config = load_config(args.config)
    engine = _make_engine(config)
    handler = _handler(config, engine)
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"你的ENTP们 Web 已启动：http://{args.host}:{args.port}")
    server.serve_forever()
    return 0


def _make_engine(config: AppConfig) -> DebateEngine:
    return DebateEngine(
        soul_path=config.soul_path,
        user_profile_path=config.user_profile_path,
        memory=MemoryStore(config.memory_path),
        llm=make_llm_client(
            api_key=config.api_key,
            base_url=config.base_url,
            model=config.model,
            temperature=config.temperature,
            thinking=config.thinking,
        ),
        tavily=TavilySearchClient(
            api_key=config.tavily_api_key,
            base_url=config.tavily_base_url,
            max_results=config.tavily_max_results,
        ),
        recent_rounds=config.recent_rounds,
    )


def _handler(config: AppConfig, engine: DebateEngine):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/debate"}:
                self._send_html(INDEX_HTML)
                return
            if parsed.path == "/api/config":
                self._send_json(
                    {
                        "model": config.model,
                        "recent_rounds": config.recent_rounds,
                        "user_profile_path": str(config.user_profile_path) if config.user_profile_path else None,
                        "thinking": config.thinking,
                        "tavily_enabled": bool(config.tavily_api_key),
                    }
                )
                return
            if parsed.path.startswith("/api/sessions/"):
                session = self._session_from_path(parsed.path)
                if not session:
                    self._send_error(HTTPStatus.NOT_FOUND, "会话不存在")
                    return
                if not parsed.path.endswith("/memory"):
                    self._send_json({"session": session.to_dict()})
                    return
                query = parse_qs(parsed.query)
                role_id = (query.get("role_id") or [""])[0]
                q = (query.get("q") or [""])[0]
                memos = engine.search_memos(session, role_id, q)
                self._send_json({"memos": [memo.__dict__ for memo in memos]})
                return
            self._send_error(HTTPStatus.NOT_FOUND, "Not found")

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            try:
                if parsed.path == "/api/profile/import":
                    filename, content = self._read_resume_upload()
                    path = update_user_profile_from_resume(config, engine.llm, filename, content)
                    self._send_json({"path": str(path)})
                    return

                body = self._read_json()
                if parsed.path == "/api/sessions":
                    session = engine.create_session(
                        title=str(body.get("title") or "重大决策辩论"),
                        background=str(body["background"]),
                        roles=[RoleConfig(**item) for item in list(body["roles"])],
                        initial_reasons={str(k): str(v) for k, v in dict(body["initial_reasons"]).items()},
                    )
                    SESSIONS[session.id] = session
                    self._send_json({"session": session.to_dict()})
                    return

                session = self._session_from_path(parsed.path)
                if not session:
                    self._send_error(HTTPStatus.NOT_FOUND, "会话不存在")
                    return

                if parsed.path.endswith("/turn"):
                    item = engine.next_turn(session)
                    self._send_json({"turn": item, "session": session.to_dict()})
                    return
                if parsed.path.endswith("/answer"):
                    engine.answer_pending_question(session, str(body.get("content", "")))
                    item = engine.next_turn(session)
                    self._send_json({"turn": item, "session": session.to_dict()})
                    return
                if parsed.path.endswith("/supplement"):
                    engine.add_user_supplement(session, str(body.get("content", "")))
                    self._send_json({"session": session.to_dict()})
                    return
                if parsed.path.endswith("/memo"):
                    memo_id = engine.add_memo(
                        session,
                        str(body["role_id"]),
                        str(body["content"]),
                        kind=str(body.get("kind") or "manual"),
                    )
                    self._send_json({"memo_id": memo_id})
                    return
                if parsed.path.endswith("/export"):
                    fmt = str(body.get("format") or "md")
                    path = export_session(session, config.export_dir, fmt=fmt)
                    self._send_json({"path": str(path)})
                    return
            except Exception as exc:
                self._send_error(HTTPStatus.BAD_REQUEST, str(exc))
                return
            self._send_error(HTTPStatus.NOT_FOUND, "Not found")

        def log_message(self, fmt: str, *args) -> None:
            print(f"[web] {self.address_string()} - {fmt % args}")

        def _session_from_path(self, path: str) -> DebateSession | None:
            parts = [part for part in path.split("/") if part]
            if len(parts) < 3 or parts[0] != "api" or parts[1] != "sessions":
                return None
            return SESSIONS.get(parts[2])

        def _read_json(self) -> dict[str, object]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw or "{}")

        def _read_resume_upload(self) -> tuple[str, str]:
            content_type = self.headers.get("Content-Type", "")
            if "multipart/form-data" not in content_type:
                raise ValueError("请使用 multipart/form-data 上传简历文件。")
            boundary = _multipart_boundary(content_type)
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                raise ValueError("上传文件为空。")
            if length > MAX_RESUME_BYTES:
                raise ValueError("简历文件不能超过 2MB。")
            raw = self.rfile.read(length)
            return _extract_resume_part(raw, boundary)

        def _send_json(self, data: dict[str, object]) -> None:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_html(self, html: str) -> None:
            payload = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_error(self, status: HTTPStatus, message: str) -> None:
            payload = json.dumps({"error": message}, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    return Handler


def update_user_profile_from_resume(
    config: AppConfig,
    llm: LLMClient,
    filename: str,
    resume_text: str,
):
    if not config.user_profile_path:
        raise ValueError("请先在配置文件中设置 user_profile_path，才能覆盖用户过往履历。")
    text = resume_text.strip()
    if not text:
        raise ValueError("简历文件内容为空。")
    markdown = llm.chat(
        [
            {
                "role": "system",
                "content": (
                    "你是一个简历信息整理助手。请把用户上传的简历文件整理成清晰、准确、可长期复用的 Markdown。"
                    "只保留文件中能够支持的事实，不要编造，不要评价，不要输出寒暄。"
                ),
            },
            {
                "role": "user",
                "content": (
                    f"文件名：{filename}\n\n"
                    "请将下面这份简历整理为 Markdown，适合放入人生重大决策 agent 的“用户过往履历”文件。"
                    "建议包含：基本定位、教育经历、工作经历、项目经历、技能、偏好/约束、可迁移优势。"
                    "如果某项信息原文没有，就省略，不要写“未提及”。\n\n"
                    "```resume\n"
                    f"{text}\n"
                    "```"
                ),
            },
        ]
    )
    markdown = _strip_outer_markdown_fence(markdown).strip()
    if not markdown:
        raise ValueError("模型没有生成可写入的 Markdown。")
    config.user_profile_path.parent.mkdir(parents=True, exist_ok=True)
    config.user_profile_path.write_text(markdown + "\n", encoding="utf-8")
    return config.user_profile_path


def _multipart_boundary(content_type: str) -> bytes:
    for item in content_type.split(";"):
        item = item.strip()
        if item.startswith("boundary="):
            value = item.removeprefix("boundary=").strip('"')
            if value:
                return value.encode("utf-8")
    raise ValueError("上传请求缺少 multipart boundary。")


def _extract_resume_part(raw: bytes, boundary: bytes) -> tuple[str, str]:
    marker = b"--" + boundary
    for part in raw.split(marker):
        part = part.removeprefix(b"\r\n")
        if part.startswith(b"--"):
            continue
        part = part.removesuffix(b"\r\n")
        if not part or b"\r\n\r\n" not in part:
            continue
        header_blob, body = part.split(b"\r\n\r\n", 1)
        headers = header_blob.decode("utf-8", errors="replace")
        if 'name="resume"' not in headers:
            continue
        filename = _multipart_filename(headers) or "resume.txt"
        return filename, _decode_resume_bytes(body)
    raise ValueError("没有找到名为 resume 的上传文件。")


def _multipart_filename(headers: str) -> str | None:
    for piece in headers.replace("\r\n", ";").split(";"):
        piece = piece.strip()
        if piece.startswith("filename="):
            return piece.removeprefix("filename=").strip('"') or None
    return None


def _decode_resume_bytes(data: bytes) -> str:
    if not data:
        raise ValueError("上传文件为空。")
    if b"\x00" in data:
        raise ValueError("暂不支持二进制简历文件，请上传 txt、md 或可直接读取的文本文件。")
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    raise ValueError("无法识别简历文件编码，请上传 UTF-8 或 GBK 文本文件。")


def _strip_outer_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```") or not stripped.endswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 3 and lines[0].startswith("```") and lines[-1] == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped


INDEX_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>你的ENTP们</title>
  <style>
    :root { color-scheme: light; --ink:#1f2328; --muted:#667085; --line:#d0d7de; --bg:#f7f8fa; --panel:#ffffff; --accent:#0f766e; --warn:#b42318; }
    * { box-sizing: border-box; }
    body { margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: var(--ink); background: var(--bg); }
    header { padding: 28px 20px 18px; border-bottom: 1px solid var(--line); background: #fff; }
    nav { margin-top: 14px; display: flex; gap: 10px; }
    nav a { color: var(--accent); text-decoration: none; font-weight: 650; }
    main { max-width: 1160px; margin: 0 auto; padding: 20px; }
    h1 { margin: 0 0 8px; font-size: 30px; }
    h2 { margin: 0 0 12px; font-size: 18px; }
    h3 { margin: 0 0 8px; font-size: 16px; }
    p { color: var(--muted); line-height: 1.6; }
    section { background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 16px; }
    label { display: block; margin: 12px 0 6px; font-weight: 650; }
    input, textarea, select { width: 100%; border: 1px solid var(--line); border-radius: 8px; padding: 10px; font: inherit; background: #fff; }
    textarea { min-height: 92px; resize: vertical; }
    button { border: 1px solid var(--accent); background: var(--accent); color: white; border-radius: 8px; padding: 10px 12px; font: inherit; cursor: pointer; }
    button.secondary { color: var(--accent); background: #fff; }
    button:disabled { opacity: .55; cursor: not-allowed; }
    .row { display: flex; gap: 8px; margin-top: 12px; }
    .row > * { flex: 1; }
    .topbar { display: flex; align-items: center; gap: 10px; margin-top: 12px; }
    .topbar h2 { flex: 1; margin: 0; }
    .topbar button { flex: 0 0 auto; padding: 8px 10px; font-size: 14px; }
    .page[hidden] { display: none; }
    .page-narrow { max-width: 760px; margin: 0 auto; }
    .form-block { border-top: 1px solid var(--line); padding-top: 16px; margin-top: 16px; }
    .block-note { margin: 0 0 8px; }
    .role-editor { border: 1px solid var(--line); border-radius: 8px; padding: 12px; margin-top: 12px; background: #fbfcfd; }
    .form-actions { display: flex; gap: 8px; margin-top: 16px; }
    .debate-layout { display: block; }
    .debate-toolbar { display: contents; }
    .chat { min-height: 420px; max-height: min(680px, calc(100vh - 520px)); overflow-y: auto; display: flex; flex-direction: column; gap: 12px; padding-right: 4px; scroll-behavior: smooth; }
    .composer { border-top: 1px solid var(--line); margin-top: 14px; padding-top: 14px; position: relative; }
    .composer textarea { min-height: 92px; padding-right: 112px; }
    .primary-action { position: absolute; right: 10px; bottom: 10px; width: auto; font-size: 13px; padding: 7px 10px; }
    .bubble { border: 1px solid var(--line); border-radius: 8px; padding: 12px; background: #fff; line-height: 1.65; }
    .bubble.user { border-color: #9ca3af; background: #f3f4f6; }
    .markdown > *:first-child { margin-top: 0; }
    .markdown > *:last-child { margin-bottom: 0; }
    .markdown h1, .markdown h2, .markdown h3 { margin: 10px 0 6px; line-height: 1.35; }
    .markdown h1 { font-size: 20px; }
    .markdown h2 { font-size: 18px; }
    .markdown h3 { font-size: 16px; }
    .markdown p { margin: 8px 0; color: var(--ink); }
    .markdown ul, .markdown ol { margin: 8px 0; padding-left: 22px; }
    .markdown li { margin: 4px 0; }
    .markdown blockquote { margin: 8px 0; padding-left: 12px; border-left: 3px solid var(--line); color: var(--muted); }
    .markdown pre { margin: 8px 0; overflow-x: auto; padding: 10px; border-radius: 8px; background: #f6f8fa; border: 1px solid var(--line); }
    .markdown code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.92em; background: #f6f8fa; border-radius: 6px; padding: 1px 4px; }
    .markdown pre code { padding: 0; background: transparent; }
    .meta { color: var(--muted); font-size: 13px; margin-bottom: 6px; }
    .session-status { margin: 4px 0; font-size: 12px; }
    .error { color: var(--warn); min-height: 16px; margin: 4px 0; font-size: 12px; }
    .floating-upload { position: fixed; right: 22px; bottom: 22px; height: 56px; min-width: 132px; border-radius: 28px; box-shadow: 0 10px 28px rgba(15, 118, 110, .24); z-index: 20; display: inline-flex; align-items: center; justify-content: center; gap: 8px; font-weight: 700; }
    .floating-upload[hidden] { display: none; }
    .floating-upload span { font-size: 24px; line-height: 1; }
    .hidden-file { display: none; }
    @media (max-width: 860px) { .debate-layout { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
  <header>
    <h1>你的ENTP们</h1>
    <p>把重大选择交给几位坚定、会互怼但讲证据的思考伙伴轮流拆解。</p>
  </header>
  <main>
    <section id="createPage" class="page page-narrow">
      <h2>创建辩论</h2>
      <div class="form-block">
        <h3>辩题</h3>
        <p class="block-note">先写清楚你真正要做的选择，以及足以让选手理解局面的背景。</p>
        <label>标题</label>
        <input id="title" value="重大决策辩论">
        <label>背景</label>
        <textarea id="background" placeholder="我现在面对的选择是……"></textarea>
      </div>
      <div class="form-block">
        <h3>选手配置</h3>
        <p class="block-note">每位选手代表一个方向，并会坚定地替这个方向争取胜利。</p>
        <div id="roles"></div>
        <div class="form-actions">
          <button id="addRole" class="secondary">增加方向</button>
          <button id="create">开始辩论!</button>
        </div>
      </div>
      <p id="status"></p>
      <p class="error" id="createError"></p>
    </section>
    <section id="debatePage" class="page" hidden>
      <div class="topbar">
        <h2 id="debateTitle">辩论内容</h2>
        <button id="newDebate" class="secondary">新建辩论</button>
        <button id="exportMd" class="secondary">导出 Markdown</button>
        <button id="exportJson" class="secondary">导出 JSON</button>
      </div>
      <p id="debateStatus" class="session-status"></p>
      <p class="error" id="debateError"></p>
      <div class="debate-layout">
        <section>
          <div id="chat" class="chat"></div>
          <div class="composer">
            <label>补充信息 / 问题回答</label>
            <textarea id="supplement" placeholder="刚想到一个关键背景，或回答当前角色的问题……"></textarea>
            <button id="debateAction" class="primary-action">下一位发言</button>
          </div>
        </section>
      </div>
    </section>
  </main>
  <input id="resumeFile" class="hidden-file" type="file" accept=".txt,.md,.markdown,.csv,.json,.rtf">
  <button id="resumeUpload" class="floating-upload" type="button"><span>+</span>导入简历</button>
  <script>
    let config = null;
    let session = null;
    let roleCounter = 0;
    const params = new URLSearchParams(location.search);

    const $ = id => document.getElementById(id);
    const api = async (url, options = {}) => {
      const res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...options });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "请求失败");
      return data;
    };
    const post = (url, body) => api(url, { method: "POST", body: JSON.stringify(body) });
    const setCreateError = err => $("createError").textContent = err ? String(err.message || err) : "";
    const setDebateError = err => $("debateError").textContent = err ? String(err.message || err) : "";

    async function init() {
      config = await api("/api/config");
      $("status").textContent = `模型：${config.model}，最近上下文轮数：${config.recent_rounds}`;
      if (location.pathname.startsWith("/debate")) {
        showDebatePage();
        await loadSession();
      } else {
        showCreatePage();
        addRole("稳健主义辩手", "选择更稳、更可预期的方向");
        addRole("冒险主义辩手", "选择更大胆、更有上升空间的方向");
      }
    }

    function showCreatePage() {
      $("createPage").hidden = false;
      $("debatePage").hidden = true;
      $("resumeUpload").hidden = false;
    }

    function showDebatePage() {
      $("createPage").hidden = true;
      $("debatePage").hidden = false;
      $("resumeUpload").hidden = true;
    }

    async function loadSession() {
      const id = params.get("session");
      if (!id) {
        setDebateError("缺少 session 参数，请先创建辩论。");
        return;
      }
      const data = await api(`/api/sessions/${encodeURIComponent(id)}`);
      session = data.session;
      render();
    }

    function addRole(title = "", direction = "") {
      roleCounter += 1;
      const id = `role_${roleCounter}`;
      const node = document.createElement("div");
      node.className = "role-editor";
      node.innerHTML = `
        <label>角色标题</label>
        <input data-role-title value="${escapeAttr(title)}" placeholder="例如 稳健主义辩手">
        <label>支持方向</label>
        <textarea data-role-direction placeholder="例如 留在当前城市继续深耕">${escapeHtml(direction)}</textarea>
        <label>初始理由</label>
        <textarea data-role-reason placeholder="这个方向最初打动我的理由……"></textarea>
        <input type="hidden" data-role-id value="${id}">
        <button type="button" class="secondary" data-remove-role>删除这个方向</button>
      `;
      node.querySelector("[data-remove-role]").onclick = () => {
        node.remove();
        refreshMemoRoles();
      };
      $("roles").appendChild(node);
      refreshMemoRoles();
    }

    function collectRoles() {
      const roles = [];
      const initial_reasons = {};
      document.querySelectorAll(".role-editor").forEach((node, index) => {
        const id = node.querySelector("[data-role-id]").value || `role_${index + 1}`;
        const title = node.querySelector("[data-role-title]").value.trim();
        const direction = node.querySelector("[data-role-direction]").value.trim();
        const reason = node.querySelector("[data-role-reason]").value.trim();
        if (title || direction || reason) {
          roles.push({ id, title, direction });
          initial_reasons[id] = reason;
        }
      });
      return { roles, initial_reasons };
    }

    function refreshMemoRoles() {
      const roles = session ? session.roles : collectRoles().roles;
      if ($("memoRole")) {
        $("memoRole").innerHTML = roles.map(role => `<option value="${escapeAttr(role.id)}">${escapeHtml(role.title || role.id)}</option>`).join("");
      }
    }

    function render() {
      if (!session) return;
      $("debateTitle").textContent = session.title;
      $("debateStatus").textContent = `会话：${session.id}`;
      refreshMemoRoles();
      $("chat").innerHTML = session.timeline.map(item => {
        if (item.type === "user") return bubble("用户补充", item.content, true);
        if (item.type === "user_answer") return bubble("用户回答", item.content, true);
        if (item.type === "tool_request") return bubble(`${item.role_title} 调用 ask_user`, item.content, false);
        return bubble(`${item.role_title}｜${item.direction}`, item.content, false);
      }).join("");
      $("chat").scrollTop = $("chat").scrollHeight;
      updateDebateAction();
    }

    function updateDebateAction() {
      if (!$("debateAction")) return;
      const hasInput = Boolean($("supplement").value.trim());
      const isAnswering = Boolean(session && session.pending_question && session.pending_question.answered !== "true");
      if (isAnswering) $("debateAction").textContent = "回答问题";
      else if (hasInput) $("debateAction").textContent = "追加补充";
      else $("debateAction").textContent = "下一位发言";
    }

    function bubble(meta, content, isUser) {
      return `<div class="bubble${isUser ? " user" : ""}"><div class="meta">${escapeHtml(meta)}</div><div class="markdown">${renderMarkdown(content)}</div></div>`;
    }

    function escapeHtml(text) {
      return String(text).replace(/[&<>"']/g, ch => ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[ch]));
    }
    function escapeAttr(text) {
      return escapeHtml(text);
    }

    function renderMarkdown(text) {
      const lines = String(text || "").replace(/\r\n/g, "\n").split("\n");
      const html = [];
      let paragraph = [];
      let listType = null;
      let inCode = false;
      let codeLines = [];

      const flushParagraph = () => {
        if (!paragraph.length) return;
        html.push(`<p>${inlineMarkdown(paragraph.join("\n")).replace(/\n/g, "<br>")}</p>`);
        paragraph = [];
      };
      const flushList = () => {
        if (!listType) return;
        html.push(`</${listType}>`);
        listType = null;
      };

      for (const rawLine of lines) {
        const line = rawLine;
        const trimmed = line.trim();
        if (trimmed.startsWith("```")) {
          if (inCode) {
            html.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
            codeLines = [];
            inCode = false;
          } else {
            flushParagraph();
            flushList();
            inCode = true;
          }
          continue;
        }
        if (inCode) {
          codeLines.push(line);
          continue;
        }
        if (!trimmed) {
          flushParagraph();
          flushList();
          continue;
        }
        const heading = /^(#{1,3})\s+(.+)$/.exec(trimmed);
        if (heading) {
          flushParagraph();
          flushList();
          const level = heading[1].length;
          html.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
          continue;
        }
        const unordered = /^[-*]\s+(.+)$/.exec(trimmed);
        const ordered = /^\d+\.\s+(.+)$/.exec(trimmed);
        if (unordered || ordered) {
          flushParagraph();
          const nextType = unordered ? "ul" : "ol";
          if (listType && listType !== nextType) flushList();
          if (!listType) {
            listType = nextType;
            html.push(`<${listType}>`);
          }
          html.push(`<li>${inlineMarkdown((unordered || ordered)[1])}</li>`);
          continue;
        }
        if (trimmed.startsWith("> ")) {
          flushParagraph();
          flushList();
          html.push(`<blockquote>${inlineMarkdown(trimmed.slice(2))}</blockquote>`);
          continue;
        }
        paragraph.push(trimmed);
      }
      if (inCode) html.push(`<pre><code>${escapeHtml(codeLines.join("\n"))}</code></pre>`);
      flushParagraph();
      flushList();
      return html.join("");
    }

    function inlineMarkdown(text) {
      return escapeHtml(text)
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/\*([^*]+)\*/g, "<em>$1</em>");
    }

    $("addRole").onclick = () => addRole();
    $("resumeUpload").onclick = () => $("resumeFile").click();
    $("resumeFile").onchange = async () => {
      const file = $("resumeFile").files[0];
      if (!file) return;
      const form = new FormData();
      form.append("resume", file);
      $("resumeUpload").disabled = true;
      setCreateError("");
      setDebateError("");
      const targetStatus = location.pathname.startsWith("/debate") ? $("debateStatus") : $("status");
      targetStatus.textContent = "正在把简历整理成 Markdown……";
      try {
        const res = await fetch("/api/profile/import", { method: "POST", body: form });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "简历导入失败");
        targetStatus.textContent = `已覆盖用户过往履历：${data.path}`;
      } catch (err) {
        if (location.pathname.startsWith("/debate")) setDebateError(err);
        else setCreateError(err);
        targetStatus.textContent = config ? `模型：${config.model}，最近上下文轮数：${config.recent_rounds}` : "";
      }
      $("resumeUpload").disabled = false;
      $("resumeFile").value = "";
    };
    $("create").onclick = async () => {
      setCreateError("");
      const { roles, initial_reasons } = collectRoles();
      try {
        const data = await post("/api/sessions", { title: $("title").value, background: $("background").value, roles, initial_reasons });
        session = data.session;
        location.href = `/debate?session=${encodeURIComponent(session.id)}`;
      } catch (err) { setCreateError(err); }
    };
    $("newDebate").onclick = () => { location.href = "/"; };
    $("supplement").oninput = updateDebateAction;
    $("debateAction").onclick = async () => {
      if (!session) return setDebateError("请先创建会话");
      setDebateError("");
      $("debateAction").disabled = true;
      try {
        const content = $("supplement").value;
        const isAnswering = session.pending_question && session.pending_question.answered !== "true";
        if (isAnswering) {
          if (!content.trim()) throw new Error("回答不能为空。");
          const pendingQuestion = session.pending_question;
          $("supplement").value = "";
          session.timeline.push({
            type: "user_answer",
            role_id: pendingQuestion.role_id,
            question: pendingQuestion.question,
            content,
          });
          session.pending_question = { ...pendingQuestion, answered: "true" };
          render();
          const data = await post(`/api/sessions/${session.id}/answer`, { content });
          session = data.session;
          render();
        } else if (content.trim()) {
          const data = await post(`/api/sessions/${session.id}/supplement`, { content });
          session = data.session;
          $("supplement").value = "";
          render();
        } else {
          const data = await post(`/api/sessions/${session.id}/turn`, {});
          session = data.session;
          render();
        }
      } catch (err) { setDebateError(err); }
      $("debateAction").disabled = false;
      updateDebateAction();
    };
    if ($("addMemo")) $("addMemo").onclick = async () => {
      if (!session) return setDebateError("请先创建会话");
      try {
        const data = await post(`/api/sessions/${session.id}/memo`, { role_id: $("memoRole").value, content: $("memoText").value });
        $("memoText").value = `已写入备忘 #${data.memo_id}`;
      } catch (err) { setDebateError(err); }
    };
    if ($("searchMemo")) $("searchMemo").onclick = async () => {
      if (!session) return setDebateError("请先创建会话");
      try {
        const data = await api(`/api/sessions/${session.id}/memory?role_id=${encodeURIComponent($("memoRole").value)}&q=${encodeURIComponent($("memoText").value)}`);
        $("memoText").value = data.memos.map(m => `#${m.id} [${m.kind}] ${m.content}`).join("\n\n") || "没有查到相关备忘。";
      } catch (err) { setDebateError(err); }
    };
    $("exportMd").onclick = async () => exportAs("md");
    $("exportJson").onclick = async () => exportAs("json");
    async function exportAs(format) {
      if (!session) return setDebateError("请先创建会话");
      try {
        const data = await post(`/api/sessions/${session.id}/export`, { format });
        $("status").textContent = `已导出：${data.path}`;
        $("debateStatus").textContent = `已导出：${data.path}`;
      } catch (err) { setDebateError(err); }
    }
    init().catch(err => {
      if (location.pathname.startsWith("/debate")) setDebateError(err);
      else setCreateError(err);
    });
  </script>
</body>
</html>
"""


if __name__ == "__main__":
    raise SystemExit(main())
