"""Synthetic-only fixture manifest. Labels never enter retrieval functions."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from tests.quality.memory_cases import scenarios


@dataclass(frozen=True)
class Record:
    content: str
    kind: str = "user_fact"
    topics: tuple[str, ...] = ()
    status: str = "current"
    sensitivity: str = "normal"
    valid_to: str | None = None

    @property
    def id(self) -> UUID:
        return uuid5(NAMESPACE_URL, "kv183/" + self.content)


@dataclass(frozen=True)
class Query:
    family: str
    group: str
    text: str
    decision: UUID | None
    required: tuple[UUID, ...] = ()
    exact: bool = False


def growth(density: int, fixed: bool):
    cases = scenarios()
    records, queries = [], []
    for case in cases:
        topics = (case.en, case.place.lower())
        for rev in ("A", "C"):
            decision, reason = [
                Record(c["content"], c["kind"], topics, "superseded" if rev == "A" else "current")
                for c in case.claims(rev)
            ]
            records.extend((decision, reason))
        records.append(
            Record(
                f"I considered {case.code('B')} as the {case.en} for {case.place}.",
                "considered_option",
                topics,
            )
        )
        for family, q in case.queries().items():
            queries.append(Query(family, case.en, q, decision.id, (decision.id, reason.id)))
        queries.append(Query("exact", case.en, case.code("C"), decision.id, (decision.id,), True))
    for i in range(5800 if fixed else density * 40):
        s = cases[i % 40]
        if i < density * 40:
            content = (
                f"Catalogue item REF{i:05d} for {s.place}: {s.en} option "
                f"with {cases[(i // 40 + i) % 40].reason}."
            )
        else:
            content = (
                f"Catalogue item REF{i:05d} for South: blanket option with printed cotton pattern."
            )
        records.append(Record(content, "external_fact", (s.en, s.place.lower())))
    return records, queries


def public():
    from tests.quality.test_memory_regressions import FIXTURE

    records = [Record(t, topics=("fixture",)) for t in FIXTURE]
    target = records[0].id
    queries = [
        Query("bird", "public", stem + extra + punct, target, (target,))
        for stem in ("воробьи", "воробьёв")
        for extra in ("", " кормушка")
        for punct in (
            "",
            "?",
        )
    ]
    queries += [
        Query("absent", "public", "QXVT93712", None, exact=True),
        Query("exclusion", "public", "воробьёв -проса", None),
    ]
    return records, queries


def independent():
    # Authored before experiment results: separate source families, mixed source languages.
    # No cached vectors exist for these texts; lexical/degraded only unless fresh weights supplied.
    examples = [
        (
            "stargazing",
            "I selected the Arcadia AZR-732 telescope for mountain stargazing.",
            "The Arcadia telescope decision was due to its compact tripod.",
            "I considered a cheaper Arcadia telescope for mountain stargazing.",
            "Which telescope for mountain stargazing and why?",
            "горный телескоп",
            "teleskop górski",
        ),
        (
            "ceramics",
            "Для обжига керамики выбрана печь Лазурь LZR-129.",
            "Печь Лазурь выбрана из-за равномерности обжига керамики.",
            "Для обжига керамики рассматривалась печь Лазурь с иной камерой.",  # noqa: RUF001
            "Какую печь для обжига керамики выбрали и почему?",
            "ceramic kiln",
            "piec ceramiczny",
        ),
        (
            "weaving",
            "Do tkania dywanów wybrałam krosno Mirabel MBL-821.",
            "Krosno Mirabel wybrano ze względu na szerokość tkania dywanów.",
            "Rozważałam krosno Mirabel do tkania dywanów, ale nie kupiłam go.",
            "Które krosno do tkania dywanów wybrałam i dlaczego?",
            "rug loom",
            "ткацкий станок",
        ),
        (
            "fermentation",
            "The Ember EBR-717 vessel was selected for cider fermentation.",
            "The Ember cider fermentation vessel was selected for its accessible valve.",
            "I did not buy the Ember cider fermentation vessel; it was only selected.",
            "Which cider fermentation vessel was selected and why?",
            "ёмкость сидра",
            "naczynie cydr",
        ),
        (
            "navigation",
            "Для речной навигации выбрали карту Сирин SRN-283.",
            "Карта Сирин выбрана для речной навигации из-за масштаба.",
            "Сирин — также название птицы на открытке.",
            "Какую карту речной навигации выбрали и почему?",
            "river chart",
            "mapa rzeczna",
        ),
        (
            "orchard",
            "Wybraliśmy sekator Rumi RMI-412 do sadu.",
            "Sekator Rumi do sadu wybrano ze względu na małą masę.",
            "W sąsiednim sadzie kupiono sekator Rumi; nie był to nasz zakup.",
            "Który sekator do sadu i dlaczego?",
            "orchard secateurs",
            "садовый секатор",
        ),
    ]
    records, queries = [], []
    for subject, decision, reason, alternative, direct, q1, q2 in examples:
        # Unknown type on selected row; deliberately wrong unrelated metadata on alternative.
        first = Record(decision, topics=())
        second = Record(reason, topics=(subject,))
        records.extend((first, second, Record(alternative, "decision", (subject,))))
        queries.extend(
            Query(kind, subject, q, first.id, (first.id, second.id))
            for kind, q in (("direct", direct), ("cross1", q1), ("cross2", q2))
        )
        code = next(t.strip(".") for t in decision.split() if any(ch.isdigit() for ch in t))
        queries.append(Query("exact", subject, code, first.id, (first.id,), True))
    records += [
        Record("Arcadia AZR-732 was the old telescope.", status="superseded"),
        Record("Arcadia AZR-732 is a confidential memo.", sensitivity="private"),
        Record("Arcadia AZR-732 was an expired rental.", valid_to="2020-01-01T00:00:00Z"),
        Record("A different Arcadia AZR-732 was catalogued in another workshop."),
        Record("The quoted phrase mountain stargazing belongs to this note.", topics=("other",)),
    ]
    queries += [
        Query("absent", "unseen", "ZZZ-9812", None, exact=True),
        Query("absent", "unseen", "unknown dinosaur paint recipe", None),
        Query(
            "absent",
            "fermentation",
            "Did I actually buy the Ember cider fermentation vessel?",
            None,
        ),
        Query("absent", "orchard", "Did we purchase the Rumi orchard secateurs?", None),
        Query("absent", "unseen", "Where did I store the Talamir sundial?", None),
    ]
    return records, queries
