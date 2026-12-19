# Shared DSH runtime storage

Two application hosts can use the same DSH session directory. A user can finish a
turn on host A, wait for the idle release window, and continue the same
conversation on host B. This does not migrate a turn that is still running.

This overlay binds the entire `/data/dsh-runtime` of `chat-api` and
`dsh-runtime-host`. With Sandbox off, a plugin subprocess uses the same storage
root and can put its HOME there too. Verify isolation and any mutable plugin
state separately. Sandbox workspaces, other mounts and live process state
require their own design.

**Keeping accounts and business data, starting Web chats from scratch?**
Use the [one-time Web chat reset runbook (中文)](RESET_WEB_CHAT.zh-CN.md)
before starting either host. It includes a read-only preview and a separate
offline apply step. Skip it on an empty database and on ordinary upgrades.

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
  Verify the actual entrypoint on both hosts before cutover. The recursive
  `chown` is unconditional and may fail with `root_squash` even when ownership
  is already correct.
- Keep host clocks synchronized. Idle eligibility is based on wall-clock time.

Use a dedicated, empty directory on the shared export. Run these checks outside
the live runtime tree with the same test path on both hosts. Choose a unique
probe name and use a principal with the same access as the runtime.

```bash
# Both hosts (set the same unused probe name)
probe=/mnt/movo-shared/dsh-runtime/.movo-probe-change-me
findmnt -T "$(dirname "$probe")" -o TARGET,SOURCE,FSTYPE,OPTIONS

# A, in a separate terminal. Wait for "locked" before testing B.
( set -C; printf 'movo-probe\n' > "$probe" ) &&
  flock -x "$probe" sh -c 'echo locked; sleep 60'

# B, while A holds the lock. A conflict must return exactly 42.
test "$(cat "$probe")" = movo-probe && ln "$probe" "$probe.link" &&
  test "$probe" -ef "$probe.link"
rc=0
flock -n -E 42 "$probe.link" true || rc=$?
test "$rc" -eq 42

# B, after the process on A has exited. This must succeed.
flock -n -E 42 "$probe.link" true
```

Stop if any check fails. Repeat in reverse with a new name. Remove only the
test files once all holders have exited. Keep the two old runtime volumes
separate. For an existing enterprise, drain and stop both hosts, verify
backups and follow the linked reset runbook before starting host A. Only a
brand new database needs initialization.

## Start both hosts

Use the same image version on both hosts. Append the overlay after every other
Compose file in the site launch command. The example below uses a site overlay
for the external stores. Replace the example paths and preserve the existing
project name and any offline image overrides. The base Compose file alone uses
local MongoDB and storage even when the runtime overlay is present.

```bash
export MOVO_SHARED_RUNTIME_ROOT=/mnt/movo-shared/dsh-runtime
export MOVO_DSH_SESSION_IDLE_SECONDS=60

docker compose \
  -f docker-compose.yml \
  -f /path/to/site.compose.yml \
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

## Upgrading an existing shared deployment with Sandbox enabled

The manager reads the shared root at `/runtime-data` through a read-only
mount. New plugin containers mount the `plugin-archives` subdirectory of
that same named volume read-only. Sandbox workspaces and package caches
remain local to each host.

Before switching, check for legacy `sandbox-runtimes` data in the old local
volume and the shared root. Resolve any legacy state separately. Keep the NFS
path stable: Docker retains the bind source of an existing named volume.

On each host, drain sandbox tasks and replace the overlay. Keep the existing
Compose files, environment and project name. Use `--profile sandbox` and
`up -d --no-deps --no-build --force-recreate sandbox-manager`. A restart alone
does not apply changed mounts. Retry the uploaded plugin's availability check
and open its UI on both hosts. To roll back, restore the previous overlay and
recreate the manager again. No chat reset or image rebuild is required.

## Acceptance

1. Start host A with user traffic held. Complete `/admin/setup` only for a
   new database. For a reset, check existing login, documents and empty Web
   chat lists for owners and participants. Then start B with traffic held.
2. On A, create a new chat with a random code and record the reply. Test an
   immediate follow-up on B. While A owns the session, B may reject the
   request. A second native session or silent rebinding is a failure.
3. Close any live stream, allow the idle release window and verify A released
   the lock. On B ask for the code without repeating it. Verify the original
   native session ID and binding. Repeat from B back to A.
4. A persistent `SessionAlreadyOwnedError` calls for checking the holder,
   idle release, pending operations and mount locking. Missing history calls
   for checking the mount, tenant, profile key, binding and stored files.
   Keep traffic held on an unexpected result.

Preserve the database backup, attachments, configuration and both old named
volumes as a consistent rollback set. The old volumes alone cannot undo a
database reset. Account for any new writes before rolling back.
