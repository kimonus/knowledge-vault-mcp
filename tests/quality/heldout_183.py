"""Held-out synthetic set for #183, frozen before the search change it evaluates.

Each query lists the keys of every record that counts as evidence; an empty tuple means the
vault holds no answer.
"""

RECORDS: dict[str, tuple[str, str]] = {
    "bike_decision": (
        "decision",
        "Решено купить велосипед с жёсткой вилкой и широкими покрышками.",
    ),
    "bike_option": ("considered_option", "Рассматривался велосипед с амортизационной вилкой."),
    "tea_pref": ("preference", "Пользователь предпочитает зелёный чай без сахара по утрам."),
    "coffee_pref": ("preference", "Пользователь пьёт кофе из гейзерной кофеварки по выходным."),
    "boiler": ("configuration", "Газовый котёл в квартире настроен на 55 градусов для радиаторов."),
    "backup": ("configuration", "Ночная резервная копия базы запускается в 02:17 по расписанию."),
    "vpn": ("configuration", "WireGuard tunnel on the home router uses port 51820."),
    "nas_later": ("decision", "Buying network storage was postponed until the disk plan is ready."),
    "nas_option": ("considered_option", "A two-bay network storage box was considered for photos."),
    "laptop": ("decision", "The user selected a refurbished ThinkPad T14 with 32 GB of memory."),
    "dock": ("preference", "A used docking station is acceptable if it is not obsolete."),
    "paint": ("decision", "Ściany w przedpokoju zostaną pomalowane na jasnoszary kolor."),
    "plant": (
        "external_fact",
        "Фикус нужно поливать после того, как подсохнет верхний слой почвы.",
    ),
    "ticket": ("user_fact", "Заявка на ремонт домофона зарегистрирована под номером QRZ-48213."),
    "soup": ("procedure", "Для борща свёклу тушат отдельно с уксусом, чтобы сохранить цвет."),
    "skis": ("user_fact", "Беговые лыжи хранятся на балконе в сером чехле."),
    "insurance": ("plan", "Страховку квартиры нужно продлить в сентябре."),
    "monitor": ("decision", "Выбран монитор 27 дюймов с матовым экраном для домашнего офиса."),
    "printer_rejected": (
        "rejected_option",
        "An inkjet printer was rejected because ink dries out.",
    ),
    "kayak": ("preference", "Interesting kayaking routes follow wooded rivers with some current."),
}

# Unrelated filler, so that a wrong answer has somewhere to come from.
FILLER = tuple(
    f"Каталожная заметка {n}: {thing} {trait}."
    for n, (thing, trait) in enumerate(
        (thing, trait)
        for thing in ("стул", "лампа", "ковёр", "чайник", "рюкзак", "зонт", "коврик", "фонарь")
        for trait in ("синего цвета", "из дерева", "с гарантией", "небольшого размера", "на складе")
    )
)

# (family, query, evidence keys)
QUERIES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("inflection", "велосипеды", ("bike_decision", "bike_option")),
    ("inflection", "котлы", ("boiler",)),
    ("inflection", "фикусы", ("plant",)),
    ("inflection", "мониторы?", ("monitor",)),
    ("inflection", "заявки домофона", ("ticket",)),
    ("partial", "котёл отопление", ("boiler",)),
    ("partial", "лыжи кладовка", ("skis",)),
    ("partial", "страховка платёж", ("insurance",)),
    ("partial", "борща рецепт", ("soup",)),
    ("partial", "WireGuard настройки", ("vpn",)),
    ("question_ru", "Какую вилку я выбрал для велосипеда?", ("bike_decision",)),
    ("question_ru", "Как часто поливать фикус?", ("plant",)),
    ("question_ru", "Когда продлевать страховку жилья?", ("insurance",)),
    ("question_ru", "Какой ноутбук я взял?", ("laptop",)),
    ("question_en", "Which laptop did I choose?", ("laptop",)),
    ("question_en", "Why was the inkjet printer rejected?", ("printer_rejected",)),
    ("question_en", "What port does my home VPN use?", ("vpn",)),
    ("question_en", "What temperature is the heating boiler set to?", ("boiler",)),
    ("question_pl", "Na jaki kolor pomalujemy przedpokój?", ("paint",)),
    ("question_pl", "Kiedy uruchamia się nocna kopia zapasowa?", ("backup",)),
    ("paraphrase", "что пить утром без сладкого", ("tea_pref",)),
    ("paraphrase", "где лежит зимний спортивный инвентарь", ("skis",)),
    ("paraphrase", "стоит ли брать подержанную док-станцию", ("dock",)),
    ("paraphrase", "сплав по лесным рекам", ("kayak",)),
    ("typo", "гейзерная кофиварка", ("coffee_pref",)),
    ("typo", "ThinkPad T41 refurbished", ("laptop",)),
    ("short", "чай", ("tea_pref",)),
    ("short", "бэкап", ("backup",)),
    ("decision_vs_option", "решение по вилке велосипеда", ("bike_decision",)),
    ("decision_vs_option", "network storage decision", ("nas_later",)),
    ("identifier", "QRZ-48213", ("ticket",)),
    ("identifier", "51820", ("vpn",)),
    ("phrase", '"верхний слой почвы"', ("plant",)),
    ("phrase", '"refurbished ThinkPad"', ("laptop",)),
    ("mixed", "монитор для home office", ("monitor",)),
    ("mixed", "настройка WireGuard порт", ("vpn",)),
    ("absent_id", "QRZ-99999", ()),
    ("absent_id", "KVX-000417", ()),
    ("absent_id", "ZX81QP", ()),
    ("nonsense", "флюмбрик заворотный", ()),
    ("nonsense", "zorblat quuxing", ()),
    ("nonsense", "xq vv mmz", ()),
    ("plausible_absent", "номер паспорта собаки", ()),
    ("plausible_absent", "abonament na siłownię", ()),
    ("plausible_absent", "piano lessons schedule", ()),
    ("plausible_absent", "кофейня возле офиса", ()),
    ("plausible_absent", "монитор давления", ()),
    ("plausible_absent", "страховка велосипеда", ()),
)

# (query, key that must not be returned)
EXCLUSIONS = (
    ("велосипед -амортизационной", "bike_option"),
    ("network storage -photos", "nas_option"),
    ('монитор -"матовым экраном"', "monitor"),
)
