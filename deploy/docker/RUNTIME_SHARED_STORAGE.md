# Shared DSH runtime storage

Two application hosts can use the same DSH session directory. A user can finish a
turn on host A, wait for the idle release window, and continue the same
conversation on host B. This does not migrate a turn that is still running.

This covers conversations that run in the main `dsh-runtime-host`. Conversations
placed in an isolated plugin Runtime, personal space or sandbox stay on their
current host and are not made cross-host by this overlay.

## Requirements

- Both hosts use the same external MongoDB, Redis, attachment storage,
  deployment secrets and authentication configuration.
- Mount the same NFS directory on both application hosts, for example
  `/mnt/movo-shared/dsh-runtime`.
- Use NFSv4.1 or NFSv4.2. DSH stores one JSONL session per conversation and
  relies on hard links and `flock(2)` for single-writer ownership. Advisory
  `flock` is unreliable on NFSv3.
- Let the container write and `chown` the directory. The runtime starts as root,
  recursively changes the directory to its `node` user, then drops privileges.
  An export with `root_squash` must still permit these operations, or the
  directory must be pre-owned with the container user's UID/GID.
- Keep host clocks synchronized. Idle eligibility is based on wall-clock time.

Check the mount and required filesystem behavior on both hosts:

```bash
findmnt -T /mnt/movo-shared/dsh-runtime

test_file=/mnt/movo-shared/dsh-runtime/.movo-fs-check
touch "$test_file"
ln "$test_file" "$test_file.link"
rm "$test_file" "$test_file.link"

flock -n "$test_file.lock" -c 'sleep 2' &
sleep 0.2
! flock -n "$test_file.lock" -c true
wait
rm -f "$test_file.lock"
```

Do not copy the old `movo-a_dsh-runtime-data` or
`movo-b_dsh-runtime-data` volume contents into a partially written shared
directory. For a clean cutover, stop both hosts, use one empty shared directory,
start host A, initialize MOVO once, and verify one conversation before starting
host B.

## Start both hosts

Use the same image version on both hosts. Append the overlay after every other
Compose file in the site launch command. With the repository Compose file:

```bash
export MOVO_SHARED_RUNTIME_ROOT=/mnt/movo-shared/dsh-runtime
export MOVO_DSH_SESSION_IDLE_SECONDS=60

docker compose \
  -f docker-compose.yml \
  -f deploy/docker/compose.shared-runtime.yml \
  --env-file /path/to/site.env \
  up -d --no-build --pull never
```

For a site-specific stack, keep its existing Compose files and append
`deploy/docker/compose.shared-runtime.yml` last.

`MOVO_DSH_SESSION_IDLE_SECONDS` is disabled by default. This overlay sets it to
`60`. The runtime releases an idle session only after the agent is idle, no event
stream is attached, and no approval, question, compaction, or connector turn is
pending. A value of `0` disables release and must not be used with shared
storage. The reaper checks at intervals of up to 30 seconds, so allow about 90
seconds after the last turn before moving the conversation to the other host.
Session-scoped approval grants are not retained after release.

## Acceptance

1. Start host A only and complete `/admin/setup` once for a new database.
2. Send a message in a conversation and record the answer.
3. Wait at least 90 seconds. Confirm host A no longer owns the session.
4. Start host B and open the same conversation. Send a follow-up that depends on
   the earlier answer.
5. `SessionAlreadyOwnedError` means host A still owns the session, the idle
   release is disabled, or the shared mount is not actually the same directory.
6. A missing conversation or history usually means a different mount, a
   different tenant/profile storage key, or host B was started before host A
   persisted the session.

Keep the old named volumes on both hosts until acceptance passes. They are a
rollback source for data written before the cutover; they do not contain turns
written to the shared directory after the switch.

Sandbox workspaces under `/workspaces`, plugin Runtime storage and personal-space
data are not included in this overlay. They need a separate shared-storage design
and are not made multi-host safe by this change.
