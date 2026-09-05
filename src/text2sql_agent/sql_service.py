"""The only model-SQL submission path: validate, then optionally execute."""
from __future__ import annotations

from dataclasses import dataclass
import time

from .config import AgentConfig
from .executor import ExecResult, ExecutionFailure, ReadOnlyExecutor
from .schema import DatabaseCatalog, quote_identifier
from .validator import validate_sql


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ExecutionFailure('SQL service exceeded time budget', category='timeout')
    return remaining


@dataclass
class SQLSubmission:
    raw_sql: str
    sql: str
    limit_applied: bool
    tables: list[str]
    execution: ExecResult | None


class SQLService:
    def __init__(self, config: AgentConfig, catalog: DatabaseCatalog, executor=None):
        self.config = config
        self.catalog = catalog
        self.executor = executor or ReadOnlyExecutor(
            config.db_path, max_rows=config.max_rows, timeout_s=config.query_timeout_s)

    def submit(self, sql: str, *, execute: bool = True,
               timeout_s: float | None = None) -> SQLSubmission:
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        _remaining(deadline)
        cfg = self.config
        parsed = validate_sql(sql, self.catalog, always_limit=cfg.always_limit, max_rows=cfg.max_rows)
        remaining = _remaining(deadline)
        result = None
        if execute:
            result = (self.executor.execute(parsed.sql) if remaining is None
                      else self.executor.execute(parsed.sql, timeout_s=remaining))
        return SQLSubmission(sql, parsed.sql, parsed.limit_applied, sorted(parsed.tables), result)

    def search_values(self, table: str, column: str, query: str, *,
                      timeout_s: float | None = None) -> dict:
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        _remaining(deadline)
        info = self.catalog.tables.get(table)
        if info is None or column not in {c.name for c in info.columns}:
            raise ValueError('unknown table or column for value search')
        # Escape LIKE wildcards: the query is a literal substring, not SQL.
        literal = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        col = quote_identifier(column)
        sql = (f'SELECT DISTINCT {col} FROM {quote_identifier(table)} '
               f"WHERE CAST({col} AS TEXT) LIKE ? ESCAPE '\\' ORDER BY {col} LIMIT 20")
        result = self.executor.execute(sql, ('%' + literal + '%',), timeout_s=_remaining(deadline))
        return {'table': table, 'column': column, 'values': [r[0] for r in result.rows],
                'truncated': result.truncated, 'source': f'value:{table}.{column}'}
