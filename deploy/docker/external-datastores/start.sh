#!/usr/bin/env bash
set -euo pipefail
umask 077

fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }

if [[ $# -lt 4 || $# -gt 5 ]]; then
  echo 'Usage: sudo bash start.sh mongo|redis /data/NEW-DIRECTORY BIND_IPV4 TLS_DIR [PORT]' >&2
  exit 2
fi
service=$1 root=$2 bind_ip=$3 tls=$4
case "$service" in
  mongo) image=${MOVO_EXTERNAL_MONGO_IMAGE:-public.ecr.aws/docker/library/mongo:7.0.48}; port=${5:-37017} ;;
  redis) image=${MOVO_EXTERNAL_REDIS_IMAGE:-registry.cn-beijing.aliyuncs.com/himovo-cn/movo-redis:7.4.2-alpine}; port=${5:-16379} ;;
  *) fail 'Choose mongo or redis.' ;;
esac

[[ $EUID == 0 ]] || fail 'Run on the Linux data host with sudo.'
[[ $(realpath -m -- "$root") == "$root" && $root == /data/* ]] || fail 'Use a canonical absolute path under /data.'
[[ -d $(dirname -- "$root") && $(findmnt -n -o TARGET -T "$(dirname -- "$root")") == /data ]] || fail '/data must be mounted and the parent directory must exist on it.'
[[ ! -e $root && ! -L $root ]] || fail 'Data directory already exists; use docker start for an existing instance.'
name=${root##*/}
[[ $name =~ ^[a-z0-9][a-z0-9_-]*$ ]] || fail 'Use a lowercase directory name suitable for a Docker container name.'
[[ $bind_ip =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ && $bind_ip != 0.0.0.0 ]] || fail 'Supply an explicit IPv4 address assigned to this host.'
ip -o -4 addr show | awk -v ip="$bind_ip" '{split($4, a, "/"); if (a[1] == ip) found=1} END {exit !found}' || fail 'Bind address is not assigned to this host.'
[[ $port =~ ^[1-9][0-9]{0,4}$ ]] && (( port <= 65535 )) || fail 'Invalid TCP port.'
[[ -z $(ss -H -ltn "sport = :$port") ]] || fail "TCP port $port is already in use."
docker image inspect "$image" >/dev/null || fail "Load or pull $image first."
if docker container inspect "$name" >/dev/null 2>&1; then fail "Container $name already exists."; fi

for f in ca.crt server.crt server.key; do
  [[ -s $tls/$f ]] || fail "Missing TLS input: $tls/$f"
done
openssl verify -purpose sslserver -CAfile "$tls/ca.crt" -untrusted "$tls/server.crt" "$tls/server.crt" >/dev/null
# OpenSSL 1.0.2 on the pilot host does not have `verify -verify_ip`.
openssl x509 -in "$tls/server.crt" -noout -text | awk -v ip="$bind_ip" '
  /X509v3 Subject Alternative Name:/ {in_san=1; next}
  in_san && /X509v3/ {in_san=0}
  in_san {n=split($0, fields, ","); for(i=1; i<=n; i++) {
    gsub(/^[[:space:]]+|[[:space:]]+$/, "", fields[i]); if(fields[i]=="IP Address:" ip) found=1
  }}
  END {exit !found}
' || fail "The server certificate must include $bind_ip as an IP subject alternative name."
cert_key=$(openssl x509 -in "$tls/server.crt" -noout -pubkey)
private_key=$(openssl pkey -passin pass: -in "$tls/server.key" -pubout)
[[ $cert_key == "$private_key" ]] || fail 'The TLS certificate and private key do not match.'

# Mount only directories created here. :Z gives each instance its own label on SELinux hosts.
mkdir -- "$root"
trap 'printf "Setup did not complete. Inspect %s before retrying with a fresh directory.\n" "$root" >&2' ERR
bind_addrs=$bind_ip
[[ $bind_ip == 127.0.0.1 ]] || bind_addrs="127.0.0.1,$bind_ip"
common=(--pull never --name "$name" --network host --restart unless-stopped --health-interval 10s --health-timeout 5s --health-retries 12 --health-start-period 15s)

case "$service" in
  mongo)
    read -r uid gid < <(docker run --rm --pull never --network none --entrypoint sh "$image" -c 'printf "%s %s\n" "$(id -u mongodb)" "$(id -g mongodb)"')
    install -d -m 0700 -o "$uid" -g "$gid" "$root/db" "$root/configdb" "$root/tls"
    install -d -m 0700 -o "$uid" -g "$gid" "$root/secrets"
    install -m 0444 -o "$uid" -g "$gid" "$tls/ca.crt" "$root/tls/ca.crt"
    cat -- "$tls/server.crt" "$tls/server.key" > "$root/tls/server.pem"
    for account in admin movo; do openssl rand -hex 32 > "$root/secrets/$account.password"; done
    chown "$uid:$gid" "$root/tls/server.pem" "$root/secrets/"*.password
    chmod 0400 "$root/tls/server.pem" "$root/secrets/"*.password

    # The unauthenticated bootstrap lives in a disposable container with no host network.
    docker run --rm -i --pull never --network none --user "$uid:$gid" \
      -v "$root/db:/data/db:Z" -v "$root/configdb:/data/configdb:Z" \
      -v "$root/secrets:/run/mongo-init:ro,Z" --entrypoint sh "$image" -se <<'MONGO_INIT'
