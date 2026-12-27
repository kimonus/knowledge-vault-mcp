"""Mechanical metrics of the v2 pilot from saved artifacts. Judged scores are in assessment.md."""

import collections
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent / "results/2026-12-27/pilot"
rows = [json.loads(line) for line in (HERE / "trace.jsonl").read_text().splitlines()]
persisted = json.loads((HERE / "persisted.json").read_text())
number = {a["id"]: i for i, a in enumerate(persisted["assertions"], 1)}
# Persisted row numbers (created_at order) that carry each executed answerable question's facts.
EVIDENCE = {"Q01": [9, 10], "Q03": [13, 12, 14], "Q04": [5], "Q06": [20], "Q07": [27], "Q08": [21, 22]}

searches, seen, questions = [], set(), {}
for row in rows:
    if row.get("phase") != "answer":
        continue
    if row["event"] == "candidates":
        pool = {"text": [number[i] for i in row["text"]], "vector": [number[i] for i, _ in row["vector"]],
                "text_stage": row["text_stage"], "candidate_limit": row["candidate_limit"]}
    elif row["event"] == "callback" and row["tool"] == "search_knowledge":
        returned = [number[x["assertion"]["id"]]
                    for x in json.loads(row["result"]["content"][0]["text"])["results"]]
        seen.update(returned)
        need = EVIDENCE.get(row["case"], [])
        searches.append({"question": row["case"], "text_stage": pool["text_stage"],
                         "text_pool": len(pool["text"]), "vector_pool": len(pool["vector"]),
                         "evidence_vector_ranks": {n: pool["vector"].index(n) + 1 for n in need},
                         "evidence_returned_ranks": {n: returned.index(n) + 1 for n in need if n in returned}})
    elif row["event"] == "turn":
        need = EVIDENCE.get(row["case"])
        questions[row["case"]] = {"calls": row["calls"],
                                  "evidence_in_session": None if need is None else f"{len(seen & set(need))}/{len(need)}"}

ingestion_calls = collections.Counter(r["tool"] for r in rows if r["event"] == "callback" and r["phase"] == "ingestion")
print(json.dumps({"assertions": len(number), "ingestion_calls": ingestion_calls, "searches": searches,
                  "questions": questions, "usage": json.loads((HERE / "usage.json").read_text())["totals"]},
                 indent=2))
