# Verified Office delivery on s72

[Benchmark index](README.md)

Each workload requested an actual downloadable Office file. Counts below are
files verified by the harness, not HTTP acceptances or completed chats. The
models, tool paths, warm-up state and resource limits differed across rounds.
“Batch” uses the harness wall-clock window; “overlap” uses execution events and
can have slightly different endpoints. Full overlap means time at the requested
simultaneous count. No generated Office artifacts are included here.

## Initial Office rounds

| Project | Workload | Submitted | Valid files | Overlap (s) | Batch (s) | Working set peak (MiB) | CPU (core-s) | Host CPU peak (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AI-platform | PPT | 1 | 1 | 259.54 | 259.91 | 2636.34 | 36.73 | 90.80 |
| AI-platform | PPT | 2 | 2 | 184.97 | 241.82 | 2821.57 | 75.11 | 100.00 |
| AI-platform | PPT | 3 | 3 | 171.38 | 311.10 | 2870.25 | 108.52 | 99.61 |
| AI-platform | WORD | 1 | 1 | 107.01 | 107.31 | 2576.82 | 23.75 | 98.47 |
| AI-platform | WORD | 2 | 2 | 128.59 | 181.73 | 2770.77 | 54.45 | 98.85 |
| AI-platform | WORD | 3 | 3 | 50.63 | 177.89 | 2843.00 | 62.87 | 100.00 |
| LinkSense early | PPT1 | 1 | 1 | 86.70 | 85.86 | 1332.93 | 16.80 | 54.62 |
| LinkSense early | PPT2 | 2 | 1 | 0 | 212.88 | 817.84 | 28.63 | 66.01 |
| LinkSense early | WORD1 | 1 | 1 | 55.59 | 55.52 | 770.51 | 7.01 | 48.45 |
| LinkSense early | WORD2 | 1 | 1 | 26.62 | 25.27 | 783.95 | 3.06 | 42.41 |
| LinkSense early | WORD3 | 2 | 2 | 0 | 163.93 | 1191.20 | 16.04 | 75.58 |
| LinkSense early | WORD4 | 1 | 1 | — | 73.04 | — | — | — |
| LinkSense early | WORD5 | 2 | 2 | 33.57 | 88.16 | 834.79 | 14.15 | 71.21 |
| LinkSense multi-user | WORD | 1 | 1 | 64.57 | 64.57 | 1099.52 | 13.07 | 60.70 |
| LinkSense multi-user | PPT | 1 | 1 | 42.07 | 42.07 | 1192.46 | 8.86 | 60.80 |
| LinkSense multi-user | WORD | 2 | 1 | 33.76 | 47.78 | 1433.52 | 15.73 | 77.20 |
| LinkSense multi-user | PPT | 2 | 2 | 102.73 | 146.69 | 1537.76 | 30.75 | 71.30 |
| LinkSense multi-user | WORD | 4 | 3 | 43.05 | 244.24 | 1972.11 | 66.32 | 99.00 |
| LinkSense multi-user | PPT | 4 | 3 | 38.12 | 241.61 | 1915.25 | 63.10 | 99.80 |
| LinkSense multi-user | WORD | 6 | 6 | 31.39 | 82.10 | 2567.34 | 45.95 | 99.30 |
| LinkSense multi-user | PPT | 6 | 6 | 41.97 | 60.66 | 2976.81 | 38.27 | 88.80 |
| LinkSense multi-user | WORD | 8 | 6 | 21.76 | 241.74 | 3538.40 | 108.24 | 96.10 |
| LinkSense multi-user | PPT | 8 | 6 | 35.24 | 242.50 | 3166.54 | 96.66 | 99.40 |
| MOVO | Script PPT | 1 | 1 | 47.25 | 47.31 | 2378.39 | 13.97 | 50.40 |
| MOVO | Script PPT | 2 | 1 | 22.47 | 45.73 | 1788.66 | 14.27 | 64.00 |
| MOVO | Word | 1 | 1 | 10.55 | 10.61 | 1224.79 | 3.81 | 34.50 |
| MOVO | Word | 2 | 2 | 8.48 | 14.40 | 1475.70 | 8.72 | 85.90 |
| MOVO | Word | 4 | 4 | 7.18 | 15.97 | 1974.99 | 14.37 | 84.60 |
| MOVO | Word | 6 | 6 | 8.37 | 46.28 | 2487.41 | 21.29 | 84.90 |
| MOVO | Native PPT probe | 1 | 0 | 4.00 | 4.00 | 1250.71 | 2.35 | 20.50 |

MOVO's editable PPT path was an image-free script fallback. Two tasks were in
flight together, but only one generated a valid file; four and six were not
attempted on that path. The native PPT probe did not invoke the presentation
tool: no enabled image-model configuration was present. This was an
availability result, not native PPT capacity. For the MOVO Word six-way round,
all six were in flight together for 8.371 s, but verified export calls peaked
at one at a time. Five tasks finished in 11.76–14.83 s; the 46.28 s tail included
one failed content-production attempt followed by a successful export.

## Higher pressure, one project at a time

After prewarming workers, LinkSense verified 8/8 Word and 8/8 PPT in separate
rounds. A prior cold eight-Word attempt never launched its turns; warm and cold
outcomes must not be combined into one limit.

| Project | Workload | Target | Admitted or submitted | Valid files | Agent peak | Full overlap (s) | Batch (s) | Memory (MiB) | Host CPU peak (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AI-platform | PPT | 8 | 8 | 7 | 8 | 8.30 | 474.60 | 3515.3 (static sample) | 100.00 |
| AI-platform | WORD | 8 | 8 | 8 | 8 | 99.37 | 298.84 | 3042.5 (static sample) | 100.00 |
| LinkSense cold | WORD | 8 | 0 | 0 | 0 | 0 | 17.74 | 2219.88 | 100.00 |
| LinkSense prewarmed | PPT | 12 | 12 | 11 | 12 | 37.99 | 186.09 | 4118.75 | 100.00 |
| LinkSense prewarmed | PPT | 16 | 16 | 15 | 16 | 39.87 | 198.64 | 5095.48 | 100.00 |
| LinkSense prewarmed | PPT | 8 | 8 | 8 | 8 | 48.88 | 88.69 | 2975.12 | 99.90 |
| LinkSense prewarmed | WORD | 12 | 12 | 11 | 12 | 22.07 | 101.33 | 4062.80 | 100.00 |
| LinkSense prewarmed | WORD | 16 | 16 | 14 | 16 | 26.22 | 611.82 | 5105.59 | 100.00 |
| LinkSense prewarmed | WORD | 8 | 8 | 8 | 8 | 27.96 | 60.65 | 3000.38 | 99.90 |

For AI-platform the admission column uses accepted Runs; for LinkSense it uses
submitted turns. The AI-platform eight-way Word/PPT jobs used independent OpenSandbox
executions. The ~240 s observation was an interim checkpoint: three Word and
seven PPT runs were active at their respective checkpoints. It was not the
final file count or a product timeout. The observer continued until the runs
settled within the longer observation window.

### Single-project breakpoint follow-up

| Project | Submitted | Valid DOCX | Valid PPTX | Agent peak | Full overlap (s) | Batch (s) | Peak MiB | Host avg % | Host peak % | CPU core-s | Observed error |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AI-platform | 10 | 5 | 4 | 9 | 0 | 405.28 | 5223.20 | 88.80 | 100.00 | 871.66 | executor_failure: 1 |
| LinkSense | 1 | 0 | 0 | 1 | 123.57 | 126.46 | 1190.20 | 35.80 | 76.20 | 24.64 | expected_office_attachment_missing: 1 |
| LinkSense | 24 | 9 | 12 | 24 | 44.51 | 271.83 | 7227.90 | 61.80 | 99.90 | 174.49 | expected_office_attachment_missing: 3 |
| MOVO | 16 | 16 | 0 | 8 | 0 | 44.58 | 8549.40 | 74.90 | 100.00 | 85.24 | — |
| MOVO | 1 | 1 | 0 | 1 | 18.03 | 18.16 | 5832.00 | 30.10 | 51.60 | 3.78 | — |
| MOVO | 20 | 20 | 0 | 20 | 0.51 | 33.36 | 8989.50 | 65.70 | 99.80 | 51.78 | — |
| MOVO | 8 | 0 | 2 | 8 | 4.93 | 72.56 | 8897.10 | 36.40 | 76.10 | 24.98 | artifact_missing: 6 |
| MOVO | 8 | 8 | 0 | 8 | 15.67 | 40.64 | 6031.00 | 70.70 | 100.00 | 72.48 | — |

The MOVO 16-Word batch delivered all 16 files in waves (peak eight); the 20-Word
batch reached 20 in-flight tasks for only 0.51 s. The numbers do not establish
sustained 16- or 20-way execution. A missing file is a delivery failure; it
does not establish an Agent launch or host failure.

## Three projects on the same host (separate experiment)

| Target per project | Combined peak | Full joint overlap (s) | AI Agent peak / files | LinkSense Agent peak / files | MOVO Agent peak / files | Host avg % | Host peak % | Host min available (MiB) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2 | 6 | 120.23 | 2 / 2 | 2 / 6 | 2 / 6 | 65.51 | 97.98 | 17598.00 |
| 4 | 12 | 87.28 | 4 / 5 | 4 / 17 | 4 / 16 | 95.10 | 100.00 | 14423.90 |
| 6 | 16 | 0 | 6 / 6 | 6 / 22 | 4 / 20 | 99.91 | 100.00 | 13232.20 |

These were refill runs, so each project's valid-file total can exceed its
concurrency target. At six per project, MOVO peaked at four, and the three
projects never overlapped at their full combined target of 18. Do not use this
experiment to assign any one project an isolated node capacity.

**Evidence:** `ai-platform-office-evidence.zip`, `linksense-office-evidence.zip`,
`linksense-office-multi-evidence.zip`, `movo-office-benchmark-evidence.zip`,
`s72-office-pressure-final.zip`, `s72-single-breakpoint-evidence.zip` and
`s72-joint-office-evidence.zip`. The AI cold evidence bundle duplicates the
AI-platform eight-way and LinkSense cold records included above.
