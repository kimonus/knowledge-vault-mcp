# pyright: reportMissingImports=false
"""Make a loaded model tokenize the way its `tokenizer.json` says it does.

The generic Transformers loader picks a tokenizer class from `config.json`. For the default
multilingual MiniLM snapshot (`model_type: bert`, but a SentencePiece-style Unigram tokenizer) it
rebuilds a WordPiece tokenizer and maps most non-English text to the unknown token, without an
error. The artifact's own `tokenizer.json` is authoritative.
"""

import hashlib
import json
import os
from pathlib import Path
from typing import Any

# Snapshots whose `tokenizer.json` has been validated against reference vectors, by SHA-256, with
# the special tokens that file defines. Only these are loaded here; anything else keeps the
# library's loader and is refused if that loader changed the tokenization algorithm.
_VALIDATED: dict[str, dict[str, str]] = {
    "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8": {
        "bos_token": "<s>",  # nosec B105
        "eos_token": "</s>",  # nosec B105
        "unk_token": "<unk>",  # nosec B105
        "sep_token": "</s>",  # nosec B105
        "pad_token": "<pad>",  # nosec B105
        "cls_token": "<s>",  # nosec B105
        "mask_token": "<mask>",  # nosec B105
    }
}


class TokenizerContractError(ValueError):
    """Fixed nonsecret diagnostics for a tokenizer that cannot be trusted."""


def _snapshot_file(model: str, name: str) -> Path | None:
    """Locate a file of the model that was just loaded, without any network access."""
    local = Path(model)
    if local.exists():
        path = local / name
        return path if path.is_file() else None
    from huggingface_hub import try_to_load_from_cache

    repositories = [model] if "/" in model else [model, f"sentence-transformers/{model}"]
    for repository in repositories:
        found = try_to_load_from_cache(
            repository, name, cache_dir=os.getenv("SENTENCE_TRANSFORMERS_HOME")
        )
        if isinstance(found, str):
            return Path(found)
    return None


def _transformer_directory(model: str) -> str:
    modules = _snapshot_file(model, "modules.json")
    if modules is None:
        return ""
    path = json.loads(modules.read_bytes())[0]["path"]
    return f"{path}/" if path else ""


def apply_tokenizer_contract(instance: Any, model: str) -> None:
    """Correct or refuse the tokenizer of a freshly loaded SentenceTransformer."""
    from tokenizers import Tokenizer
    from transformers import PreTrainedTokenizerFast

    directory = _transformer_directory(model)
    path = _snapshot_file(model, f"{directory}tokenizer.json")
    if path is None:
        # A BERT snapshot may ship only its WordPiece vocabulary. Without either file the
        # library builds a tokenizer holding nothing but the special tokens.
        if _snapshot_file(model, f"{directory}vocab.txt") is None:
            raise TokenizerContractError("Model has no usable tokenizer files")
        return
    raw = path.read_bytes()
    # Parsing also refuses a malformed file that the library may have silently worked around.
    declared = Tokenizer.from_str(raw.decode("utf-8"))
    special_tokens = _VALIDATED.get(hashlib.sha256(raw).hexdigest())
    if special_tokens is None:
        loaded = instance.tokenizer.backend_tokenizer.model
        if type(loaded) is not type(declared.model):
            raise TokenizerContractError("Loaded tokenizer differs from tokenizer.json")
        return
    transformer = instance[0]
    if getattr(transformer, "do_lower_case", False):
        raise TokenizerContractError("Model configuration would change the validated tokenizer")
    transformer.processor = PreTrainedTokenizerFast(
        tokenizer_object=declared,
        model_max_length=instance.tokenizer.model_max_length,
        model_input_names=["input_ids", "token_type_ids", "attention_mask"],
        **special_tokens,
    )
