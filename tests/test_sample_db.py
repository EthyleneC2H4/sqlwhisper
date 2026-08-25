import sqlite3

from text2sql_agent.sample_db import build_db


def _con(path):
    return sqlite3.connect(path)


def test_build_deterministic(tmp_path):
    p1, p2 = tmp_path / "a.db", tmp_path / "b.db"
    build_db(p1)
    build_db(p2)
    q1 = _con(p1).execute("SELECT name,email,city,segment FROM customers WHERE customer_id=1").fetchone()
    q2 = _con(p2).execute("SELECT name,email,city,segment FROM customers WHERE customer_id=1").fetchone()
    assert q1 == q2


def test_total_amount_matches_items(tmp_path):
    p = tmp_path / "x.db"
    build_db(p)
    n = _con(p).execute(
        """
        SELECT COUNT(*) FROM orders o
        JOIN order_items i ON i.order_id = o.order_id
        GROUP BY o.order_id
        HAVING ABS(o.total_amount - SUM(i.quantity * i.unit_price)) > 0.01
        """
    ).fetchall()
    assert n == []


def test_schema_and_row_counts(tmp_path):
    p = tmp_path / "y.db"
    build_db(p)
    con = _con(p)
    tables = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert {"customers", "categories", "products", "orders", "order_items"} <= tables
    assert con.execute("SELECT COUNT(*) FROM customers").fetchone()[0] >= 150
    assert con.execute("SELECT COUNT(*) FROM categories").fetchone()[0] >= 8
    assert con.execute("SELECT COUNT(*) FROM products").fetchone()[0] >= 120
    assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] >= 500
    assert con.execute("SELECT COUNT(*) FROM order_items").fetchone()[0] >= 1000
    # referential integrity
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    # indexes exist
    idx = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_orders_customer", "idx_orders_date", "idx_items_order", "idx_items_product"} <= idx


def test_data_domains(tmp_path):
    p = tmp_path / "z.db"
    build_db(p)
    con = _con(p)
    segments = {r[0] for r in con.execute("SELECT DISTINCT segment FROM customers")}
    assert segments <= {"basic", "plus", "vip"} and len(segments) == 3
    statuses = {r[0] for r in con.execute("SELECT DISTINCT status FROM orders")}
    assert statuses == {"pending", "shipped", "delivered", "cancelled"}
    bad_dates = con.execute(
        "SELECT COUNT(*) FROM orders WHERE order_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'"
    ).fetchone()[0]
    assert bad_dates == 0
    # bilingual city names present (Chinese AND ASCII)
    zh_cities = con.execute("SELECT COUNT(*) FROM customers WHERE city GLOB '*[一-龥]*'").fetchone()[0]
    en_cities = con.execute("SELECT COUNT(*) FROM customers WHERE city NOT GLOB '*[一-龥]*' AND city != ''").fetchone()[0]
    assert zh_cities > 50 and en_cities > 10
    # prices positive
    assert con.execute("SELECT COUNT(*) FROM products WHERE price <= 0").fetchone()[0] == 0
