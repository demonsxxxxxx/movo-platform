# MOVO 多节点环境文件说明

## 文件

- movo-multinode.env.example 提供双节点、共享数据面和文档队列变量模板。
- validate-multinode-env.sh 在启动前拒绝占位值、错误节点表和缺失挂载。

## 使用

~~~bash
cp deploy/env/movo-multinode.env.example .env
chmod 600 .env
mkdir -p /srv/movo/secrets /srv/movo/knowledge
chmod 700 /srv/movo/secrets
deploy/env/validate-multinode-env.sh .env
docker compose --env-file .env config --quiet
~~~

A、B 必须共享 MongoDB、Redis、Weaviate、知识目录和 runtime.env。只有 MOVO_NODE_ID 分别填写 A、B。MOVO_NODE_URLS 使用两台应用节点之间可达的内部 origin。

bootstrap 首次启动会在 MOVO_DEPLOYMENT_SECRETS_MOUNT/runtime.env 生成服务密钥。A 启动完成后，用受控的密钥传输方式复制到 B。外部数据库和模型密码由密钥管理系统注入。模板中的 CHANGE_ME 不是有效配置。
