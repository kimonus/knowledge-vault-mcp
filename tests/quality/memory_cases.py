"""Development only. Ten template families crossed with four scopes."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5


@dataclass(frozen=True)
class Scenario:
    n: int
    en: str
    ru: str
    pl: str
    place: str
    reason: str

    @property
    def context(self):
        return uuid5(NAMESPACE_URL, f"kv183/{self.n}")

    def code(self, revision):
        return f"KVX{revision}{100 + self.n}"

    def queries(self):
        return {
            "short": f"{self.place} {self.ru}",
            "indirect": f"Проект {self.place}, {self.ru}. На чём я остановился и по какой причине?",
            "ru": f"Какой {self.ru} я выбрал для {self.place} и почему?",
            "en": f"Which {self.en} did I choose for {self.place} and why?",
            "pl": f"Który model ({self.pl}) wybrałem do projektu {self.place} i dlaczego?",
        }

    def source(self, revision):
        return (
            f"We discussed {self.code('B')}. My final {self.en} for {self.place} "
            f"is {self.code(revision)} because of {self.reason}."
        )

    def claims(self, revision):
        name = self.code(revision)
        return [
            {
                "content": f"I selected {name} as the {self.en} for {self.place}.",
                "kind": "decision",
            },
            {"content": f"The deciding factor for {name} was {self.reason}.", "kind": "user_fact"},
        ]


def scenarios():
    families = [
        ("router", "роутер", "router", "stable roaming"),
        ("printer", "принтер", "drukarka", "cheap toner"),
        ("monitor", "монитор", "monitor", "low glare"),
        ("projector", "проектор", "projektor", "short throw"),
        ("microphone", "микрофон", "mikrofon", "noise rejection"),
        ("scanner", "сканер", "skaner", "duplex scanning"),
        ("server", "сервер", "serwer", "low power draw"),
        ("tablet", "планшет", "tablet", "a bright screen"),
        ("speaker", "динамик", "głośnik", "clear speech"),
        ("drill", "шуруповёрт", "wkrętarka", "battery life"),
    ]
    return [
        Scenario(
            i * 4 + j,
            en,
            ru,
            pl,
            place,
            reason + " and " + ("warranty", "price", "size", "availability")[j],
        )
        for i, (en, ru, pl, reason) in enumerate(families)
        for j, place in enumerate(("Amber", "Granite", "Willow", "Orchid"))
    ]
