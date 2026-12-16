<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/innovatex-harness-dark.png">
    <img src="assets/innovatex-harness.png" alt="InnovateX Harness" width="520">
  </picture>
</p>

<h1 align="center">innovatex-harness</h1>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a> · <a href="#quick-start">Quick start</a> · <a href="#architecture">Architecture</a> · <a href="deploy/dsh/README.md">Desktop plugins</a>
</p>

innovatex-harness is a self-hosted enterprise agent platform built on [MOVO Community Edition](https://github.com/himovo/movo) and DeepSeek Harness (DSH). Teams can search internal documents, call tools and produce reports or spreadsheets in one workspace. Administrators manage models, knowledge sources, permissions and usage by organization.

This fork includes an [enterprise sign-in and MCP Connector pilot](deploy/docker/ENTERPRISE_IDENTITY_PILOT.md), a [desktop conversation bridge](deploy/dsh/desktop-turn-bridge/README.md) and [standalone database scripts](deploy/docker/external-datastores/README.md). Each integration has its own setup instructions.

## Quick start

Install Git and Docker Compose v2, then run these commands on Linux, macOS or Ubuntu under WSL 2 on Windows:

```bash
git clone https://github.com/demonsxxxxxx/movo-platform.git
cd movo-platform
chmod +x movo
./movo up --build
```

Open the [setup wizard](http://localhost:3000/admin/setup) to create an organization, set up an administrator and connect a default chat model.

**Keep `--build` to run this fork.** Without it, `./movo up` uses prebuilt images that default to upstream MOVO. The `--mirror cn` option is for prebuilt images only. Existing installations keep the `movo` launcher, `MOVO_*` settings and volume names.

## Platform capabilities

| Capability | What you can do |
| --- | --- |
| DSH-native Agent runtime | Use planning, tool calls, Skills, sub-agents and governed execution through the bundled DSH Runtime Host. |
| Enterprise knowledge and research | Search internal documents and public sources, run multi-round research, retain citations and inspect supporting evidence. |
| Document and multimodal intelligence | Parse PDF, DOCX, XLSX, PPTX, CSV and Markdown files, including images, charts and other visual content. |
| Content and file generation | Create reports, articles, PPTX presentation files, spreadsheets, PDFs and Markdown deliverables. |
| Skills, Tools and MCP | Reuse workflows and connect HTTP or MCP services to business systems. |
| Automation and governance | Schedule tasks, require approval for sensitive tool actions, trace executions and retain generated artifacts. |
| Enterprise administration | Manage organizations, users, roles, models, knowledge, Skills, Tools, audit records and runtime health. |

Typical use cases include enterprise knowledge Q&A, policy and project-material retrieval, multi-source research, competitive analysis, report and presentation generation, spreadsheet processing, translation, template filling and controlled system integration.

## Community Edition

A tenant created by the self-hosted setup flow is marked as `community`:

- no member-count limit;
- billing and commercial plan enforcement are disabled;
- self-managed model connections are enabled;
- data and runtime services remain in your own deployment.

The repository includes the Web user workspace, administration console, conversation and Agent APIs, DSH Runtime Host, document parser and retrieval services, and Docker deployment configuration.

### Browser Agent and Code Agent

The self-hosted Web workspace supports chat, research, knowledge, files and content generation. To use **Browser Agent** or **Code Agent**, install [MOVO Desktop](https://www.himovo.com/en/download.html) and connect it to your self-hosted innovatex-harness service.

MOVO Desktop provides the local browser session, code workspace, project terminal and Git integration required by these capabilities. It is distributed separately as proprietary software; its source code is not included in this repository and is not part of the Community Edition source release.

| Capability | Self-hosted Web | MOVO Desktop |
| --- | :---: | :---: |
| Chat, research and enterprise knowledge | ✓ | ✓ |
| Document understanding and content generation | ✓ | ✓ |
| Browser Agent | — | ✓ |
| Code Agent, local projects, terminal and Git | — | ✓ |
| Requires a self-hosted innovatex-harness service | ✓ | ✓, connects to that service |
| Source included in this repository | ✓ | —, distributed separately |

## Architecture

```mermaid
flowchart LR
    U[User workspace] --> G[Gateway]
    A[Admin console] --> G
    G --> C[Chat API]
    G --> M[Admin API]
    C --> D[DSH Runtime Host]
    C --> P[Document services]
    M --> P
    C --> S[(MongoDB / Redis / Weaviate)]
    M --> S
    P --> S
```

The default Docker Compose deployment starts 12 services: the gateway, two Web applications, three application APIs, the DSH Runtime Host, a document worker, MongoDB, Redis, Weaviate and a one-time secret bootstrap service.

## Deployment and operations

### Requirements and platform notes

- Git
- Docker Desktop, or Docker Engine with Docker Compose v2 or newer (`docker compose` or standalone `docker-compose`)
- at least 8 GB of available memory
- at least 20 GB of available disk space for images and application data
- network access to the selected image registries during the initial image pull (GHCR/Docker Hub by default, or ACR with `--mirror cn`)
- credentials for at least one compatible model API to complete setup

The setup wizard checks the deployment and guides you through creating the organization and initial accounts, connecting a default chat model, and optionally configuring embedding, reranking, vision, image generation and Web search providers. Provider credentials are encrypted before storage.

For offline or LAN-only installs, see [restricted-network deployment and setup troubleshooting](deploy/RESTRICTED_NETWORKS.md).

For a separate database host, see the [standalone MongoDB and Redis scripts](deploy/docker/external-datastores/README.md) (in Chinese).

After setup:

| Entry | Default URL | Purpose |
| --- | --- | --- |
| User workspace | `http://localhost:3000/` | Conversations, research, knowledge, files and content generation |
| Admin console | `http://localhost:3000/admin/` | Users, models, knowledge, Skills, Tools and governance |
| Setup wizard | `http://localhost:3000/admin/setup` | First-run initialization only |

### Common operations

```bash
./movo status
./movo logs chat-api
./movo restart
./movo update     # Prebuilt images only; rebuild from source to keep this fork
./movo fix       # Only for sequence conflicts reported during upgrade; pauses chat
./movo backup /path/on/a/large-disk/movo-backup
./movo down       # Stop containers and preserve data
./movo down -v    # Permanently delete deployment data after confirmation
```

For production, pin a release tag instead of using `latest`, and back up data before upgrades. For upstream images, see the [MOVO deployment guide](https://www.himovo.com/en/guide/getting-started.html) for setup details.

### Configuration

The default local deployment does not require an `.env` file. To change the public port, canonical URL, image version or volume prefix:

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

Keep `MOVO_VOLUME_PREFIX` stable after first startup. DNS, TLS certificates and the external reverse proxy remain the deployment operator's responsibility.
Set a distinct `MOVO_PLUGIN_UI_PORT` for each deployment on the same host. For HTTPS, configure `MOVO_PLUGIN_UI_PUBLIC_ORIGIN` to a separate HTTPS origin routed to the plugin UI gateway port.

## Build from source

Building locally is intended for contributors and developers. Build and start
the source tree with:

```bash
./movo up --build
```

To build the images without starting the services:

```bash
./movo build
```

Source builds download Playwright, LibreOffice, Docling and model assets, so they need substantially more time and disk space than the prebuilt-image path.

## Repository layout

| Path | Component |
| --- | --- |
| `apps/user-web/` | Vue 3 user workspace |
| `apps/admin-web/` | Vue 3 setup and administration console |
| `services/chat-api/` | FastAPI conversation, task, Agent, Skill and DSH gateway |
| `services/chat-api/dsh/runtime-host/` | Node.js DSH Runtime Host |
| `services/admin-api/` | FastAPI organization, user, model and platform management API |
| `services/document-parser/` | Document parsing, preview, retrieval API and worker |
| [`deploy/dsh/`](deploy/dsh/README.md) | innovatex-harness DSH Desktop plugins, downloads, and pilot verification |
| `deploy/` | Bootstrap and gateway configuration |

## Contributing and support

- [Report a bug or request a feature](https://github.com/demonsxxxxxx/movo-platform/issues) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
- Upstream resources: [MOVO documentation](https://www.himovo.com/en/guide/introduction.html) · [Community support](SUPPORT.md)

Before submitting a change, run the relevant checks in the contribution guide, including `python3 scripts/check_open_source_hygiene.py`.

## License

MOVO is source-available under the [MOVO Community License](LICENSE), based on Apache License 2.0 with additional conditions. Without written authorization, the license does not permit operating a hosted multi-tenant SaaS offering, removing or modifying the MOVO logo and copyright notices in the included frontends, or selling MOVO or a derivative as an OEM, white-label, or rebranded enterprise Agent platform whose primary product is MOVO itself.

These additional restrictions mean that the MOVO Community License is not the unmodified Apache License 2.0 and should not be represented as an OSI-approved open-source license. For commercial licensing, multi-tenant SaaS authorization, OEM or white-label distribution, or alternative branding rights, contact `support@himovo.com`.
