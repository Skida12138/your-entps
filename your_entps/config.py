from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path


@dataclass(frozen=True)
class RoleConfig:
    id: str
    title: str
    direction: str


@dataclass(frozen=True)
class AppConfig:
    api_key: str
    base_url: str
    model: str
    thinking: dict[str, object] | None
    tavily_api_key: str
    tavily_base_url: str
    tavily_max_results: int
    soul_path: Path
    user_profile_path: Path | None
    memory_path: Path
    export_dir: Path
    recent_rounds: int
    temperature: float


def load_config(path: str | Path) -> AppConfig:
    config_path = Path(path).expanduser().resolve()
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    base_dir = config_path.parent

    model = os.getenv("YOUR_ENTPS_MODEL", raw.get("model", "claude-opus-4-6"))
    api_key = os.getenv("YOUR_ENTPS_API_KEY", raw.get("api_key", ""))
    base_url = os.getenv("YOUR_ENTPS_BASE_URL", raw.get("base_url", _default_base_url(model)))
    tavily_api_key = os.getenv("TAVILY_API_KEY", raw.get("tavily_api_key", ""))
    tavily_base_url = os.getenv("TAVILY_BASE_URL", raw.get("tavily_base_url", "https://api.tavily.com"))

    return AppConfig(
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        model=model,
        thinking=_load_thinking(raw.get("thinking")),
        tavily_api_key=tavily_api_key,
        tavily_base_url=tavily_base_url.rstrip("/"),
        tavily_max_results=int(raw.get("tavily_max_results", 5)),
        soul_path=_resolve(base_dir, raw.get("soul_path", "soul.md")),
        user_profile_path=_optional_resolve(base_dir, raw.get("user_profile_path")),
        memory_path=_resolve(base_dir, raw.get("memory_path", "data/memory.sqlite3")),
        export_dir=_resolve(base_dir, raw.get("export_dir", "exports")),
        recent_rounds=int(raw.get("recent_rounds", 2)),
        temperature=float(raw.get("temperature", 0.8)),
    )

def _resolve(base_dir: Path, value: str) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def _optional_resolve(base_dir: Path, value: str | None) -> Path | None:
    if value is None or str(value).strip() == "":
        return None
    return _resolve(base_dir, str(value))


def _load_thinking(value: object) -> dict[str, object] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("thinking 必须是对象，例如 {\"type\": \"adaptive\"}。")
    return value


def _default_base_url(model: str) -> str:
    if "claude" in model.lower():
        return "https://api.anthropic.com"
    return "https://api.openai.com/v1"
