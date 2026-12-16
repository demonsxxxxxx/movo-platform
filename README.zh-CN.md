<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/innovatex-harness-dark.png">
    <img src="assets/innovatex-harness.png" alt="InnovateX Harness" width="520">
  </picture>
</p>

<h1 align="center">innovatex-harness</h1>

<p align="center">
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#快速启动">快速启动</a> · <a href="#系统架构">系统架构</a> · <a href="deploy/dsh/README.md">桌面插件</a>
</p>

innovatex-harness 是基于 [MOVO 社区版](https://github.com/himovo/movo) 和 DeepSeek Harness（DSH）的私有化企业智能体平台。员工可以在同一个工作台里检索企业资料、调用工具、生成报告和表格。管理员可以按组织管理模型、知识库、权限和用量。

本仓库在上游基础上提供了[企业登录与 MCP Connector 试点](deploy/docker/ENTERPRISE_IDENTITY_PILOT.md)、[桌面问答同步](deploy/dsh/desktop-turn-bridge/README.md)和[独立数据机部署脚本](deploy/docker/external-datastores/README.md)。这些功能需要按各自的说明配置。

## 快速启动

安装 Git 和 Docker Compose v2 后，在 Linux、macOS 或 Windows 的 Ubuntu WSL 2 终端中执行：

```bash
git clone https://github.com/demonsxxxxxx/movo-platform.git
cd movo-platform
chmod +x movo
./movo up --build
```

首次启动后，打开 [初始化向导](http://localhost:3000/admin/setup)，创建组织和管理员账号，并连接默认对话模型。

**请保留 `--build`。** 这个选项会构建当前仓库的代码。直接运行 `./movo up` 或使用 `--mirror cn` 会选择预构建镜像，默认来源为上游，可能不包含本仓库的改动。启动脚本仍叫 `movo`，配置项沿用 `MOVO_*`，已有部署无需改名或迁移数据卷。

## 平台能力

| 能力 | 可以完成的工作 |
| --- | --- |
| DSH 原生 Agent Runtime | 通过内置 DSH Runtime Host 使用任务规划、工具调用、Skill、子智能体和受控执行能力。 |
| 企业知识与研究 | 检索内部文档和公开信息，执行多轮研究，保留引用并查看支撑依据。 |
| 文档与多模态理解 | 解析 PDF、DOCX、XLSX、PPTX、CSV、Markdown，以及文档中的图片、图表等视觉内容。 |
| 内容与文件生成 | 生成报告、文章、PPTX 演示文稿、电子表格、PDF 和 Markdown 等交付成果。 |
| Skill、工具与 MCP | 复用工作流，通过 HTTP 或 MCP 服务连接企业业务系统。 |
| 自动化与治理 | 创建定时任务，对敏感工具操作进行审批，追踪执行过程并留存产物。 |
| 企业管理后台 | 管理组织、用户、角色、模型、知识、Skill、工具、审计记录和运行状态。 |

典型场景包括企业知识问答、制度与项目资料检索、多源研究、竞品分析、报告和 PPT 生成、表格处理、翻译、模板填充，以及受控的业务系统集成。

## 社区版说明

通过私有化初始化流程创建的租户会被标记为 `community`：

- 不限制成员数量；
- 不启用计费和商业套餐限制；
- 支持自行配置模型服务；
- 数据和运行服务保留在部署者自己的环境中。

本仓库包括用户工作台、管理后台、对话与 Agent API、DSH Runtime Host、文档解析与检索服务，以及完整的 Docker 部署配置。

### 浏览器 Agent 与 Code Agent

私有化部署的 Web 工作台支持对话、研究、知识、文件和内容生成。如需使用**浏览器 Agent** 或 **Code Agent**，请下载安装 [MOVO Desktop](https://www.himovo.com/download.html)，并将它连接到你自行部署的 innovatex-harness 服务。

MOVO Desktop 为这些能力提供本地浏览器会话、代码工作区、项目终端和 Git 集成。该桌面客户端是独立分发的专有软件，源码不包含在本仓库中，也不属于社区版源码发布范围。

| 能力 | 私有化 Web 端 | MOVO Desktop |
| --- | :---: | :---: |
| 对话、研究与企业知识 | ✓ | ✓ |
| 文档理解与内容生成 | ✓ | ✓ |
| 浏览器 Agent | — | ✓ |
| Code Agent、本地项目、终端与 Git | — | ✓ |
| 是否需要私有化部署 innovatex-harness 服务 | ✓ | ✓，连接该服务 |
| 源码是否包含在本仓库 | ✓ | —，独立分发 |

## 系统架构

```mermaid
flowchart LR
    U[用户工作台] --> G[统一网关]
    A[管理后台] --> G
    G --> C[Chat API]
    G --> M[Admin API]
    C --> D[DSH Runtime Host]
    C --> P[文档服务]
    M --> P
    C --> S[(MongoDB / Redis / Weaviate)]
    M --> S
    P --> S
```

默认 Docker Compose 部署会启动 12 个服务：统一网关、两个 Web 应用、三个应用 API、DSH Runtime Host、文档 Worker、MongoDB、Redis、Weaviate，以及一次性的密钥初始化服务。

## 部署与运维

### 环境要求与平台说明

- Git
- Docker Desktop，或 Docker Engine 与 Docker Compose v2 及更新版本（支持 `docker compose` 和独立的 `docker-compose`）
- 至少 8 GB 可用内存
- 至少 20 GB 可用磁盘空间，用于镜像和应用数据
- 首次拉取时可以访问所选镜像源（默认 GHCR/Docker Hub，或 `--mirror cn` 对应的 ACR）
- 至少一个兼容模型 API 的访问凭证，用于完成初始化

初始化向导会检查部署状态，并引导你创建组织和初始账号、连接默认对话模型；还可以按需配置 Embedding、Rerank、Vision、图片生成和联网搜索服务。供应商凭证会加密后存储。

如果在离线环境或仅限局域网的环境中部署，请参阅[受限网络部署与初始化排查](deploy/RESTRICTED_NETWORKS.md)。

需要在另一台数据机上单独部署 MongoDB 和 Redis 时，请参阅[外置 MongoDB / Redis 部署脚本](deploy/docker/external-datastores/README.md)。

初始化完成后：

| 入口 | 默认地址 | 用途 |
| --- | --- | --- |
| 用户工作台 | `http://localhost:3000/` | 对话、研究、知识、文件和内容生成 |
| 管理后台 | `http://localhost:3000/admin/` | 用户、模型、知识、Skill、工具和治理配置 |
| 初始化向导 | `http://localhost:3000/admin/setup` | 仅用于首次初始化 |

### 常用运维命令

```bash
./movo status
./movo logs chat-api
./movo restart
./movo update     # 仅用于预构建镜像；使用本仓库源码时请重新构建
./movo fix       # 仅在升级提示会话序号冲突时使用；会暂时停止聊天
./movo backup /path/on/a/large-disk/movo-backup
./movo down       # 停止容器并保留数据
./movo down -v    # 确认后永久删除本部署的数据
```

生产部署应固定版本标签，不要直接使用 `latest`，升级前先备份数据。上游镜像的使用方法见[MOVO 快速开始](https://www.himovo.com/guide/getting-started.html)。

### 配置

默认本地部署不需要创建 `.env` 文件。如需修改公开端口、访问地址、镜像版本或数据卷前缀：

```bash
cp .env.example .env
```

```env
MOVO_PORT=3000
MOVO_PLUGIN_UI_PORT=3100
MOVO_VOLUME_PREFIX=movo
MOVO_IMAGE_PREFIX=ghcr.io/himovo/movo
MOVO_VERSION=vX.Y.Z
PUBLIC_BASE_URL=https://innovatex-harness.example.com
```

首次启动后应保持 `MOVO_VOLUME_PREFIX` 不变。DNS、TLS 证书和外部反向代理由部署者负责配置。
同一主机部署多个实例时，每个实例需使用不同的 `MOVO_PLUGIN_UI_PORT`。HTTPS 部署还需将 `MOVO_PLUGIN_UI_PUBLIC_ORIGIN` 设为独立的 HTTPS 地址，并由反向代理转发到插件页面网关端口。

## 从源码构建

本地构建主要面向贡献者和开发人员。使用下面的命令从源码构建并启动：

```bash
./movo up --build
```

如果只构建镜像但不启动服务：

```bash
./movo build
```

源码构建需要下载 Playwright、LibreOffice、Docling 和模型资源，因此会比使用预构建镜像消耗更多时间和磁盘空间。

## 仓库结构

| 路径 | 组件 |
| --- | --- |
| `apps/user-web/` | Vue 3 用户工作台 |
| `apps/admin-web/` | Vue 3 初始化与管理后台 |
| `services/chat-api/` | FastAPI 对话、任务、Agent、Skill 和 DSH 网关 |
| `services/chat-api/dsh/runtime-host/` | Node.js DSH Runtime Host |
| `services/admin-api/` | FastAPI 组织、用户、模型和平台管理 API |
| `services/document-parser/` | 文档解析、预览、检索 API 和 Worker |
| [`deploy/dsh/`](deploy/dsh/README.md) | innovatex-harness 的 DSH Desktop 插件、安装包与验收记录 |
| `deploy/` | 初始化与统一网关配置 |

## 参与贡献与支持

- [提交问题或功能建议](https://github.com/demonsxxxxxx/movo-platform/issues) · [贡献指南](CONTRIBUTING.md) · [安全策略](SECURITY.md)
- 上游参考：[MOVO 文档](https://www.himovo.com/guide/introduction.html) · [社区支持](SUPPORT.md)

提交前请按贡献指南完成相关检查，并运行 `python3 scripts/check_open_source_hygiene.py`。

## 许可证

MOVO 依据 [MOVO Community License](LICENSE) 提供源码。该许可证以 Apache License 2.0 为基础并附加了额外条件：未经书面授权，不允许将 MOVO 作为托管式多租户 SaaS 服务运营，不允许移除或修改所含前端中的 MOVO Logo 与版权声明，也不得将 MOVO 或其衍生版本作为主要产品，以 OEM、White-label（白标）或重新品牌的企业 Agent 平台向第三方商业销售。

由于存在这些附加限制，MOVO Community License 并非未经修改的 Apache License 2.0，也不应被描述为 OSI 认可的开源许可证。如需商业授权、多租户 SaaS 授权、OEM/白标分发或替换品牌，请联系 `support@himovo.com`。
