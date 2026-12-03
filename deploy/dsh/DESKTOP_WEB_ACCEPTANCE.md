# DSH Desktop → MOVO Web：验收报告与下一步

**试点结果（2026-12-03）：真实 DSH Desktop 通过插件 `0.1.2` 把一轮问答保存到 72。此前已验证完全退出 DSH 后仍可通过私有链接回看。72 现已上线左侧「桌面会话记录」；同一真实 AD 账号从无参数首页进入，不用预先拿链接即可查到并回看这一轮。同租户另一真实账号的访问隔离仍待验证。**

## 已验收

测试环境：本机 Windows，InnovateX Harness `0.2.1-alpha.1.20261125.1`（安装包标识 `@deepseek-ai/dsh-desktop`），MOVO 72 内网试点。结果只覆盖本次安装版本、测试账号和入口。

| 日期 | 真机操作 | 实际结果 |
| --- | --- | --- |
| 2026-12-02 | 用桌面自带的 `dsh.cmd plugin --profile desktop add` 安装[只读探针](desktop-session-probe/README.md)，从桌面界面发送指定测试句。 | 探针通过 `session/event` 收到同一原生会话的 `user/message`（113）、有文本的 `assistant/message`（119）和 `turn/end`（121，`complete: true`）。日志只留事件类型、序号和随机测试标识。 |
| 2026-12-03 | Web 通过 Windows AD 免登；桌面插件通过 `enterpriseAuth.accessToken()` 获取自身凭据。两端分别调用 MOVO 现有员工登录入口 `POST /askai-api/api/auth/enterprise/login/user`。 | 两端均返回 HTTP `200` 并获得各自的 MOVO 会话；返回的 `userId` 和 `mainId` 分别完全一致。桌面未借用浏览器令牌。两边的测试会话已注销，临时身份探针已卸载。 |

前两次桌面探针测试未上传问答，原来的探针会话不会出现在 MOVO Web。

## 首版实现：三处改动，一轮闭环

```text
DSH Desktop 原会话 → 外部插件捕获一轮已完成的测试问答
                 → MOVO chat-api 认证、按本人归属持久化
                 → MOVO Web 登录后读取同一条私有记录
```

| 改哪里 | 最小改动 | 复用与边界 |
| --- | --- | --- |
| **DSH Desktop 外部插件** | 在 `deploy/dsh/` 下新增独立桥接插件，沿用[探针](desktop-session-probe/index.js)验证过的事件订阅。试点只匹配一条明确指定的测试消息；正常结束后仅上报用户问题和助手回答。使用桌面自身凭据换取 MOVO 原生会话。 | 复用 DSH 插件安装机制、`session/event` 和 Host 的 `enterpriseAuth.accessToken()`。不修改安装包、原生会话运行时或 `dsh-mcp-connector`。不扫描历史；上报正文不包含工具事件、文件或凭据，凭据仅用于现有登录和请求鉴权。 |
| **MOVO 后端 `services/chat-api`** | [私有写入、列表和详情接口](../../services/chat-api/app/api/endpoints/desktop_turns.py)沿用[终端用户鉴权](../../services/chat-api/app/api/principal.py)。服务端先按 `main_id`、`owner_user_id` 隔离再分页查询，列表只含短预览和时间，不返回回答。详情再按记录 ID 匹配，重试以提交 ID 去重。 | 复用[现有 AD 登录](../../services/chat-api/app/api/endpoints/enterprise_login.py)和 MongoDB。沿用原试点开关；新增索引随启动创建，不迁移数据，不改普通聊天写入、桌面 Code 绑定或原快照分享。 |
| **MOVO Web `apps/user-web`** | 从左侧「桌面会话记录」进入独立列表 `/desktop-history`。点开后可以刷新详情并返回列表。仍支持 `/?desktop-turn=<记录 ID>`，记录 ID 不是分享令牌。 | 复用 Web 登录态及[现有快照阅读组件](../../apps/user-web/src/components/session/SessionSnapshotConversation.vue)。不是 Web 插件，不混入普通会话列表，不提供发送框。 |

### 首版验证结果

