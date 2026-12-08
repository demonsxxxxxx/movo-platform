# MOVO Runtime and script capacity on s72

[Benchmark index](README.md)

DSH Host, its resident Runtimes, and script-task containers are different
resource pools. Ordinary document-reading tools can run without a script
container. Measure cold starts and script execution separately before choosing
node limits.

## DSH Host: cold starts cost CPU; idle Runtimes retain memory

DSH Host had 1.25 CPU cores and a 2 GiB limit. Cold waves restarted only the
Host and waited for health; warm waves reused the same sessions. A local model
fixture held each turn open for about 12 seconds and called no tool. The
sampled DSH working set before a cold wave was 166–169 MiB.

| Submitted | Runtime state | Completed | Agent peak | Latest start (s) | Base MiB | Peak MiB | Post-wave MiB | CPU core-s | Quota periods throttled (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | cold | 1 | 1 | 3.68 | 166.00 | 352.60 | 338.70 | 4.12 | 14.50 |
| 1 | warm | 1 | 1 | 0.14 | 338.70 | 353.10 | 339.00 | 0.29 | 0.00 |
| 5 | cold | 5 | 5 | 18.92 | 168.80 | 1041.40 | 1033.40 | 23.70 | 74.00 |
| 5 | warm | 5 | 5 | 0.66 | 1033.40 | 1050.90 | 1034.60 | 0.40 | 0.00 |
| 10 | cold | 8 | 8 | 35.14 | 165.90 | 1865.70 | 1558.00 | 44.03 | 81.10 |

The sampled post-wave increase was about **173 MiB per resident Runtime** at
the one- and five-Runtime points. This is a local estimate, not a per-user
reservation or a verified extrapolation to twenty users. At ten cold
submissions, the host container reached about 1,866 MiB and recorded 81.1% of
CPU quota periods throttled, with no observed OOM. The exact cause of each
503 was not isolated. The separate [five-way CPU quota control](movo-document-review.md#single-attachment-and-synthetic-coldwarm-review)
confirms that CPU allocation affects cold startup on this host.

Sharing a Host does not make all users share a Runtime. MOVO discovers
Runtimes by tenant and profile version; [the profile includes the subject user](../../../services/chat-api/app/dsh_runtime/profile/compiler.py#L78).
On the same Host, one user can reuse an existing compatible Runtime across
multiple separate conversations. Concurrent turns still consume separate
execution capacity. A/B routing can duplicate a user's resident Runtime when
both nodes execute tasks for that user.

## Independent script containers

The real Sandbox Manager ran synthetic jobs directly, without DSH or model
wait. Each child had a configured limit of **one CPU core / 1 GiB**, not a
resource reservation. Manager and proxy working sets were about 36–38 MiB
and 13–14 MiB. A per-task container can remain resident after its script stops,
so resident and executing counts can differ.

| Case | Offered | Slots | Passed | Script peak | Resident peak | Max child MiB | Latest start (s) | Slowest call (s) | Host peak % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cpu1 | 1 | 2 | 1 | 1 | 1 | 5.23 | 0.39 | 2.91 | 85.23 |
| cpu2 | 2 | 2 | 2 | 2 | 2 | 5.41 | 0.68 | 3.78 | 98.44 |
| cpu4 | 4 | 4 | 4 | 4 | 4 | 5.24 | 1.04 | 4.83 | 100.00 |
| default6 | 6 | 2 | 6 | 2 | 6 | 5.24 | 9.49 | 13.51 | 93.44 |
| light1 | 1 | 2 | 1 | 1 | 1 | 5.23 | 0.39 | 4.41 | 72.88 |
| light5 | 5 | 5 | 5 | 5 | 5 | 5.24 | 0.90 | 4.92 | 97.44 |
| light10 | 10 | 10 | 10 | 10 | 10 | 5.24 | 1.78 | 5.80 | 97.47 |
| word1 | 1 | 2 | 1 | 1 | 1 | 27.05 | 0.47 | 1.85 | 93.10 |
| word2 | 2 | 2 | 2 | 2 | 2 | 27.04 | 0.58 | 1.95 | 95.35 |
| word4 | 4 | 4 | 4 | 4 | 4 | 27.04 | 0.86 | 2.44 | 100.00 |

Six lightweight submissions at the default two-slot setting all finished,
but only two scripts executed at once; the last script began after about
9.49 s. At ten slots, ten lightweight scripts overlapped and their combined
working set reached 52.28 MiB. The generated-Word control produced and
reopened a valid file with 12 tables: about 27 MiB per child and 0.325–0.374
CPU core-s in the script itself. Those calls included a deliberate one-second
sampling hold. The four-way fixed CPU drill briefly reached 100% host CPU,
with no OOM or failed job; that peak does not establish a failure limit.

## Representative DOCX review script

The actual script containers read the whole 1.17 MB synthetic Word sample:
28 headings, 28 tables and 4,200 cells. The script verified a duplicate table
number, a repeated header and two placeholders. This did not run OCR, page
rendering, a model or DSH. The script used roughly 0.31–0.36 CPU core-s per
file and about 17 MiB of sampled container working set; the Python process
peak RSS was about 28 MiB. These are different memory measures.

| Offered | Passed | Script peak | Latest start (s) | Slowest script body (s) | Slowest call (s) | Host avg % | Host peak % |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 1 | 1 | 0.47 | 0.39 | 0.89 | 79.50 | 97.70 |
| 2 | 2 | 2 | 0.52 | 0.43 | 0.97 | 81.00 | 98.60 |
| 4 | 4 | 4 | 0.72 | 0.47 | 1.15 | 83.60 | 100.00 |
| 6 | 6 | 6 | 1.35 | 0.64 | 1.98 | 92.90 | 100.00 |
| 8 | 8 | 5 | 1.90 | 0.75 | 2.37 | 88.60 | 100.00 |
| 10 | 10 | 6 | 2.75 | 0.82 | 3.28 | 93.50 | 100.00 |

All 31 jobs passed. Four simultaneous scripts were enough to briefly reach
100% whole-host CPU; ten submissions still passed, with six script bodies
observed overlapping and the last script starting after 2.75 s. At ten,
sampled host CPU at or above 94% lasted about 2.61 s continuously, versus
about 0.34 s at four. Background services share these CPU figures. This was
one synchronized burst per level, not a long-running stability test or a
capacity threshold for live MOVO traffic.

For the shared four-core host, retaining two script slots initially leaves
headroom while validating a four-slot mixed run. Test script bursts alongside
DSH cold starts and ordinary chat before raising both pools together.

## Earlier sustained and sandbox controls

In the separate 55-second refill test, MOVO used synthetic short chats and
model-driven calls to a local stub. DSH had 1.25 CPU cores and 6 GiB; this is
not the 2 GiB cold-start experiment above. The test required short-chat P95
first text ≤2 s, short completion ≤3 s, long completion ≤9 s and ≥99% success.

| In-flight peak | DSH cores | Valid / total | Short first-text P95 (s) | Short completion P95 (s) | Long completion P95 (s) | Throughput (tasks/s) | Met gate |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 4 | 1.25 | 78/78 | 0.80 | 1.08 | 5.40 | 1.35 | Yes |
| 8 | 1.25 | 148/148 | 1.41 | 1.60 | 5.95 | 2.55 | Yes |
| 12 | 1.25 | 196/196 | 1.77 | 1.90 | 6.51 | 3.35 | Yes |
| 16 | 1.25 | 214/214 | 2.19 | 2.60 | 7.51 | 3.60 | No |
| 16 | 2.25 | 207/207 | 2.27 | 2.60 | 7.76 | 3.47 | No |

More DSH CPU did not fix the short-chat response target in that warm mixed
workload. The first cold mixed round at 1.25 cores / 2 GiB observed 1/10 valid
within the harness window and 97.5% DSH quota periods throttled. Do not combine
that client-window result with the later no-tool cold result.

The earlier standalone sandbox drills used a different mix. For the synthetic
CPU report, the two-slot settings accepted batches of 1/2/4/8 and verified
3/6/12/24 tasks across three waves per setting. Three slots with 4/8 offers and
four slots with 4 offers also passed all 12/24/12 jobs. Four slots with 8 offers
stopped after two waves on the sustained host-CPU guard; all 16 dispatched jobs
still verified. For the lighter 2,000-row CSV summary, 10 offered at each of
4/6/8/10 slots verified 30/30 at every setting, across three waves per setting.
These are manager-only tests, not results for DSH and scripts running together.

**Evidence:** `s72-movo-component-cost-evidence.zip` (five Runtime waves and
ten script-container waves), `s72-movo-ordinary-review-script-evidence.zip`
(six waves), the earlier synthetic refill and standalone runner summaries, and [the Sandbox Manager source](../../../services/sandbox-manager/app/task_containers.py#L249)
for the script container limits.
