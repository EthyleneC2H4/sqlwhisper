"""Few-shot example retrieval: BM25 over questions (DAIL-SQL style selection).

The pool is the union of curated seed pairs and pairs learned from production
runs (research/03 #6: self-improving few-shot corpus).
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .linking import tokenize


@dataclass(frozen=True)
class Example:
    question: str
    sql: str
    source: str = "seed"  # seed | learned


def _normalize(text: str) -> str:
    return re.sub(r"\s+", "", text.lower())


class BM25Index:
    """Minimal BM25 (Okapi) index."""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1 = k1
        self.b = b
        self._docs: list[Counter] = []
        self._df: Counter = Counter()

    def add(self, tokens: list[str]) -> int:
        tf = Counter(tokens)
        doc_id = len(self._docs)
        self._docs.append(tf)
        for term in tf:
            self._df[term] += 1
        return doc_id

    def _idf(self, term: str) -> float:
        n = len(self._docs)
        df = self._df.get(term, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def search(self, query_tokens: list[str], k: int) -> list[tuple[int, float]]:
        if not self._docs or not query_tokens:
            return []
        n = len(self._docs)
        avgdl = sum(sum(d.values()) for d in self._docs) / n
        scores: dict[int, float] = defaultdict(float)
        for term in dict.fromkeys(query_tokens):
            idf = self._idf(term)
            if idf <= 0:
                continue
            for did, tf in enumerate(self._docs):
                f = tf.get(term, 0)
                if not f:
                    continue
                dl = sum(tf.values())
                scores[did] += idf * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / avgdl)
                )
        return sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:k]


class FewShotRetriever:
    def __init__(self, paths: list[Path] | tuple[Path, ...]):
        seed_examples: list[Example] = []
        learned_examples: list[Example] = []
        for path in paths:
            path = Path(path)
            if not path.is_file():
                raise FileNotFoundError(path)
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue  # tolerate corrupt lines
                if not isinstance(row, dict):
                    continue
                question = row.get("question")
                sql = row.get("sql")
                if (not isinstance(question, str) or not question.strip()
                        or not isinstance(sql, str) or not sql.strip()):
                    continue
                if "ok" in row:
                    if row["ok"] is True:
                        learned_examples.append(Example(question, sql, "learned"))
                    continue
                source = row.get("source", "seed")
                if not isinstance(source, str):
                    continue
                seed_examples.append(Example(question, sql, source))

        examples: list[Example] = []
        seen_questions: set[str] = set()
        for ex in seed_examples:
            norm = _normalize(ex.question)
            if norm in seen_questions:
                continue
            seen_questions.add(norm)
            examples.append(ex)
        for ex in reversed(learned_examples[-500:]):
            norm = _normalize(ex.question)
            if norm in seen_questions:
                continue
            seen_questions.add(norm)
            examples.append(ex)

        self._examples = examples
        self._index = BM25Index()
        self._doc_to_example: dict[int, int] = {}
        for i, ex in enumerate(examples):
            doc_id = self._index.add(tokenize(ex.question))
            self._doc_to_example[doc_id] = i

    def retrieve(self, question: str, k: int = 3) -> list[Example]:
        asked_norm = _normalize(question)
        hits = self._index.search(tokenize(question), k + len(self._examples))
        out: list[Example] = []
        for _did, _score in hits:
            ex = self._examples[self._doc_to_example[_did]]
            if _normalize(ex.question) == asked_norm:
                continue  # the question itself is never its own example
            out.append(ex)
            if len(out) >= k:
                break
        return out
