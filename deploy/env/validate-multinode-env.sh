#!/usr/bin/env sh
set -eu
file=\${1:-.env}
[ -r "$file" ] || { echo "env file is not readable: $file" >&2; exit 2; }
set -a
. "$file"
set +a
required="MOVO_MULTI_NODE MOVO_NODE_ID MOVO_NODE_URLS MOVO_MONGODB_URI MOVO_REDIS_URL MOVO_DOC_PROCESSING_MONGODB_URI MOVO_DOC_PROCESSING_REDIS_URL MOVO_DOC_PROCESSING_WEAVIATE_ENDPOINT MOVO_DEPLOYMENT_SECRETS_MOUNT MOVO_KNOWLEDGE_MOUNT"
for name in $required; do
  eval "value=\\\${$name-}"
  case "$value" in ""|*CHANGE_ME*|*example.com*|*example.internal*) echo "missing or placeholder: $name" >&2; exit 1;; esac
done
[ "$MOVO_MULTI_NODE" = "1" ] || { echo "MOVO_MULTI_NODE must be 1" >&2; exit 1; }
case "$MOVO_NODE_ID" in A|B) ;; *) echo "MOVO_NODE_ID must be A or B" >&2; exit 1;; esac
python3 - "$MOVO_NODE_ID" "$MOVO_NODE_URLS" <<'PY'
import json, sys
node, raw = sys.argv[1:]
try: peers = json.loads(raw)
except json.JSONDecodeError as exc: raise SystemExit(f"invalid MOVO_NODE_URLS: {exc}")
if set(peers) != {"A", "B"}: raise SystemExit("MOVO_NODE_URLS must contain exactly A and B")
for name, url in peers.items():
    if not isinstance(url, str) or not url.startswith(("http://", "https://")): raise SystemExit(f"invalid origin: {name}")
    if "/" in url.split("://", 1)[1]: raise SystemExit(f"origin cannot contain a path: {name}")
if node not in peers: raise SystemExit("MOVO_NODE_ID is absent from MOVO_NODE_URLS")
PY
for path in "$MOVO_DEPLOYMENT_SECRETS_MOUNT" "$MOVO_KNOWLEDGE_MOUNT"; do
  [ -d "$path" ] || { echo "mount directory does not exist: $path" >&2; exit 1; }
done
echo "MOVO multi-node environment looks valid for node $MOVO_NODE_ID"
