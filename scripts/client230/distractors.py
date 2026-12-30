"""Seeded synthetic distractors for issue #230. None may answer a question of set.json.

Each family shares wording with some records but differs in the subject the questions name:
another club, another room, another sensor, another activity.
"""

import itertools
import random

RU_CLUB = [
    "шахматистов",
    "фотографов",
    "садоводов",
    "бегунов",
    "туристов",
    "реставраторов",
    "астрономов",
    "рыболовов",
    "вышивальщиц",
    "моделистов",
    "краеведов",
    "гончаров",
]
RU_NAME = [
    "«Орбита»",
    "«Маяк»",
    "«Ладья»",
    "«Сова»",
    "«Родник»",
    "«Компас»",
    "«Янтарь»",
    "«Рябина»",
    "«Парус»",
    "«Кедр»",
    "«Искра»",
    "«Берег»",
]
RU_DAY = ["понедельника", "вторника", "пятницы", "субботы", "воскресенья"]
RU_DAY_TO = ["понедельник", "вторник", "пятницу", "субботу", "воскресенье"]
RU_REASON = [
    "так удобнее участникам",
    "прежнее помещение ремонтируют",
    "так дешевле аренда",
    "изменилось расписание автобусов",
    "руководитель занят по вечерам",
    "в зале плохое отопление",
    "мешает шум с улицы",
]
RU_ROOM = [
    "ванной",
    "мастерской",
    "прачечной",
    "веранды",
    "гаража",
    "прихожей",
    "кладовой",
    "кабинета",
    "беседки",
    "мансарды",
]
RU_ITEM = ["плитку", "полку", "дверь", "раковину", "скамью", "перегородку", "стойку", "люстру"]
RU_MATERIAL = [
    "сосновую",
    "стальную",
    "стеклянную",
    "бамбуковую",
    "каменную",
    "ясеневую",
    "алюминиевую",
    "фанерную",
]
RU_WORKER = ["Электрика", "Сантехника", "Маляра", "Столяра", "Кровельщика", "Стекольщика"]
RU_PERSON = ["Ольга", "Игорь", "Марина", "Павел", "Светлана", "Антон", "Ирина", "Денис", "Юлия"]
RU_THING = [
    "чайник",
    "ключи от шкафа",
    "рассылку",
    "стенд с объявлениями",
    "аптечку",
    "проектор",
    "гостевую книгу",
    "цветы у входа",
]

PL_PLACE = [
    "garażu",
    "piwnicy",
    "kurniku",
    "magazynie",
    "pasiece",
    "altanie",
    "stodole",
    "warsztacie",
    "spiżarni",
    "biurze",
]
PL_SENSOR = ["temperatury", "światła", "ruchu", "dymu", "zalania", "ciśnienia", "hałasu"]
PL_MODEL = ["TS", "LX", "MV", "SD", "HS"]
PL_FAULT = [
    "zaniżał odczyty",
    "często się zawieszał",
    "zużywał za dużo baterii",
    "tracił połączenie",
    "miał pękniętą obudowę",
    "reagował z opóźnieniem",
]
PL_PLANT = ["ogórki", "paprykę", "zioła", "kwiaty", "truskawki", "dynie", "fasolę", "maliny"]
PL_TASK = [
    "Wietrzenie",
    "Karmienie kur",
    "Sprzątanie",
    "Odbiór warzyw",
    "Zbieranie jajek",
    "Koszenie trawnika",
    "Przegląd narzędzi",
]
PL_HOUR = ["piątą", "szóstą", "siódmą", "ósmą", "dziewiątą", "dziesiątą", "jedenastą"]
PL_WHEN = ["rano", "wieczorem"]
PL_GOAL = [
    "nie przeszkadzać sąsiadom",
    "uniknąć upału",
    "zdążyć przed pracą",
    "oszczędzać prąd",
    "mieć pomoc wolontariuszy",
]
PL_BUY = [
    "kosiarki",
    "drabiny",
    "drugiego stołu",
    "nowej szafy",
    "namiotu",
    "agregatu",
    "drugiej taczki",
    "regału",
    "wentylatora",
]
PL_NO = [
    "zbyt wysokiej ceny",
    "braku chętnych do obsługi",
    "długiego czasu dostawy",
    "słabych opinii",
    "braku prądu na miejscu",
]
PL_GROUP = [
    "Orkiestra",
    "Zespół teatralny",
    "Kółko taneczne",
    "Kapela",
    "Kabaret",
    "Grupa recytatorska",
    "Zespół bębniarzy",
]
PL_SEASON = ["jesienny", "zimowy", "letni"]
PL_EVENT = ["pokaz", "spektakl", "występ", "wieczorek", "przegląd"]
PL_VENUE = ["bibliotece", "remizie", "szkole", "świetlicy", "auli liceum", "muzeum", "parku"]
PL_WHY = ["cenę wynajmu", "dojazd", "większą scenę", "parking", "termin", "ogrzewanie"]
PL_TOWN = ["w Brzezinach", "w Lipnie", "w Jaworzu", "w Dąbkach", "w Olszynie", "w Sosnówce"]

