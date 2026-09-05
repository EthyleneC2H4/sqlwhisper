"""Database schema introspection and compact M-Schema-style rendering.

Introspection is metadata-only by default. Value sampling and row counts are
explicit opt-ins; this module makes no local accuracy claim for the rendering.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

MAX_CATALOG_BYTES = 1024 * 1024


def _check_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise TimeoutError('schema introspection deadline exceeded')


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    default: str | None
    pk: bool
    comment: str | None = None
    samples: tuple[str, ...] = ()
    distinct_count: int | None = None


@dataclass(frozen=True)
class TableInfo:
    name: str
    comment: str | None
    columns: tuple[ColumnInfo, ...]
    fks: tuple[tuple[str, str, str], ...]  # (column, ref_table, ref_column)
    row_count: int | None


@dataclass(frozen=True)
class DatabaseCatalog:
    db_path: Path
    tables: dict[str, TableInfo]

    def column_whitelist(self) -> dict[str, set[str]]:
        """table_lower -> set of column_lower, for validator hallucination checks."""
        return {
            name.lower(): {c.name.lower() for c in t.columns}
            for name, t in self.tables.items()
        }

    def table_names(self) -> set[str]:
        return set(self.tables)

    def total_columns(self) -> int:
        return sum(len(t.columns) for t in self.tables.values())

    def schema_fingerprint(self) -> str:
        structure = [
            (name, [(c.name, c.data_type, c.nullable, c.default, c.pk) for c in t.columns],
             sorted(t.fks)) for name, t in sorted(self.tables.items())
        ]
        return hashlib.sha256(json.dumps(structure, ensure_ascii=False).encode()).hexdigest()


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def readonly_uri(path: Path) -> str:
    return path.resolve().as_uri() + '?mode=ro'


class SchemaIntrospector:
    """Reads the live SQLite catalog plus a sidecar JSON of Chinese comments."""

    def __init__(self, db_path: Path, catalog_path: Path | None = None, *,
                 sample_values: bool = False, include_stats: bool = False,
                 timeout_s: float = 30.0,
                 comments: dict | None = None):
        self.db_path = Path(db_path)
        self.catalog_path = Path(catalog_path) if catalog_path else None
        self.sample_values = sample_values
        self.include_stats = include_stats
        self.timeout_s = timeout_s
        self.comments = comments

    def _load_comments(self, deadline: float) -> dict:
        _check_deadline(deadline)
        if self.comments is not None:
            return self.comments
        if not self.catalog_path or not self.catalog_path.is_file():
            _check_deadline(deadline)
            return {}
        with self.catalog_path.open('rb') as stream:
            raw = stream.read(MAX_CATALOG_BYTES + 1)
        _check_deadline(deadline)
        if len(raw) > MAX_CATALOG_BYTES:
            raise ValueError(
                f'catalog sidecar exceeds {MAX_CATALOG_BYTES} bytes: {self.catalog_path}')
        parsed = json.loads(raw.decode('utf-8'))
        _check_deadline(deadline)
        return parsed.get("tables", {})

    def introspect(self, *, deadline: float | None = None) -> DatabaseCatalog:
        own_deadline = time.monotonic() + self.timeout_s
        deadline = own_deadline if deadline is None else min(deadline, own_deadline)
        _check_deadline(deadline)
        comments = self._load_comments(deadline)
        _check_deadline(deadline)
        con = sqlite3.connect(readonly_uri(self.db_path), uri=True, timeout=self.timeout_s)
        con.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        try:
            names = []
            for row in con.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ):
                _check_deadline(deadline)
                names.append(row[0])
            tables: dict[str, TableInfo] = {}
            for tname in names:
                _check_deadline(deadline)
                tcom = comments.get(tname, {}).get("comment")
                ccoms: dict[str, str] = comments.get(tname, {}).get("columns", {})

                cols: list[ColumnInfo] = []
                for _, cname, ctype, notnull, dflt, pk in con.execute(
                    f'PRAGMA table_info({quote_identifier(tname)})'
                ):
                    _check_deadline(deadline)
                    samples = (self._sample_column(con, tname, cname,
                                                   deadline=deadline)
                               if self.sample_values else ())
                    cols.append(
                        ColumnInfo(
                            name=cname,
                            data_type=(ctype or "TEXT").upper(),
                            nullable=not notnull,
                            default=dflt,
                            pk=bool(pk),
                            comment=ccoms.get(cname),
                            samples=samples,
                            distinct_count=None,
                        )
                    )

                fks = []
                for (_id, _seq, ref_table, frm, ref_col, *_rest) in con.execute(
                    f'PRAGMA foreign_key_list({quote_identifier(tname)})'
                ):
                    _check_deadline(deadline)
                    fks.append((frm, ref_table, ref_col))
                row_count = (
                    con.execute(
                        f'SELECT COUNT(*) FROM {quote_identifier(tname)}').fetchone()[0]
                    if self.include_stats else None)
                _check_deadline(deadline)
                tables[tname] = TableInfo(
                    name=tname, comment=tcom, columns=tuple(cols),
                    fks=tuple(fks), row_count=row_count,
                )
        except sqlite3.OperationalError as exc:
            if 'interrupted' in str(exc).lower() and time.monotonic() >= deadline:
                raise TimeoutError('schema introspection deadline exceeded') from exc
            raise
        finally:
            con.close()
        _check_deadline(deadline)
        return DatabaseCatalog(db_path=self.db_path, tables=tables)

    @staticmethod
    def _sample_column(con: sqlite3.Connection, table: str, column: str,
                       limit: int = 4, *, deadline: float | None = None) -> tuple[str, ...]:
        if deadline is not None:
            _check_deadline(deadline)
        rows = con.execute(
            f'SELECT DISTINCT {quote_identifier(column)} FROM {quote_identifier(table)} '
            f'WHERE {quote_identifier(column)} IS NOT NULL LIMIT ?', (limit,)
        ).fetchall()
        if deadline is not None:
            _check_deadline(deadline)
        samples = tuple(str(r[0])[:24] for r in rows[:3])
        if deadline is not None:
            _check_deadline(deadline)
        return samples


def render_m_schema(catalog: DatabaseCatalog,
                    tables: Iterable[str] | None = None) -> str:
    """Render selected tables in M-Schema dialect (Chinese markers)."""
    selected = sorted(catalog.tables) if tables is None else sorted(tables)
    unknown = [t for t in selected if t not in catalog.tables]
    if unknown:
        raise KeyError(f"unknown tables: {unknown}")
    chosen = set(selected)

    lines = [f"【DB_ID】{catalog.db_path.stem}", "【Tables】"]
    fk_lines: list[str] = []
    for tname in selected:
        t = catalog.tables[tname]
        header = f"# {tname} ({t.comment})" if t.comment else f"# {tname}"
        lines.append(header)
        for c in t.columns:
            parts = [f"({c.name})", c.data_type]
            if c.pk:
                parts.append("主键")
            elif not c.nullable:
                parts.append("NOT NULL")
            if c.comment:
                parts.append(c.comment)
            line = "[" + " ".join(parts) + "]"
            if c.samples:
                line += f" 示例值: {', '.join(c.samples)}"
            lines.append(line)
        for col, ref_t, ref_c in t.fks:
            if ref_t in chosen:  # only edges inside the rendered subset
                fk_lines.append(f"{tname}.{col} = {ref_t}.{ref_c}")

    if fk_lines:
        lines.append("【Foreign keys】")
        lines.extend(sorted(set(fk_lines)))
    return "\n".join(lines)
