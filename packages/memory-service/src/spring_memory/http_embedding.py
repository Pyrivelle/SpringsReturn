"""Local OpenAI-compatible embeddings adapter; no model download on import."""
import json
import math
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .vector import checked_vector


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpEmbeddingProvider:
    def __init__(self, url: str, *, model_id: str, dimension: int = 512,
                 revision: str = "1", query_prefix: str = "", timeout: float = 15):
        parsed = urlparse(url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("Embedding endpoint must be local loopback HTTP")
        if not model_id.strip() or not revision.strip() or dimension <= 0:
            raise ValueError("Model, revision and dimension are required")
        if not math.isfinite(timeout) or not 0 < timeout <= 120:
            raise ValueError("Invalid embedding timeout")
        self.url, self.remote_model = url, model_id
        self.model_id = f"{model_id}:{revision}:query={query_prefix}"
        self.dimension, self.query_prefix, self.timeout = dimension, query_prefix, timeout
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def _embed(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Embedding text cannot be empty")
        request = Request(self.url, data=json.dumps({"model": self.remote_model,
                          "input": text}).encode(), headers={"Content-Type": "application/json"})
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                raw = response.read(1_000_001)
            if len(raw) > 1_000_000:
                raise ValueError("Embedding response too large")
            result = json.loads(raw)
            return checked_vector(result["data"][0]["embedding"], self.dimension)
        except Exception:
            raise RuntimeError("Local embedding request failed") from None

    def embed_document(self, text: str):
        return self._embed(text)

    def embed_query(self, text: str):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Query cannot be empty")
        return self._embed(self.query_prefix + text)
