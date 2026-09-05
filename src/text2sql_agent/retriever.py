"""Few-shot example retrieval: BM25 over questions (DAIL-SQL style selection).

The pool is the union of curated seed pairs and pairs learned from production
runs (research/03 #6: self-improving few-shot corpus).
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from .linking import tokenize

MAX_FEW_SHOT_BYTES = 1024 * 1024


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError('few-shot retrieval deadline exceeded')


def _read_bounded_text(path: Path, max_bytes: int,
                       deadline: float | None) -> str:
    _check_deadline(deadline)
    with path.open('rb') as stream:
        raw = stream.read(max_bytes + 1)
    _check_deadline(deadline)
    if len(raw) > max_bytes:
        raise ValueError(f'few-shot sidecar exceeds {max_bytes} bytes: {path}')
    text = raw.decode('utf-8')
    _check_deadline(deadline)
    return text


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

    def search(self, query_tokens: list[str], k: int, *,
               deadline: float | None = None) -> list[tuple[int, float]]:
        _check_deadline(deadline)
        if not self._docs or not query_tokens:
            return []
        n = len(self._docs)
        avgdl = sum(sum(d.values()) for d in self._docs) / n
        scores: dict[int, float] = defaultdict(float)
        for term in dict.fromkeys(query_tokens):
            _check_deadline(deadline)
            idf = self._idf(term)
            if idf <= 0:
                continue
            for did, tf in enumerate(self._docs):
                _check_deadline(deadline)
                f = tf.get(term, 0)
                if not f:
                    continue
                dl = sum(tf.values())
                scores[did] += idf * f * (self.k1 + 1) / (
                    f + self.k1 * (1 - self.b + self.b * dl / avgdl)
                )
        _check_deadline(deadline)
        return sorted(scores.items(), key=lambda x: (-x[1], x[0]))[:k]


class FewShotRetriever:
    def __init__(self, paths: list[Path] | tuple[Path, ...], *,
                 approved_examples: list[Example] | None = None,
                 deadline: float | None = None,
                 max_file_bytes: int = MAX_FEW_SHOT_BYTES):
        _check_deadline(deadline)
        seed_examples: list[Example] = []
        learned_examples: list[Example] = []
        for path in paths:
            _check_deadline(deadline)
            path = Path(path)
            if not path.is_file():
                raise FileNotFoundError(path)
            text = _read_bounded_text(path, max_file_bytes, deadline)
            for line in text.splitlines():
                _check_deadline(deadline)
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
                # Raw outcome files are never trusted as seed corpora. Reviewed
                # memory enters through LearningStore's scope-filtered examples.
                if "ok" in row or "review_status" in row or row.get("source") == "learned":
                    continue
                source = row.get("source", "seed")
                if not isinstance(source, str):
                    continue
                seed_examples.append(Example(question, sql, source))

        learned_examples = list(approved_examples or [])
        examples: list[Example] = []
        seen_questions: set[str] = set()
        for ex in seed_examples:
            _check_deadline(deadline)
            norm = _normalize(ex.question)
            if norm in seen_questions:
                continue
            seen_questions.add(norm)
            examples.append(ex)
        for ex in learned_examples[:500]:
            _check_deadline(deadline)
            norm = _normalize(ex.question)
            if norm in seen_questions:
                continue
            seen_questions.add(norm)
            examples.append(ex)

        self._examples = examples
        self._index = BM25Index()
        self._doc_to_example: dict[int, int] = {}
        for i, ex in enumerate(examples):
            _check_deadline(deadline)
            doc_id = self._index.add(tokenize(ex.question))
            self._doc_to_example[doc_id] = i
        _check_deadline(deadline)

    def retrieve(self, question: str, k: int = 3, *,
                 deadline: float | None = None) -> list[Example]:
        _check_deadline(deadline)
        if k <= 0:
            return []
        asked_norm = _normalize(question)
        hits = self._index.search(tokenize(question), k + len(self._examples),
                                  deadline=deadline)
        out: list[Example] = []
        for _did, _score in hits:
            _check_deadline(deadline)
            ex = self._examples[self._doc_to_example[_did]]
            if _normalize(ex.question) == asked_norm:
                continue  # the question itself is never its own example
            out.append(ex)
            if len(out) >= k:
                break
        _check_deadline(deadline)
        return out
