from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any
from urllib import error, request


@dataclass
class TavilySearchClient:
    api_key: str
    base_url: str = "https://api.tavily.com"
    max_results: int = 5
    timeout: int = 30

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def search(
        self,
        query: str,
        search_depth: str = "basic",
        max_results: int | None = None,
    ) -> str:
        if not self.api_key:
            raise RuntimeError("缺少 Tavily API key。请在 config.json 的 tavily_api_key 或 TAVILY_API_KEY 中配置。")
        query = query.strip()
        if not query:
            raise ValueError("搜索 query 不能为空。")

        payload = {
            "query": query,
            "search_depth": search_depth if search_depth in {"basic", "advanced"} else "basic",
            "max_results": max_results or self.max_results,
            "include_answer": True,
        }
        req = request.Request(
            f"{self.base_url}/search",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Tavily 返回错误 {exc.code}: {detail}") from exc
        except error.URLError as exc:
            raise RuntimeError(f"无法连接 Tavily: {exc.reason}") from exc

        return _format_tavily_result(body)


def _format_tavily_result(body: dict[str, Any]) -> str:
    lines = []
    answer = body.get("answer")
    if isinstance(answer, str) and answer.strip():
        lines.extend(["Answer:", answer.strip(), ""])

    results = body.get("results") or []
    if results:
        lines.append("Results:")
    for index, item in enumerate(results, start=1):
        title = str(item.get("title") or "Untitled").strip()
        url = str(item.get("url") or "").strip()
        content = str(item.get("content") or "").strip()
        score = item.get("score")
        score_text = f" score={score}" if score is not None else ""
        lines.append(f"{index}. {title}{score_text}")
        if url:
            lines.append(f"   URL: {url}")
        if content:
            lines.append(f"   Snippet: {content}")
    return "\n".join(lines).strip() or json.dumps(body, ensure_ascii=False)
