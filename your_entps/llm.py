from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Protocol


Message = dict[str, Any]
DEFAULT_MAX_TOKENS = 4096


class LLMClient(Protocol):
    def chat(self, messages: list[Message]) -> str:
        ...

    def chat_result(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> "ChatResult":
        ...


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]

    def to_openai_tool_call(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: list[ToolCall]


def make_llm_client(
    api_key: str,
    base_url: str,
    model: str,
    temperature: float = 0.8,
    thinking: dict[str, Any] | None = None,
    timeout: int = 90,
) -> LLMClient:
    if is_claude_model(model):
        return AnthropicSDKClient(
            api_key=api_key,
            base_url=base_url,
            model=model,
            temperature=temperature,
            thinking=thinking,
            timeout=timeout,
        )
    return OpenAISDKClient(
        api_key=api_key,
        base_url=base_url,
        model=model,
        temperature=temperature,
        extra_body={"thinking": thinking} if thinking else None,
        timeout=timeout,
    )


def is_claude_model(model: str) -> bool:
    return "claude" in model.lower()


@dataclass
class OpenAISDKClient:
    api_key: str
    base_url: str
    model: str
    temperature: float = 0.8
    extra_body: dict[str, Any] | None = None
    timeout: int = 90

    def chat(self, messages: list[Message]) -> str:
        return self.chat_result(messages).content

    def chat_result(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> ChatResult:
        if not self.api_key:
            raise RuntimeError("缺少 API key。请在 config.json 或 YOUR_ENTPS_API_KEY 中配置。")
        try:
            from openai import OpenAI
        except ImportError as exc:
            raise RuntimeError("当前模型需要 openai SDK。请先安装依赖：pip install openai") from exc

        client = OpenAI(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if self.extra_body:
            payload["extra_body"] = self.extra_body
        if tools:
            payload["tools"] = tools
        if tool_choice:
            payload["tool_choice"] = tool_choice
        try:
            response = client.chat.completions.create(**payload)
        except Exception as exc:
            raise RuntimeError(f"模型接口返回错误: {exc}") from exc
        return _extract_openai_result(_as_dict(response))


@dataclass
class AnthropicSDKClient:
    api_key: str
    base_url: str
    model: str
    temperature: float = 0.8
    thinking: dict[str, Any] | None = None
    timeout: int = 90
    max_tokens: int = DEFAULT_MAX_TOKENS

    def chat(self, messages: list[Message]) -> str:
        return self.chat_result(messages).content

    def chat_result(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> ChatResult:
        if not self.api_key:
            raise RuntimeError("缺少 API key。请在 config.json 或 YOUR_ENTPS_API_KEY 中配置。")
        try:
            from anthropic import Anthropic
        except ImportError as exc:
            raise RuntimeError("当前模型需要 anthropic SDK。请先安装依赖：pip install anthropic") from exc

        client = Anthropic(api_key=self.api_key, base_url=self.base_url, timeout=self.timeout)
        anthropic_messages, system = _to_anthropic_messages(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": anthropic_messages,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
        }
        if system:
            payload["system"] = system
        if self.thinking:
            payload["thinking"] = self.thinking
        if tools:
            payload["tools"] = [_to_anthropic_tool(tool) for tool in tools]
        if tool_choice:
            payload["tool_choice"] = _to_anthropic_tool_choice(tool_choice)
        try:
            response = client.messages.create(**payload)
        except Exception as exc:
            raise RuntimeError(f"模型接口返回错误: {exc}") from exc
        return _extract_anthropic_result(_as_dict(response))


# Backwards-compatible name for older imports.
OpenAICompatibleClient = OpenAISDKClient


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if hasattr(value, "dict"):
        return value.dict()
    raise RuntimeError(f"无法解析 SDK 响应类型: {type(value)!r}")


def _extract_openai_result(body: dict[str, Any]) -> ChatResult:
    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError(f"模型接口响应缺少 choices: {body}")
    message = choices[0].get("message") or {}
    content = message.get("content") or ""
    if isinstance(content, list):
        content = "".join(str(item.get("text") or "") if isinstance(item, dict) else str(item) for item in content)
    if not isinstance(content, str):
        raise RuntimeError(f"模型接口响应 message.content 类型异常: {body}")
    return ChatResult(content=content.strip(), tool_calls=_extract_openai_tool_calls(message))


def _extract_openai_tool_calls(message: dict[str, Any]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        function = raw.get("function") or {}
        name = function.get("name")
        if not isinstance(name, str):
            continue
        arguments = function.get("arguments") or "{}"
        try:
            parsed = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
        except json.JSONDecodeError:
            parsed = {"raw": arguments}
        calls.append(ToolCall(id=str(raw.get("id") or ""), name=name, arguments=parsed))
    return calls


def _to_anthropic_messages(messages: list[Message]) -> tuple[list[dict[str, Any]], str]:
    converted: list[dict[str, Any]] = []
    system_parts: list[str] = []
    for message in messages:
        role = str(message.get("role") or "user")
        if role == "system":
            system_parts.append(str(message.get("content") or ""))
            continue
        if role == "tool":
            converted.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": str(message.get("tool_call_id") or ""),
                            "content": str(message.get("content") or ""),
                        }
                    ],
                }
            )
            continue
        if role == "assistant" and message.get("tool_calls"):
            content_blocks: list[dict[str, Any]] = []
            text = str(message.get("content") or "").strip()
            if text:
                content_blocks.append({"type": "text", "text": text})
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                arguments = function.get("arguments") or "{}"
                try:
                    parsed = json.loads(arguments) if isinstance(arguments, str) else dict(arguments)
                except json.JSONDecodeError:
                    parsed = {"raw": arguments}
                content_blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or ""),
                        "name": str(function.get("name") or ""),
                        "input": parsed,
                    }
                )
            converted.append({"role": "assistant", "content": content_blocks})
            continue
        if role not in {"user", "assistant"}:
            role = "user"
        converted.append({"role": role, "content": str(message.get("content") or "")})
    return converted, "\n\n".join(part for part in system_parts if part).strip()


def _to_anthropic_tool(tool: dict[str, Any]) -> dict[str, Any]:
    function = tool.get("function") or {}
    return {
        "name": function.get("name"),
        "description": function.get("description", ""),
        "input_schema": function.get("parameters") or {"type": "object", "properties": {}},
    }


def _to_anthropic_tool_choice(tool_choice: str | dict[str, Any]) -> dict[str, Any] | None:
    if tool_choice == "auto":
        return {"type": "auto"}
    if tool_choice == "none":
        return {"type": "none"}
    if isinstance(tool_choice, dict):
        function = tool_choice.get("function") or {}
        name = function.get("name")
        if name:
            return {"type": "tool", "name": name}
    return None


def _extract_anthropic_result(body: dict[str, Any]) -> ChatResult:
    text_parts: list[str] = []
    tool_calls: list[ToolCall] = []
    for block in body.get("content") or []:
        block_type = block.get("type")
        if block_type == "text":
            text_parts.append(str(block.get("text") or ""))
        elif block_type == "tool_use":
            raw_input = block.get("input") or {}
            arguments = raw_input if isinstance(raw_input, dict) else {"raw": raw_input}
            tool_calls.append(
                ToolCall(
                    id=str(block.get("id") or ""),
                    name=str(block.get("name") or ""),
                    arguments=arguments,
                )
            )
    return ChatResult(content="\n".join(part.strip() for part in text_parts if part.strip()), tool_calls=tool_calls)
