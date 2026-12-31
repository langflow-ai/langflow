<!-- markdownlint-disable MD030 -->

<p align="center"><a href="README.md">English</a> | 简体中文</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./docs/static/img/langflow-logo-color-blue-bg.svg">
  <img src="./docs/static/img/langflow-logo-color-black-solid.svg" alt="Langflow logo">
</picture>

[![Release Notes](https://img.shields.io/github/release/langflow-ai/langflow?style=flat-square)](https://github.com/langflow-ai/langflow/releases)
[![PyPI - License](https://img.shields.io/badge/license-MIT-orange)](https://opensource.org/licenses/MIT)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/langflow?style=flat-square)](https://pypistats.org/packages/langflow)
[![Twitter](https://img.shields.io/twitter/url/https/twitter.com/langflow-ai.svg?style=social&label=Follow%20%40Langflow)](https://twitter.com/langflow_ai)
[![YouTube Channel](https://img.shields.io/badge/Subscribe-red?logo=youtube&logoColor=white)](https://www.youtube.com/@Langflow)
[![Discord Server](https://img.shields.io/discord/1116803230643527710?logo=discord&style=social&label=Join)](https://discord.gg/EqksyE2EX9)
[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/langflow-ai/langflow)

[Langflow](https://langflow.org) 是一个用于构建与部署 AI 智能体和工作流的强大平台。它为开发者提供可视化创作体验，以及内置的 API 与 MCP 服务器，可将每个工作流变成能集成到任意框架或技术栈应用中的工具。Langflow 开箱即用，支持所有主流 LLM、向量数据库以及不断丰富的 AI 工具库。

## ✨ 亮点功能

- **可视化构建界面**，快速上手与迭代。
- **源码访问**，可用 Python 自定义任意组件。
- **交互式演练场**，逐步控制，立即测试与优化你的流程。
- **多智能体编排**，带会话管理与检索。
- **部署为 API**，或导出为 JSON 供 Python 应用使用。
- **部署为 MCP 服务器**，将流程变成 MCP 客户端的工具。
- **可观测性**，集成 LangSmith、LangFuse 等。
- **企业级**安全与可扩展性。

## 🖥️  Langflow Desktop

Langflow Desktop 是上手 Langflow 最简单的方式。所有依赖均已包含，无需管理 Python 环境或手动安装包。
支持 Windows 和 macOS。

[📥 下载 Langflow Desktop](https://www.langflow.org/desktop)

## ⚡️ 快速开始

### 本地安装（推荐）

需要 Python 3.11 至 3.14 以及 [uv](https://docs.astral.sh/uv/getting-started/installation/)（推荐的包管理器）。

#### 安装

在新目录中运行：
```shell
uv venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
uv pip install langflow -U
```

最新版 Langflow 包即安装完成。
更多信息见[安装并运行 Langflow OSS Python 包](https://docs.langflow.org/get-started-installation#install-and-run-the-langflow-oss-python-package)。

#### 运行

官方发布包与带标签的源码归档默认禁用自动登录。启动 Langflow 前请设置 `LANGFLOW_SUPERUSER_PASSWORD`，然后以用户名 `langflow`（或你配置的 `LANGFLOW_SUPERUSER`）登录。开发分支默认保留自动登录。见[身份验证配置](https://docs.langflow.org/api-keys-and-authentication#start-a-langflow-server-with-authentication-enabled)。

启动 Langflow，运行：
```shell
uv run langflow run
```

Langflow 将在 http://127.0.0.1:7860 启动。

就是这样！你已准备好用 Langflow 构建了！🎉

## 📦 其他安装方式

### 从源码运行
如果你已克隆本仓库并想参与贡献，在仓库根目录运行：
```shell
make run_cli
```
更多信息见 [DEVELOPMENT.md](./DEVELOPMENT.md)。

### Docker
启动容器前设置并导出强密码（Bash）：
```shell
read -rsp "Langflow administrator password: " LANGFLOW_SUPERUSER_PASSWORD; echo
export LANGFLOW_SUPERUSER_PASSWORD
docker run -p 7860:7860 -e LANGFLOW_SUPERUSER_PASSWORD langflowai/langflow:latest
```
Langflow 可在 http://localhost:7860/ 访问。以 `langflow` 和你输入的密码登录。官方 Docker 镜像默认要求身份验证。
如果你已有自动登录的安装，在切换默认设置前请遵循[升级说明](https://docs.langflow.org/api-keys-and-authentication#upgrade-from-auto-login)。
配置选项见 [Docker 部署指南](https://docs.langflow.org/deployment-docker)。

## 🛡️ 安全

安全信息见我们的[安全政策](./SECURITY.md)。

## 🚀 部署

Langflow 完全开源，可部署到所有主流云平台。部署方法见 [Langflow 部署指南](https://docs.langflow.org/deployment-overview)。

## ⭐ 保持更新

在 GitHub 上为 Langflow 点 Star，第一时间获知新版本。

![Star Langflow](https://github.com/user-attachments/assets/03168b17-a11d-4b2a-b0f7-c1cce69e5a2c)

## 👋 参与贡献

我们欢迎各水平开发者贡献。如果你想参与，请查看我们的[贡献指南](./CONTRIBUTING.md)，帮助 Langflow 更易于使用。

---

[![Star History Chart](https://api.star-history.com/svg?repos=langflow-ai/langflow&type=Timeline)](https://star-history.com/#langflow-ai/langflow&Date)

## ❤️ 贡献者

[![langflow contributors](https://contrib.rocks/image?repo=langflow-ai/langflow)](https://github.com/langflow-ai/langflow/graphs/contributors)
