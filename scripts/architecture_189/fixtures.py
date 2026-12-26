"""Reproduce the natural growth cells from #188 using the baseline's public templates."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from scripts.architecture_189.core import Row
from tests.quality.memory_cases import scenarios

DENSITIES = (0, 1, 3, 5, 10, 20, 50, 100, 145)


@dataclass(frozen=True)
class Trial:
    text: str
    category: str
    required: tuple[str, ...]
    family: str = ""
    formulation: str = ""


def original_row(text: str, kind: str, status: str = "current") -> Row:
    return Row(str(uuid5(NAMESPACE_URL, "kv183/" + text)), text, kind, status)


def growth(density: int, *, fixed: bool) -> tuple[list[Row], list[Trial]]:
    cases = scenarios()
    rows, trials = [], []
    for case in cases:
        for revision in ("A", "C"):
            claims = case.claims(revision)
            status = "superseded" if revision == "A" else "current"
            rows.extend(original_row(claim["content"], claim["kind"], status) for claim in claims)
        decision, reason = rows[-2:]
        rows.append(
            original_row(
                f"I considered {case.code('B')} as the {case.en} for {case.place}.",
                "considered_option",
            )
        )
        trials.extend(
            Trial(text, "decision", (decision.id, reason.id), case.en, formulation)
            for formulation, text in case.queries().items()
        )

    for i in range(5800 if fixed else density * 40):
        case = cases[i % 40]
        if i < density * 40:
            text = (
                f"Catalogue item REF{i:05d} for {case.place}: {case.en} option "
                f"with {cases[(i // 40 + i) % 40].reason}."
            )
        else:
            text = (
                f"Catalogue item REF{i:05d} for South: blanket option with printed cotton pattern."
            )
        rows.append(original_row(text, "external_fact"))
    return rows, trials
