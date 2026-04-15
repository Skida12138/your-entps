# 你的ENTP们

“你的ENTP们”是一个帮助用户做人生重大决策的多角色辩论 agent。用户输入背景和多个备选方向，每个方向由一个坚定支持者角色代表。角色轮流发言、互相说服，用户可以在每次发言后补充信息。系统会为每个角色建立可查询记忆，尽量依赖记忆和最近 2 轮上下文，减少前后不一致和引用幻觉。

## 功能

- 多方向辩论：每个角色坚定支持一个方向，目标是说服其他角色和用户。
- 用户逐步补充信息：每个模型发言后，CLI 和 Web 都支持追加背景。
- 工具式追问：模型可调用 `ask_user` 提问，用户回答后仍由当前角色继续本轮发言。
- 可配置人格风格：通过 `soul.md` 控制说话风格和注意事项。
- 可配置用户履历：通过单独的 Markdown 文件维护用户过往经历和长期约束。
- 可输入角色标题：用户创建会话时输入角色标题，它会组成 system prompt 第一句 `你是一个xxxx`。
- 可配置模型：支持 `api_key`、`base_url`、`model`、`temperature` 和额外请求参数，并按模型名自动选择 OpenAI 或 Anthropic SDK。
- Tavily 搜索：配置 Tavily key 后，模型可调用 `tavily_search` 获取联网搜索结果。
- 角色记忆：提供创建备忘、查询备忘接口，发言前检索相关记忆。
- 低上下文依赖：默认只给模型最近 2 轮发言，其余依赖结构化记忆。
- 导出对话：支持 Markdown 和 JSON。
- 双入口：命令行版和网页版。

## 快速开始

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp config.example.json config.json
python -m your_entps.cli --config config.json
```

启动 Web 版：

```bash
python -m your_entps.web --config config.json --host 127.0.0.1 --port 8765
```

然后打开：

```text
http://127.0.0.1:8765
```

Web 版分为两个子页面：

- `/`：创建辩论，填写背景、角色标题、支持方向和初始理由。
- `/debate?session=...`：操作辩论，继续发言、回答 `ask_user`、追加补充、管理记忆和导出。

如果安装为包，也可以使用：

```bash
your-entps --config config.json
your-entps-web --config config.json
```

运行冒烟测试：

```bash
python3 -m unittest discover
```

## 配置

复制 `config.example.json` 为 `config.json` 后修改：

```json
{
  "api_key": "sk-your-key",
  "base_url": "https://api.anthropic.com",
  "model": "claude-opus-4-6",
  "thinking": {
    "type": "adaptive"
  },
  "tavily_api_key": "",
  "tavily_base_url": "https://api.tavily.com",
  "tavily_max_results": 5,
  "soul_path": "soul.example.md",
  "user_profile_path": "user_profile.example.md",
  "memory_path": "data/memory.sqlite3",
  "export_dir": "exports",
  "recent_rounds": 2,
  "temperature": 0.8
}
```

也可以用环境变量覆盖配置：

- `YOUR_ENTPS_API_KEY`
- `YOUR_ENTPS_BASE_URL`
- `YOUR_ENTPS_MODEL`
- `TAVILY_API_KEY`
- `TAVILY_BASE_URL`

## Thinking 与联网搜索

示例配置默认使用 `claude-opus-4-6`，因此会通过 Anthropic SDK 调用 `messages.create`，并把 `thinking: {"type": "adaptive"}` 传给 Anthropic。模型名包含 `claude` 时使用 Anthropic SDK；模型名包含 GPT/ChatGPT 或其它未知名称时使用 OpenAI SDK 的 `chat.completions.create`。如果不配置 `base_url`，Claude 默认使用 `https://api.anthropic.com`，其它模型默认使用 `https://api.openai.com/v1`。

如果切回 ChatGPT/GPT 系列模型，可以把配置改成类似：

```json
{
  "api_key": "sk-your-openai-key",
  "base_url": "https://api.openai.com/v1",
  "model": "gpt-5.4",
  "thinking": null
}
```

`tavily_api_key` 为空时不会暴露联网搜索工具。填入 Tavily key 或设置 `TAVILY_API_KEY` 后，模型可以调用 `tavily_search`；后端会请求 Tavily，把搜索结果作为 tool result 回填给同一轮模型继续发言。搜索结果也会写入当前角色记忆，便于后续引用时回查。

## 用户过往履历

`user_profile_path` 指向一个独立 Markdown 文件，适合放长期稳定信息，比如教育经历、工作经历、关键项目、家庭责任、健康约束、价值观和风险偏好。每轮发言都会读取这个文件，因此你可以直接编辑它，不需要把长期背景反复粘贴到每个新会话里。

Web 版右下角有“导入简历”悬浮按钮。上传 txt、md 或其它可直接读取的文本简历后，后端会把文件内容交给当前配置的大模型整理成 Markdown，并覆盖 `user_profile_path` 指向的履历文件。

具体决策中的临时背景仍然填写在“决策背景”或“补充信息”中；过往履历负责提供稳定底色，当前背景负责描述这一次到底要选什么。

## CLI 使用方式

CLI 会依次询问：

1. 决策背景
2. 本次要辩论的方向数量
3. 每个方向的角色 ID、角色标题、支持方向和初始理由
4. 每个角色发言后的补充信息

常用命令：

- 直接回车：进入下一位角色
- 输入补充内容：追加给所有后续角色
- `/memo 角色ID 内容`：给某个角色写入备忘
- `/memory 角色ID 关键词`：查询某个角色备忘
- `/export`：导出当前对话
- `/quit`：退出

## Web API

Web 页面已内置基本界面，同时也暴露 JSON API：

- `GET /api/config`：读取模型、履历路径和运行设置
- `POST /api/profile/import`：上传简历文件，生成 Markdown 并覆盖用户过往履历
- `POST /api/sessions`：创建会话，body 中传入 `roles` 和 `initial_reasons`
- `POST /api/sessions/{id}/turn`：生成下一位角色发言
- `POST /api/sessions/{id}/answer`：回答当前角色通过 `ask_user` 提出的问题，并让该角色继续发言
- `POST /api/sessions/{id}/supplement`：追加用户补充信息
- `POST /api/sessions/{id}/memo`：创建备忘
- `GET /api/sessions/{id}/memory?role_id=xxx&q=关键词`：查询备忘
- `POST /api/sessions/{id}/export`：导出对话

## 记忆策略

每次角色发言后，系统会自动把该角色的立场、论点、被点名反驳的内容写入备忘。模型下一次发言前会收到：

- 当前决策背景
- 用户过往履历
- 自己支持的方向和初始理由
- 所有角色的方向摘要
- 最近 2 轮发言
- 当前用户新增补充
- 与本次主题相关的角色备忘

这让 agent 不需要把完整历史塞进上下文，也能检查自己的论据是否与已有备忘冲突。

## 项目结构

```text
your_entps/
  cli.py       命令行入口
  web.py       Web 入口和内置页面
  engine.py    决策辩论核心流程
  llm.py       OpenAI-compatible 客户端
  memory.py    SQLite 角色记忆
  export.py    Markdown/JSON 导出
  config.py    配置加载
```

## 重要提醒

这个工具适合辅助澄清重大选择，不应替代专业法律、医疗、财务或心理咨询。涉及高风险决策时，请把它当作思考伙伴，而不是最终裁判。
