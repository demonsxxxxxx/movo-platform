# innovatex-harness · 启动独立的 MongoDB 和 Redis 容器

在已运行 Docker、已挂载 `/data` 的 Linux 数据机上，从仓库根目录执行。每次执行启动一个容器，目录名就是容器名；请为每个实例指定新的目录。执行账号需要能操作 Docker，并能在目标目录的父目录下创建文件。

```bash
bash deploy/docker/external-datastores/start.sh mongo /data/movo-mongo-test
bash deploy/docker/external-datastores/start.sh redis /data/movo-redis-test
docker ps --filter name=movo-mongo-test --filter name=movo-redis-test
```

| 服务 | 默认镜像版本 | 容器内端口 | 数据目录 |
| --- | --- | --- | --- |
| MongoDB | `7.0.48` | `27017` | `/data/movo-mongo-test/db` 和 `/data/movo-mongo-test/configdb` |
| Redis | `7.4.2-alpine` | `6379` | `/data/movo-redis-test/data`，启用 AOF |

镜像不存在时脚本会拉取镜像；使用获准的镜像源时，可分别设置 `MOVO_EXTERNAL_MONGO_IMAGE`、`MOVO_EXTERNAL_REDIS_IMAGE`。脚本遇到同名容器或已有数据目录会退出，不会覆盖数据；重启现有实例用 `docker start` 或 `docker restart`。

**运维交接：** 脚本只启动容器和挂载数据，不发布宿主机端口，不创建数据库账号，不要求证书，也不会改防火墙或 innovatex-harness 的连接配置。应用接入前，由基础架构同事配置认证、TLS（如需）、可访问的网络及端口。容器健康只代表进程能响应，不能代替 innovatex-harness 的实际连通及读写验证。

55 上已运行的 MongoDB `37017` 和 Redis `16379` 是之前部署的实例，继续沿用原来的配置和数据目录；不要用此脚本覆盖。
