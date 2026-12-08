# Agent concurrency on s72

[Benchmark index](README.md)

The fixed-duration Python tasks primarily held execution slots. They did not
represent heavy CPU work, model inference capacity or verified Office delivery.

## Baseline and earlier fixed-duration drills

| Observation | Result |
| --- | --- |
| Read-only idle sample (17.3 s, five snapshots) | Host CPU busy 20.44%; ai-platform Compose median working set 1,646.9 MiB; LinkSense 706.8 MiB; OpenSandbox control service 125.5 MiB; no active execution containers seen. |
| Later idle snapshot, all three deployments | LinkSense 793.3 MiB / 1.75 core-s; MOVO 987.7 MiB / 2.95 core-s; AI-platform 3,231.4 MiB / 1.48 core-s. A separate 24.2 s MOVO preflight measured 1,002.7 MiB peak / 4.52 core-s, no OOM. |
| Original two independent conversations | AI-platform 2/2 with two OpenSandbox containers. LinkSense max one observed under its deployed global limit of one. |
| LinkSense 25 s script, first ladder | Three simultaneous Python processes verified. Four/five UI attempts produced only three backend submissions, so that was a submission limit, not host capacity. Peak project/Worker working sets 1,236.7/509.9 MiB in the verified three-way round. |
| LinkSense 25 s follow-up, configured limits 6 / 8 / 10 | 5 / 6 / 6 tasks accepted and completed. Six Python processes verified at the 8 setting; the 10-setting process sampler was invalid. Six-way execution-window working-set peak 1,590 MiB (full-window peak 1,694 MiB); host CPU peak 70.7%. |
| 75 s script, two submissions each | Both 2/2. LinkSense 82.02 s shared execution, 747.6→1,148.0 MiB project working set; AI-platform 86.73 s, 1,952.4→2,597.9 MiB. LinkSense reused a Worker; AI-platform had two OpenSandbox containers. |
| 75 s script, six submissions each | LinkSense 6/6, 76.39 s shared runtime, 749→1,650 MiB. AI-platform 3 completed, 3 rejected by `user_active_run_limit_exceeded` (HTTP 409); three accepted runs overlapped 90.83 s, 2,359→3,509 MiB. This did not compare two six-way runs. |
| Sandbox-specific 75 s sampling | AI-platform 3 OpenSandbox containers used 24.21 core-s and read 134.0 MiB. LinkSense 3/6 scripts shared one Worker in these particular runs; Worker CPU was 4.40/8.67 core-s. No observed OOM. |

The early MOVO sandbox preflight did not establish native sandbox concurrency:
model setup, image availability and Docker network allocation still had to be
resolved. The later independent manager experiments are recorded in
[MOVO Runtime and script capacity](movo-runtime-and-script-capacity.md).

## Multi-user 55-second script hold

One project was stressed at a time. Script counts require matching tool or
execution evidence and a qualifying duration; Agent run overlap comes from
run boundaries. For LinkSense the qualifying count is a lower bound from
matched command events, not a direct count of all OS processes.

| Project | Submitted | Completed | Agent peak | Full Agent overlap (s) | Verified scripts | Script peak | Peak working set (MiB) | Project CPU (core-s) | Host CPU avg / peak |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AI-platform | 12 | 12 | 12 | 69.41 | 12 | 12 | 4898.30 | 139.22 | 73.3% / 100.0% |
| LinkSense | 4 | 4 | 4 | 63.90 | 4 | 4 | 1887.80 | 27.57 | 50.7% / 97.6% |
| LinkSense | 16 | 16 | 16 | 56.30 | 15 | 15 | 5281.30 | 56.39 | 59.7% / 99.3% |
| LinkSense | 24 | 24 | 24 | 28.66 | 17 | 17 | 6719.30 | 44.42 | 57.3% / 100.0% |
| LinkSense | 32 | 0 | 0 | 0 | 0 | 0 | 941.70 | 6.33 | 99.9% / 100.0% |
| MOVO | 1 | 1 | 1 | 61.29 | 1 | 1 | 5188.40 | 12.85 | 31.5% / 56.2% |
| MOVO | 4 | 4 | 4 | 62.34 | 4 | 4 | 2905.80 | 45.95 | 59.1% / 100.0% |
| MOVO | 12 | 12 | 12 | 22.13 | 12 | 11 | 5554.60 | 95.52 | 54.1% / 100.0% |
| MOVO | 20 | 20 | 20 | 38.44 | 12 | 8 | 5866.30 | 110.25 | 45.8% / 100.0% |
| MOVO | 28 | 20 | 28 | 90.85 | 9 | 8 | 6954.30 | 128.48 | 47.8% / 100.0% |

The first LinkSense 32-user attempt timed out during prewarm/setup before any
turn submission. The later 32-request burst did submit and returned 32 HTTP
503s, with no Run starts; health probes remained successful. Keep these two
attempts separate. MOVO's 28-way run had eight client deadlines without an
observed terminal state in that window. There were no OOMs in the sampled
multi-user rounds. AI-platform's 12-way result reflects the benchmark's
effective configuration, not the earlier default single-account limit.

## Architecture-directed fresh/ready-worker comparison

| Route | Submitted outcome | Peak Agent / verified script | Peak project working set |
| --- | --- | ---: | ---: |
| LinkSense 10, cold | 0 admitted; 10 HTTP 503 | 0 / 0 | 2,639 MiB |
| LinkSense 10, prewarmed | 10 admitted and completed | 10 / 10 | See round evidence |
| LinkSense 15, prewarmed | All 15 prewarm probes confirmed; 4 accepted and completed, 11 HTTP 500 | 4 / 4 | 4,644 MiB |
| MOVO 10, shared Chat API script backend | 10 turns completed, 8 qualifying scripts; two timed out near the tool deadline | 10 / 8 | 8,147 MiB |

The successful LinkSense 10-way run overlapped all ten Agent turns for 51.74 s
and all ten verified scripts for 40.40 s. MOVO overlapped all ten turns for
58.88 s; the drain guard stopped escalation after Python children remained.
This MOVO route ran Python inside the Chat API backend, not inside the separate
Sandbox Manager containers measured later. The failed 15-user prewarmed
LinkSense run does not invalidate higher successes under different conditions.

**Evidence:** `s72-agent-slot-evidence.zip`,
`s72-movo-linksense-ladder-evidence.zip`, plus the initial resource baseline,
long-task, six-concurrency and native-sandbox QA notes.
