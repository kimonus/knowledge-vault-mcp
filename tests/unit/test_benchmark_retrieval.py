import importlib.util
import math
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "benchmark_retrieval.py"
spec = importlib.util.spec_from_file_location("benchmark_retrieval", SCRIPT)
assert spec is not None and spec.loader is not None
benchmark = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = benchmark
spec.loader.exec_module(benchmark)


def test_experimental_query_keeps_filters_parameters_and_outer_tie_break():
    statement = (
        "SELECT assertions.id, assertions.embedding <=> %(vector)s AS distance "
        "FROM assertions WHERE assertions.embedding_model = %(model)s "
        "ORDER BY assertions.embedding <=> %(vector)s, assertions.id LIMIT %(limit)s"
    )
    rewritten = benchmark.ann_sql(statement)
    assert rewritten == (
        "SELECT * FROM (SELECT assertions.id, assertions.embedding <=> %(vector)s AS distance "
        "FROM assertions WHERE assertions.embedding_model = %(model)s "
        "ORDER BY assertions.embedding <=> %(vector)s LIMIT %(limit)s) "
        "AS pool ORDER BY distance, id"
    )
    with pytest.raises(ValueError, match="ordering changed"):
        benchmark.ann_sql(statement.replace(", assertions.id LIMIT", " LIMIT"))

    params = {"vector": "synthetic", "model": "fixture", "limit": 10}
    assert benchmark.SAMPLE.get() is None
    assert benchmark.before_cursor(None, None, statement, params, None, False) == (
        statement,
        params,
    )
    mode = benchmark.USE_ANN.set(True)
    try:
        assert benchmark.before_cursor(None, None, statement, params, None, False) == (
            rewritten,
            params,
        )
    finally:
        benchmark.USE_ANN.reset(mode)


def test_threshold_probes_fall_on_expected_sides_of_cosine_cutoff():
    query = benchmark.axis(7)
    for similarity, should_match in ((0.649, False), (0.651, True)):
        candidate = benchmark.axis(7, similarity, 3)
        cosine = sum(a * b for a, b in zip(query, candidate, strict=True))
        cosine /= math.hypot(*query) * math.hypot(*candidate)
        assert len(candidate) == 384
        assert (cosine >= 0.65) == should_match


def test_explain_keeps_ordering_and_strips_bound_vector():
    connection = Mock()
    connection.execute.return_value.fetchone.return_value = (
        [
            {
                "Planning Time": 0.1,
                "Execution Time": 0.3,
                "Plan": {
                    "Node Type": "Index Scan",
                    "Order By": "(embedding <=> '[0,1]'::vector)",
                    "Sort Key": ["id"],
                },
            }
        ],
    )
    report = benchmark.explain(connection, ("SELECT 1", {}))
    assert report["plan"]["Order By"] == ["(embedding <=> <query vector>)"]
    assert report["plan"]["Sort Key"] == ["id"]
