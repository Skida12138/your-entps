from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import uuid

from your_entps.config import RoleConfig
from your_entps.llm import ChatResult, LLMClient, Message
from your_entps.memory import Memo, MemoryStore
from your_entps.tavily import TavilySearchClient


@dataclass
class DebateSession:
    id: str
    title: str
    background: str
    roles: list[RoleConfig]
    initial_reasons: dict[str, str]
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    next_role_index: int = 0
    timeline: list[dict[str, str]] = field(default_factory=list)
    pending_question: dict[str, str] | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "background": self.background,
            "roles": [role.__dict__ for role in self.roles],
            "initial_reasons": self.initial_reasons,
            "created_at": self.created_at,
            "next_role_index": self.next_role_index,
            "timeline": self.timeline,
            "pending_question": self.pending_question,
        }


class DebateEngine:
    def __init__(
        self,
        soul_path: str | Path,
        user_profile_path: str | Path | None,
        memory: MemoryStore,
        llm: LLMClient,
        tavily: TavilySearchClient | None = None,
        recent_rounds: int = 2,
    ):
        self.soul_path = Path(soul_path)
        self.user_profile_path = Path(user_profile_path) if user_profile_path else None
        self.memory = memory
        self.llm = llm
        self.tavily = tavily
        self.recent_rounds = max(1, recent_rounds)

    def create_session(
        self,
        background: str,
        roles: list[RoleConfig],
        initial_reasons: dict[str, str],
        title: str = "重大决策辩论",
    ) -> DebateSession:
        self._validate_roles(roles)
        missing = [role.id for role in roles if role.id not in initial_reasons]
        if missing:
            raise ValueError(f"缺少这些角色的初始理由: {', '.join(missing)}")
        session = DebateSession(
            id=str(uuid.uuid4()),
            title=title.strip() or "重大决策辩论",
            background=background.strip(),
            roles=roles,
            initial_reasons={key: value.strip() for key, value in initial_reasons.items()},
        )
        for role in roles:
            self.memory.add(
                session.id,
                role.id,
                "initial_reason",
                f"我支持的方向是：{role.direction}\n初始理由：{session.initial_reasons[role.id]}",
            )
        return session

    def add_user_supplement(self, session: DebateSession, content: str) -> None:
        content = content.strip()
        if not content:
            return
        session.timeline.append({"type": "user", "content": content})
        for role in session.roles:
            self.memory.add(session.id, role.id, "user_supplement", content)

    def answer_pending_question(self, session: DebateSession, answer: str) -> None:
        if not session.pending_question:
            raise ValueError("当前没有等待回答的问题。")
        answer = answer.strip()
        if not answer:
            raise ValueError("回答不能为空。")
        role_id = session.pending_question["role_id"]
        session.timeline.append(
            {
                "type": "user_answer",
                "role_id": role_id,
                "question": session.pending_question["question"],
                "content": answer,
            }
        )
        session.pending_question["answered"] = "true"
        self.memory.add(session.id, role_id, "user_answer", answer)
        for role in session.roles:
            if role.id != role_id:
                self.memory.add(session.id, role.id, "user_answer_to_other_role", answer)

    def add_memo(self, session: DebateSession, role_id: str, content: str, kind: str = "manual") -> int:
        self._require_role(session, role_id)
        return self.memory.add(session.id, role_id, kind, content)

    def search_memos(self, session: DebateSession, role_id: str, query: str, limit: int = 8) -> list[Memo]:
        self._require_role(session, role_id)
        return self.memory.search(session.id, role_id, query, limit=limit)

    def next_turn(self, session: DebateSession) -> dict[str, str]:
        if session.pending_question and session.pending_question.get("answered") != "true":
            raise ValueError("当前角色正在等待用户回答 ask_user 问题。")
        role_index = self._active_role_index(session)
        role = session.roles[role_index]
        continuing_after_answer = bool(
            session.pending_question and session.pending_question.get("answered") == "true"
        )
        messages = self._build_messages(session, role, continuing_after_answer=continuing_after_answer)
        tools = None if continuing_after_answer else self._available_tools()
        result = self._run_model_with_tools(session, role, role_index, messages, tools)
        if isinstance(result, dict):
            return result

        content = result.content
        item = {
            "type": "assistant",
            "role_id": role.id,
            "role_title": role.title,
            "direction": role.direction,
            "content": content,
        }
        session.timeline.append(item)
        session.next_role_index = (role_index + 1) % len(session.roles)
        session.pending_question = None
        self._remember_turn(session, role, content)
        return item

    def _build_messages(
        self,
        session: DebateSession,
        role: RoleConfig,
        continuing_after_answer: bool = False,
    ) -> list[Message]:
        soul = self.soul_path.read_text(encoding="utf-8") if self.soul_path.exists() else ""
        user_profile = self._read_user_profile()
        query = self._memory_query(session, role)
        memos = self.memory.search(session.id, role.id, query, limit=10)
        recent = self._recent_timeline(session)
        system = "\n\n".join(
            [
                f"你是一个{role.title}。",
                soul,
                "你正在参与一场帮助用户做人生重大决策的多角色辩论。",
                "你必须坚定支持自己代表的方向，目标是说服其他角色和用户，但不能替用户作最终决定。",
                "你必须尽量回应其他角色提出的观点，尤其是会削弱你当前方向立场的观点；不要回避强反驳。",
                "如果缺少某个答案会显著影响你本轮论证，你可以调用 ask_user 工具向用户问一个具体问题；不要在正文里直接提问。",
                "如果刚刚已经通过 ask_user 得到用户回答，你必须基于这个回答继续完成本轮发言，不要再次调用工具或换角色。",
                "发言前先检查备忘：如果你的论据与备忘冲突，要指出冲突并修正；如果要引用其他角色观点，只能引用最近发言或备忘中确实存在的内容。",
                f"上下文窗口只包含最近 {self.recent_rounds} 轮发言，不要假装知道更早的逐字内容；更早信息以备忘为准。",
            ]
        )
        user = "\n\n".join(
            [
                f"决策标题：{session.title}",
                self._format_user_profile(user_profile),
                f"用户背景：\n{session.background}",
                self._roles_summary(session),
                f"你支持的方向：{role.direction}",
                f"你选择这个方向的初始理由：{session.initial_reasons.get(role.id, '')}",
                self._format_memos(memos),
                self._format_recent(recent),
                self._format_pending_instruction(session, continuing_after_answer),
            ]
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _run_model_with_tools(
        self,
        session: DebateSession,
        role: RoleConfig,
        role_index: int,
        messages: list[Message],
        tools: list[dict[str, object]] | None,
    ) -> ChatResult | dict[str, str]:
        for _ in range(4):
            result = self.llm.chat_result(messages, tools=tools, tool_choice="auto" if tools else None)
            if not result.tool_calls:
                return result
            if any(call.name == "ask_user" for call in result.tool_calls):
                return self._record_user_question(session, role, role_index, result)

            tool_messages = self._execute_tool_calls(session, role, result)
            messages = [
                *messages,
                {
                    "role": "assistant",
                    "content": result.content,
                    "tool_calls": [call.to_openai_tool_call() for call in result.tool_calls],
                },
                *tool_messages,
            ]
        raise RuntimeError("工具调用次数过多，已停止本轮生成。")

    def _record_user_question(
        self,
        session: DebateSession,
        role: RoleConfig,
        role_index: int,
        result: ChatResult,
    ) -> dict[str, str]:
        question = self._extract_user_question(result)
        item = {
            "type": "tool_request",
            "role_id": role.id,
            "role_title": role.title,
            "direction": role.direction,
            "content": question,
        }
        session.pending_question = {
            "role_index": str(role_index),
            "role_id": role.id,
            "question": question,
            "answered": "false",
        }
        session.timeline.append(item)
        return item

    def _execute_tool_calls(
        self,
        session: DebateSession,
        role: RoleConfig,
        result: ChatResult,
    ) -> list[Message]:
        messages: list[Message] = []
        for call in result.tool_calls:
            if call.name != "tavily_search":
                raise RuntimeError(f"模型调用了未知工具：{call.name}")
            content = self._run_tavily_search(session, role, call.arguments)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "name": call.name,
                    "content": content,
                }
            )
        return messages

    def _run_tavily_search(
        self,
        session: DebateSession,
        role: RoleConfig,
        arguments: dict[str, object],
    ) -> str:
        if not self.tavily or not self.tavily.enabled:
            raise RuntimeError("tavily_search 工具未启用。请配置 tavily_api_key 或 TAVILY_API_KEY。")
        query = str(arguments.get("query") or "").strip()
        search_depth = str(arguments.get("search_depth") or "basic")
        max_results = int(arguments.get("max_results") or self.tavily.max_results)
        content = self.tavily.search(query=query, search_depth=search_depth, max_results=max_results)
        self.memory.add(
            session.id,
            role.id,
            "tavily_search",
            f"Query: {query}\n{content}",
        )
        return content

    def _extract_user_question(self, result: ChatResult) -> str:
        for call in result.tool_calls:
            if call.name == "ask_user":
                question = str(call.arguments.get("question") or "").strip()
                reason = str(call.arguments.get("reason") or "").strip()
                if question:
                    return f"{question}\n\n提问原因：{reason}" if reason else question
        raise RuntimeError("模型调用了未知工具，当前只支持 ask_user。")

    def _available_tools(self) -> list[dict[str, object]]:
        tools: list[dict[str, object]] = [ASK_USER_TOOL]
        if self.tavily and self.tavily.enabled:
            tools.append(TAVILY_SEARCH_TOOL)
        return tools

    def _active_role_index(self, session: DebateSession) -> int:
        if session.pending_question:
            return int(session.pending_question["role_index"])
        return session.next_role_index

    def _remember_turn(self, session: DebateSession, role: RoleConfig, content: str) -> None:
        memo = "\n".join(
            [
                f"本轮发言者：{role.title}",
                f"支持方向：{role.direction}",
                "本轮主张与论据：",
                _squash(content, limit=1200),
            ]
        )
        self.memory.add(session.id, role.id, "own_turn", memo)

        claims = _extract_named_references(content, [item.title for item in session.roles])
        if claims:
            self.memory.add(session.id, role.id, "references", "\n".join(claims))

    def _recent_timeline(self, session: DebateSession) -> list[dict[str, str]]:
        max_items = self.recent_rounds * max(1, len(session.roles))
        return session.timeline[-max_items:]

    def _memory_query(self, session: DebateSession, role: RoleConfig) -> str:
        pieces = [role.direction, session.initial_reasons.get(role.id, "")]
        pieces.extend(item.get("content", "") for item in session.timeline[-4:])
        return " ".join(pieces)

    def _roles_summary(self, session: DebateSession) -> str:
        lines = ["所有方向："]
        for role in session.roles:
            lines.append(f"- {role.id} / {role.title}：{role.direction}")
        return "\n".join(lines)

    def _read_user_profile(self) -> str:
        if not self.user_profile_path or not self.user_profile_path.exists():
            return ""
        return self.user_profile_path.read_text(encoding="utf-8").strip()

    def _format_user_profile(self, user_profile: str) -> str:
        if not user_profile:
            return "用户过往履历：未配置。"
        return f"用户过往履历：\n{user_profile}"

    def _format_memos(self, memos: list[Memo]) -> str:
        if not memos:
            return "相关备忘：暂无。"
        lines = ["相关备忘："]
        for memo in memos:
            lines.append(f"- [{memo.kind} #{memo.id}] {memo.content}")
        return "\n".join(lines)

    def _format_recent(self, timeline: list[dict[str, str]]) -> str:
        if not timeline:
            return "最近发言：暂无，这是第一轮。"
        lines = ["最近发言："]
        for item in timeline:
            if item["type"] == "assistant":
                lines.append(f"- {item['role_title']}：{_squash(item['content'], 8192)}")
            elif item["type"] == "tool_request":
                lines.append(f"- {item['role_title']} 调用 ask_user：{_squash(item['content'], 8192)}")
            elif item["type"] == "user_answer":
                lines.append(f"- 用户回答：{_squash(item['content'], 8192)}")
            else:
                lines.append(f"- 用户补充：{_squash(item['content'], 8192)}")
        return "\n".join(lines)

    def _format_pending_instruction(
        self,
        session: DebateSession,
        continuing_after_answer: bool,
    ) -> str:
        if continuing_after_answer and session.pending_question:
            return (
                "用户已经回答了你通过 ask_user 提出的问题。请立刻继续并完成本轮发言。"
                "结构建议：1. 明确吸收用户回答；2. 强化当前方向的立场；3. 逐条回应其他角色最可能削弱你立场的观点；4. 把当前方向的代价解释为可接受、可管理或值得交换。控制在 500-900 字。"
            )
        return (
            "请输出本轮发言，或在确实必须先问用户时调用 ask_user。"
            "如果直接发言，结构建议：1. 强化当前方向的立场；2. 逐条回应其他角色最可能削弱你立场的观点；3. 把当前方向的代价解释为可接受、可管理或值得交换。控制在 500-900 字。"
        )

    def _require_role(self, session: DebateSession, role_id: str) -> None:
        if role_id not in {role.id for role in session.roles}:
            raise ValueError(f"未知角色 ID：{role_id}")

    def _validate_roles(self, roles: list[RoleConfig]) -> None:
        if not roles:
            raise ValueError("至少需要输入一个方向。")
        seen: set[str] = set()
        for role in roles:
            if not role.id or not role.title or not role.direction:
                raise ValueError("每个方向都必须包含角色 ID、角色标题和支持方向。")
            if role.id in seen:
                raise ValueError(f"角色 ID 重复：{role.id}")
            seen.add(role.id)


