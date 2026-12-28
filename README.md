# CowAgent（二次开发分支）

CowAgent 是一个开源的 Personal AI Agent 与可扩展的 Agent Harness。它能够自主规划并执行任务，调用内置工具、技能与 MCP，通过长期记忆和知识库持续了解你，并支持多模型、多渠道、多智能体协作。

> **Fork 说明**
>
> - 本仓库 fork 自 [zhayujie/CowAgent](https://github.com/zhayujie/CowAgent)（MIT License），上游基线版本 v2.3.1；本分支仓库为 [GRANDMocher/CowAgent](https://github.com/GRANDMocher/CowAgent)。
> - 本分支从 [v1.0.0](https://github.com/GRANDMocher/CowAgent/releases/tag/v1.0.0) 开始独立编号。此前显示 v2.3.1 的本分支安装不会自动识别这次更新，请在本分支源码目录运行 `cow update`。
> - 为聚焦团队协作与项目管理，本分支**移除了桌面客户端和移动端 App**，仅保留 Web 控制台（`web` 通道）与后端，并精简了大部分上游测试。
> - `docs/` 目录沿用上游 Mintlify 文档，其中部分内容（尤其界面、安装脚本以及已移除的桌面/移动端）可能与本分支不一致，请以本 README 和当前代码为准。

## 本分支的主要改动

- **Web 控制台重组**：侧边栏分为「团队」「项目」「个人管理」「团队管理」「监控」五组，保留主题切换、自定义菜单与版本更新入口。
- **完善团队与智能体体系**：新增部门/人员管理、数字分身（`AVATAR.md`）、智能体独立模型/外部引擎、按智能体选择技能与工具、核心文件在线编辑、头像，以及团队会话内的委派协作。
- **模拟用户与个人隔离**：侧边栏可切换模拟用户（仅保存在浏览器本地，**不是真实登录体系**）；个人管理中的配置、记忆、集成按用户隔离，非默认用户的配置覆盖写入 `<instance_root>/users/<user_id>/config.json`。
- **项目工作区**：对话可绑定项目目录，支持创建、浏览、排序与管理项目（删除项目只移除记录，不删除磁盘文件）；可在「配置 → 文件配置」按用户自定义创建智能体/分身时使用的默认初始文件（`AGENT.md`、`AVATAR.md`、`RULE.md`、`MEMORY.md`、`BOOTSTRAP.md`）。
- **全局知识库与独立权限**：知识库为所有智能体与用户共用的全局资源；每个会话可独立设置知识库权限（`knowledge-write` / `knowledge-read-only` / `knowledge-none`），与工作区权限互不影响，并对知识读取、写入与记忆检索生效。
- **能力管理**：内置工具支持全局启停（团队管理 → 能力 → 工具），智能体可在此基础上二次勾选；保留技能安装、上传、表单创建以及 MCP 服务管理。
- **工具增强**：新增 `desktop` 工具（枚举当前工作区程序窗口、按窗口区域截图，不做全屏截图），并改进浏览器/桌面截图与 `agent_delegate` 团队委派。
- **记忆系统**：保留三层记忆（上下文 → 天级 → 核心）；移除梦境日记与自主进化功能；强化多智能体场景下的记忆边界与委派上下文处理。
- **任务中心**：整合后台任务看板与审批、定时任务（周/列表视图）及执行记录。
- 其余上游能力（多模型、多渠道、MCP、权限模式、主题、设备配对与备份恢复等）继续保留。

## 功能概览

### Web 控制台

启动后访问 `http://localhost:9899`。控制台页面按侧边栏分组如下：

| 分组 | 页面 | 说明 |
| :--- | :--- | :--- |
| 团队 | 部门人员 | 维护部门与成员归属；成员为模拟用户，同一成员只属于一个部门 |
| 团队 | 智能体 | 创建智能体 / 数字分身；查看概况，配置能力（技能/工具），编辑核心文件；按部门展示 |
| 项目 | 对话 | 与智能体或团队对话；左侧面板管理项目与会话；支持项目工作区、`@` 文件引用、会话级权限设置、上下文用量等 |
| 项目 | 任务 | 后台任务看板与审批、定时任务（周/列表视图）、执行记录 |
| 个人管理 | 配置 | 基础配置、模型配置（多厂商与自定义 OpenAI 兼容接口）、文件配置（默认初始文件）、设备管理 |
| 个人管理 | 记忆 | 查看与编辑记忆文件 |
| 个人管理 | 集成 | 聊天通道接入与管理、用户、访问地址/项目目录/Chat API/网页分享/Guest 页面等设置 |
| 团队管理 | 能力 | 技能、MCP、内置工具的管理与启停 |
| 团队管理 | 知识 | 全局知识库：文档树、关系图谱、导入与编辑、改动历史 |
| 监控 | 日志 | 运行日志查看与下载 |

### 智能体与团队

- **智能体**与**数字分身**：每个智能体拥有独立工作区；可配置模型或第三方引擎（ACP 协议预设，如 Claude Code、Codex 等），并可单独选择技能、工具、头像与核心文件。
- **部门人员**：用模拟用户组织团队成员；部门清单保存在 `agents/departments.json`，用户清单保存在 `agents/users.json`。
- **委派协作**：同一会话中可组建团队并指定成员作答；智能体之间可通过 `agent_delegate` 委派任务并回传结果。
- **核心文件**：智能体使用 `AGENT.md`、`RULE.md`、`MEMORY.md`、`BOOTSTRAP.md`；数字分身使用 `AVATAR.md`、`RULE.md`、`MEMORY.md`、`BOOTSTRAP.md`，可在控制台直接编辑与预览。用户基本信息 `USER.md` 不再是智能体核心文件，而是按模拟用户存放在 `<instance_root>/users/<user_id>/USER.md`，由该用户名下的智能体共享加载。

### 记忆与知识

- **长期记忆**：上下文 → 天级记忆 → `MEMORY.md` 三层结构，配合 Deep Dream 蒸馏与关键词/向量混合检索；「个人管理 → 记忆」可浏览与编辑记忆文件。
- **知识库**：以 Markdown Wiki 形式整理结构化知识，支持分类、文档编辑/导入、文档关系图谱与版本历史；知识库全局共享，但可在会话级设置访问权限。

### 工具与技能

内置工具包括文件读写与检索（`read`/`write`/`edit`/`ls`/`search_files`）、终端（`bash`）、发送（`send`）、联网（`web_fetch`/`web_search`）、视觉（`vision`）、浏览器（`browser`）、桌面窗口（`desktop`）、记忆（`memory_get`/`memory_search`）、定时任务（`scheduler`）、任务与审批（`task`/`request_approval`）、子智能体与团队委派（`subagent`/`agent_delegate`）、环境变量（`env_config`）、时间（`time`）等，并支持 MCP 接入。

技能可从技能市场、GitHub 等来源安装，也可上传或通过表单/对话创建；在「团队管理 → 能力」中统一管理，并可对单个智能体勾选可用技能与工具。

## 项目结构

```text
CowAgent/
├── app.py                  # 启动入口：加载配置并启动通道
├── config.py               # 配置项定义与读取
├── config-template.json    # 配置模板（复制为 config.json 使用）
├── requirements.txt        # Python 依赖
├── pyproject.toml          # 包元数据与 cow CLI 入口
├── agent/                  # Agent 核心：团队/智能体、记忆、知识、工具、权限、技能、子代理、任务等
├── bridge/                 # 通道与 Agent 之间的桥接层
├── channel/                # 各消息通道实现，Web 控制台位于 channel/web
├── cli/                    # cow 命令行工具
├── common/                 # 通用工具、状态目录、国际化、日志、原子写入等
├── models/                 # 各模型厂商适配
├── plugins/                # 插件（含 channel/工具扩展）
├── skills/                 # 内置技能
├── scripts/                # 本地启动/管理脚本
├── docker/                 # Docker 相关文件（仍引用上游镜像）
├── docs/                   # 上游 Mintlify 文档
└── voice/                  # 语音识别与合成适配
```

## 快速开始

### 环境要求

- Python 3.7 及以上（推荐 3.10–3.13）
- Git
- 可选：Node.js 与 Playwright（浏览器工具，执行 `cow install-browser` 安装）
- 可选：ripgrep（加速文件搜索，缺失时使用内置兜底方案）

### 源码运行

```bash
git clone https://github.com/GRANDMocher/CowAgent.git
cd CowAgent

python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux / macOS: source .venv/bin/activate

pip install -r requirements.txt
pip install -e .

cp config-template.json config.json   # Windows 可用 copy
python app.py
```

也可以使用本仓库自带的脚本：Linux / macOS 运行 `./run.sh` 或 `./scripts/start.sh`；Windows 运行 `.\scripts\run.ps1`（启动/停止等管理命令）。通过 `pip install -e .` 安装后可使用 `cow` 命令。

启动后打开 `http://localhost:9899`，在控制台完成模型、通道、技能等配置；首次启动前也可先编辑 `config.json`。

> **重要提醒**
>
> 1. 不要直接使用上游 README 中的一键安装命令（`irm https://cdn.link-ai.tech/code/cow/run.ps1 | iex` 或 `bash <(curl -fsSL https://cdn.link-ai.tech/code/cow/run.sh)`）。它们会从上游 `zhayujie/CowAgent` 克隆代码；若在父目录执行，还可能把当前 fork 目录重命名备份。请使用本仓库源码安装或本仓库内的本地脚本。
> 2. 本仓库的安装脚本和版本检查使用 `GRANDMocher/CowAgent`。更新命令从当前分支配置的远端拉取，失败时不会切换远端。若以前使用过旧脚本，建议用 `git remote -v` 核对地址。
> 3. 根目录 `Dockerfile` 与 `docker/docker-compose.yml` 仍引用上游镜像（`zhayujie/cowagent` / `ghcr.io/zhayujie/cowagent`），不包含本分支改动；如需 Docker 部署，请基于本仓库源码自行构建镜像。

检查更新时优先使用 `GITHUB_TOKEN`，其次使用 `GH_TOKEN`。如果已通过 Git Credential Manager 登录 GitHub，可在本仓库运行 `git config --local cowagent.githubAccount 你的GitHub用户名`。这样只在本地记录用户名，点击「检查更新」时才读取凭据。使用 `git config --local --unset cowagent.githubAccount` 取消。未配置这三项时使用匿名访问。

### 公网部署

在 `config.json` 中设置：

- `web_host`: `"0.0.0.0"`（默认仅本机可访问）
- `web_password`: 设置强密码（未设置时无鉴权，不建议公网暴露）
- `web_port`: 控制台端口，默认 `9899`
- `web_allowed_hosts`: 需要在无密码时限制可访问的主机名列表（可选）

并确保防火墙/安全组放行对应端口。

## 配置与数据目录

- `config.json` 保存在项目根目录，已被 `.gitignore` 忽略；请勿提交包含 API Key 或密码的配置。
- 首次配置可直接使用 `config-template.json` 模板，或在控制台「个人管理 → 配置」中修改。

常用配置项：

| 配置项 | 说明 |
| :--- | :--- |
| `cow_lang` | 界面与提示语言：`auto`（默认）/ `zh` / `en` |
| `channel_type` | 启用的通道，单值或逗号分隔/列表（默认 `web`） |
| `model` | 默认对话模型（如 `deepseek-flash`） |
| `*_api_key` / `*_api_base` | 各模型厂商凭据与接口地址（DeepSeek、Claude、OpenAI、Gemini、GLM、Qwen、Kimi、MiniMax、Doubao、ERNIE、MiMo、CowAgent、LinkAI 等） |
| `web_host` / `web_port` / `web_password` | Web 控制台监听地址、端口与访问密码 |
| `agent_workspace` | Agent 工作区根目录，默认 `~/cow` |
| `project_workspace_root` | 新建项目的默认根目录，默认 `<shared_root>/projects` |
| `agent_permission_mode` | 默认工作区权限：`read-only` / `workspace-write` / `full-access` |
| `knowledge` | 是否启用知识库 |
| `subagent` | 子智能体配置（`enabled`、`max_concurrent`） |
| `external_api_enabled` / `external_api_token` | 是否开放 Chat API 及其访问令牌 |
| `agent_default_files` / `avatar_default_files` | 按用户保存的智能体/分身默认初始文件 |

数据布局（见 `common/state_dir.py`）：

- **共享资源**：知识库、技能、MCP、凭据、项目等，由所有智能体共用（知识库始终全局共享）。
- **每个智能体**：独立工作区，保存人设与核心文件、会话、记忆、发布产物等。
- **每个模拟用户**：`users/<user_id>/`，保存该用户的个人配置覆盖（`config.json`）、个人档案（`USER.md`）等。

## 权限与安全

- **工作区权限**（`agent_permission_mode`，也可在会话级设置）：
  - `read-only`：只读；拒绝文件写入、越权命令与有副作用的工具操作
  - `workspace-write`：仅允许在当前工作空间及 Agent 状态目录内写入
  - `full-access`：不限制范围
- **知识库权限**（会话级，独立于工作区权限）：
  - `knowledge-write`：可读取、检索与写入知识库（默认）
  - `knowledge-read-only`：只读
  - `knowledge-none`：不可读取、检索或写入（记忆检索也会过滤知识库条目）
- **能力开关**：团队管理 → 能力 → 工具可全局启停内置工具；智能体详情中可进一步勾选该智能体可用的技能与工具。
- 权限检查属于参数级校验而非操作系统沙箱；需要硬隔离时请启用 `agent_security.sandbox`（macOS / Linux）或使用容器。
- Agent 可以执行命令与读写文件，请仅在可信环境中使用，并妥善保护 `config.json` 与工作区数据。
- 模拟用户切换仅用于本地测试展示，不能作为多租户鉴权机制使用。

## 命令行（cow CLI）

安装（`pip install -e .`）后可使用 `cow` 命令：

| 命令 | 说明 |
| :--- | :--- |
| `cow start \| stop \| restart` | 启动 / 停止 / 重启服务 |
| `cow status \| logs` | 查看运行状态与日志 |
| `cow update` | 拉取代码并重启（版本检查使用本分支的 GitHub Releases） |
| `cow version \| help` | 查看版本与帮助 |
| `cow skill ...` | 管理技能（列表、安装、搜索等） |
| `cow knowledge ...` | 管理知识库（列表、查看等） |
| `cow backup \| restore` | 备份与恢复配置及 Agent 工作区 |
| `cow pair` | 生成配对码，连接其他设备 |
| `cow login \| codex` | 登录 CowAgent 模型服务 / 管理 Codex 订阅登录 |
| `cow context ...` | 上下文相关管理 |
| `cow install-browser` | 安装浏览器工具（Playwright + Chromium） |

## 支持的模型与通道

模型厂商：DeepSeek、Claude、OpenAI、Gemini、Qwen（DashScope）、GLM（智谱）、Kimi（Moonshot）、MiniMax、Doubao（火山方舟）、ERNIE（千帆）、MiMo、CowAgent 模型服务、LinkAI，以及自定义 OpenAI 兼容接口。对话、视觉、图像生成、语音识别/合成与向量嵌入可分别路由到不同厂商。

通道：Web 控制台（默认）、Terminal、微信（Weixin）、飞书、钉钉、企微机器人（WeCom Bot）、QQ、企微自建应用（WeCom App）、微信客服、微信公众号、Telegram、Slack、Discord。可在「个人管理 → 集成」中接入与配置；支持多实例的通道类型包括飞书、钉钉、企微机器人、QQ、Telegram、Slack、Discord、微信。

## 开发说明

- 代码风格与静态检查遵循 `pyproject.toml` 中的 Ruff 配置（`E` / `F` / `W` / `B`）。
- Web 控制台前端位于 `channel/web/`：后端按 `core/`、`api/` 分模块，页面由 `templates/` 片段在服务端拼装，脚本为经典脚本（非 ES Module），按 `chat.html` 中的顺序加载，无打包步骤。修改前端结构前请阅读 `channel/web/README.md`。
- 本分支的回归测试位于 `tests/`。安装 pytest 后运行 `python -m pytest tests/ -q`，控制台路由检查运行 `node channel/web/tools/check-router.mjs`。涉及外部服务的改动仍需在对应环境验证。
- 本分支遵循上游的 MIT 协议；上游社区规范（英文 issue/PR 等）见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

## 许可证与致谢

- 本项目基于 [MIT License](LICENSE) 开源。
- 上游项目：[zhayujie/CowAgent](https://github.com/zhayujie/CowAgent)
- 本二次开发分支：[GRANDMocher/CowAgent](https://github.com/GRANDMocher/CowAgent)
- 免责声明：Agent 模式会消耗较多 Token，请选择质量与成本合适的模型；Agent 可访问本地操作系统，请仅在可信环境部署，并自行遵守所在地区的法律法规。
