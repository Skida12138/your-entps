from __future__ import annotations

import argparse
import sys

from your_entps.config import RoleConfig, load_config
from your_entps.engine import DebateEngine
from your_entps.export import export_session
from your_entps.llm import make_llm_client
from your_entps.memory import MemoryStore
from your_entps.tavily import TavilySearchClient


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="your-entps", description="你的ENTP们")
    parser.add_argument("--config", default="config.json", help="配置文件路径")
    args = parser.parse_args(argv)

    config = load_config(args.config)
    engine = DebateEngine(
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

    print("你的ENTP们：通过辩论发现你真正的内心")
    title = input("给这个决策起个标题（可回车跳过）：").strip() or "重大决策辩论"
    background = _multiline("请输入决策背景，单独输入 END 结束：")
    roles = _collect_roles()
    initial_reasons: dict[str, str] = {}
    for role in roles:
        print(f"\n角色 {role.id} / {role.title}")
        print(f"支持方向：{role.direction}")
        initial_reasons[role.id] = _multiline("请输入这个方向的初始理由，单独输入 END 结束：")

    session = engine.create_session(background=background, roles=roles, initial_reasons=initial_reasons, title=title)
    print("\n会话已创建。命令：/memo 角色ID 内容，/memory 角色ID 关键词，/export，/quit。")

    while True:
        try:
            item = engine.next_turn(session)
        except Exception as exc:
            print(f"\n生成失败：{exc}", file=sys.stderr)
            return 1

        print("\n" + "=" * 72)
        print(f"{item['role_title']}（支持：{item['direction']}）")
        print("-" * 72)
        print(item["content"])
        print("=" * 72)

        if item["type"] == "tool_request":
            answer = _multiline("请回答这个问题；回答后仍由当前角色继续发言。单独输入 END 结束：")
            try:
                engine.answer_pending_question(session, answer)
            except ValueError as exc:
                print(f"回答失败：{exc}")
            continue

        command = input("补充信息或输入命令；直接回车继续：").strip()
        if not command:
            continue
        if command == "/quit":
            return 0
        if command == "/export":
            path = export_session(session, config.export_dir, fmt="md")
            print(f"已导出：{path}")
            continue
        if command.startswith("/memo "):
            _handle_memo(engine, session, command)
            continue
        if command.startswith("/memory "):
            _handle_memory(engine, session, command)
            continue
        engine.add_user_supplement(session, command)


def _multiline(prompt: str) -> str:
    print(prompt)
    lines: list[str] = []
    while True:
        line = input()
        if line.strip() == "END":
            break
        lines.append(line)
    return "\n".join(lines).strip()


def _collect_roles() -> list[RoleConfig]:
    while True:
        raw = input("这次要辩论几个方向？").strip()
        try:
            count = int(raw)
        except ValueError:
            print("请输入数字。")
            continue
        if count > 0:
            break
        print("至少需要 1 个方向。")

    roles: list[RoleConfig] = []
    for index in range(1, count + 1):
        print(f"\n方向 {index}")
        role_id = input("角色 ID（可回车自动生成）：").strip() or f"role_{index}"
        title = input("角色标题，例如 稳健主义辩手：").strip()
        direction = input("支持方向，例如 留在当前城市继续深耕：").strip()
        roles.append(RoleConfig(id=role_id, title=title, direction=direction))
    return roles


def _handle_memo(engine: DebateEngine, session, command: str) -> None:
    try:
        _, role_id, content = command.split(" ", 2)
        memo_id = engine.add_memo(session, role_id, content)
        print(f"已写入备忘 #{memo_id}")
    except ValueError as exc:
        print(f"备忘失败：{exc}")


def _handle_memory(engine: DebateEngine, session, command: str) -> None:
    try:
        _, role_id, query = command.split(" ", 2)
        memos = engine.search_memos(session, role_id, query)
    except ValueError as exc:
        print(f"查询失败：{exc}")
        return
    if not memos:
        print("没有查到相关备忘。")
        return
    for memo in memos:
        print(f"#{memo.id} [{memo.kind}] {memo.content}")


if __name__ == "__main__":
    raise SystemExit(main())
