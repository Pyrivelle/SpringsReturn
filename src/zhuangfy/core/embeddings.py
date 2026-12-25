"""Optional, local-only BGE inference. The caller supplies all texts for one comparison."""
from __future__ import annotations

import os
from pathlib import Path
from threading import Lock

from ..paths import Paths


def model_folder() -> Path | None:
    configured = os.getenv("SPRINGSRETURN_EMBEDDING_DIR", "").strip()
    if configured:
        return Path(configured)
    paths = Paths.current()
    data = paths.linked_directory("memory_service")
    if data and not os.environ.get("ZHUANGFY_DATA_DIR"):
        snapshots = data / "memory_core/embedding_cache/models--Qdrant--bge-small-zh-v1.5/snapshots"
        for path in sorted(snapshots.glob("*/model_optimized.onnx")):
            if (path.parent / "tokenizer.json").is_file():
                return path.parent
    return None


class LocalEncoder:
    def __init__(self):
        self._lock = Lock()
        self._model = None
        self.failed = False

    def _open(self, folder):
        if not folder:
            raise FileNotFoundError
        import onnxruntime as ort
        from tokenizers import Tokenizer
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        self._tokens = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokens.enable_truncation(max_length=256)
        self._tokens.enable_padding()
        self._model = ort.InferenceSession(str(folder / "model_optimized.onnx"),
                                           sess_options=opts, providers=["CPUExecutionProvider"])

    def _encode(self, texts):
        import numpy as np
        batch = self._tokens.encode_batch(texts)
        inputs = {key: np.asarray([getattr(x, attr) for x in batch], dtype=np.int64)
                  for key, attr in (("input_ids", "ids"), ("attention_mask", "attention_mask"),
                                    ("token_type_ids", "type_ids"))}
        vec = self._model.run(["last_hidden_state"], inputs)[0][:, 0, :].copy()
        return vec / np.maximum(np.linalg.norm(vec, axis=1, keepdims=True), 1e-8)

    def similarities(self, query: str, documents: list[str]) -> list[float]:
        """No vector or query survives a public lookup. No model download or network fallback."""
        if not documents or not query or self.failed:
            return []
        with self._lock:
            try:
                if self._model is None:
                    self._open(model_folder())
                rows = self._encode([query, *documents])
                return (rows[1:] @ rows[0]).tolist()
            except Exception:
                self._model = None
                self.failed = True
                return []
