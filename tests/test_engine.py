from pathlib import Path
import unittest

from your_entps.config import RoleConfig
from your_entps.engine import DebateEngine
from your_entps.llm import ChatResult, ToolCall
from your_entps.memory import MemoryStore


class FakeLLM:
    def chat_result(self, messages, tools=None, tool_choice=None):
        assert "最近 2 轮发言" in messages[0]["content"]
        assert "ask_user" in messages[0]["content"]
        assert "尽量回应其他角色提出的观点" in messages[0]["content"]
        assert "用户过往履历" in messages[1]["content"]
        assert "长期做产品" in messages[1]["content"]
        return ChatResult(
            content="我坚持选择 A，因为它与当前备忘一致。B 的风险观点并不足以推翻 A。",
            tool_calls=[],
        )


class FakeToolLLM:
    def __init__(self):
        self.calls = 0

    def chat_result(self, messages, tools=None, tool_choice=None):
        self.calls += 1
        if self.calls == 1:
            assert tools
            return ChatResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        name="ask_user",
                        arguments={"question": "你最不能接受的风险是什么？", "reason": "这会影响风险论证。"},
                    )
                ],
            )
        assert tools is None
        assert "用户回答" in messages[1]["content"]
        return ChatResult(content="收到答案后，我继续支持 A。", tool_calls=[])


class FakeSearchLLM:
    def __init__(self):
        self.calls = 0

    def chat_result(self, messages, tools=None, tool_choice=None):
        self.calls += 1
        if self.calls == 1:
            assert any(tool["function"]["name"] == "tavily_search" for tool in tools)
            return ChatResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_search",
                        name="tavily_search",
                        arguments={"query": "career change risk evidence", "max_results": 3},
                    )
                ],
            )
        assert messages[-1]["role"] == "tool"
        assert "Search result" in messages[-1]["content"]
        return ChatResult(content="基于搜索结果，我继续支持 A。", tool_calls=[])


class FakeTavily:
    enabled = True
    max_results = 5

    def search(self, query, search_depth="basic", max_results=None):
        assert query == "career change risk evidence"
        assert max_results == 3
        return "Search result: useful external evidence."


class EngineTest(unittest.TestCase):
    def test_engine_creates_session_turn_and_memory(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            soul = tmp_path / "soul.md"
            soul.write_text("保持清醒。", encoding="utf-8")
            profile = tmp_path / "profile.md"
            profile.write_text("长期做产品，偏好高学习密度。", encoding="utf-8")
            roles = [
                RoleConfig(id="a", title="A 方向辩手", direction="选择 A"),
                RoleConfig(id="b", title="B 方向辩手", direction="选择 B"),
            ]
            engine = DebateEngine(
                soul_path=soul,
                user_profile_path=profile,
                memory=MemoryStore(tmp_path / "memory.sqlite3"),
                llm=FakeLLM(),
                recent_rounds=2,
            )
            session = engine.create_session("背景", roles, {"a": "A 的理由", "b": "B 的理由"})
            engine.add_user_supplement(session, "补充")
            turn = engine.next_turn(session)

            self.assertEqual(turn["role_id"], "a")
            self.assertEqual(session.next_role_index, 1)
            memos = engine.search_memos(session, "a", "A")
            self.assertTrue(memos)

    def test_ask_user_tool_keeps_same_role_until_answered(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            soul = tmp_path / "soul.md"
            soul.write_text("保持清醒。", encoding="utf-8")
            roles = [
                RoleConfig(id="a", title="A 方向辩手", direction="选择 A"),
                RoleConfig(id="b", title="B 方向辩手", direction="选择 B"),
            ]
            engine = DebateEngine(
                soul_path=soul,
                user_profile_path=None,
                memory=MemoryStore(tmp_path / "memory.sqlite3"),
                llm=FakeToolLLM(),
                recent_rounds=2,
            )
            session = engine.create_session("背景", roles, {"a": "A 的理由", "b": "B 的理由"})
            question = engine.next_turn(session)

            self.assertEqual(question["type"], "tool_request")
            self.assertEqual(question["role_id"], "a")
            self.assertEqual(session.next_role_index, 0)
            self.assertIsNotNone(session.pending_question)

            engine.answer_pending_question(session, "我最不能接受长期现金流中断。")
            answer = engine.next_turn(session)

            self.assertEqual(answer["type"], "assistant")
            self.assertEqual(answer["role_id"], "a")
            self.assertEqual(session.next_role_index, 1)
            self.assertIsNone(session.pending_question)

    def test_tavily_search_tool_continues_same_turn(self):
        import tempfile

        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            soul = tmp_path / "soul.md"
            soul.write_text("保持清醒。", encoding="utf-8")
            roles = [
                RoleConfig(id="a", title="A 方向辩手", direction="选择 A"),
                RoleConfig(id="b", title="B 方向辩手", direction="选择 B"),
            ]
            engine = DebateEngine(
                soul_path=soul,
                user_profile_path=None,
                memory=MemoryStore(tmp_path / "memory.sqlite3"),
                llm=FakeSearchLLM(),
                tavily=FakeTavily(),
                recent_rounds=2,
            )
            session = engine.create_session("背景", roles, {"a": "A 的理由", "b": "B 的理由"})
            turn = engine.next_turn(session)

            self.assertEqual(turn["type"], "assistant")
            self.assertEqual(turn["role_id"], "a")
            self.assertEqual(session.next_role_index, 1)
            memos = engine.search_memos(session, "a", "career")
            self.assertTrue(any(memo.kind == "tavily_search" for memo in memos))


if __name__ == "__main__":
    unittest.main()
