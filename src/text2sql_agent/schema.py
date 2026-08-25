"""Database schema introspection and M-Schema rendering.

M-Schema is the semi-structured schema serialization introduced by XiYan-SQL
(research/03): hierarchical, comment-annotated, with sampled values -- shown
to beat plain DDL prompts for Text2SQL accuracy.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    default: str | None
    pk: bool
    comment: str | None = None
    samples: tuple[str, ...] = ()
    distinct_count: int = 0


@dataclass(frozen=True)
class TableInfo:
    name: str
    comment: str | None
    columns: tuple[ColumnInfo, ...]
    fks: tuple[tuple[str, str, str], ...]  # (column, ref_table, ref_column)
    row_count: int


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


class SchemaIntrospector:
    """Reads the live SQLite catalog plus a sidecar JSON of Chinese comments."""

    def __init__(self, db_path: Path, catalog_path: Path | None = None):
        self.db_path = Path(db_path)
        self.catalog_path = Path(catalog_path) if catalog_path else None

    def _load_comments(self) -> dict:
        if not self.catalog_path or not self.catalog_path.is_file():
            return {}
        return json.loads(self.catalog_path.read_text(encoding="utf-8")).get("tables", {})

    def introspect(self) -> DatabaseCatalog:
        comments = self._load_comments()
        con = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            names = [
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            ]
            tables: dict[str, TableInfo] = {}
            for tname in names:
                tcom = comments.get(tname, {}).get("comment")
                ccoms: dict[str, str] = comments.get(tname, {}).get("columns", {})

                cols: list[ColumnInfo] = []
                for _, cname, ctype, notnull, dflt, pk in con.execute(
                    f'PRAGMA table_info("{tname}")'
                ):
                    samples, distinct = self._sample_column(con, tname, cname)
                    cols.append(
                        ColumnInfo(
                            name=cname,
                            data_type=(ctype or "TEXT").upper(),
                            nullable=not notnull,
                            default=dflt,
                            pk=bool(pk),
                            comment=ccoms.get(cname),
                            samples=samples,
                            distinct_count=distinct,
                        )
                    )

                fks = [
                    (frm, ref_table, ref_col)
                    for _id, _seq, ref_table, frm, ref_col, *_rest in con.execute(
                        f'PRAGMA foreign_key_list("{tname}")'
                    )
                ]
                row_count = con.execute(f'SELECT COUNT(*) FROM "{tname}"').fetchone()[0]
                tables[tname] = TableInfo(
                    name=tname, comment=tcom, columns=tuple(cols),
                    fks=tuple(fks), row_count=row_count,
                )
        finally:
            con.close()
        return DatabaseCatalog(db_path=self.db_path, tables=tables)

    @staticmethod
    def _sample_column(con: sqlite3.Connection, table: str, column: str,
                       limit: int = 4) -> tuple[tuple[str, ...], int]:
        rows = con.execute(
            f'SELECT DISTINCT "{column}" FROM "{table}" '
            f'WHERE "{column}" IS NOT NULL LIMIT {limit}'
        ).fetchall()
        distinct = con.execute(
            f'SELECT COUNT(DISTINCT "{column}") FROM "{table}"'
        ).fetchone()[0]
        samples = tuple(str(r[0])[:24] for r in rows[:3])
        return samples, distinct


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
