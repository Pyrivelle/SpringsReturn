"""Host-owned per-turn tool constraints. No network or skill imports."""

from __future__ import annotations
import re
from typing import Protocol


class ToolPolicy(Protocol):
    event: str
    def reject(self, arguments: dict) -> str: ...
    def succeeded(self, arguments: dict) -> None: ...


def _search_terms(query: str) -> set[str]:
    """Conservative language-independent anchors for same-turn search checks."""
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", query.casefold())
    terms: set[str] = set()
    for word in words:
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            terms.update(word[i:i+2] for i in range(len(word)-1))
        elif len(word) >= 3:
            terms.add(word)
    return terms


def _search_relation(previous: str, proposed: str) -> str:
    """Detect near-repeat or unrelated query, without claiming full semantics."""
    old, new = _search_terms(previous), _search_terms(proposed)
    if not old or not new:
        return "unknown"
    common = len(old & new)
    overlap = common / min(len(old), len(new))
    similarity = common / len(old | new)
    if similarity >= .72:
        return "duplicate"
    if overlap < .18:
        return "topic_drift"
    return "related"


class SearchPolicy:
    event = "search_result"

    def __init__(self):
        self.queries: list[str] = []

    def reject(self, arguments: dict) -> str:
        query = arguments.get("query", "")
        if self.queries and isinstance(query, str):
            relations = [_search_relation(item, query) for item in self.queries]
            if "duplicate" in relations:
                return "duplicate_search"
            if "related" not in relations and "unknown" not in relations:
                return "search_topic_drift"
        return ""

    def succeeded(self, arguments: dict) -> None:
        query = arguments.get("query", "")
        if isinstance(query, str):
            self.queries.append(query)


def turn_policies() -> dict[str, ToolPolicy]:
    return {"web_search.search": SearchPolicy()}
