# Enterprise identity pilot

The pilot is disabled by default. It covers Web sign-in for one initialized
MOVO enterprise. The browser obtains a company JWT from the existing Windows
login endpoint. The MOVO chat API verifies it directly, as AI Platform does.
MOVO creates or reuses an employee by the signed work ID and issues a native
session. There is no identity bridge or bridge service credential. DingTalk
supplies the department tree only.

When enabled, the Web login view attempts Windows sign-in once on entry. An
existing session is not replaced. A failed attempt leaves the AD retry button;
the admin login also retains the system-operator recovery option. Explicit
sign-out suppresses automatic sign-in in that browser tab until successful
manual AD sign-in. Use a managed browser configured for integrated Windows
authentication on the approved company origin.

## Transport and architecture decisions

The 72 intranet pilot uses HTTP by default to match AI Platform. Configure the
company login URL explicitly; HTTPS remains supported when configured. There
is no automatic protocol upgrade or downgrade.
HTTP does not encrypt tokens, so keep it within the approved pilot network.
On 72, use MOVO's stock Nginx template without the initial workstation IP
allowlist. Keep the existing LAN and loopback listeners on port 18372. For
the Connector rollout, the dedicated plugin UI listens on the same LAN IP
and loopback on port 18373. AD sign-in and MOVO roles still control access to
protected application functions.
The transport choice does not change token verification, employee binding,
or admin authorization. Confirm changes to authentication architecture,
transport defaults, trust boundaries, or network exposure with the project
owner before implementing them.

## Prepare a staging tenant

1. Initialize the staging instance through native Setup before enabling the
   pilot. Back up its data and retain the native `system_admin` recovery account.
2. New employees need no prior enrollment. If an existing employee must retain
   assets and roles, bind the exact verified work ID before their first AD sign-in.
   As `system_admin`, use `POST /admin-api/api/directory/users/{user_id}/identities`
   with provider `ad` and `bindStatus: bound`. The existing employee must have
   a login name. MOVO never claims a record based on name, login alias, email,
   or phone. New users get no local password or automatic position-role grant.
   Use the native position-role assignment and disable controls for AD accounts.
3. Use an approved company verifier configuration for chat-api. The 72 pilot
   uses the existing AI Platform deployment configuration after approval to
   share that verifier. An HS256 verifier key can also sign tokens, so keep it
   out of source control, chat and logs.

Configure these settings in the private MOVO deployment environment, never in Git:

| MOVO setting | Value |
| --- | --- |
| `MOVO_ENTERPRISE_IDENTITY_ENABLED` | `true` on both APIs via the override, only after staging preparation. |
| `MOVO_ENTERPRISE_MAIN_ID` | The initialized MOVO `main_id`, not `default`. |
| `MOVO_ENTERPRISE_ADMIN_IDS` | Same comma-separated list source as AI Platform's `AI_ADMIN_WORK_IDS`. |
| `MOVO_ENTERPRISE_AD_LOGIN_URL` | Company `GetADName` URL, reachable from the browser. Use the existing HTTP endpoint on the 72 pilot. Approve the MOVO staging origin for Windows authentication and credentialed CORS. |
| `COMPANY_LOGIN_JWT_SECRET`, `COMPANY_LOGIN_JWT_ISSUER`, `COMPANY_LOGIN_JWT_AUDIENCE` | Approved company HS256 verifier settings for chat-api only. Use the signed `workid`, `username`, `cnname`, `depart`, `role`, `iat`, `nbf`, `exp`, `iss`, and `aud` contract. |

Build the modified API and Web images with `docker-compose.build.yml`. Append
`deploy/docker/compose.enterprise-identity.yml` last when configuring and
starting the stack. Roll out the APIs and both Web apps together. Do not use the
upstream updater to replace the private images. Leave the Docker volumes intact.

### Recreate the APIs on 72

When using the existing mounted pilot stack, keep its Compose project and all
five Compose files. Pass the approved AI Platform deployment environment as the
first `--env-file` and MOVO's `pilot.env` as the second, so MOVO retains its own
settings. Only `chat-api` receives the company verifier settings. Do not render
the effective Compose configuration into a terminal or log.

When recreating the containers, wait for both APIs to become healthy, then test
and reload the MOVO Nginx gateway so it resolves the new API container addresses.
Check `/askai-api/api/auth/enterprise/config` through the gateway and repeat a
Windows browser sign-in after verifier rotation or a deployment source change.

