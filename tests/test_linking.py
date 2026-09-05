from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.linking import SchemaLinker, score_tables, tokenize
from text2sql_agent.schema import ColumnInfo, DatabaseCatalog, SchemaIntrospector, TableInfo


def test_tokenize_mixed_language():
    toks = set(tokenize("查询北京的VIP客户 Orders"))
    assert "vip" in toks
    assert "北京" in toks          # CJK bigram
    assert "orders" in toks


def test_tokenize_short_cjk_produces_bigrams():
    toks = tokenize("订单")
    assert "订单" in toks


@pytest.fixture(scope="module")
def catalog(tmp_path_factory):
    p = tmp_path_factory.mktemp("linkdb") / "ecommerce.db"
    build_db(p)
    root = Path(__file__).resolve().parents[1]
    return SchemaIntrospector(p, root / "data" / "catalog.json").introspect()


def test_score_english_prefers_matching_table(catalog):
    scores = score_tables("top 5 products by price", catalog)
    assert scores["products"] > 0
    assert scores["categories"] == 0


def test_score_chinese_uses_comments(catalog):
    scores = score_tables("订单金额最高的客户", catalog)
    assert scores["orders"] > 0      # via 订单表 comment
    assert scores["customers"] > 0   # via 客户表 comment


def test_small_catalog_returns_all_tables(catalog):
    linker = SchemaLinker(full_budget=50)
    assert linker.select_tables("随便什么问题", catalog) == catalog.table_names()


def _fake_table(name, prefix, n_cols, fks=()):
    cols = tuple(
        ColumnInfo(name=f"{prefix}_{i}", data_type="TEXT", nullable=True,
                   default=None, pk=(i == 0))
        for i in range(n_cols)
    )
    return TableInfo(name=name, comment=None, columns=cols, fks=fks, row_count=10)


def _big_catalog() -> DatabaseCatalog:
    cluster_a = _fake_table("sales_fact", "sf_amt", 30)
    cluster_b = _fake_table("dim_customer", "dc_name",
                            25)  # referenced BY sales via fk below
    a_with_fk = TableInfo(name="sales_fact", comment=None,
                          columns=cluster_a.columns,
                          fks=(("sf_amt_1", "dim_customer", "dc_name_0"),),
                          row_count=10)
    filler = _fake_table("unrelated_log", "log_msg", 45)
    return DatabaseCatalog(db_path=Path("fake.db"),
                           tables={"sales_fact": a_with_fk,
                                   "dim_customer": cluster_b,
                                   "unrelated_log": filler})


def test_large_catalog_prunes_via_fk_closure():
    cat = _big_catalog()
    assert cat.total_columns() > 50
    linker = SchemaLinker(full_budget=50)
    # question references dim_customer's column prefix
    picked = linker.select_tables("show customers grouped by dc_name_0", cat)
    assert "dim_customer" in picked
    assert "sales_fact" not in picked   # one relevant seed needs no connecting path
    assert "unrelated_log" not in picked


def test_no_hit_returns_no_schema_for_directory_exploration():
    cat = _big_catalog()
    linker = SchemaLinker(full_budget=50)
    assert linker.select_tables("完全无关词组 xyzzy", cat) == set()


def test_long_fk_chain_does_not_expand_unrelated_connected_tables():
    tables = {n: _fake_table(n, 'column', 20, (("column_1", nxt, "column_0"),) if nxt else ())
              for n, nxt in [('alpha','bridge'), ('bridge','omega'), ('omega','audit'), ('audit',None)]}
    cat = DatabaseCatalog(Path('fake.db'), tables)
    assert SchemaLinker(50).select_tables('alpha omega', cat) == {'alpha','bridge','omega'}
    assert SchemaLinker(50).select_tables('alpha', cat) == {'alpha'}
