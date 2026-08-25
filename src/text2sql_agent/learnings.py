"""Learning store: persist query outcomes for self-improving retrieval.

Lightweight version of the "learnings" pattern from Dash (research/01):
successful question->SQL pairs flow back into the few-shot pool on the next
session; failures record the error taxonomy for later analysis.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .retriever import Example


class LearningStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    def _append(self, record: dict) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def record_success(self, question: str, sql: str) -> None:
        self._append({"ts": time.time(), "question": question,
                      "sql": sql, "ok": True})

    def record_failure(self, question: str, sql: str | None,
                       error_category: str) -> None:
        self._append({"ts": time.time(), "question": question,
                      "sql": sql, "ok": False,
                      "error_category": error_category})

    def success_examples(self, limit: int = 500) -> list[Example]:
        if not self.path.is_file():
            return []
        out: list[Example] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("ok") is True and row.get("question") and row.get("sql"):
                out.append(Example(question=str(row["question"]),
                                   sql=str(row["sql"]), source="learned"))
        return list(reversed(out[-limit:])) if limit else []  # most recent first

    def all_records(self) -> list[dict]:
        """Every persisted record including failures (for analysis/eval)."""
        if not self.path.is_file():
            return []
        records: list[dict] = []
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return records