## Verify and operate

- On a managed Windows browser, open MOVO and confirm sign-in without typing
  a password. Verify first sign-in creates one employee and repeat sign-in
  returns the same employee ID. Test company `admin`, `developer`, allowlist-only,
  and ordinary staff. The first three may use the matching organization's admin
  console only. The pilot does not create `system_admin`, change existing local
  admin accounts, or grant MOVO position capabilities. Resolve a conflicting local
  admin username before using enterprise admin sign-in.
- While enabled, local password login for employees, legacy tenant selection,
  and invitation acceptance are disabled. Only the local system operator can
  maintain directory, account and position-role records. Keep the single
  system-operator recovery account tightly controlled.
- Pilot sessions last up to 8 hours. The company token authenticates the
  sign-in; the resulting MOVO session has its own fixed lifetime. A sign-in
  with a token that no longer grants admin authority disables the managed
  admin record and revokes its sessions.
  Disable the employee in MOVO to block sign-in and revoke both types of
  sessions. Deleting the employee and binding is not a sign-in block: if AD
  still authenticates them, a later sign-in can provision an account. Changes
  in AD do not push revocation to existing sessions in this pilot; those
  sessions remain valid until the 8-hour expiry, logout, or an explicit MOVO
  disable/revoke action.
- Roll back the pilot switch on both APIs together. Rotate MOVO signing secrets
  or explicitly revoke old sessions when switching authentication modes in an
  existing test instance if old native sessions must not be accepted again.

## Import the department tree independently

Run the operator command inside the pilot admin-api container (with its normal
deployment environment). Use the same approved directory base as AI Platform.
The command reads `/api/DingTalk/departs/pure` and previews changes by default.

```sh
python -m app.services.dingtalk_department_sync --base-url "$DINGTALK_DIRECTORY_BASE_URL" --main-id "$MOVO_ENTERPRISE_MAIN_ID"
```

After reviewing the preview and backing up the pilot data, rerun with `--apply`
in a maintenance window. Do not run concurrent directory edits or imports.
The import preserves MOVO IDs for departments previously imported by this tool,
does not delete missing departments, and does not change employees, membership,
AD bindings, roles, or sessions. It does not merge existing departments by name.

Desktop login, company password fallback, unattended directory synchronization,
department ACL mapping and production rollout are outside this pilot.

## Use AD sign-in in organization plugins

Deploy chat-api and dsh-runtime-host from the same revision, including the
image used for sandbox plugin containers. With
`MOVO_ENTERPRISE_IDENTITY_ENABLED=true`, review the code of
**every enabled organization plugin** before rollout. Enabling a plugin lets
its server-side code request the employee's company JWT via
`await ctx.enterpriseAuth.accessToken()`. Use it only in memory for requests to
approved services. Never log it, send it to the browser or save it in plugin
settings. Keep the Runtime Host and credential endpoint private.

Upload and enable the package in organization plugin management. Employees
with access can open it after signing in with AD. Sign out and back in once
when upgrading from a session without a stored credential. There is no
per-plugin environment variable or additional trust prompt. Uploaded archives
are bound to the installation, version, archive ID and digest automatically.
For remote packages the binding uses the configured source and registry;
use an uploaded archive when byte-for-byte verification is required.

An AD-backed plugin page ticket lasts up to two hours, or until the current
login expires, whichever comes first. Reopening the plugin issues a new ticket
without extending the eight-hour sign-in or the company JWT. Other plugin
pages retain the one-hour default.

Chat API stores the JWT encrypted in the login session. Each
plugin UI uses a separate runtime for that login. Each credential request
rechecks the session, AD binding and current plugin access. Personal plugins,
including same-name overrides, never receive the provider. Disabling a plugin,
replacing its package or revoking access blocks further redemption. Logout
stops the login runtimes; it cannot revoke copies of an already issued company
JWT at the issuer.

Web chat authorizes only a uniquely owned, session-exposed organization tool
for the current speaker and active turn. With on-demand loading the tool also
needs its installed tool contract. Personal plugins run separately. If a
legacy chat process loads a personal plugin alongside organization plugins,
the whole shared process is ineligible for this route.

