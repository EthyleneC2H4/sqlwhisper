"""Static SQL validation via sqlglot -- the hallucination & safety firewall.

Rule family (in order): parse -> single statement -> SELECT-only ->
identifier whitelist against the live catalog (hallucination guard) ->
LIMIT enforcement. Execution additionally runs behind a read-only
connection + SQLite authorizer (defense in depth).
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from .schema import DatabaseCatalog


class ValidationError(Exception):
    def __init__(self, message: str, category: str = "validation_error"):
        super().__init__(message)
        self.category = category


@dataclass(frozen=True)
class ParsedSQL:
    sql: str                    # normalized SQL actually handed to the executor
    tables: frozenset[str]      # real catalog tables referenced (lowercase)
    columns: frozenset[str]     # column identifiers seen (lowercase)
    has_aggregation: bool
    limit_applied: bool


def validate_sql(sql: str, catalog: DatabaseCatalog, *, always_limit: bool = True,
                 max_rows: int = 200) -> ParsedSQL:
    whitelist = catalog.column_whitelist()          # table_lower -> {col_lower}

    # 1. parse ---------------------------------------------------------------
    try:
        statements = [s for s in sqlglot.parse(sql, read="sqlite") if s is not None]
    except sqlglot.errors.ParseError as exc:
        raise ValidationError(f"SQL syntax error: {exc}", category="syntax") from exc

    # 2. exactly one statement ----------------------------------------------
    if len(statements) != 1:
        raise ValidationError(
            f"expected exactly one statement, got {len(statements)}",
            category="multi_statement",
        )
    tree = statements[0]

    # 3. SELECT-only ----------------------------------------------------------
    forbidden_types = (
        exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop,
        exp.AlterTable, exp.Attach, exp.Detach, exp.Pragma, exp.Command,
    )
    if not isinstance(tree, exp.Select):
        if isinstance(tree, forbidden_types):
            raise ValidationError(
                f"only SELECT statements are allowed, got {type(tree).__name__}",
                category="forbidden",
            )
        raise ValidationError(
            f"unrecognized SQL statement: {str(tree)[:120]}",
            category="syntax",
        )
    if tree.args.get("into") is not None:
        raise ValidationError("SELECT ... INTO is not allowed", category="forbidden")
    if tree.args.get("into") is not None:
        raise ValidationError("SELECT ... INTO is not allowed", category="forbidden")

    # CTE names act as local "tables" with their own output contract.
    cte_names: set[str] = set()
    cte_outputs: set[str] = set()
    for cte in tree.find_all(exp.CTE):
        cte_names.add(cte.alias.lower())
        select_body = cte.this
        projections = getattr(select_body, "expressions", [])
        for proj in projections:
            try:
                cte_outputs.add(proj.alias_or_name.lower())
            except Exception:   # noqa: BLE001 - defensive on odd projections
                continue

    # 4. identifier whitelist --------------------------------------------------
    alias_to_table: dict[str, str] = {}
    real_tables: set[str] = set()
    for t in tree.find_all(exp.Table):
        name = t.name
        lname = name.lower()
        if lname in cte_names:
            continue
        if lname not in whitelist:
            raise ValidationError(
                f"unknown table '{name}'; allowed tables: "
                f"{sorted(set(whitelist) | cte_names)}",
                category="unknown_identifier",
            )
        real_tables.add(lname)
        alias_to_table[t.alias_or_name.lower()] = lname

    union_cols: set[str] = set()
    for tname in real_tables:
        union_cols |= whitelist[tname]
    allowed_bare = union_cols | cte_outputs

    seen_cols: set[str] = set()
    for c in tree.find_all(exp.Column):
        cname = c.name.lower()
        seen_cols.add(cname)
        ref = (c.table or "").lower()
        if ref:
            if ref in cte_names:
                continue  # CTE outputs already vetted above
            resolved = alias_to_table.get(ref)
            if resolved is None:
                raise ValidationError(
                    f"unknown table or alias '{c.table}' for column '{cname}'",
                    category="unknown_identifier",
                )
            if cname not in whitelist[resolved]:
                raise ValidationError(
                    f"unknown column '{c.table}.{c.name}' (not in table '{resolved}')",
                    category="unknown_identifier",
                )
        elif cname not in allowed_bare:
            raise ValidationError(
                f"unknown column '{c.name}' (must exist in one of the referenced tables)",
                category="unknown_identifier",
            )

    # 5. LIMIT enforcement ------------------------------------------------------
    limit_applied = False
    if always_limit and tree.args.get("limit") is None:
        tree = tree.limit(max_rows)
        limit_applied = True

    return ParsedSQL(
        sql=tree.sql(dialect="sqlite"),
        tables=frozenset(real_tables),
        columns=frozenset(seen_cols),
        has_aggregation=bool(list(tree.find_all(exp.AggFunc))),
        limit_applied=limit_applied,
    )
