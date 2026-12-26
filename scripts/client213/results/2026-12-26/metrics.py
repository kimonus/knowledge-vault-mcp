"""Aggregate completed client turns without needing the gold key."""
import collections
import json
import math
from pathlib import Path
import statistics

path = Path(__file__).with_name("trace.jsonl")
rows = [json.loads(line) for line in path.read_text().splitlines()]

def elapsed(rows):
    numbers = sorted(r["ms"] for r in rows)
    if not numbers:
        return None
    return {
        "median_ms": round(statistics.median(numbers), 1),
        "p95_nearest_rank_ms": numbers[math.ceil(0.95 * len(numbers)) - 1],
        "total_ms": round(sum(numbers), 1),
    }

metrics = {}
for phase in ("ingestion", "answer"):
    calls = [r for r in rows if r["event"] == "tool" and r["phase"] == phase]
    turns = [r for r in rows if r["event"] == "turn" and r["phase"] == phase]
    completed = [r for r in turns if r["status"] == "completed"]
    completed_usage = [r["usage"]["total"] for r in completed if r.get("usage")]
    metrics[phase] = {
        "turns": len(turns),
        "completed": len(completed),
        "tool_attempts": len(calls),
        "mcp_calls": sum(not r["rejection"] for r in calls),
        "mcp_errors": sum((r["result"] or {}).get("isError", False) for r in calls),
        "budget_rejections": sum("budget" in (r["rejection"] or "") for r in calls),
        "calls_by_tool": collections.Counter(r["tool"] for r in calls),
        "call_latency": elapsed(calls),
        "turn_latency": elapsed(turns),
        "tokens": completed_usage[-1] if completed_usage else None,
    }
metrics["candidate_traces"] = sum(r["event"] == "candidates" for r in rows)
metrics["denied_network_requests"] = sum(r["event"] == "network-denied" for r in rows)
print(json.dumps(metrics, ensure_ascii=False, indent=2))
