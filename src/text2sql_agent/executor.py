"""Read-only SQL execution sandbox.

Three independent layers of protection (research/05 production checklist):
1. SQLite URI ``mode=ro`` -- the file is opened read-only at the VFS level.
2. ``set_authorizer`` -- only SELECT/READ/FUNCTION/RECURSIVE opcodes pass;
   any write or DDL attempt is denied at the VM level even if a hostile
   statement somehow reached this layer.
3. Progress-handler deadline -- long-running queries are interrupted and
   reported as a distinct ``timeout`` category for the repair loop.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from .schema import readonly_uri


class ExecutionFailure(Exception):
    def __init__(self, message: str, category: str = "execution_error"):
        super().__init__(message)
        self.category = category  # execution_error | timeout


@dataclass(frozen=True)
class ExecResult:
    columns: list[str]
    rows: list[tuple]
    truncated: bool
    elapsed_ms: int
    row_count: int = field(default=0)
    empty: bool = field(default=False)


_ALLOWED_ACTIONS = frozenset({
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    sqlite3.SQLITE_RECURSIVE,
})


class ReadOnlyExecutor:
    def __init__(self, db_path: str | Path, max_rows: int = 200,
                 timeout_s: float = 30.0):
        self.db_path = Path(db_path)
        self.max_rows = max_rows
        self.timeout_s = timeout_s

    # ------------------------------------------------------------------ #
    def execute(self, sql: str, parameters: tuple = (), *, timeout_s: float | None = None) -> ExecResult:
        timeout = min(self.timeout_s, timeout_s) if timeout_s is not None else self.timeout_s
        if timeout <= 0:
            raise ExecutionFailure('query exceeded time budget', category='timeout')
        deadline = time.monotonic() + timeout

        def progress_handler() -> int:
            if time.monotonic() > deadline:
                raise TimeoutError("query exceeded time budget")
            return 0  # continue

        def authorizer(action, arg1, arg2, dbname, source):
            return (sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS
                    else sqlite3.SQLITE_DENY)

        con = sqlite3.connect(readonly_uri(self.db_path), uri=True, timeout=timeout)
        try:
            con.set_authorizer(authorizer)
            con.set_progress_handler(progress_handler, 10_000)
            start = time.monotonic()
            try:
                cur = con.execute(sql, parameters)
                cols = [d[0] for d in cur.description] if cur.description else []
                fetched = cur.fetchmany(self.max_rows + 1)
            except TimeoutError as exc:
                raise ExecutionFailure(str(exc), category="timeout") from exc
            except sqlite3.OperationalError as exc:
                msg = str(exc)
                if "interrupted" in msg.lower():
                    raise ExecutionFailure(msg, category="timeout") from exc
                raise ExecutionFailure(msg) from exc
            except sqlite3.Error as exc:
                raise ExecutionFailure(str(exc)) from exc
            elapsed_ms = int((time.monotonic() - start) * 1000)

            truncated = len(fetched) > self.max_rows
            rows = fetched[: self.max_rows]
            return ExecResult(
                columns=cols,
                rows=[tuple(r) for r in rows],
                truncated=truncated,
                elapsed_ms=elapsed_ms,
                row_count=len(rows),
                empty=len(rows) == 0,
            )
        finally:
            con.close()
