# innovatex-harness · Desktop session event probe

Use this temporary DSH bundle to check whether a locally installed external
plugin sees the native session events in InnovateX Harness Desktop
`0.2.1-alpha.1.20261125.1` (`@deepseek-ai/dsh-desktop`). It has no dependencies,
network calls, innovatex-harness credentials, or conversation write access.

1. Fully quit Desktop. Pack this directory with `npm pack --offline
   --ignore-scripts --pack-destination <scratch>`. Use the installed Desktop
   `resources/runtime/cli/bin/dsh.cmd` to run `plugin --profile desktop add
   <absolute-tgz-path> --offline --ignore-scripts`.
2. Set `MOVO_DESKTOP_PROBE_PROMPT` to a unique one-line synthetic prompt
   starting with `MOVO desktop probe `. Set `MOVO_DESKTOP_PROBE_OUTPUT` to a
   new absolute JSONL path in workspace scratch. Launch the installed Desktop
   executable from that same shell, with the usual supported launch settings.
3. Use the designated test account and start a fresh text conversation. Send
   the exact synthetic prompt once and wait for the reply. The file should
   contain `armed`, then `user/message`, `assistant/message`, and `turn/end`
   with `complete: true`. The last three rows must show one generated probe
   ID and increasing sequence numbers. `armed` alone proves only plugin load.
4. Fully quit Desktop and run `dsh plugin --profile desktop remove
   movo-desktop-session-probe` using the same bundled command. The two launch
   variables are not needed to run Desktop normally.

The probe compares the synthetic prompt inside the Host but never writes
message text or the native session ID. It ignores unrelated sessions and stops
after the first matching turn ends. It is inert unless both launch variables
are set. This check does not persist any turn in innovatex-harness.

## Verified on the installed Windows desktop

On 2026-12-02, the installed version above loaded the bundle through its own
Desktop plugin manager. Sending the synthetic prompt from the Desktop UI
produced `user/message` (113), `assistant/message` (119), and `turn/end` (121)
with `complete: true`, all under one generated probe ID. This verifies delivery
of native events to an external bundle in that build. innovatex-harness ingestion and
account-scoped Web history were not exercised by this probe.
