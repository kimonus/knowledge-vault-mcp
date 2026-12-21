"""Additional v2 SQL assertions. Requires the disposable DB owned by checks.py."""

from scripts.retrieval_c.fixtures import Record
from scripts.retrieval_c.prototype import retrieve

from knowledge_vault.domain.models import SearchFilters


def require_pool(result, required, allowed):
    assert required
    assert required <= set(result.text)
    assert required <= result.pool <= allowed
    assert set(result.ranked) == result.pool
    assert set(result.text) <= allowed and set(result.semantic) <= allowed


def public_real_scope(engine, pg, records, queries, vectors, model, seed):
    """Actual cached exclusion vector; new lexical-only positive row has no fake vector."""
    positive = Record("Для воробьёв подготовили овёс.", topics=("fixture",))
    seed(pg, engine, records + [positive], vectors)
    forbidden = records[0].id
    q = queries[9].text
    with engine.connect() as conn:
        control = retrieve(conn, q, vectors[q], SearchFilters(), model, "baseline")
        assert forbidden in control.semantic
        for arm in ("morph", "topic"):
            for vector in (None, vectors[q]):
                result = retrieve(conn, q, vector, SearchFilters(), model, arm)
                require_pool(result, {positive.id}, {positive.id})
                assert forbidden not in result.pool
    return {"distinct_probes_per_arm": 2, "out_of_scope_real_vector_control": True}


def independent_constraints(engine, records, model):
    filters = SearchFilters(sensitivities=["normal"], valid_at="2025-01-01T00:00:00Z")
    allowed = {
        r.id
        for r in records
        if r.status == "current" and r.sensitivity == "normal" and r.valid_to is None
    }
    rows = {r.id: r.content.casefold() for r in records if r.id in allowed}
    conditions = {
        "telescope OR kiln": lambda t: "telescope" in t or "kiln" in t,
        "telescope or vessel": lambda t: "telescope" in t or "vessel" in t,
        "telescope Or vessel": lambda t: "telescope" in t or "vessel" in t,
        "telescope AND stargazing": lambda t: "telescope" in t and "stargazing" in t,
        '"mountain stargazing"': lambda t: "mountain stargazing" in t,
        "telescope -cheaper": lambda t: "telescope" in t and "cheaper" not in t,
        "telescope NOT cheaper": lambda t: "telescope" in t and "cheaper" not in t,
    }
    with engine.connect() as conn:
        for arm in ("morph", "topic"):
            for q, condition in conditions.items():
                expected = {uid for uid, content in rows.items() if condition(content)}
                require_pool(retrieve(conn, q, None, filters, model, arm), expected, expected)
            for q in (
                "telescope -AZR-732",
                "AZR-732 OR telescope",
                '"AZR-732"',
                "telescope or",
                "telescope AND (kiln OR vessel)",
            ):
                try:
                    retrieve(conn, q, None, filters, model, arm)
                except ValueError:
                    pass
                else:
                    raise AssertionError("unsupported explicit query did not reject")
            expected_alias = {
                r.id for r in records if "stargazing" in r.topics and r.id in allowed
            }
            alias = retrieve(
                conn,
                "starwatch",
                None,
                filters.model_copy(update={"topics": ["starwatch"]}),
                model,
                arm,
                aliases={"starwatch": "stargazing"},
            )
            require_pool(alias, expected_alias, expected_alias)
            collision = {uid for uid in allowed if "azr-732" in rows[uid]}
            full = retrieve(conn, "AZR-732", None, filters, model, arm)
            require_pool(full, collision, collision)
            assert len(collision) == 2 and not full.single_literal_row
            truncated = retrieve(conn, "AZR-732", None, filters, model, arm, depth=1)
            assert truncated.literal_count_lower_bound == 2 and not truncated.single_literal_row
    return {
        "distinct_probes_per_arm": len(conditions) + 5 + 3,
        "all_degraded": True,
        "required_and_forbidden_membership": True,
    }
