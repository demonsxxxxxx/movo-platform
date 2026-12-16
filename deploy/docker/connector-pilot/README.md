# DSH MCP Connector changes for the innovatex-harness pilot

The 72 pilot uses Connector **1.0.6-movo.2**. Start with an approved 1.0.6
archive unpacked into a `package/` directory. From its parent directory,
apply `dsh-mcp-connector-1.0.6-movo.1.patch` and then
`dsh-mcp-connector-1.0.6-movo.2.patch`, checking each patch with
`git apply --check` before applying it. The first patch makes credential
lookup work inside an authorized chat turn; the second distinguishes the
Gateway's live catalog from locally installed and enabled services.

Set the package version to `1.0.6-movo.2` and the `mcp-connector` entry's
`config.gatewayUrl` in `cordis.patch.yml` to the pilot MCP Gateway. Repack it
without changing the package layout.
Upload and enable the archive as an organization plugin in innovatex-harness.
Enterprise sign-in follows the site AD setting automatically. See [the pilot guide](../ENTERPRISE_IDENTITY_PILOT.md)
for the 72 Gateway address, upgrade checks, and rollback.

`dsh-mcp-connector-1.0.4-movo.patch` preserves the earlier Connector-side
credential-reference change and its regression test. Its baseline is Connector
1.0.4 under `AI应用/DSH-Plugin/dsh-mcp-connector-main` in the AI monorepo at
`f9264ba1ac39a4b595e381552723f95b7d377703`. From the AI monorepo root, use
the absolute path to the patch:

```sh
PLUGIN_DIR='AI应用/DSH-Plugin/dsh-mcp-connector-main'
git apply --check --directory="$PLUGIN_DIR" "$PATCH_PATH"
git apply --directory="$PLUGIN_DIR" "$PATCH_PATH"
node --test "$PLUGIN_DIR/test/enterprise-gateway.test.mjs"
```

Do not apply the 1.0.4 patch to 1.0.6. Version 1.0.6 keeps the JWT in memory
and uses `server_list` to discover Gateway services. Keep plugin archives and
site credentials outside Git. The included MIT license covers the Connector
patch; MOVO retains its own license and notices at the repository root.