def session_from_dict(data: dict[str, object]) -> DebateSession:
    return DebateSession(
        id=str(data["id"]),
        title=str(data["title"]),
        background=str(data["background"]),
        roles=[RoleConfig(**item) for item in data["roles"]],  # type: ignore[arg-type]
        initial_reasons={str(k): str(v) for k, v in dict(data["initial_reasons"]).items()},
        created_at=str(data["created_at"]),
        next_role_index=int(data.get("next_role_index", 0)),
        timeline=[dict(item) for item in data.get("timeline", [])],  # type: ignore[arg-type]
        pending_question=data.get("pending_question"),  # type: ignore[arg-type]
    )


def encode_session(session: DebateSession) -> str:
    return json.dumps(session.to_dict(), ensure_ascii=False)


def decode_session(text: str) -> DebateSession:
    return session_from_dict(json.loads(text))


def _squash(text: str, limit: int) -> str:
    squashed = re.sub(r"\s+", " ", text).strip()
    if len(squashed) <= limit:
        return squashed
    return squashed[: limit - 1] + "…"


def _extract_named_references(content: str, role_titles: list[str]) -> list[str]:
    references: list[str] = []
    for title in role_titles:
        if title in content:
            references.append(f"发言中提到了 {title}，原句附近内容需要以后引用时回查最近发言或备忘。")
    return references


ASK_USER_TOOL = {
    "type": "function",
    "function": {
        "name": "ask_user",
        "description": "当缺少一个会显著影响当前角色本轮论证的关键信息时，向用户提出一个具体问题。用户回答后，同一个角色会继续本轮发言。",
        "parameters": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "要问用户的单个具体问题。",
                },
                "reason": {
                    "type": "string",
                    "description": "为什么这个答案会影响当前方向的论证。",
                },
            },
            "required": ["question"],
            "additionalProperties": False,
        },
    },
}


TAVILY_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "tavily_search",
        "description": "搜索互联网以获取最新或外部事实。用于验证事实、查找当前信息、补充公开资料。不要用它编造用户私人的经历或偏好。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "搜索关键词，尽量具体。",
                },
                "search_depth": {
                    "type": "string",
                    "enum": ["basic", "advanced"],
                    "description": "搜索深度。默认 basic。",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "description": "返回结果数量。",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}