In sandbox mode, the parent Runtime Host retains the grant. A dedicated
plugin container uses its own lease on the existing sandbox relay. Only the
authorized plugin backend can receive the JWT: during its login for a page,
or during its tool invocation in chat. Ordinary chat containers and desktop
hosts receive no web login grants. Keep the internal Compose address
`http://chat-api:8000` and the existing gateway rules; do not publish the
credential endpoint. The approved MCP Gateway must be reachable through the
existing sandbox egress policy.

The login routes and directory startup hook use MOVO's `ProductExtension`.
On upstream upgrades, check `extension_api`, the Runtime Host's tool dispatch,
lease relay and history isolation together. Roll back both images together,
including the sandbox runtime image. Keep data volumes and session secrets.
The DSH core and plugin package are unchanged.

### Check the Connector

On the pilot, enter through `http://10.56.1.72:18372/`, sign in with Windows AD,
and open **My Plugins → dsh-mcp-connector → Open plugin UI** on port `18373`.
Connector 1.0.8 uses the same package on desktop and web. The
[older pilot package](connector-pilot/README.md) targets 1.0.6. Both need
the site's approved MCP Gateway. Connector 1.0.4 expects business tools in
`tools/list` and can show an empty catalog on discovery-based gateways.

Verify with two accounts with different Gateway permissions. Check their
catalogs, invoke a permitted read-only tool in chat, then verify cancellation
and sign-out stop further redemption. Connector enablement is local to its
Host and does not synchronize from the desktop.

The older mounted pilot appends a release-specific source-bind Compose override
after its five Compose files. [The checked-in template](compose.connector-mounted-pilot.yml)
preserves the source mounts and listeners. For that stack, use the approved
LAN IP, absolute source path, and the existing port settings (`MOVO_PORT=18372`,
`MOVO_PLUGIN_UI_PORT=18373`). New image builds do not need the source-bind
override. To roll back the mounted pilot, disable affected organization plugins
from MOVO Admin and recreate `dsh-runtime-host`, `chat-api` and `gateway`
using the original five files. Preserve the current data and secrets volumes.

## Reproduce Connector sign-in with synthetic credentials

The synthetic test mode is **off by default**. Do not enable it on the AD
pilot or change that instance's issuer to run the fixture. This mode activates
with enterprise login enabled, `MOVO_ENTERPRISE_MCP_POC_ENABLED=true`, and the
synthetic issuer `movo-mcp-poc-fixture`. No company token or key is needed to
run the fixture. It exercises the standalone Connector entry, not chat UI,
tool execution, or a user's separate desktop Host.

MOVO verifies the company JWT and stores it encrypted with the login session.
The standalone Connector receives a dedicated DSH Runtime. Chat API passes a
short-lived session- and Connector-scoped grant to that Runtime, not to the
browser. The Host's `enterpriseAuth.accessToken()` redeems it only while the
login, account, AD binding and plugin access remain active. This reuses the
Host and the Connector's existing auth method, without a separate identity
service or a Gateway protocol change. The following fixture exercises MOVO's
subprocess plugin mode.

### Reproduce the integration check

Use a disposable Linux environment with no external network connectivity. The
Python fixture and the Node check must share the same loopback interface. Use
the MOVO chat-api and locked Runtime Host dependencies, the chat-api test
dependencies (including `pytest`), and an unmodified local Connector 1.0.4
checkout containing `lib/`. Do not mount the running pilot's environment files,
database, or storage. Run the Python fixture from a writable scratch directory:

```sh
PYTHONPATH="$CHAT_API_SOURCE" python \
  "$CHAT_API_SOURCE/tests/dsh_runtime/mcp_login_poc_fixture.py"
```

Then run the Node check. `RUNTIME_HOST_SOURCE` is
`$CHAT_API_SOURCE/dsh/runtime-host`, with its locked dependencies installed;
`POC_SCRATCH` is an existing writable scratch directory.

```sh
node "$RUNTIME_HOST_SOURCE/tests/mcp-login-poc.mjs" \
  "$CONNECTOR_SOURCE" "$POC_SCRATCH"
```

Expected: `demo-a` sees only `inventory.lookup`, and `demo-b` sees only
`quality.lookup`. After `demo-a` signs out, its old Runtime cannot redeem a
credential. `demo-b` remains unaffected, and signing in again gives `demo-a`
a new Runtime scope. This runs the MOVO sign-in, logout and redemption routes,
the official DSH Host boot and the unmodified Connector auth and catalog
modules. The tests simulate AD, the directory database and the MCP Gateway;
they do not open the complete Connector UI or call `tools/call`.
