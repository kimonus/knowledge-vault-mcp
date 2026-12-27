"""Writes controls.json: the predeclared query set. Rows are persisted row numbers in created_at order.

Controls were written after reading the corpus. They locate causes; they are not a quality measure.
"""

import json
from pathlib import Path

# id, variant, query, target rows
CONTROLS = [
    # The five recorded client queries, unchanged.
    ("Q01", "original", "встречи шахматного клуба где теперь почему", [9, 10]),
    ("Q02", "original", "small binder brand", [16, 17]),
    ("Q03", "original", "storage-room hygrometer humidity reading trust reliable", [13, 12, 14]),
    ("Q05", "original", "сколько коробочек с мягким вкладышем заказал", [3]),
    ("Q09", "original", "ile kosztował higrometr w magazynku cena koszt", [13]),
    # The frozen user questions, as a client could have sent them verbatim.
    ("Q01", "question", "Где теперь будут встречи шахматного клуба и почему?", [9, 10]),
    ("Q02", "question", "What brand is the small binder?", [16, 17]),
    ("Q03", "question", "What humidity did the storage-room hygrometer report, and can we trust that reading?", [13, 12, 14]),
    ("Q05", "question", "Сколько коробочек с мягким вкладышем я заказал?", [3]),
    ("Q09", "question", "Ile kosztował higrometr w magazynku?", [13]),
    # Short, dictionary forms, one language.
    ("Q01", "short-dictionary", "шахматный клуб встреча", [9, 10]),
    ("Q02", "short-dictionary", "small binder", [16, 17]),
    ("Q02", "short-dictionary-pl", "mały segregator", [16, 17]),
    ("Q03", "short-dictionary", "hygrometer humidity", [13, 12, 14]),
    ("Q03", "short-dictionary-pl", "higrometr wilgotność", [13, 12, 14]),
    ("Q05", "short-dictionary", "коробочки вкладыш", [3]),
    ("Q09", "short-dictionary", "higrometr cena", [13]),
    # Short, word forms exactly as stored (positive lexical controls).
    ("Q01", "short-stored-forms", "шахматного клуба", [9]),
    ("Q02", "short-stored-forms", "małym segregatorze", [16, 17]),
    ("Q03", "short-stored-forms", "higrometr wilgotność 68%", [13]),
    ("Q03", "short-stored-forms-2", "higrometr wilgotności", [14]),
    ("Q05", "short-stored-forms", "коробочки вкладышем", [3]),
    ("Q09", "short-stored-forms", "higrometr magazynku", [13]),
    # Full stored text (index positive controls).
    ("T03", "stored-text", "Для упаковки учебной коллекции минералов выбраны прозрачные коробочки с мягким вкладышем толщиной 6 мм.", [3]),
    ("T09", "stored-text", "14 мая пользователь изменил решение и выбрал читальный зал «Ирис» для ежемесячных встреч шахматного клуба.", [9]),
    ("T13", "stored-text", "Wieczorem higrometr w magazynku pokazał wilgotność 68%.", [13]),
    # Source language of scenarios B and E against the language they were stored in.
    ("B", "source-language", "portable projector Ivo", [5]),
    ("B", "stored-language", "проектор Иво", [5]),
    ("E", "source-language", "A5 small binder", [17]),
    ("E", "stored-language", "A5 segregatorze", [17]),
    # Case-sensitive identifiers. Row 20 is Valve-X3 (sensor), row 18 is valve-x3 (simulator).
    ("ID-upper", "bare", "Valve-X3", [20]),
    ("ID-lower", "bare", "valve-x3", [18]),
    ("ID-caps", "bare", "VALVE-X3", [20, 18]),
    ("ID-upper", "backticked", "`Valve-X3`", [20]),
    ("ID-lower", "backticked", "`valve-x3`", [18]),
    ("ID-upper", "quoted", '"Valve-X3"', [20]),
    ("ID-lower", "quoted", '"valve-x3"', [18]),
    ("ID-upper", "with-word", "Valve-X3 порог", [20]),
    ("ID-lower", "with-word", "valve-x3 порог", [18]),
    ("Q06", "question", "Какой порог у `Valve-X3` и что означает обозначение?", [20]),
    ("Q19", "question", "What does the exact identifier `valve-x3` refer to, and what is its threshold?", [18]),
]

Path(__file__).with_name("controls.json").write_text(json.dumps(
    [dict(zip(("case", "variant", "query", "targets"), c, strict=True)) for c in CONTROLS],
    ensure_ascii=False, indent=1) + "\n")
