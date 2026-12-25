"""Optional CPU-only local BGE. No hub, downloads, network or persistent vectors."""
from __future__ import annotations

from collections import OrderedDict
from hashlib import sha256
from ..core.embeddings import LocalEncoder, model_folder


class Encoder(LocalEncoder):
    """Cache only private document vectors by digest. Queries are never cached."""
    def __init__(self):
        super().__init__()
        self._vectors = OrderedDict()

    def _load(self):
        self._open(model_folder())

    def clear(self):
        with self._lock:
            self._vectors.clear()

    def scores(self, query: str, documents: list[str]) -> list[float]:
        if self.failed or not documents:
            return [0.0] * len(documents)
        with self._lock:
            try:
                if self._model is None:
                    self._load()
                import numpy as np
                keys = [sha256(t.encode()).digest() for t in documents]
                missing = {k: t for k, t in zip(keys, documents) if k not in self._vectors}
                new = list(missing)
                for i in range(0, len(new), 12):
                    ids = new[i:i+12]
                    batch = self._encode([missing[k] for k in ids])
                    self._vectors.update(zip(ids, batch))
                values = np.stack([self._vectors[k] for k in keys])
                while len(self._vectors) > 4096:
                    self._vectors.popitem(last=False)
                return (values @ self._encode([query])[0]).tolist()
            except Exception:
                # Bad or missing optional weights never disable text search.
                self._model = None
                self._vectors.clear()
                self.failed = True
                return [0.0] * len(documents)
