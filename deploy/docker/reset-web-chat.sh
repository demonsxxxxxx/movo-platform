#!/usr/bin/env bash
# One operator runs this once for the shared database. Never run during startup.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
usage() {
  cat <<'HELP'
Usage: reset-web-chat.sh --database DB --main-id TENANT [reset options] -- COMPOSE_OPTIONS
Preview by default. Specify the site's Compose file(s) with -f after --.
Also accepts -p, --env-file, --project-directory and --profile with separate values.
Apply with --apply PLAN --writers-stopped --backup-verified.
After an interruption only, use --resume PLAN with the same acknowledgements.
HELP
}
if [[ "${1:-}" == --help ]]; then usage; exit 0; fi
options=()
while [[ $# -gt 0 && "$1" != -- ]]; do options+=("$1"); shift; done
if [[ $# -lt 2 || ${#options[@]} -eq 0 ]]; then usage >&2; exit 2; fi
shift
# Only project selection is allowed here. Never forward an arbitrary subcommand.
site=()
has_file=false
while (( $# )); do
  if [[ $# -lt 2 || -z "$2" || "$2" == -* ]]; then usage >&2; exit 2; fi
  case "$1" in
    -f|--file) has_file=true ;;
    -p|--project-name|--env-file|--project-directory|--profile) ;;
    *) usage >&2; exit 2 ;;
  esac
  site+=("$1" "$2")
  shift 2
done
if [[ "$has_file" != true ]]; then usage >&2; exit 2; fi
# Reuse the image entrypoint to load the deployment secrets. Never start services.
exec docker compose "${site[@]}" run --rm --no-deps --pull never -T \
  -e AUTO_INSTALL_SYSTEM_DEPS_ON_START=false -e AUTO_INSTALL_PLAYWRIGHT_ON_START=false \
  chat-api python - "${options[@]}" < "$here/reset_web_chat.py"
