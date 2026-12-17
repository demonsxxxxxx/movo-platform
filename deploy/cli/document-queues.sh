#!/usr/bin/env bash
# T23. Run from the project directory, using the same COMPOSE_FILE as the deployment.
set -euo pipefail

compose() { docker compose --profile document-split "$@"; }
audit() { compose exec -T document-api python -m app.workers.queue_admin "$@"; }

case "${1:-status}" in
  status) audit ;;
  drained) audit --drained "${2:?specify legacy or split}" ;;
  adopt-legacy) audit --adopt-legacy "${2:?provide a reconciled legacy job ID}" ;;
  redeliver) audit --redeliver "${2:?provide a reconciled job ID}" ;;
  split|legacy)
    if [[ "$1" == split ]]; then
      compose up -d --no-deps document-preview-worker document-parse-worker document-index-worker
    else
      compose up -d --no-deps document-worker
    fi
    # Refuse to change the producer until all target queues have consumers.
    audit --check "$1"
    export MOVO_DOC_PROCESSING_QUEUE_MODE="$1"
    compose up -d --no-deps --wait document-api
    audit --check "$1"
    echo "Persist MOVO_DOC_PROCESSING_QUEUE_MODE=$1 in deployment configuration."
    echo "Leave previous consumers running until the drained check passes on every host."
    ;;
  *) echo "Usage: bash deploy/cli/document-queues.sh {status|legacy|split|drained MODE|redeliver JOB_ID|adopt-legacy JOB_ID}" >&2; exit 2 ;;
esac
