#!/usr/bin/env bash
set -euo pipefail

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

if [[ $# -ne 2 ]]; then
  echo 'Usage: bash start.sh mongo|redis /data/NEW-DIRECTORY' >&2
  exit 2
fi

service=$1
root=$2
[[ $root == /data/* && $(realpath -m -- "$root") == "$root" ]] || fail 'Use a canonical absolute path under /data.'
parent=$(dirname -- "$root")
[[ -d $parent && $(findmnt -n -o TARGET -T "$parent") == /data ]] || fail '/data must be mounted and the parent directory must exist on it.'
[[ ! -e $root && ! -L $root ]] || fail 'Data directory already exists; use docker start for an existing instance.'
name=${root##*/}
[[ $name =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail 'Use a lowercase directory name suitable for a Docker container name.'

case "$service" in
  mongo)
    image=${MOVO_EXTERNAL_MONGO_IMAGE:-public.ecr.aws/docker/library/mongo:7.0.48}
    data_dirs=(db configdb)
    health_cmd="mongosh --norc --quiet --eval 'quit(db.runCommand({ping:1}).ok === 1 ? 0 : 1)'"
    command=(mongod)
    ;;
  redis)
    image=${MOVO_EXTERNAL_REDIS_IMAGE:-registry.cn-beijing.aliyuncs.com/himovo-cn/movo-redis:7.4.2-alpine}
    data_dirs=(data)
    health_cmd="redis-cli ping | grep -qx PONG"
    command=(redis-server --appendonly yes --appendfsync everysec)
    ;;
  *) fail 'Choose mongo or redis.' ;;
esac

docker info >/dev/null
if docker container inspect "$name" >/dev/null 2>&1; then fail "Container $name already exists."; fi
if ! docker image inspect "$image" >/dev/null 2>&1; then docker pull "$image"; fi

# Only new instance directories are created or relabeled. No host ports are published.
(umask 077; mkdir -- "$root")
mounts=()
for dir in "${data_dirs[@]}"; do
  mkdir -- "$root/$dir"
  target=/data/$dir
  if [[ $service == redis ]]; then target=/data; fi
  mounts+=(--volume "$root/$dir:$target:Z")
done

docker run -d --pull never --name "$name" --restart unless-stopped \
  --health-cmd "$health_cmd" --health-interval 10s --health-timeout 5s --health-retries 12 --health-start-period 15s \
  "${mounts[@]}" "$image" "${command[@]}" >/dev/null

printf '%s started. Data directory: %s\n' "$name" "$root"
printf 'Check readiness with: docker inspect --format '\''{{.State.Health.Status}}'\'' %s\n' "$name"
