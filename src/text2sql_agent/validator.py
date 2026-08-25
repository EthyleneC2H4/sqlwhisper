"""Static SQL validation via sqlglot -- the hallucination & safety firewall.

Rule family (in order): parse -> single statement -> SELECT-only ->
identifier whitelist against the live catalog (hallucination guard) ->
LIMIT enforcement. Execution additionally runs behind a read-only
connection + SQLite authorizer (defense in depth).

Identifier resolution mirrors SQLite's own rules so valid SQL is never
rejected here: CTE outputs, derived-table (subquery source) outputs, and
output aliases referenced from GROUP BY / HAVING / ORDER BY are all legal.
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


_ALIAS_CONTEXT_NODES = (exp.Group, exp.Having, exp.Order, exp.Ordered)


def _in_alias_context(column: exp.Column) -> bool:
    """True when the column sits under GROUP BY / HAVING / ORDER BY of some
    scope -- exactly where SQLite permits referencing output aliases."""
    node = column.parent
    while node is not None and not isinstance(node, exp.Select):
        if isinstance(node, _ALIAS_CONTEXT_NODES):
            return True
        node = node.parent
    return False


def _output_names(select_node) -> set[str]:
    """Lowercased output column names a scope exposes (aliases or plain cols)."""
    out: set[str] = set()
    for proj in getattr(select_node, "expressions", []) or []:
        try:
            name = proj.alias_or_name.lower()
        except Exception:       # noqa: BLE001 - defensive on odd projections
            continue
        if name and name != "*":
            out.add(name)
    return out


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
        exp.Alter, exp.Attach, exp.Detach, exp.Pragma, exp.Command,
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

    # Scope inventory ---------------------------------------------------------
    #   cte_names          local "tables" defined by WITH
    #   cte_outputs        columns those CTEs expose
    #   derived_by_alias   subquery-source alias -> exposed columns
    #   all_output_aliases every SELECT scope's output names (SQLite allows
    #                      these in GROUP BY / HAVING / ORDER BY)
    cte_names: set[str] = set()
    cte_outputs: set[str] = set()
    for cte in tree.find_all(exp.CTE):
        cte_names.add(cte.alias.lower())
        cte_outputs |= _output_names(cte.this)

    derived_by_alias: dict[str, set[str]] = {}
    derived_flat: set[str] = set()
    for sub in tree.find_all(exp.Subquery):
        outputs = _output_names(sub.this) if isinstance(sub.this, exp.Select) else set()
        derived_flat |= outputs
        if sub.alias:
            derived_by_alias[sub.alias.lower()] = outputs

    all_output_aliases: set[str] = set()
    for sel in tree.find_all(exp.Select):
        all_output_aliases |= _output_names(sel)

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
    allowed_bare = union_cols | cte_outputs | derived_flat

    seen_cols: set[str] = set()
    for c in tree.find_all(exp.Column):
        cname = c.name.lower()
        seen_cols.add(cname)
        ref = (c.table or "").lower()
        if ref:
            if ref in cte_names:
                continue  # CTE outputs already vetted above
            if ref in derived_by_alias:
                if cname not in derived_by_alias[ref]:
                    raise ValidationError(
                        f"unknown column '{c.table}.{c.name}' "
                        f"(not produced by subquery '{c.table}')",
                        category="unknown_identifier",
                    )
                continue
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
        elif cname in allowed_bare:
            continue
        elif cname in all_output_aliases and _in_alias_context(c):
            continue  # SQLite-style output alias in GROUP BY/HAVING/ORDER BY
        else:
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
