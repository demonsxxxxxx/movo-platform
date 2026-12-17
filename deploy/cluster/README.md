# MOVO 双节点上线与回退

适用于同一组织、独立 DSH 主机、共享 MongoDB 的 Web 版。先在隔离环境使用测试账号和样本文件。以下命令假定 chat-api 能读取共享配置，运维工具使用 Python 3.12。

## T05 与 T30　迁移和就绪

1. 默认不开启多节点。首次初始化只在单节点 A 完成。核对统一组织、登录和管理员签名密钥、模型网关签名、后台服务及文档服务和回调凭据。两台 chat-api 需要相同的共享凭据。原机独有的沙箱、DSH 存储目录不要共享挂载。附件与知识目录须使用相同的共享存储。测试 A 登录、B 读历史、注销后两端均拒绝。
2. 停止所有旧版写入、调度和后台恢复，核对外部工具回执并完成备份。从已加载 A 的 MongoDB 设置的独立维护容器依次执行下列命令。检查输出中 active 为 0，确认这些没有归属的旧会话均属于 A 后才能执行第二条。遇到活动轮次先核对处理，脚本不会强行改写。第二次应用应显示 updated 为 0。

```bash
python -m app.dsh_runtime.cluster_preflight --home-node A
python -m app.dsh_runtime.cluster_preflight --home-node A --apply --writers-stopped
```

3. 设置 MOVO_MULTI_NODE=1，MOVO_NODE_ID 各自为 A 或 B。MOVO_NODE_URLS 设为内部可达的地址表，如 `{"A":"http://app-a:8000","B":"http://app-b:8000"}`。先启动 A 验证，再启动 B。每台仅运行一个 chat-api 进程。保留会话归属节点的地址，即使该节点暂时下线。服务启动会拒绝未知归属及缺少租约字段的在途轮次。首次启动将共享配置的 HMAC 存入 movo_cluster_config。若后续节点校验失败，先检查挂载和组织。计划轮换时在全部写进程停止、备份旧设置后，由数据库管理员归档并移除 shared-config-v1 记录，再按顺序重新初始化两端。
4. 网关 /healthz 仅检查入口。chat-api /ready 检查 DSH 和集群数据库，并区分可用槽位及排空状态。网关 /readyz 代理 /ready/new，专供新会话的负载均衡探测。后两者对满载、排空返回 503。已有会话、取消和补读仍需可达。聊天代理禁止自动重投，外层代理同样禁用 POST 重试。

## T29 与 T31　排空、备份和单机回退

- 在目标节点 chat-api 容器内执行 `touch "${MOVO_DRAIN_FILE:-/tmp/movo-drain}"`，确认 /readyz 返回 503。先停新会话和调度，再核对活动绑定、工具回执及队列在途和延迟重试。停机前等待既有任务结束。跨容器重建时临时排空文件可能消失，须同时在外部入口摘除该节点。
- 故障回退时隔离 B 的 API、定时执行、恢复扫描、Worker 及 DSH，确认 B 不再产生写入。保持 A 使用识别租约的代码和原节点配置，只将 A 放入流量池。对仍属 B 的会话逐条确认检查点和外部回执，未确认时保留历史并停止重放。不能仅靠改写 home_node 恢复 DSH。
- 监测 sandbox_task_resources.archive_pending 与 sandbox_task_audits.cleanup_pending。资源所在节点恢复前不得手动清除待办。核对同名资源未被误删。释放凭据在失败后最多占用 5 分钟，扫描每分钟重试。未能确认释放的记录保持待处理。
- 冻结两端及外部写入，清空全部队列并保存 Redis 等辅助数据的恢复策略。检查 A、B 的未归档沙箱、独立密钥和额外挂载，对清单外的数据另做快照。将两个节点的运行目录、共享目录和密钥只读挂载到受限的备份环境。用 MongoDB Database Tools 的受限配置文件提供连接串。该脚本只备份一个数据库，其他数据库需分别备份。保留的归档含密钥，应加密存放、限权并单独保存校验摘要。

```bash
python deploy/cluster/snapshot.py backup /backup/run01 --writers-stopped \
  --mongo-config /secure/dump.yml --database gragentic \
  --storage /shared/storage --knowledge /shared/knowledge --secrets /secure/cluster \
  --runtime-a /readonly/a-runtime --runtime-b /readonly/b-runtime
python deploy/cluster/snapshot.py verify /backup/run01
python deploy/cluster/snapshot.py stage /backup/run01 /isolated/run01
```

仅在可信备份和全新隔离环境执行恢复。stage 只解包，不会连接恢复数据库。确认下列配置指向空的演练库且网络无法访问生产，再导入归档。恢复对应卷和配置，禁用外部副作用，重建向量索引。核对登录、历史、原会话追问、文件预览与跨节点检索，记录 manifest 的冻结时间、实测恢复时长和数据差异。

```bash
mongorestore --config=/secure/isolated-restore.yml --gzip --archive=/backup/run01/mongo.archive.gz
```

## T32　容量验收

compare_load.py 消费压测器导出的 JSONL。每一行对应一个逻辑请求，重试合并后再导出。group 使用 single、dual、survivor、transition，分别代表单机、双机、摘机后稳定窗口和切换窗口。kind 使用 short、long、tool、document。status 使用 ok、failed、rejected、cancelled。violations 由业务对账填入误终结、重复执行、过期写入和越权次数总和。不要写入业务文本或凭据。

```json
{"group":"dual","kind":"long","request_id":"case01","status":"ok","queue_ms":20,"ttft_ms":850,"mongo_reads":12,"model_limits":0,"violations":0}
```

三种稳定工况均按相同采样时长、相同配额和请求类型比例分别采集。首字时间仅针对成功的聊天请求。主动取消不计完成率，限流和失败计入分母。transition 单独报告，切换期间的计数与异常不可丢弃。每种负载至少重复三轮，先按相同到达率比体验，再选各自能满足质量标准且无持续排队增长的最大稳定负载比吞吐。以下阈值仅为示例。在等量测试中接近单机满完成率时，不应要求吞吐增长 20%。

```bash
python deploy/cluster/compare_load.py equal.jsonl --seconds 900 --min-completion .99 --max-latency-ratio 1.1 --min-throughput-ratio .99
python deploy/cluster/compare_load.py capacity.jsonl --seconds 900 --min-completion .99 --max-latency-ratio 1.1 --min-throughput-ratio 1.2
```

脚本输出指标和未达标项，存在问题时退出非零。它不生成业务流量，不能代替双机演练。
