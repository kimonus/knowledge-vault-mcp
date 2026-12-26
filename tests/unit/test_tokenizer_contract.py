"""The loaded model must tokenize as its tokenizer.json says (#204).

A tiny random model with the shape of the default snapshot (`model_type: bert` with a Unigram
tokenizer) reproduces the defect with the pinned libraries. Nothing is downloaded.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from knowledge_vault.embeddings import tokenizer as contract
from knowledge_vault.embeddings.base import EmbeddingsUnavailableError
from knowledge_vault.embeddings.providers import SentenceTransformerProvider

torch = pytest.importorskip("torch")
sentence_transformers = pytest.importorskip("sentence_transformers")

SPECIAL = ["<s>", "<pad>", "</s>", "<unk>"]
WORDS = ["привет", "мир", "hello", "world", "Xy7", "xy7", ",", "?"]
TEXTS = ["привет мир", "hello world", "Xy7", "xy7", "  привет,\tworld ?\n", "мир " * 40]
MAX_LENGTH = 16
POOLING = {"word_embedding_dimension": 384, "pooling_mode_mean_tokens": True}


def _write_tokenizer(root: Path) -> None:
    from tokenizers import AddedToken, Tokenizer, models, pre_tokenizers, processors

    vocab = [(token, 0.0) for token in SPECIAL] + [(f"▁{word}", -1.0) for word in WORDS]
    vocab += [(word, -2.0) for word in (",", "?")] + [("▁", -3.0)]
    tokenizer = Tokenizer(models.Unigram(vocab, unk_id=3))
    tokenizer.pre_tokenizer = pre_tokenizers.Metaspace()
    tokenizer.post_processor = processors.TemplateProcessing(
        single="<s> $A </s>", special_tokens=[("<s>", 0), ("</s>", 2)]
    )
    tokenizer.add_special_tokens([*SPECIAL, AddedToken("<mask>", lstrip=True)])
    tokenizer.save(str(root / "tokenizer.json"))


def _write_snapshot(root: Path) -> Path:
    from transformers import BertConfig, BertModel

    root.mkdir()
    torch.manual_seed(204)
    BertModel(
        BertConfig(
            vocab_size=32,
            hidden_size=384,
            num_hidden_layers=1,
            num_attention_heads=6,
            intermediate_size=64,
            max_position_embeddings=64,
        )
    ).save_pretrained(root)
    _write_tokenizer(root)
    documents: dict[str, Any] = {
        "tokenizer_config.json": {
            "do_lower_case": True,
            "unk_token": "<unk>",
            "sep_token": "</s>",
            "pad_token": "<pad>",
            "cls_token": "<s>",
            "mask_token": "<mask>",
        },
        "sentence_bert_config.json": {"max_seq_length": MAX_LENGTH, "do_lower_case": False},
        "modules.json": [
            {
                "idx": 0,
                "name": "0",
                "path": "",
                "type": "sentence_transformers.models.Transformer",
            },
            {
                "idx": 1,
                "name": "1",
                "path": "1_Pooling",
                "type": "sentence_transformers.models.Pooling",
            },
        ],
        "1_Pooling/config.json": POOLING,
    }
    (root / "1_Pooling").mkdir()
    for name, document in documents.items():
        (root / name).write_text(json.dumps(document))
    return root


@pytest.fixture
def snapshot(tmp_path: Path) -> Path:
    return _write_snapshot(tmp_path / "snapshot")


@pytest.fixture
def validated(snapshot: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Treat the synthetic tokenizer as the validated one."""
    (tokens,) = contract._VALIDATED.values()
    digest = hashlib.sha256((snapshot / "tokenizer.json").read_bytes()).hexdigest()
    monkeypatch.setattr(contract, "_VALIDATED", {digest: tokens})
    return snapshot


def _reference(root: Path, texts: list[str]) -> Any:
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(root / "tokenizer.json"))
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    tokenizer.enable_truncation(max_length=MAX_LENGTH)
    return tokenizer.encode_batch(texts)


def _load(root: Path) -> Any:
    return SentenceTransformerProvider(str(root), 384)._load()


def test_library_loader_alone_reproduces_the_defect(snapshot: Path) -> None:
    model = sentence_transformers.SentenceTransformer(str(snapshot), local_files_only=True)
    assert type(model.tokenizer).__name__ == "BertTokenizer"
    ids = model.tokenizer(TEXTS)["input_ids"]
    assert [row for row in ids if model.tokenizer.unk_token_id in row]
    assert ids != [entry.ids for entry in _reference(snapshot, TEXTS)]


