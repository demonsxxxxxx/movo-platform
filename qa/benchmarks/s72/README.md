# s72 Agent capacity and Office benchmark results

Historical results for MOVO, LinkSense and AI-platform on the shared s72 test
host (4 logical CPUs, about 31 GiB RAM), November–December 2026. These are
configuration-specific observations, not service-level commitments or a ranking
of the three architectures.

| Start here | What it covers |
| --- | --- |
| [Agent concurrency](agent-concurrency.md) | Idle baseline, 25/75-second probes, 55-second multi-user runs, cold versus prewarmed admission, and cleanup gates |
| [Office delivery](office-delivery.md) | Verified Word/PPT files, isolated-project pressure tests, and the separate three-project shared-host run |
| [MOVO document review](movo-document-review.md) | Single-document baseline, cold and warm parsing, CPU quota controls, and a real-model comparison of two reading paths |
| [MOVO Runtime and script capacity](movo-runtime-and-script-capacity.md) | DSH Host cold/warm overhead, independent sandbox costs, and a representative Word review script |

## What the measurements support

- **MOVO:** Count running tasks, cold Runtime starts, resident Runtimes and
  executing scripts separately. At 1.25 CPU cores and 2 GiB for DSH Host,
  five cold submissions completed; ten produced eight completions and two
  HTTP 503s. Ordinary DOCX review can use built-in reading tools without a
  script sandbox. In the measured real-model pair, direct reading took
  24.7 s versus 49.7 s with a requested general parse first, with different
  findings. Neither result guarantees coverage of the full document.
- **LinkSense:** Worker prewarming changed whether the same ten-task batch
  could start. In a separate 55 s run, 24 Agent turns overlapped, but only 17
  script intervals met the strict timing criterion. A higher admission
  setting did not guarantee that a later cold burst would start.
- **AI-platform:** The early six-submission test hit the per-account limit at
  three. A later test confirmed 12 live OpenSandbox instances and 12 verified
  overlapping script executions after configuration changes. This was not
  a 12-file Office delivery test.
- **For a 100-employee rollout:** Validate durable admission, visible queue
  state after refresh, automatic slot refill and node-failure recovery
  separately. No benchmark here established 100-person admission or a
  sustained mixed-load or multi-node capacity limit.

## Reading the numbers

**Submitted**, **admitted**, **started**, **simultaneously in flight**,
**tool execution verified**, and **valid file delivered** are different
outcomes. An HTTP success or a completed turn alone does not verify a file.
“Peak” is a sampled maximum unless stated otherwise; overlap is an observed
interval, not sustained throughput. CPU core-seconds are accumulated CPU work;
host CPU percentages include other co-resident workloads. MiB values refer to
the services listed for that round and must not be compared as if every round
used the same image, baseline, quotas, upstream model or isolation mode.

Source names in each report identify the original QA evidence bundles or
run notes. The Markdown retains aggregate observations and verified findings;
source documents, credentials, raw logs, generated Office files and private
service addresses are not published here. Missing evidence is not treated as
zero or as a failure of the underlying service.