cd /tmp
mongod --bind_ip 127.0.0.1 --dbpath /data/db --logpath /tmp/mongo-init.log --fork --noauth
trap 'mongod --shutdown --dbpath /data/db >/dev/null' EXIT
mongosh --norc --quiet --host 127.0.0.1 --eval '
  const fs = require("fs");
  const password = user => fs.readFileSync(`/run/mongo-init/${user}.password`, "utf8").trim();
  db.getSiblingDB("admin").createUser({user: "admin", pwd: password("admin"), roles: ["root"]});
  db.getSiblingDB("gragentic").createUser({user: "movo", pwd: password("movo"), roles: ["readWrite"]});
' >/dev/null
MONGO_INIT

    # Ping verifies the TLS listener; test application authentication separately.
    docker run -d "${common[@]}" \
      -v "$root/db:/data/db:Z" -v "$root/configdb:/data/configdb:Z" -v "$root/tls:/run/mongo-tls:ro,Z" \
      --health-cmd "mongosh --norc --quiet --host $bind_ip --port $port --tls --tlsCAFile /run/mongo-tls/ca.crt --eval 'quit(db.runCommand({ping:1}).ok === 1 ? 0 : 1)' >/dev/null" \
      "$image" mongod --bind_ip "$bind_addrs" --port "$port" --auth --tlsMode requireTLS \
      --tlsCertificateKeyFile /run/mongo-tls/server.pem --tlsCAFile /run/mongo-tls/ca.crt \
      --tlsAllowConnectionsWithoutCertificates >/dev/null
    ;;
  redis)
    read -r uid gid < <(docker run --rm --pull never --network none --entrypoint sh "$image" -c 'printf "%s %s\n" "$(id -u redis)" "$(id -g redis)"')
    install -d -m 0700 -o "$uid" -g "$gid" "$root/data"
    install -d -m 0750 -o root -g "$gid" "$root/tls" "$root/conf"
    install -d -m 0700 "$root/secrets"
    install -m 0440 -o root -g "$gid" "$tls/ca.crt" "$tls/server.crt" "$tls/server.key" "$root/tls/"
    password=$(openssl rand -hex 32)
    printf '%s\n' "$password" > "$root/secrets/movo.password"
    hash=$(printf '%s' "$password" | openssl dgst -sha256 -r)
    unset password
    # Use this Redis instance only for one MOVO environment. Disable the default user.
    printf 'user default off\nuser movo on #%s ~* &* +@all\n' "${hash%% *}" > "$root/conf/users.acl"
    cat > "$root/conf/redis.conf" <<REDIS_CONF
bind ${bind_addrs//,/ }
protected-mode yes
port 0
tls-port $port
tls-cert-file /run/redis-tls/server.crt
tls-key-file /run/redis-tls/server.key
tls-ca-cert-file /run/redis-tls/ca.crt
tls-auth-clients no
tls-protocols "TLSv1.2 TLSv1.3"
aclfile /run/redis-config/users.acl
dir /data
appendonly yes
appendfsync everysec
maxmemory 256mb
maxmemory-policy noeviction
REDIS_CONF
    chgrp "$gid" "$root/conf/redis.conf" "$root/conf/users.acl"
    chmod 0440 "$root/conf/redis.conf" "$root/conf/users.acl"

    # A NOAUTH response confirms the TLS listener is up and authentication is required.
    docker run -d "${common[@]}" --user "$uid:$gid" \
      -v "$root/data:/data:Z" -v "$root/tls:/run/redis-tls:ro,Z" -v "$root/conf:/run/redis-config:ro,Z" \
      --health-cmd "redis-cli --tls --cacert /run/redis-tls/ca.crt -h $bind_ip -p $port PING 2>&1 | grep -q '^NOAUTH '" \
      "$image" redis-server /run/redis-config/redis.conf >/dev/null
    ;;
esac

printf '%s started at %s:%s. Data and private configuration: %s\n' "$name" "$bind_ip" "$port" "$root"
printf 'Check readiness with: docker inspect --format '\''{{.State.Health.Status}}'\'' %s\n' "$name"