def test_provider_executes_tokenizer_json(validated: Path) -> None:
    features = _load(validated).preprocess(TEXTS)
    reference = _reference(validated, TEXTS)
    assert features["input_ids"].tolist() == [entry.ids for entry in reference]
    assert features["attention_mask"].tolist() == [entry.attention_mask for entry in reference]
    assert not features.get("token_type_ids", torch.zeros(1)).any()
    assert features["input_ids"].shape[1] == MAX_LENGTH
    # Case is preserved although tokenizer_config.json says do_lower_case.
    assert reference[2].ids != reference[3].ids
    assert all(3 not in entry.ids for entry in reference[:4])


async def test_provider_vectors_match_reference_pooling_and_batching(validated: Path) -> None:
    provider = SentenceTransformerProvider(str(validated), 384)
    vectors = torch.tensor(await provider.embed(TEXTS))
    encoder = _load(validated)[0].auto_model.eval()
    reference = _reference(validated, TEXTS)
    ids = torch.tensor([entry.ids for entry in reference])
    mask = torch.tensor([entry.attention_mask for entry in reference])
    with torch.no_grad():
        hidden = encoder(input_ids=ids, attention_mask=mask).last_hidden_state
    pooled = (hidden * mask[:, :, None]).sum(1) / mask.sum(1)[:, None]
    expected = torch.nn.functional.normalize(pooled)
    assert torch.allclose(vectors, expected, atol=1e-5)
    single = torch.tensor([(await provider.embed([text]))[0] for text in TEXTS])
    assert torch.allclose(vectors, single, atol=1e-5)


def _edit(root: Path, name: str, value: str | None) -> None:
    if value is None:
        (root / name).unlink()
    else:
        (root / name).write_text(value)


async def _refused(root: Path) -> None:
    provider = SentenceTransformerProvider(str(root), 384)
    with pytest.raises(EmbeddingsUnavailableError) as raised:
        await provider.embed(["private text"])
    assert str(raised.value) == "local embedding model could not be loaded"
    assert provider.degraded


async def test_unvalidated_algorithm_mismatch_is_refused(snapshot: Path) -> None:
    await _refused(snapshot)


@pytest.mark.parametrize("value", ["{not json", '{"model": {}}', None])
async def test_malformed_or_missing_tokenizer_is_refused(
    validated: Path, value: str | None
) -> None:
    _edit(validated, "tokenizer.json", value)
    await _refused(validated)


async def test_lowercasing_configuration_is_refused(validated: Path) -> None:
    _edit(
        validated,
        "sentence_bert_config.json",
        json.dumps({"max_seq_length": MAX_LENGTH, "do_lower_case": True}),
    )
    await _refused(validated)


async def test_wordpiece_snapshots_keep_the_library_loader(snapshot: Path) -> None:
    from tokenizers import Tokenizer, models

    vocab = {token: index for index, token in enumerate(("<pad>", "<unk>", "<s>", "</s>", "a"))}
    Tokenizer(models.WordPiece(vocab, unk_token="<unk>")).save(str(snapshot / "tokenizer.json"))
    assert type(_load(snapshot).tokenizer).__name__ == "BertTokenizer"
    # A snapshot that ships only its WordPiece vocabulary stays usable.
    (snapshot / "tokenizer.json").unlink()
    (snapshot / "vocab.txt").write_text("\n".join(vocab))
    assert type(_load(snapshot).tokenizer).__name__ == "BertTokenizer"


def test_named_models_are_resolved_in_the_local_cache(
    snapshot: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def cached(repository: str, name: str, *, cache_dir: str | None) -> str | None:
        del cache_dir
        asked.append(repository)
        if repository != "sentence-transformers/short-name" or not (snapshot / name).is_file():
            return None
        return str(snapshot / name)

    monkeypatch.setattr("huggingface_hub.try_to_load_from_cache", cached)
    assert contract._snapshot_file("short-name", "tokenizer.json") == snapshot / "tokenizer.json"
    assert asked == ["short-name", "sentence-transformers/short-name"]
    assert contract._snapshot_file("owner/absent", "tokenizer.json") is None


def test_validated_digest_is_the_pinned_artifact() -> None:
    fixture = Path(__file__).parents[2] / "scripts/ci/fixtures/arm64-real-model.json"
    assert set(contract._VALIDATED) == {json.loads(fixture.read_text())["files"]["tokenizer.json"]}
