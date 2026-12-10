# 在独立数据机部署 MongoDB 和 Redis

这里记录 `28372` 验证环境使用的部署方式：在数据机上分别启动 MongoDB 和 Redis，MOVO 应用节点通过内网连接。脚本根据 55 上的现用容器配置整理，用于**新建实例**；不会接管现有容器或导入旧数据。Weaviate、附件和工作区仍由 MOVO 部署管理。

| 服务 | 脚本默认端口 | 55 上的现用数据路径 | 持久化与认证 |
| --- | --- | --- | --- |
| MongoDB 7.0.48 | `37017` | `/data/movo-extmongo-s55/db`、`configdb` | TLS + 用户认证；应用账号只读写 `gragentic`，管理员账号单独保管。 |
| Redis 7.4.2 | `16379` | `/data/movo-extredis-s55/data` | 只开 TLS 端口，默认用户禁用；AOF 每秒刷盘，`256mb`、`noeviction`。 |

## 启动新实例

1. 在 Linux 数据机准备 Docker、Bash、OpenSSL、`ip`、`ss` 和 `findmnt`，确认 `/data` 已挂到数据盘。在已有服务的机器上，使用**新的数据目录和空闲端口**。同一个数据库数据目录只交给一个实例写入。
2. 用已有的内部 CA 为部署 IP 签发服务端证书。把 `ca.crt`、含必要中间证书的 `server.crt` 和 `server.key` 放在主机的私有目录；证书 SAN 必须包含客户端连接的 IP。可以为两个服务提供不同的证书目录。不要把私钥、密码或带凭据的连接串放进仓库。
3. 在数据机预拉取镜像或用 `docker load` 导入。脚本运行时只使用本地镜像，不主动联网下载。

   ```bash
   sudo docker pull public.ecr.aws/docker/library/mongo:7.0.48
   sudo docker pull registry.cn-beijing.aliyuncs.com/himovo-cn/movo-redis:7.4.2-alpine
   ```

4. 从仓库根目录执行。`DATA_IP` 是数据机上分配的内网 IPv4，`MONGO_TLS_DIR`、`REDIS_TLS_DIR` 是步骤 2 的绝对路径。先确保数据端口只允许获准的 MOVO 主机访问。脚本用 Docker host 网络，只绑定所填地址和 `127.0.0.1`，不修改主机防火墙。

   ```bash
   sudo bash deploy/docker/external-datastores/start.sh mongo /data/movo-mongo-test "$DATA_IP" "$MONGO_TLS_DIR" 47017
   sudo bash deploy/docker/external-datastores/start.sh redis /data/movo-redis-test "$DATA_IP" "$REDIS_TLS_DIR" 26379
   sudo docker ps --filter name=movo-mongo-test --filter name=movo-redis-test
   ```

   目录名也是容器名。脚本生成的密码保存在各自的 `secrets/` 内：MongoDB 是 `admin.password` 和 `movo.password`，Redis 只有 `movo.password`。不要输出到共享终端、日志或聊天。若初始化没有完成，先检查新目录和容器日志；脚本不会删除数据或在已有目录上重跑。

## 让 MOVO 使用新服务

脚本只管数据机。`28372` 的 MOVO 接入通过现场的私有 Compose 覆盖完成；新部署需准备自己的覆盖文件，不要直接修改仓库默认的 `docker-compose.yml`。

- **MongoDB：** `chat-api` 设置 `MONGODB_URI`，`admin-api` 设置 `ASKAI_ADMIN_MONGODB_URI`，`document-api` 和 `document-worker` 设置 `MOVO_DOC_PROCESSING_MONGODB_URI`。四者使用同一个外库、`movo` 用户和参数 `authSource=gragentic`、`tls=true`。把 CA 证书只读挂到这四个容器，URI 的 `tlsCAFile` 填**容器内路径**。
- **Redis：** 使用专供这一套 MOVO 的 Redis。`admin-api` 设置 `ASKAI_ADMIN_REDIS_URL`，`document-api` 和 `document-worker` 设置 `MOVO_DOC_PROCESSING_REDIS_URL`。连接串用 `rediss`、`movo` 用户和 DB `0`；文档队列的连接参数为 `ssl_cert_reqs=required`、`ssl_ca_certs=<容器内 CA 路径>`、`ssl_check_hostname=true`。`noeviction` 会在内存用尽时拒绝写入，不会为了腾空间丢弃任务；使用量上升时需要监控并评估上限。
- **验收：** 等容器健康后，从 MOVO 的实际网络使用应用账号读写。再发一轮对话并刷新历史；提交一次文档任务并确认 Worker 能取到任务和返回结果。Docker 健康状态只验证监听和 TLS，不能代替应用账号或队列验收。

## 重启、备份和切回

现有实例用 `docker start <容器名>` 或 `docker restart <容器名>`，不要重跑新建脚本。切换已有 MOVO 的数据库前先停写并备份，等文档队列处理完再切换 Redis。MongoDB 用独立的备份/恢复流程，Redis 的 AOF 需要单独保护；数据库备份不包含 MOVO 的文件卷。若新库已开始接受需要保留的写入，不能直接切回旧库，先确定如何同步这些写入。55 上的现用服务无需因为收录脚本而重建。
