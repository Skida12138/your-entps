import unittest

from your_entps.llm import (
    AnthropicSDKClient,
    OpenAISDKClient,
    _extract_anthropic_result,
    _to_anthropic_messages,
    _to_anthropic_tool,
    make_llm_client,
)


class LLMClientTest(unittest.TestCase):
    def test_make_llm_client_uses_anthropic_for_claude_models(self):
        client = make_llm_client(
            api_key="key",
            base_url="https://api.anthropic.com",
            model="claude-opus-4-6",
            thinking={"type": "adaptive"},
        )

        self.assertIsInstance(client, AnthropicSDKClient)
        self.assertEqual(client.thinking, {"type": "adaptive"})

    def test_make_llm_client_uses_openai_for_gpt_models(self):
        client = make_llm_client(
            api_key="key",
            base_url="https://api.openai.com/v1",
            model="gpt-5.4",
            thinking={"type": "adaptive"},
        )

        self.assertIsInstance(client, OpenAISDKClient)
        self.assertEqual(client.extra_body, {"thinking": {"type": "adaptive"}})

    def test_anthropic_message_conversion_preserves_tool_calls(self):
        messages, system = _to_anthropic_messages(
            [
                {"role": "system", "content": "你是一个辩手。"},
                {"role": "user", "content": "背景"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "tavily_search",
                                "arguments": '{"query":"career risk"}',
                            },
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_1",
                    "name": "tavily_search",
                    "content": "Search result",
                },
            ]
        )

        self.assertEqual(system, "你是一个辩手。")
        self.assertEqual(messages[1]["content"][0]["type"], "tool_use")
        self.assertEqual(messages[1]["content"][0]["input"], {"query": "career risk"})
        self.assertEqual(messages[2]["content"][0]["type"], "tool_result")

    def test_anthropic_tool_and_result_conversion(self):
        tool = _to_anthropic_tool(
            {
                "type": "function",
                "function": {
                    "name": "ask_user",
                    "description": "ask",
                    "parameters": {"type": "object", "properties": {"question": {"type": "string"}}},
                },
            }
        )
        result = _extract_anthropic_result(
            {
                "content": [
                    {"type": "text", "text": "我支持 A。"},
                    {"type": "tool_use", "id": "call_2", "name": "ask_user", "input": {"question": "为什么？"}},
                ]
            }
        )

        self.assertEqual(tool["input_schema"]["properties"]["question"]["type"], "string")
        self.assertEqual(result.content, "我支持 A。")
        self.assertEqual(result.tool_calls[0].name, "ask_user")
        self.assertEqual(result.tool_calls[0].arguments, {"question": "为什么？"})


if __name__ == "__main__":
    unittest.main()
