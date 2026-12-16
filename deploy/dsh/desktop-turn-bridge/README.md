# innovatex-harness Desktop turn bridge

This external DSH bundle uploads one explicitly selected, successfully
completed text turn. It does not change Desktop or scan past sessions.

Enable `MOVO_DESKTOP_TURN_PILOT_ENABLED=true` on the innovatex-harness chat API where
enterprise login is already enabled. No new service or credential is needed.
The 72 pilot package carries its innovatex-harness address and exact synthetic prompt in
[`cordis.patch.yml`](cordis.patch.yml). It requires no launch arguments or
manual environment variables. Keep the 72 HTTP pilot on its approved internal
network. Do not embed a credential in the package.

### Run the Windows pilot

1. Fully exit Desktop. Download the `.tgz` from the repository's
   [plugin release](https://github.com/demonsxxxxxx/movo-platform/releases/tag/movo-desktop-turn-bridge-v0.1.2), then install or upgrade with
   the bundled `dsh.cmd plugin --profile desktop add <archive> --offline --ignore-scripts`.
2. Open InnovateX Harness from its desktop shortcut and sign in as usual.
3. In a fresh Desktop session, send this exact prompt:

```text
MOVO desktop pilot 8d41c7. Reply only MOVO-BRIDGE-OK. Do not use tools.
```

The plugin writes receipts to `~/.dsh/logs/movo-desktop-turn-bridge.jsonl`
(or under `DSH_HOME` if configured by the installation). Use the most recent
`runId`. `armed` confirms that the plugin is listening; `saved` includes the
private Web URL; `failed` or `skipped` does not. The receipt contains no
login token or message content. An upload retry reuses the same submission
ID. There is no disk-backed retry queue. The bridge only handles the first
matching test round per plugin run.

Fully exit Desktop, then sign in to innovatex-harness Web as the same user and open
**Desktop history** from the sidebar. The receipt's private URL still works.
A second signed-in account in the same organization must not see the turn in
the list and must receive `404` from the detail API. See the
[acceptance record](../DESKTOP_WEB_ACCEPTANCE.md) for the test scope.

Disable the backend flag to close the pilot endpoints. Fully quit Desktop before
removing the bundle with `dsh.cmd plugin --profile desktop remove movo-desktop-turn-bridge`.

From this source directory, run `node --test index.test.js` to test the plugin.
Use `npm pack --offline --ignore-scripts --pack-destination <output-dir>` to
build an installable archive.
