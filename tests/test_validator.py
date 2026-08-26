"""Validator is the security core -- this suite pins its contract hard."""

from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import ParsedSQL, ValidationError, validate_sql


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    p = tmp_path_factory.mktemp("valdb") / "ecommerce.db"
    build_db(p)
    root = Path(__file__).resolve().parents[1]
    return SchemaIntrospector(p, root / "data" / "catalog.json").introspect()


def _validate(catalog, sql, **kw):
    return validate_sql(sql, catalog, **kw)


# ---------------------------------------------------------------- accepts --
def test_accepts_plain_select(catalog):
    p = _validate(catalog, "SELECT COUNT(*) FROM customers")
    assert "customers" in p.tables


def test_accepts_join_and_normalizes_case(catalog):
    p = _validate(
        catalog,
        "SELECT c.NAME FROM CUSTOMERS c JOIN Orders o ON o.customer_id = c.customer_id "
        "WHERE o.total_amount > 100 GROUP BY c.name HAVING COUNT(*) > 1",
    )
    assert {"customers", "orders"} <= p.tables
    assert p.has_aggregation is True


def test_accepts_cte(catalog):
    p = _validate(
        catalog,
        "WITH big AS (SELECT customer_id, total_amount FROM orders WHERE total_amount > 500) "
        "SELECT COUNT(*) FROM big",
    )
    assert "orders" in p.tables


def test_accepts_subquery_and_bare_columns(catalog):
    _validate(
        catalog,
        "SELECT name FROM products WHERE price > (SELECT AVG(price) FROM products)",
    )


# ---------------------------------------------------------------- rejects --
@pytest.mark.parametrize("sql", [
    "DROP TABLE customers",
    "DELETE FROM orders",
    "INSERT INTO orders VALUES (1, 2, '2024-01-01', 'x', 1)",
    "UPDATE orders SET status = 'x'",
    "PRAGMA database_list",
    "ATTACH DATABASE 'x.db' AS x",
    "VACUUM",
    "CREATE TABLE evil (id INTEGER)",
])
def test_rejects_non_select_statements(catalog, sql):
    with pytest.raises(ValidationError) as e:
        _validate(catalog, sql)
    assert e.value.category in ("forbidden", "syntax")


def test_rejects_multiple_statements(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog, "SELECT 1 FROM customers; SELECT 2 FROM orders")
    assert e.value.category == "multi_statement"


def test_rejects_hallucinated_table(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog, "SELECT * FROM users")
    assert e.value.category == "unknown_identifier"
    assert "users" in str(e.value)


def test_rejects_hallucinated_column(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog, "SELECT wat_column FROM customers")
    assert e.value.category == "unknown_identifier"
    assert "wat_column" in str(e.value)


def test_rejects_hallucinated_qualified_column(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog,
                  "SELECT c.nickname FROM customers c JOIN orders o "
                  "ON o.customer_id = c.customer_id")
    assert "nickname" in str(e.value)


def test_rejects_syntax_error(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog, "SELEC * FORM customers")
    assert e.value.category == "syntax"


def test_rejects_select_into(catalog):
    with pytest.raises(ValidationError) as e:
        _validate(catalog,
                  "SELECT * INTO new_orders FROM orders")   # not even legal sqlite, but gate it
    assert e.value.category in ("forbidden", "syntax")


# ------------------------------------------------------------------ limit --
def test_injects_limit_when_missing(catalog):
    p = _validate(catalog, "SELECT name FROM customers", max_rows=42)
    assert p.limit_applied is True
    assert "LIMIT" in p.sql.upper()


def test_preserves_existing_limit(catalog):
    p = _validate(catalog, "SELECT name FROM customers LIMIT 5", max_rows=42)
    assert p.limit_applied is False
    assert "5" in p.sql


def test_no_limit_when_disabled(catalog):
    p = _validate(catalog, "SELECT name FROM customers", always_limit=False)
    assert p.limit_applied is False


# ------------------------------------------------------------------- misc --
def test_parsed_contract_fields(catalog):
    p = _validate(catalog,
                  "SELECT o.order_id FROM orders o WHERE o.status = 'pending'")
    assert isinstance(p, ParsedSQL)
    assert p.columns >= {"order_id"}
    assert p.has_aggregation is False


# --------------------------------------------------- sqlite alias semantics --
def test_accepts_output_alias_in_group_by(catalog):
    """SQLite allows GROUP BY on a SELECT alias (model-generated SQL does
    this constantly); the whitelist must not reject it."""
    p = _validate(catalog,
                  "SELECT strftime('%Y-%m', order_date) AS month, COUNT(*) "
                  "FROM orders GROUP BY month ORDER BY month")
    assert p.has_aggregation is True


def test_rejects_alias_reference_outside_group_context(catalog):
    """WHERE may NOT reference output aliases -- still an error."""
    with pytest.raises(ValidationError, match="unknown column"):
        _validate(catalog,
                  "SELECT total_amount AS amt FROM orders WHERE amt > 100")


def test_accepts_derived_table_columns(catalog):
    p = _validate(catalog,
                  "SELECT category_name, price FROM ("
                  "SELECT ca.name AS category_name, p.price "
                  "FROM categories ca JOIN products p "
                  "ON p.category_id = ca.category_id) WHERE price > 10")
    assert "categories" in p.tables


def test_rejects_bogus_column_from_derived_table(catalog):
    with pytest.raises(ValidationError, match="unknown column 'nope'"):
        _validate(catalog,
                  "SELECT nope FROM (SELECT name FROM customers) ")


def test_accepts_top_level_union_all(catalog):
    sql = ("SELECT name FROM customers WHERE segment = 'vip' "
           "UNION ALL SELECT name FROM customers WHERE segment = 'plus'")
    parsed = validate_sql(sql, catalog)
    assert "UNION" in parsed.sql.upper()


def test_accepts_cte_referenced_with_alias(catalog):
    sql = ("WITH vip AS (SELECT customer_id, name FROM customers) "
           "SELECT v.customer_id FROM vip AS v")
    validate_sql(sql, catalog)


def test_rejects_bogus_column_qualified_by_cte_alias(catalog):
    sql = ("WITH vip AS (SELECT customer_id FROM customers) "
           "SELECT v.nope FROM vip AS v")
    with pytest.raises(ValidationError, match="nope"):
        validate_sql(sql, catalog)


def test_rejects_bogus_column_qualified_by_cte_name(catalog):
    sql = ("WITH vip AS (SELECT customer_id FROM customers) "
           "SELECT vip.nope FROM vip")
    with pytest.raises(ValidationError, match="nope"):
        validate_sql(sql, catalog)


def test_accepts_compound_select_as_derived_table(catalog):
    sql = ("SELECT t.customer_id FROM ("
           "SELECT customer_id FROM customers "
           "UNION ALL SELECT customer_id FROM orders) AS t")
    validate_sql(sql, catalog)
