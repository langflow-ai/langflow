<!-- markdownlint-disable MD030 -->

[English](./README.md) | [简体中文](./README.zh-CN.md)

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

[Langflow](https://langflow.org) 是一个用于构建和部署 AI 驱动的智能体与工作流的强大平台。它既提供可视化的开发体验，也提供内置的 API 和 MCP 服务器，可将每个工作流转换为工具，集成到基于任何框架或技术栈构建的应用程序中。Langflow 开箱即用，支持所有主流 LLM、向量数据库以及不断增长的 AI 工具库。

## ✨ 核心特性

- **可视化构建界面**，让你快速上手并迭代。
- **源代码访问**，可使用 Python 自定义任意组件。
- **交互式演练场**，通过逐步控制立即测试并完善你的流程。
- **多智能体编排**，支持对话管理和检索。
- **部署为 API**，或导出为 JSON 供 Python 应用使用。
- **部署为 MCP 服务器**，将你的流程转换为面向 MCP 客户端的工具。
- **可观测性**，支持 LangSmith、LangFuse 及其他集成。
- **企业级**安全性与可扩展性。

## 🖥️  Langflow Desktop

Langflow Desktop 是开始使用 Langflow 最简单的方式。它包含全部依赖，因此你无需管理 Python 环境或手动安装软件包。
支持 Windows 和 macOS。

[📥 下载 Langflow Desktop](https://www.langflow.org/desktop)

## ⚡️ 快速开始

### 本地安装（推荐）

需要 Python 3.11 至 3.14 以及 [uv](https://docs.astral.sh/uv/getting-started/installation/)（推荐的包管理器）。

#### 安装

在一个全新的目录中运行：
```shell
uv pip install langflow -U
```

最新版的 Langflow 软件包即安装完成。
更多信息请参阅[安装并运行 Langflow OSS Python 包](https://docs.langflow.org/get-started-installation#install-and-run-the-langflow-oss-python-package)。

#### 运行

官方发布包和带标签的源码归档包默认禁用自动登录。启动 Langflow 前请先设置 `LANGFLOW_SUPERUSER_PASSWORD`，然后使用用户名 `langflow`（或你配置的 `LANGFLOW_SUPERUSER`）登录。开发分支默认仍保留自动登录。详情请参阅[身份验证配置](https://docs.langflow.org/api-keys-and-authentication#start-a-langflow-server-with-authentication-enabled)。

要启动 Langflow，请运行：
```shell
uv run langflow run
```

Langflow 会在 http://127.0.0.1:7860 启动。

就是这样！你已准备好使用 Langflow 进行构建了！🎉

## 📦 其他安装方式

### 从源码运行
如果你已克隆此仓库并希望参与贡献，请在仓库根目录运行以下命令：
```shell
make run_cli
```
更多信息请参阅 [DEVELOPMENT.md](./DEVELOPMENT.md)。

### Docker
启动容器前，请先设置并导出强密码（Bash）：
```shell
read -rsp "Langflow administrator password: " LANGFLOW_SUPERUSER_PASSWORD; echo
export LANGFLOW_SUPERUSER_PASSWORD
docker run -p 7860:7860 -e LANGFLOW_SUPERUSER_PASSWORD langflowai/langflow:latest
```
Langflow 可通过 http://localhost:7860/ 访问。使用用户名 `langflow` 和你输入的密码登录。官方 Docker 镜像默认要求身份验证。
如果你已经安装了自动登录的版本，在切换到默认设置之前，请按照[升级说明](https://docs.langflow.org/api-keys-and-authentication#upgrade-from-auto-login)操作。
有关配置选项，请参阅 [Docker 部署指南](https://docs.langflow.org/deployment-docker)。

## 🛡️ 安全

有关安全信息，请参阅我们的[安全策略](./SECURITY.md)。

## 🚀 部署

Langflow 完全开源，你可以将其部署到所有主流云平台。要了解如何部署 Langflow，请参阅我们的 [Langflow 部署指南](https://docs.langflow.org/deployment-overview)。

## ⭐ 获取最新动态

在 GitHub 上为 Langflow 点亮 Star，即可第一时间收到新版本通知。

![Star Langflow](https://github.com/user-attachments/assets/03168b17-a11d-4b2a-b0f7-c1cce69e5a2c)

## 👋 参与贡献

我们欢迎各种水平的开发者参与贡献。如果你愿意贡献，请查看我们的[贡献指南](./CONTRIBUTING.md)，帮助 Langflow 变得更加易于使用。

---

[![Star History Chart](https://api.star-history.com/svg?repos=langflow-ai/langflow&type=Timeline)](https://star-history.com/#langflow-ai/langflow&Date)

## ❤️ 贡献者

[![langflow contributors](https://contrib.rocks/image?repo=langflow-ai/langflow)](https://github.com/langflow-ai/langflow/graphs/contributors)
