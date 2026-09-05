"""Lexical schema linking: pick which tables to show the LLM for a question.

Recall-first by design (research/03: recall matters more than precision here).
CJK coverage comes from character bigrams -- no external tokenizer dependency.
"""

from __future__ import annotations

import re
from collections import deque
from itertools import combinations

from .schema import DatabaseCatalog

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[一-鿿]+")


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens (+ underscore splits) and CJK character bigrams."""
    text_l = text.lower()
    out: list[str] = []
    for word in _WORD_RE.findall(text_l):
        out.append(word)
        if "_" in word:
            out.extend(p for p in word.split("_") if p)
    for run in _CJK_RUN_RE.findall(text_l):
        chars = list(run)
        if len(chars) == 1:
            out.append(run)
        else:
            out.extend(a + b for a, b in zip(chars, chars[1:]))
    return list(dict.fromkeys(out))


def score_tables(question: str, catalog: DatabaseCatalog) -> dict[str, float]:
    """Weighted lexical overlap: table name x3, columns x2, comments x1
    (substring hits count half)."""
    qtoks = set(tokenize(question))

    def overlap(doc_tokens: set[str], weight: float) -> float:
        # Bare numbers carry no schema-linking signal ("top 5" must not hit col_5).
        meaningful = {t for t in qtoks if not t.isdigit()}
        exact = sum(weight for t in doc_tokens if t in meaningful)
        near = sum(
            weight / 2
            for t in doc_tokens
            if t not in meaningful and len(t) >= 2
            and any((q in t or t in q) for q in meaningful)
        )
        return exact + near

    scores: dict[str, float] = {}
    for tname, tinfo in catalog.tables.items():
        name_toks = set(tokenize(tname))
        col_toks: set[str] = set()
        com_toks: set[str] = set()
        if tinfo.comment:
            com_toks.update(tokenize(tinfo.comment))
        for c in tinfo.columns:
            col_toks.update(tokenize(c.name))
            if c.comment:
                com_toks.update(tokenize(c.comment))
        scores[tname] = (
            overlap(name_toks, 3.0) + overlap(col_toks, 2.0) + overlap(com_toks, 1.0)
        )
    return scores


class SchemaLinker:
    """Selects the table subset to inject into the prompt."""

    def __init__(self, full_budget: int = 50):
        self.full_budget = full_budget

    def select_tables(self, question: str, catalog: DatabaseCatalog) -> set[str]:
        # Small schemas: skip linking entirely, inject everything.
        if catalog.total_columns() <= self.full_budget:
            return catalog.table_names()

        scores = score_tables(question, catalog)
        seeds = sorted((t for t, s in scores.items() if s > 0),
                       key=lambda t: (-scores[t], t))[:3]
        picked = set(seeds)
        graph = {t: set() for t in catalog.tables}
        for name, table in catalog.tables.items():
            for _, ref, _ in table.fks:
                if ref in graph:
                    graph[name].add(ref)
                    graph[ref].add(name)
        # Only paths needed to connect relevant seeds, not the entire component.
        for source, target in combinations(seeds, 2):
            frontier = deque([(source, [source])])
            seen = {source}
            while frontier:
                node, path = frontier.popleft()
                if node == target:
                    picked.update(path)
                    break
                for neighbour in sorted(graph[node] - seen):
                    seen.add(neighbour)
                    frontier.append((neighbour, path + [neighbour]))
        return picked