| 环节 | 已验证的结果 |
| --- | --- |
| 72 部署 | 仅更新 MOVO `chat-api` 和 `user-web`，两者健康；新接口拒绝未登录请求（`401`）。 |
| 接口幂等与纯文本展示（合成数据） | 用真实 Web 域账号直接向 72 的新接口提交合成问答。两次并发提交返回同一记录 ID；复用提交 ID 却改正文，返回 `409`。原账号打开并刷新只读入口，均可看到同一轮问答，类似 HTML 的内容按纯文本显示。未在真实桌面上人为制造断线。 |
| 隔离 | 自动测试验证同租户另一账号返回 `404`，未登录或已注销的会话返回 `401`。同租户另一真实域账号尚未在 72 上验证。 |
| 桌面首发（`0.1.1`） | 2026-12-03 16:25（北京时间），原生会话收到测试问题，助手回复 `MOVO-BRIDGE-OK` 并正常结束。DSH 在真实问题之后插入了 `source.kind=time-context` 的 `user/message` 事件，旧版当成第二条用户消息，记录 `skipped / no_completed_text_turn`，未上传。 |
| 桌面实发并保存（`0.1.2`） | 16:35 启动后插件记录 `armed`。16:45 用户在已有桌面会话重发指定测试句；原生事件记录问题（140）、时间上下文（141）、回复（143）和正常结束（145）。插件写入 `saved` 回执并返回 72 的私有链接。修复只忽略 `time-context`，不放宽第二条真实用户消息的过滤；插件测试 9 项通过。72 未因这次修复重新部署。 |
| 完全退出后回看（真实桌面上报） | 16:48 通过 DSH 的「应用 → 退出」正常关闭，确认 DSH Desktop 进程数为 0。随后用隔离的 Edge 浏览器走真实 Windows AD 免登，打开并刷新回执里的链接，记录接口两次均返回 `200`。页面逐字显示测试问题和 `MOVO-BRIDGE-OK`，标为只读，没有输入框或发送按钮。验证结束时 DSH 仍未运行；测试 Web 会话已注销。 |
| 从首页查找（72 已上线） | 真实 AD 账号从无参数首页 `/` 进入，点击左侧「桌面会话记录」，在列表找到 16:45 的实际桌面问答。列表、点击详情和刷新详情均返回 `200`。核对原问题、`MOVO-BRIDGE-OK`、只读状态和返回列表；测试 Web 会话已注销。此次测试没有再次关闭用户已重新启动的 DSH；完全退出后的持久化由上项独立验证。 |
| 新列表回归 | 本地 API 测试覆盖分页、预览、跨账号和跨租户隔离。浏览器使用模拟数据验证键盘进入、翻页、关闭试点后不显示导航，以及旧私有链接。72 上未登录访问列表和详情均返回 `401`。 |

72 沿用原 Compose 配置；本次侧栏发布新增最后一层覆盖，只更新 `chat-api` 和 `user-web`。如需撤回侧栏并保留专用链接，在 72 执行 `bash /data/movo-enterprise-pilot/release/.codex-tmp/01a23492-8a26-78a0-9b8a-df02742b7d26/desktop-history-v1/rollout.sh rollback`。回滚不删除记录或数据卷。

**为什么不是只改插件？** 插件能收到并上报问答，但关掉桌面后，必须由 MOVO 持久保存并检查访问权限。现有[快照分享接口](../../services/chat-api/app/api/endpoints/session_snapshots.py)创建时要求 MOVO 桌面 Code 绑定；读取按租户和分享令牌查找，不要求是所有者。可以复用它的展示组件，但不能沿用这条分享接口来做本人私有历史。也不把试点记录伪装成可续聊的普通 MOVO 会话：这一阶段只验证回看，不接管桌面执行。

升级时，主要复查 DSH 插件的事件与登录凭据接口，以及 MOVO 新路由、页面入口和复用组件；不需要重打 DSH 安装包。部署沿用现有试点入口，不调整认证或网络架构。

## 剩余验收与下一步

请同组织的另一位同事用自己的 AD 账号登录 MOVO。确认左侧列表没有本轮记录，再打开本轮私有链接，应看到「无法查看这条记录」。浏览器网络面板中的 `GET /askai-api/api/desktop-turns/<记录 ID>` 应返回 `404`；网页状态不能代替接口状态。只需记录接口状态，不传请求头或令牌。

Web → 原桌面会话续聊的实现与验收路径另行确认。设备配对、在线状态、完整会话同步、文件和审批不在此阶段。