EN_CLUB = [
    "rowing",
    "cycling",
    "chess",
    "hiking",
    "archery",
    "drama",
    "gardening",
    "astronomy",
    "climbing",
    "pottery",
]
EN_OLD = [
    "tent",
    "bike rack",
    "banner",
    "notice board",
    "trailer",
    "workbench",
    "projector",
    "kettle",
    "bench",
    "ladder",
]
EN_WHY = [
    "a replacement would arrive too late",
    "the repair is quick",
    "members prefer it",
    "the budget is tight",
    "spare parts were donated",
]
EN_MEET = [
    "Committee meetings",
    "Kit inspections",
    "Cleaning days",
    "Beginner sessions",
    "Social evenings",
    "Route briefings",
    "Book swaps",
]
EN_ORD = ["first", "second", "third", "last"]
EN_DAY = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Sunday"]
EN_NAME = ["Ada", "Bruno", "Clara", "Dmitri", "Elena", "Felix", "Greta", "Hugo", "Ines", "Jonas"]
EN_DUTY = [
    "attendance list",
    "first aid box",
    "website",
    "photo archive",
    "key cabinet",
    "coffee fund",
    "mailing list",
    "meeting minutes",
]
EN_REFUSED = [
    "online voting",
    "digital member cards",
    "automatic renewals",
    "a chat group",
    "electronic sign-in sheets",
    "printed catalogues",
]
EN_KEY = [
    "max_items",
    "timeout_seconds",
    "log_level",
    "retry_delay",
    "batch_size",
    "poll_interval",
    "cache_ttl",
    "upload_quota",
]
EN_SCRIPT = ["door", "irrigation", "lighting", "inventory sync", "newsletter", "greenhouse fan"]
EN_DEVICE = [
    "door sensor",
    "solar monitor",
    "tide gauge",
    "freezer probe",
    "air quality box",
    "water meter",
    "boiler controller",
]
EN_NET = ["office", "mesh", "cellular", "workshop", "library", "private"]


def families() -> list[list[str]]:
    p = itertools.product
    return [
        [
            f"Клуб {c} {n} перенёс встречи с {a} на {b}, потому что {r}."
            for c, n, a, b, r in p(RU_CLUB, RU_NAME, RU_DAY, RU_DAY_TO, RU_REASON)
        ],
        [
            f"Для {room} в доме {n} выбрали {m} {i} вместо обычной, так как {r}."
            for room, n, m, i, r in p(RU_ROOM, RU_NAME, RU_MATERIAL, RU_ITEM, RU_REASON)
        ],
        [
            f"{w} для объекта {n} {s}: кандидатов {k}, решение примут в {d}."
            for w, n, s, k, d in p(
                RU_WORKER,
                RU_NAME,
                ["ещё ищут", "уже нашли", "пока не выбрали"],
                range(1, 9),
                RU_DAY_TO,
            )
        ],
        [
            f"{who} отвечает за {t} в клубе {c} {n}."
            for who, t, c, n in p(RU_PERSON, RU_THING, RU_CLUB, RU_NAME)
        ],
        [
            f"W {place} nr {k} wymieniono czujnik {s} na model {m}-{num}, ponieważ stary {f}."
            for place, k, s, m, num, f in p(
                PL_PLACE, range(1, 4), PL_SENSOR, PL_MODEL, (4, 12, 41, 55, 70), PL_FAULT
            )
        ],
        [
            f"Pompa Pump-{x}{num} podlewa {plant} na działce {k} {town}."
            for x, num, plant, k, town in p("ACDEF", range(1, 30), PL_PLANT, range(1, 9), PL_TOWN)
        ],
        [
            f"{task} {town} zaplanowano na {h} {when}, żeby {g}."
            for task, town, h, when, g in p(PL_TASK, PL_TOWN, PL_HOUR, PL_WHEN, PL_GOAL)
        ],
        [
            f"Na działce {k} {town} zrezygnowano z zakupu {b} z powodu {why}."
            for k, town, b, why in p(range(1, 25), PL_TOWN, PL_BUY, PL_NO)
        ],
        [
            f"{g} {town} postanowił, że {s} {e} odbędzie się w {v}, ze względu na {why}."
            for g, town, s, e, v, why in p(PL_GROUP, PL_TOWN, PL_SEASON, PL_EVENT, PL_VENUE, PL_WHY)
        ],
        [
            f"The {c} club of district {k} chose to repair the old {o} instead of buying a new one, "
            f"because {w}."
            for c, k, o, w in p(EN_CLUB, range(1, 25), EN_OLD, EN_WHY)
        ],
        [
            f"{m} of the {c} club are held on the {o} {d} of each month in room {k}."
            for m, c, o, d, k in p(EN_MEET, EN_CLUB, EN_ORD, EN_DAY, range(1, 7))
        ],
        [
            f"{who} volunteered to keep the {duty} of the {c} club in district {k}."
            for who, duty, c, k in p(EN_NAME, EN_DUTY, EN_CLUB, range(1, 9))
        ],
        [
            f"The {c} club of district {k} rejected {x} because members found the trial confusing."
            for c, k, x in p(EN_CLUB, range(1, 60), EN_REFUSED)
        ],
        [
            f"The config key {key} is set to {v} in the {s} script of site {k}."
            for key, v, s, k in p(EN_KEY, range(1, 40), EN_SCRIPT, range(1, 6))
        ],
        [
            f"The {d} at site {k} uploads readings every {m} minutes over the {n} network."
            for d, k, m, n in p(EN_DEVICE, range(1, 40), (1, 5, 10, 20, 30, 60), EN_NET)
        ],
    ]


def distractors(count: int, seed: int = 230) -> list[str]:
    rng = random.Random(seed)
    pools = families()
    for pool in pools:
        rng.shuffle(pool)
    mixed = [s for group in itertools.zip_longest(*pools) for s in group if s is not None]
    unique = list(dict.fromkeys(mixed))
    assert len(unique) >= count, (len(unique), count)
    return unique[:count]
