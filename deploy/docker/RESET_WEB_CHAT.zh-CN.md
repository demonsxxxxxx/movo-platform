# MOVO 双节点切换时一次性清空旧 Web 对话

适用场景为企业已初始化、A 和 B 接入同一个 MongoDB、普通 Web 对话从两块本地卷切换到新的 NFS 目录。用户继续用原账号登录，从新对话开始。**只在一台应用机手动执行一次。** 全新空库、日常启动、扩容、镜像升级均跳过本步骤。不要把清空命令写入启动钩子或定时任务。

## 影响范围

| 对象 | 处理方式 |
| --- | --- |
| 当前企业所有用户的 Web 对话 | 以 `chat_sessions.main_id` 和会话 ID 为边界，删除对话、消息、协作者关系、执行记录、运行时绑定和事件。原对话从本人及参与者的列表消失，旧链接无法再打开原对话。 |
| 保留的数据库内容 | 账号、登录态、组织、权限、配置、知识库、文档、上传记录、定时任务定义、其他企业的数据。能识别为桌面、远程设备、Code 或有 Code 历史快照的会话也保留，预览中计为 `protected_chats`。 |
| 文件和其他服务 | 不清空 Redis，不删除附件、业务目录、旧卷、插件 HOME 或 NFS 文件。旧消息里的附件入口随消息消失，应单独核验业务资料的访问路径。旧卷只做备份，禁止把两台机器的 JSONL 混入新目录。 |

删除范围固定为 `kernel_event_projections`、`kernel_event_inbox`、`session_participants`、`execution_logs`、`execution_runs_v3`、`chat_messages`、`agent_kernel_bindings` 和 `chat_sessions`。每个集合同时限定企业及清单中的会话 ID。没有对应会话根记录的历史孤立数据不会被全表清理。脚本只支持已完成初始化且 `main_id` 明确、非 `default` 的企业。

## 1. 准备新目录和停写窗口

1. 在两机确认相同镜像版本、部署密钥、外部 MongoDB 和 Redis、附件与业务存储。基础 Compose 中的 MongoDB 指向 `mongo:27017`，仅追加共享盘配置不会切到数据机。核对现场实际使用的 Compose 覆盖文件、项目名和密钥。凭据不要粘贴到命令行或工单。
2. 准备独立的空目录，按[共享存储说明](RUNTIME_SHARED_STORAGE.md)在 A、B 双向验证同一 NFS 导出、硬链接、跨机互斥和容器入口的写入及 `chown` 权限。保持当前未启用 Sandbox 的运行方式。启用 Sandbox 需另验工作区路径和会话恢复。插件资料、个人空间和附件存储要单独验收。
3. Nginx 进入维护状态，暂停定时调度和其他入口。排空运行中、待审批或挂起的轮次和任务。停掉 A、B 的应用写入进程、后台任务和自动恢复进程，保留数据机服务。确认没有自动拉起或第三个写入者。禁用绑定旧会话的固定任务，新会话建好并重新绑定后再启用。
4. 在同一停写窗口备份并核验 MongoDB、两台旧卷、附件与站点配置，保留可恢复副本。两个确认参数表示操作人已完成这些检查，脚本无法替你操作 Nginx、验证备份或阻止其他机器写入。

## 2. 从 A 预览

从现场部署根目录用 Bash 操作。独立分发时把 `reset-web-chat.sh` 和 `reset_web_chat.py` 放在同一目录。脚本经 Docker Compose 调用已有的 `chat-api` 镜像和入口加载站点配置，只运行传入的 Python，禁止拉镜像和启动依赖。确保该镜像已在本机，且从这个容器能访问数据机。

以下路径、项目名和两个标识需要替换为现场值。数据库名来自预期的 `MONGODB_DB`，企业标识来自目标库 `system_bootstrap` 中 `_id=singleton` 且 `completed=true` 的 `main_id`。请独立核实它们属于目标数据机。脚本只核对库名、企业和清单，无法区分内容完全相同的克隆库。

