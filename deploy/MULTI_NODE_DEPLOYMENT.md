# MOVO 多节点试部署说明

## 交付范围

本包包含环境模板、校验脚本、Compose 共享数据配置、集群预检、文档队列切换、备份恢复和验收记录。默认保持单节点行为和 legacy 文档队列。试部署阶段不接收生产流量。

## 拓扑约束

A、B 共享 MongoDB、Redis、Weaviate、知识文件目录和 runtime.env。每台机器只运行一个 chat-api 进程。DSH Runtime Host、DSH 运行目录和沙箱工作目录保持本机私有。

## 1. 准备环境

~~~bash
cp deploy/env/movo-multinode.env.example .env
chmod 600 .env
mkdir -p /srv/movo/secrets /srv/movo/knowledge
chmod 700 /srv/movo/secrets
deploy/env/validate-multinode-env.sh .env
docker compose --env-file .env config --quiet
~~~

两台应用节点的共享地址、知识目录和 runtime.env 必须一致。只把 MOVO_NODE_ID 分别设为 A、B。MongoDB、Redis、Weaviate 各保留一套。

## 2. 初始化 A

~~~bash
docker compose --env-file .env up -d bootstrap
docker compose --env-file .env --no-deps up -d dsh-runtime-host chat-api admin-api document-api document-worker gateway
docker compose --env-file .env ps
~~~

A 的 bootstrap 完成后，将 secrets/runtime.env 通过受控方式复制到 B 的相同路径。完成组织初始化后执行：

~~~bash
docker compose --env-file .env exec -T chat-api python -m app.dsh_runtime.cluster_preflight --home-node A
docker compose --env-file .env exec -T chat-api python -m app.dsh_runtime.cluster_preflight --home-node A --apply --writers-stopped
~~~

## 3. 启动 B

~~~bash
deploy/env/validate-multinode-env.sh .env
docker compose --env-file .env --no-deps up -d dsh-runtime-host chat-api admin-api document-api document-worker gateway
docker compose --env-file .env ps
~~~

按以下顺序验收：

1. A、B 的 /ready 正常。
2. movo_nodes 每个节点 ID 只有一个有效实例。
3. A 创建会话，B 读取历史和订阅。
4. B 创建会话，A 读取历史。
5. A 排空后新会话只进入 B。
6. 同一请求在 A、B 重试只产生一条消息和一轮执行。
7. 取消、断线补读、节点重启和租约过期均有记录。

## 4. 文档队列

首轮保持 MOVO_DOC_PROCESSING_QUEUE_MODE=legacy。确认共享 Redis、知识目录和回调地址后，再启动独立消费者：

~~~bash
docker compose --env-file .env --profile document-split up -d document-preview-worker document-parse-worker document-index-worker
bash deploy/cli/document-queues.sh status
bash deploy/cli/document-queues.sh check split
~~~

积压、延迟重试和在途任务完成对账后，才把生产者切到 split。旧任务无租约时，停止旧消费者并确认副作用后才允许显式接收。

## 5. 排空和回退

触发节点排空后，确认新会话就绪探针返回 503。故障节点先隔离 API、调度、恢复扫描和 Worker，确认它不再写共享数据。未确认的外部动作、取消和执行中轮次保留人工核对记录，不自动重放。队列回退使用 deploy/cli/document-queues.sh legacy。

## 6. 证据

保存版本和镜像摘要、节点与实例 ID、脱敏环境摘要、Compose 状态、ready 输出、绑定和租约记录、队列对账、备份清单及回退结果。密钥、连接密码、用户内容和文件 URL 必须脱敏。

真实双机故障、跨机文件访问、外部工具副作用和容量指标需要在部署环境实测后才能放量。
