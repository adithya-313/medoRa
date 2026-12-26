"""The fourth candidate of ADR-007: a small language model turns names into lists of numbers, similar names into similar lists.

The library and the model (about 90 MB) are not part of medoRa. The workflow .github/workflows/adr007.yml installs them.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from cloud.catalogue.names import ParsedName

MODEL = "sentence-transformers/all-MiniLM-L6-v2"


class EmbeddingSimilarity:
    """Similarity as the cosine between the number lists of two names: 1 for equal, near 0 for unrelated."""

    def __init__(self, texts: Sequence[str]) -> None:
        # Imported here so that the rest of the benchmark also runs without the library.
        from sentence_transformers import SentenceTransformer

        self.model: Any = SentenceTransformer(MODEL)
        self.vectors: Any = self.model.encode(list(texts), normalize_embeddings=True, batch_size=256)

    def __call__(self, wanted: ParsedName) -> list[tuple[float, int]]:
        """Score every product of the catalogue."""
        vector = self.model.encode([wanted.text], normalize_embeddings=True)[0]
        return [(float(score), position) for position, score in enumerate(self.vectors @ vector)]
