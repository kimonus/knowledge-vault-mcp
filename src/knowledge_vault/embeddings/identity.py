"""Which embedding space a stored vector belongs to.

The model name alone does not say how text was turned into the vector: the same weights behind a
different tokenizer produce vectors that must never be compared with each other. Every writer and
reader therefore uses one identity that binds the configured model to the inference contract.
"""

# Change this whenever the same configured model would encode the same text differently. Vectors
# stored under another value are excluded from search until they are rebuilt.
INFERENCE_CONTRACT = "tokenizer-json-v1"
# `assertions.embedding_model` and `embedding_jobs.model` are VARCHAR(500).
MAX_IDENTITY_CHARS = 500


def embedding_identity(model: str) -> str:
    return f"{model}#{INFERENCE_CONTRACT}"
