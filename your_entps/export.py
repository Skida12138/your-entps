from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from your_entps.engine import DebateSession


def export_session(session: "DebateSession", export_dir: str | Path, fmt: str = "md") -> Path:
    export_path = Path(export_dir)
    export_path.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_id = "".join(ch for ch in session.id if ch.isalnum() or ch in "-_")
    suffix = "json" if fmt == "json" else "md"
    path = export_path / f"{stamp}-{safe_id}.{suffix}"
    if suffix == "json":
        path.write_text(json.dumps(session.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        path.write_text(_to_markdown(session), encoding="utf-8")
    return path


def _to_markdown(session: "DebateSession") -> str:
    lines = [
        f"# 你的ENTP们：{session.title}",
        "",
        f"- 会话 ID：`{session.id}`",
        f"- 创建时间：`{session.created_at}`",
        "",
        "## 背景",
        "",
        session.background,
        "",
        "## 方向",
        "",
    ]
    for role in session.roles:
        reason = session.initial_reasons.get(role.id, "")
        lines.extend([f"### {role.title}", "", f"- 支持方向：{role.direction}", f"- 初始理由：{reason}", ""])
    lines.extend(["## 对话", ""])
    for item in session.timeline:
        if item["type"] == "assistant":
            lines.extend([f"### {item['role_title']}", "", item["content"], ""])
        elif item["type"] == "tool_request":
            lines.extend([f"### {item['role_title']} 提问", "", item["content"], ""])
        elif item["type"] == "user_answer":
            lines.extend(["### 用户回答", "", item["content"], ""])
        elif item["type"] == "user":
            lines.extend(["### 用户补充", "", item["content"], ""])
    return "\n".join(lines)
