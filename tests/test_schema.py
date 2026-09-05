from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.schema import DatabaseCatalog, SchemaIntrospector, render_m_schema


@pytest.fixture(scope="module")
def db_file(tmp_path_factory):
    p = tmp_path_factory.mktemp("schemadb") / "ecommerce.db"
    build_db(p)
    return p


@pytest.fixture(scope="module")
def catalog(db_file) -> DatabaseCatalog:
    root = Path(__file__).resolve().parents[1]
    return SchemaIntrospector(db_file, root / "data" / "catalog.json",
                              sample_values=True, include_stats=True).introspect()


def test_introspect_tables_and_columns(catalog):
    assert set(catalog.tables) == {"customers", "categories", "products", "orders", "order_items"}
    cust = catalog.tables["customers"]
    assert [c.name for c in cust.columns] == [
        "customer_id", "name", "email", "city", "signup_date", "segment"]
    pk = next(c for c in cust.columns if c.name == "customer_id")
    assert pk.pk is True
    seg = next(c for c in cust.columns if c.name == "segment")
    assert seg.comment and "vip" in seg.comment
    assert seg.samples  # sampled values present


def test_foreign_keys(catalog):
    orders = catalog.tables["orders"]
    assert ("customer_id", "customers", "customer_id") in orders.fks
    items = catalog.tables["order_items"]
    assert ("order_id", "orders", "order_id") in items.fks
    assert ("product_id", "products", "product_id") in items.fks


def test_row_counts(catalog):
    assert catalog.tables["categories"].row_count == 8
    assert catalog.tables["orders"].row_count >= 500


def test_column_whitelist_lowercase(catalog):
    wl = catalog.column_whitelist()
    assert "customers" in wl
    assert "customer_id" in wl["customers"] and "SEGMENT".lower() in wl["customers"]


def test_render_full(catalog):
    text = render_m_schema(catalog)
    assert "【DB_ID】" in text
    assert "# customers" in text
    assert "主键" in text
    assert "【Foreign keys】" in text
    assert "orders.customer_id = customers.customer_id" in text
    # catalog comments flow into rendering
    assert "客户表" in text
    # sampled values rendered
    assert "示例值:" in text


def test_render_subset(catalog):
    text = render_m_schema(catalog, tables={"customers"})
    assert "# customers" in text
    assert "# orders" not in text
    assert "order_items" not in text


def test_render_unknown_table_raises(catalog):
    with pytest.raises(KeyError):
        render_m_schema(catalog, tables={"nope"})


def test_introspect_without_catalog(tmp_path, db_file):
    cat = SchemaIntrospector(db_file).introspect()
    assert cat.tables["customers"].columns[0].comment is None


def test_metadata_python_loops_respect_introspection_timeout(db_file):
    with pytest.raises(TimeoutError, match='deadline'):
        SchemaIntrospector(db_file, timeout_s=1e-9).introspect()
