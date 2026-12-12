"""V18 offline measurement of logical requests. Input contains no prompts, tokens or credentials."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

GROUPS = ("single", "dual", "survivor", "transition")
KINDS = ("short", "long", "tool", "document")


def p95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def number(value: float) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Expected a finite nonnegative measurement")
    return value


def summarize(rows: list[dict], seconds: float) -> dict:
    included = [row for row in rows if row["status"] != "cancelled"]
    success = [row for row in included if row["status"] == "ok"]
    latency = [number(row["ttft_ms"]) for row in success if row["kind"] != "document"]
    return {
        "requests": len(included), "cancelled": len(rows) - len(included),
        "completion": len(success) / len(included) if included else None,
        "completed_per_min": 60 * len(success) / seconds,
        "first_text_p95_ms": p95(latency),
        "queue_p95_ms": p95([number(row["queue_ms"]) for row in included]),
        "mongo_reads": sum(number(row["mongo_reads"]) for row in included),
        "model_limits": sum(number(row["model_limits"]) for row in included),
        "rejected": sum(row["status"] == "rejected" for row in included),
        "violations": sum(number(row["violations"]) for row in rows),
    }


def compare(rows: list[dict], *, seconds: float, min_completion: float, max_latency_ratio: float,
            min_throughput_ratio: float) -> dict:
    if (not number(seconds) or not 0 < number(min_completion) <= 1 or
            not number(max_latency_ratio) or not number(min_throughput_ratio)):
        raise ValueError("Set positive comparison thresholds")
    keys = set()
    for row in rows:
        key = (row["group"], row["request_id"])
        if key in keys or not row["request_id"]:
            raise ValueError("Each logical request needs a unique identifier within its group")
        keys.add(key)
        if row["kind"] not in KINDS or row["group"] not in GROUPS:
            raise ValueError("Invalid request kind or scenario")
        if row["status"] not in {"ok", "rejected", "failed", "cancelled"}:
            raise ValueError("Unaccounted request")
    metrics = {}
    issues = []
    for group in GROUPS:
        subset = [r for r in rows if r["group"] == group]
        if not subset:
            issues.append(f"{group}: no samples")
        metrics[group] = {"total": summarize(subset, seconds)}
        if metrics[group]["total"]["violations"]:
            issues.append(f"{group}: invariant violation")
        if group == "transition":
            continue
        for kind in KINDS:
            stats = summarize([r for r in subset if r["kind"] == kind], seconds)
            metrics[group][kind] = stats
            if (stats["completion"] or 0) < min_completion:
                issues.append(f"{group}/{kind}: insufficient completion")
            if kind != "document" and stats["first_text_p95_ms"] is not None:
                baseline = metrics["single"][kind]["first_text_p95_ms"]
                if baseline is None or stats["first_text_p95_ms"] > baseline * max_latency_ratio:
                    issues.append(f"{group}/{kind}: first text latency")
    if metrics["dual"]["total"]["completed_per_min"] < (
        metrics["single"]["total"]["completed_per_min"] * min_throughput_ratio
    ):
        issues.append("dual: throughput target missed")
    return {"groups": metrics, "issues": issues}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    for field in ("seconds", "min-completion", "max-latency-ratio", "min-throughput-ratio"):
        parser.add_argument("--" + field, type=float, required=True)
    args = vars(parser.parse_args())
    rows = [json.loads(line) for line in args.pop("log").read_text().splitlines() if line.strip()]
    result = compare(rows, **args)
    print(json.dumps(result, indent=2))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
