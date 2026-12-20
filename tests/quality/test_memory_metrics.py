import pytest

from .memory_cases import scenarios
from .memory_metrics import aggregate, lifecycle, score
from .memory_private import paired, replay


def test_equivalence_and_completeness():
    groups = [{"old", "copy"}, {"reason"}]
    row = score(groups, ["copy", "old", "a", "b", "c", "reason"])
    assert row["hit1"] and not row["all5"] and row["all10"]
    assert row["recall5"] == 0.5 and row["ndcg10"] < 1
    assert score(groups, [])["mrr25"] == 0
    assert score([], []) == {"nonempty": 0}
    with pytest.raises(ValueError):
        score(groups, ["copy", "copy"])
    with pytest.raises(ValueError):
        aggregate([row, score([], [])])


def test_lifecycle_and_fixtures():
    cases = scenarios()
    assert len({c.context for c in cases}) == 40
    assert len({c.code(k) for c in cases for k in "ABC"}) == 120
    fields = "extracted faithful indexed query_preserves_intent evidence_complete"
    fields += " correct grounded current citations_valid abstained"
    labels = dict.fromkeys(fields.split())
    labels["indexed"] = True
    result = lifecycle([labels])
    assert result["indexed"] == {"observed": 1, "yes": 1}
    assert result["correct"]["observed"] == 0


def test_one_change():
    config = dict.fromkeys(
        [
            "corpus",
            "cases",
            "model",
            "representation",
            "query",
            "retriever",
            "ranker",
            "expansion",
            "client",
            "budget",
        ],
        "a",
    )
    assert paired(config, dict(config, ranker="b")) == "ranker"
    for edits in ({}, {"cases": "b"}, {"query": "b", "ranker": "b"}):
        with pytest.raises(ValueError):
            paired(config, {**config, **edits})


async def test_private_summary_never_embeds_content_or_identifiers():
    async def search(q, limit, purpose):
        assert limit == 25 and purpose == "maintenance"
        if q == "missing":
            raise RuntimeError("sensitive source")
        return ["example-id"]

    cards = [
        dict(intent="example-intent", queries=["example-query", "missing"], groups=[["example-id"]])
    ]
    result = await replay(cards, search)
    assert result[0]["metrics"]["hit1"] == 1
    assert result[1]["errors"] == 1 and result[1]["metrics"] is None
    assert "example-" not in str(result) and "sensitive" not in str(result)
    with pytest.raises(ValueError):
        await replay(cards * 2, search)
