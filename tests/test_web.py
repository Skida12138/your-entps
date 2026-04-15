from pathlib import Path
import tempfile
import unittest

from your_entps.config import AppConfig
from your_entps.web import _extract_resume_part, update_user_profile_from_resume


class FakeProfileLLM:
    def __init__(self):
        self.messages = None

    def chat(self, messages):
        self.messages = messages
        return "```markdown\n# 用户过往履历\n\n- 长期做产品。\n```"


class WebImportTest(unittest.TestCase):
    def test_resume_import_generates_markdown_and_overwrites_profile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            profile = tmp_path / "profile.md"
            profile.write_text("旧履历", encoding="utf-8")
            config = AppConfig(
                api_key="test",
                base_url="https://example.test/v1",
                model="fake",
                thinking={"type": "adaptive"},
                tavily_api_key="",
                tavily_base_url="https://api.tavily.com",
                tavily_max_results=5,
                soul_path=tmp_path / "soul.md",
                user_profile_path=profile,
                memory_path=tmp_path / "memory.sqlite3",
                export_dir=tmp_path / "exports",
                recent_rounds=2,
                temperature=0.8,
            )
            llm = FakeProfileLLM()

            path = update_user_profile_from_resume(config, llm, "resume.md", "长期做产品。")

            self.assertEqual(path, profile)
            self.assertEqual(profile.read_text(encoding="utf-8"), "# 用户过往履历\n\n- 长期做产品。\n")
            self.assertIn("文件名：resume.md", llm.messages[1]["content"])

    def test_extract_resume_part_reads_uploaded_text_file(self):
        boundary = b"abc123"
        raw = (
            b"--abc123\r\n"
            b'Content-Disposition: form-data; name="resume"; filename="resume.txt"\r\n'
            b"Content-Type: text/plain\r\n\r\n"
            + "产品经理\n".encode("utf-8")
            + b"\r\n--abc123--\r\n"
        )

        filename, content = _extract_resume_part(raw, boundary)

        self.assertEqual(filename, "resume.txt")
        self.assertEqual(content, "产品经理\n")


if __name__ == "__main__":
    unittest.main()
