# MOVO document review: parse once or let the Agent choose

[Benchmark index](README.md)

Ordinary attachment review is distinct from knowledge ingestion. For the local
storage DOCX path measured here, `document_parse` executes in Chat API; the
standalone Document API and the knowledge/preview Document Worker are not in
that measured path. MOVO also provides `document_review_source` to return
locatable blocks from a DOCX. See the
[tool adapter](../../../services/chat-api/app/enterprise_capabilities/runtime/adapters.py#L160),
[DOCX dispatch](../../../services/chat-api/app/services/document_parser.py#L1244)
and [source reader](../../../services/chat-api/app/enterprise_capabilities/docx_review/service.py#L37).

## Single attachment and synthetic cold/warm review

The original single-document smoke used a deterministic local model. Upload
was 0.070 s, submit-to-server-start 4.293 s and start-to-completion 2.902 s.
`document_parse` took 2.203 s; a match in the first table verified actual
attachment reading. The fixture was not an accuracy test and did not enable an
independent script sandbox. The historical smoke did not verify session deletion.

The following isolated rounds used a 1.17 MB synthetic DOCX with seven tables
and an embedded image; a local fixture only accepted output grounded in parsed
text. They exercised ordinary attachments, not indexing. There were **39/39
verified tasks** across the 1/2/5-user ladder and five-way quota experiment.
Times below are per-round slowest observations; small-wave empirical P95 is the
maximum at these sample sizes.

| Wave | Verified | DSH cores | Chat API cores | Start (s) | Parse tool (s) | Total (s) | Agent peak | Tool peak | DSH quota periods throttled (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| cold-base-a-5-r1 | 5/5 | 1.25 | 1.10 | 17.10 | 0.30 | 17.52 | 2 | 2 | 94.80 |
| cold-base-b-5-r1 | 5/5 | 1.25 | 1.10 | 18.70 | 0.40 | 19.40 | 3 | 2 | 91.10 |
| cold-dsh2-5-r1 | 5/5 | 2.00 | 1.10 | 11.14 | 0.96 | 12.34 | 4 | 4 | 80.50 |
| standard-1-r1 | 1/1 | 1.25 | 1.10 | 3.35 | 0.25 | 4.13 | 1 | 1 | 17.50 |
| standard-1-r2 | 1/1 | 1.25 | 1.10 | 0.13 | 0.19 | 0.46 | 1 | 1 | 0.00 |
| standard-1-r3 | 1/1 | 1.25 | 1.10 | 0.17 | 0.17 | 0.47 | 1 | 1 | 16.70 |
| standard-2-r1 | 2/2 | 1.25 | 1.10 | 3.61 | 0.18 | 3.96 | 1 | 1 | 17.10 |
| standard-2-r2 | 2/2 | 1.25 | 1.10 | 0.18 | 0.33 | 0.75 | 2 | 2 | 0.00 |
| standard-2-r3 | 2/2 | 1.25 | 1.10 | 0.19 | 0.36 | 0.97 | 2 | 2 | 10.00 |
| standard-5-r1 | 5/5 | 1.25 | 1.10 | 10.34 | 0.48 | 10.74 | 2 | 2 | 87.00 |
| standard-5-r2 | 5/5 | 1.25 | 1.10 | 0.53 | 1.11 | 2.02 | 5 | 5 | 0.00 |
| standard-5-r3 | 5/5 | 1.25 | 1.10 | 0.53 | 1.01 | 2.16 | 5 | 5 | 10.50 |

Increasing only the DSH Host cap from 1.25 to 2 cores improved five-way cold
startup; restoring 1.25 cores reproduced the delay. This is a quota effect
under that workload, not a host hardware limit. Five warm Agent runs and five
tool calls could overlap; overlap does not imply five parallel parser processes.

## Warm DOCX route and Chat API quota control

**53/53 verified tasks** (48 warm, five cold warmup). All used
`local_docx_object`; no non-probe Document API request was observed during the
measured windows. The Chat API shipped one Uvicorn process and synchronously
unpacked the DOCX and visited its tables within the local branch.

| Wave | Verified | DSH cores | Chat API cores | Start (s) | Parse tool (s) | Total (s) | Agent peak | Tool peak | DSH quota periods throttled (%) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| base-a-1-r1 | 1/1 | 1.25 | 1.10 | 0.17 | 0.20 | 0.56 | 1 | 1 | 0.00 |
| base-a-5-r1 | 5/5 | 1.25 | 1.10 | 0.57 | 1.01 | 1.92 | 5 | 5 | 0.00 |
| base-a-5-r2 | 5/5 | 1.25 | 1.10 | 0.58 | 0.85 | 2.02 | 5 | 4 | 23.50 |
| base-a-5-r3 | 5/5 | 1.25 | 1.10 | 0.54 | 1.16 | 2.16 | 5 | 5 | 0.00 |
| base-b-1-r1 | 1/1 | 1.25 | 1.10 | 0.14 | 0.17 | 0.48 | 1 | 1 | 0.00 |
| base-b-5-r1 | 5/5 | 1.25 | 1.10 | 0.72 | 1.43 | 2.53 | 5 | 5 | 4.20 |
| base-b-5-r2 | 5/5 | 1.25 | 1.10 | 0.63 | 1.07 | 1.93 | 5 | 5 | 0.00 |
| base-b-5-r3 | 5/5 | 1.25 | 1.10 | 0.60 | 1.19 | 2.14 | 5 | 5 | 5.30 |
| chat2-1-r1 | 1/1 | 1.25 | 2.00 | 0.12 | 0.17 | 0.42 | 1 | 1 | 0.00 |
| chat2-5-r1 | 5/5 | 1.25 | 2.00 | 0.77 | 1.67 | 2.82 | 5 | 5 | 0.00 |
| chat2-5-r2 | 5/5 | 1.25 | 2.00 | 0.65 | 1.35 | 2.51 | 5 | 5 | 0.00 |
| chat2-5-r3 | 5/5 | 1.25 | 2.00 | 1.03 | 1.20 | 2.53 | 5 | 5 | 0.00 |
| warmup-5-r1 | 5/5 | 1.25 | 1.10 | 17.62 | 0.65 | 18.49 | 3 | 3 | 91.30 |

Across the warm five-user waves, Chat API used 1.31–2.21 core-s during the
script-free tool window versus 0.21–0.47 core-s for DSH Host. Chat API working
set peaked at 202–236 MiB and DSH Host at 975–986 MiB. The host still had at
least 18.5 GiB available and no OOM. Increasing Chat API to two cores did not
improve five-way delay in this control; the measurements did not time each
parser substep separately.

## Same original, same configured model, two real conversations

Each conversation received the identical Word attachment and a document-only
editorial review request. A also explicitly requested `document_parse` first.
This was not a platform preprocessing change; B could select its reading tool.
Server-side Run and tool events give the timing below. Originals and output
text are intentionally excluded.

| Path | Verified tool calls | Server start to finish | Checks against source |
| --- | --- | ---: | --- |
| A: requested general parse first | `document_parse` ×1 (28.8 s), `document_review_source` ×2 | 49.7 s | Duplicate table caption number independently confirmed. |
| B: Agent chose the reading path | `document_review_source` ×2, no general parse | 24.7 s | Duplicated header text confirmed. Another header contained both languages; whether that is a defect depends on the style policy. |

B did not identify A's duplicate table number; neither verified the table of
contents page numbers. One pair supports a latency and coverage difference
for this attachment, not a general accuracy ranking. For a fixed audit, scan
captions/headings across the document when coverage is required, then read
specific source blocks to verify findings. Do not require general parsing
solely because an attachment exists.

**Evidence:** `s72-movo-single-document-baseline.json`,
`s72-movo-doc-concurrency-evidence.zip`, `s72-movo-hot-docx-cpu-evidence.zip`,
and the redacted real-model A/B observations and server event timings.
