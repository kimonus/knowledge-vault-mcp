"""#204: the corrected provider.embed path against the historical ONNX path. Synthetic texts only.

Modes: `reference` (ONNX Runtime environment) writes ids and vectors; `candidate` (project
environment) compares the real provider with them.
"""

import asyncio
import hashlib
import importlib.metadata as md
import json
import os
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).parent
MODEL = Path(os.environ["MODEL_DIR"])
HASHES = {
    "onnx/model.onnx": "10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a",
    "tokenizer.json": "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
    "model.safetensors": "eaa086f0ffee582aeb45b36e34cdd1fe2d6de2bef61f8a559a1bbc9bd955917b",
}
TOLERANCE = 1e-5  # #203 measured 2.2e-7 between the encoders on identical tensors.


def frozen_texts() -> list[str]:
    fixture = json.loads((ROOT / "fixture.json").read_text())
    texts = [
        row["content"]
        for case in fixture["scenarios"]
        for row in case["planned_calls"][2]["arguments"]["assertions"]
    ]
    texts += json.loads((ROOT / "frozen.json").read_text())["queries"][:12]
    texts += json.loads((ROOT / "en.json").read_text())
    texts += list(json.loads((ROOT / "reference.json").read_text()))
    assert len(texts) == 49
    return texts


def held_out() -> list[str]:
    return [
        "Xy7",
        "xy7",
        "XY7",
        "Set KNOWLEDGE_VAULT_EMBEDDING_MODEL=/models/A-b_c.v2 in values.yaml",
        "Ошибка HTTP 503 появилась в getUserByID(), а не в GetUserById().",
        "Użytkownik woli zieloną herbatę; the user prefers green tea.",
        "  leading,\ttabs\nnewlines   and    runs of spaces  ",
        "Что?! (Да...) «нет» — 100% ~/path#frag",
        "literal <s> </s> <unk> <pad> <mask> tokens",
        "İ ﬁ ① ＡＢＣ 漢字 e\u0301 zero\u200bwidth 🙂",
        "",
        " ",
    ]


def boundary(tokenizer) -> list[str]:
    """Texts of exactly 127, 128 and 129 tokens before truncation, and far beyond."""
    found = {}
    for count in range(1, 200):
        text = "мир " * count + "Xy7"
        length = len(tokenizer.encode(text).ids)
        if length in (126, 127, 128, 129, 130):
            found.setdefault(length, text)
    assert len(found) >= 3, sorted(found)
    return [*found.values(), "слово word " * 400]


def reference() -> None:
    import onnxruntime as ort
    from tokenizers import Tokenizer

    for name, expected in HASHES.items():
        actual = hashlib.sha256((MODEL / name).read_bytes()).hexdigest()
        print("SHA256", name, actual)
        assert actual == expected
    plain = Tokenizer.from_file(str(MODEL / "tokenizer.json"))
    plain.no_truncation()
    plain.no_padding()
    texts = frozen_texts() + held_out() + boundary(plain)
    tokenizer = Tokenizer.from_file(str(MODEL / "tokenizer.json"))
    tokenizer.enable_padding()
    tokenizer.enable_truncation(max_length=128)
    session = ort.InferenceSession(
        str(MODEL / "onnx/model.onnx"), providers=["CPUExecutionProvider"]
    )
    vectors, ids = [], []
    for start in range(0, len(texts), 16):
        batch = tokenizer.encode_batch(texts[start : start + 16])
        mask = np.array([entry.attention_mask for entry in batch], dtype=np.int64)
        values = {
            "input_ids": np.array([entry.ids for entry in batch], dtype=np.int64),
            "attention_mask": mask,
            "token_type_ids": np.zeros_like(mask),
        }
        hidden = session.run(None, {i.name: values[i.name] for i in session.get_inputs()})[0]
        pooled = (hidden * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
        vectors += list(pooled / np.linalg.norm(pooled, axis=1)[:, None])
        ids += [[i for i, keep in zip(e.ids, e.attention_mask) if keep] for e in batch]
    np.save("/tmp/kv204-reference.npy", np.array(vectors))
    Path("/tmp/kv204-reference.json").write_text(json.dumps({"texts": texts, "ids": ids}))
    lengths = [len(row) for row in ids]
    print(
        "REFERENCE",
        json.dumps(
            {
                "versions": {n: md.version(n) for n in ["onnxruntime", "tokenizers"]},
                "texts": len(texts),
                "max_tokens": max(lengths),
                "at_limit": lengths.count(128),
                "unknown_in_frozen": sum(row.count(3) for row in ids[:49]),
            }
        ),
    )


def compare(label: str, vectors: np.ndarray, expected: np.ndarray) -> dict[str, float]:
    a, b = np.asarray(vectors, dtype=np.float64), np.asarray(expected, dtype=np.float64)
    cosine = (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))
    result = {"n": len(a), "max_abs": float(np.abs(a - b).max()), "cos_min": float(cosine.min())}
    print(label, json.dumps(result))
    return result


def candidate() -> None:
    from knowledge_vault.embeddings import providers

    record = json.loads(Path("/tmp/kv204-reference.json").read_text())
    texts, ids = record["texts"], record["ids"]
    expected = np.load("/tmp/kv204-reference.npy")
    print(
        "CANDIDATE_VERSIONS",
        json.dumps(
            {
                n: md.version(n)
                for n in ["torch", "sentence-transformers", "transformers", "tokenizers"]
            }
        ),
    )
    # The stock loader first, as the control.
    fixed = providers.apply_tokenizer_contract
    providers.apply_tokenizer_contract = lambda *_: None
    stock = providers.SentenceTransformerProvider(str(MODEL), 384)
    stock_vectors = np.array(asyncio.run(stock.embed(texts)))
    print("STOCK_CLASS", type(stock._instance.tokenizer).__name__)
    print("STOCK_UNKNOWN_IN_FROZEN", sum(r.count(3) for r in stock._instance.tokenizer(texts[:49])["input_ids"]))
    compare("STOCK_VS_REFERENCE", stock_vectors[:49], expected[:49])
    providers.apply_tokenizer_contract = fixed

    for name in [str(MODEL), "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"]:
        provider = providers.SentenceTransformerProvider(name, 384)
        vectors = np.array(asyncio.run(provider.embed(texts)))
        model = provider._instance
        features = model.preprocess(texts)
        actual = [
            [i for i, keep in zip(row, mask) if keep]
            for row, mask in zip(
                features["input_ids"].tolist(), features["attention_mask"].tolist()
            )
        ]
        differing = [n for n, (a, b) in enumerate(zip(actual, ids, strict=True)) if a != b]
        print(
            "LOADED",
            json.dumps(
                {
                    "by": "directory" if name == str(MODEL) else "hub name from local cache",
                    "tokenizer": type(model.tokenizer).__name__,
                    "max_seq_length": model.max_seq_length,
                    "differing_token_rows": differing,
                }
            ),
        )
        assert not differing
        result = compare("FULL_PATH_VS_REFERENCE", vectors, expected)
        assert result["max_abs"] <= TOLERANCE
        single = np.array([asyncio.run(provider.embed([text]))[0] for text in texts])
        assert compare("SINGLE_VS_BATCH", single, vectors)["max_abs"] <= TOLERANCE


{"reference": reference, "candidate": candidate}[sys.argv[1]]()