```bash
export MOVO_SHARED_RUNTIME_ROOT=/mnt/movo-shared/dsh-runtime-new
export MOVO_DSH_SESSION_IDLE_SECONDS=60
EXPECTED_DB='替换为目标库名'
EXPECTED_MAIN_ID='替换为企业标识'
scope=(--database "$EXPECTED_DB" --main-id "$EXPECTED_MAIN_ID")
site=(--env-file /path/to/site.env -p movo-a
      -f docker-compose.yml
      -f /path/to/site.compose.yml
      -f deploy/docker/compose.shared-runtime.yml)
reset_script=deploy/docker/reset-web-chat.sh
docker compose "${site[@]}" config --quiet
bash "$reset_script" "${scope[@]}" -- "${site[@]}"
```

保留站点已有的全部覆盖文件，离线站点也要保留 `-f offline-compose.json`，共享挂载文件放最后。脚本的 `--` 后只接带独立值的 Compose 参数，不能加 `up`、`down` 或服务名。预览只读，查看输出最后一行 JSON。

| 返回状态 | 处理 |
| --- | --- |
| `preview` | 核对八个集合的 `counts`、保留数量和空的 `blockers`。核对预期数量，尤其是意外为零或过大的情况。记录本次的 `plan`。 |
| `blocked` | 退出码为 2。根据 `blockers` 处理活动对话、运行时绑定、未决审批、挂起任务、固定任务或排队中的运行。完成后重新停写、备份并预览。 |
| `interrupted_or_running` | 已有未完成清单，退出码为 2。确认原进程和其他操作者都已停止后再依照第 4 节处理。 |
| `already_complete` | 此企业已清空过，显示首次清单数量，不会删除后来新建的会话。不要手动移除完成标记。 |

## 3. 执行一次

在同一终端、同一停写窗口内填入刚复核的 64 位摘要。执行时会重新计算范围，清单不符会拒绝。**此步会实际删除数据库记录。**

```bash
PLAN='替换为上一步返回的完整摘要'
bash "$reset_script" "${scope[@]}" --apply "$PLAN" \
  --writers-stopped --backup-verified -- "${site[@]}"
```

只有返回 `complete` 且核对删除数量无误才能放行。脚本先把选定 ID 记入 `movo_web_chat_resets`，每批最多 2,000 个会话，先删除依赖记录，再删除会话本身，最后复查并将清单标记为完成、移除 ID 数组。清单超过 MongoDB 单文档上限时在删除前拒绝。已完成的企业即使重复传入原命令也会直接返回 `already_complete`。

## 4. 中断与回退

此操作兼容单机 MongoDB，跨集合删除没有全局事务。任何异常都要保持停写，先用第 2 节命令查询状态。确认原进程已经退出、备份可用、期间没有恢复写入且仍需继续时，取回原清单的 `plan` 执行下列命令。禁止并发续跑。

```bash
bash "$reset_script" "${scope[@]}" --resume "$PLAN" \
  --writers-stopped --backup-verified -- "${site[@]}"
```

续跑只处理原清单的 ID，`removed_this_run` 仅统计本次删除。若检测到异常增长、受保护会话或停写期间有其他写入，先离线核对。若决定回退，停止所有写入，保留切换后的增量，再按同一时间点恢复数据库、原卷、附件和配置。仅切回旧卷无法恢复数据库中的对话。已放行业务后不能直接用旧备份覆盖新数据。

## 5. 验收再放量

- 沿用原企业和账号，不重跑 `/admin/setup`。保持业务流量关闭，按站点原启动命令带上共享挂载，先起 A，再起 B。确认两边 `chat-api` 与 `dsh-runtime-host` 都把同一共享目录挂到 `/data/dsh-runtime`。
- 用原账号和原协作者刷新页面，检查本人和共享列表、旧链接、登录、知识库与业务文件。检查被禁用的固定任务，重新指定新会话再恢复调度。
- A 上新建对话并发送随机代号，B 上追问时不复述代号。先试立即切换，再等 A 释放锁后重试，并反向验证 B → A。核对原生会话 ID、绑定和上一轮问答均保留，确认每轮只执行一次。
- 原主干的空闲释放默认 60 秒，扫描间隔最长约 30 秒，订阅、审批等会延长等待。A 持锁时 B 仍可能返回忙。若要求立即切机无感续问，还需按会话转发到持有节点或显式交接。出现空白重绑、双写、持续持锁或资料不可访问时继续维护，先排查再开放 VDI 流量。
