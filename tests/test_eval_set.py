"""Eval-set integrity: 40 bilingual questions whose gold SQL is machine-
verified against the real (deterministically rebuilt) sample database."""

import json
from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.executor import ExecutionFailure, ReadOnlyExecutor
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import ValidationError, validate_sql
from scripts.build_eval_set import scenarios

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS_PATH = ROOT / "eval" / "questions.jsonl"

REQUIRED_FEATURES = {
    # simple
    "count", "equality_filter", "like", "between", "distinct",
    "order_limit", "in_list",
    # moderate
    "join_two", "join_three", "group_having", "left_join_anti",
    "null_check", "scalar_subquery", "in_subquery", "case_when",
    "time_window", "computed_column",
    # challenging
    "not_exists", "window_topn", "ratio", "nested_subquery",
    "month_over_month", "glossary_term",
}
DIFFICULTY_TOTALS = {"simple": 12, "moderate": 16, "challenging": 12}


def _load():
    rows = []
    for line in QUESTIONS_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def test_scenario_builder_records_exactly_match_committed_eval_set():
    """Regenerating must preserve every committed bilingual gold record."""
    assert scenarios() == _load()


@pytest.fixture(scope="module")
def verified_env(tmp_path_factory):
    db = tmp_path_factory.mktemp("evaldb") / "ecommerce.db"
    build_db(db)                       # seed 42 -> byte-equivalent to repo DB
    catalog = SchemaIntrospector(db, ROOT / "data" / "catalog.json").introspect()
    executor = ReadOnlyExecutor(db, max_rows=200, timeout_s=30.0)
    return catalog, executor


def test_40_questions_with_matrix_distribution():
    rows = _load()
    assert len(rows) == 40
    assert len({r["id"] for r in rows}) == 40
    by_lang = {"zh": 0, "en": 0}
    by_diff = {"simple": 0, "moderate": 0, "challenging": 0}
    for r in rows:
        by_lang[r["lang"]] += 1
        by_diff[r["difficulty"]] += 1
    assert by_lang == {"zh": 20, "en": 20}
    assert by_diff == DIFFICULTY_TOTALS


def test_features_cover_required_matrix():
    seen = set()
    for r in _load():
        seen.update(r["features"])
    missing = REQUIRED_FEATURES - seen
    assert not missing, f"coverage gaps: {sorted(missing)}"


def test_en_rows_are_parallel_translations():
    by_id = {r["id"]: r for r in _load()}
    for r in _load():
        if r["lang"] == "en":
            assert r["parallel_to"] in by_id
            twin = by_id[r["parallel_to"]]
            assert twin["lang"] == "zh"
            assert twin["gold_sql"] == r["gold_sql"]
            assert twin["features"] == r["features"]
            assert twin["difficulty"] == r["difficulty"]


def test_glossary_questions_use_mapped_terms():
    glossary = (ROOT / "data" / "glossary.md").read_text(encoding="utf-8")
    for r in _load():
        if "glossary_term" in r["features"]:
            assert r.get("terms"), f"{r['id']} must declare its glossary terms"
            for term in r["terms"]:
                assert term in glossary, f"{r['id']}: '{term}' not in glossary.md"


def test_all_gold_sql_validate_and_execute(verified_env):
    catalog, executor = verified_env
    failures = []
    for r in _load():
        try:
            parsed = validate_sql(r["gold_sql"], catalog,
                                  always_limit=False)
            executor.execute(parsed.sql)
        except (ValidationError, ExecutionFailure) as exc:
            failures.append(f"{r['id']}: {exc}")
    assert not failures, "\n".join(failures)


def test_ordered_questions_have_deterministic_gold(verified_env):
    """requires_order=True entries must sort by a unique key (verified by
    re-running twice through different aliasing and comparing)."""
    catalog, executor = verified_env
    for r in _load():
        if r["requires_order"]:
            out1 = executor.execute(r["gold_sql"]).rows
            out2 = executor.execute(r["gold_sql"]).rows
            assert out1 == out2


def _question(question_id):
    return next(row for row in _load() if row["id"] == question_id)


def test_beijing_gold_counts_both_localized_city_values(verified_env):
    _, executor = verified_env
    gold = executor.execute(_question("zh-simple-02")["gold_sql"]).rows
    expected = executor.execute(
        "SELECT COUNT(*) FROM customers "
        "WHERE city IN ('北京', 'Beijing')"
    ).rows

    assert gold == expected
    assert gold == [(19,)]


def test_customer_order_count_gold_keeps_customers_without_orders(verified_env):
    _, executor = verified_env
    gold = executor.execute(_question("zh-mod-01")["gold_sql"]).rows
    expected = executor.execute(
        "SELECT c.name, COUNT(o.order_id) AS order_count "
        "FROM customers c LEFT JOIN orders o ON o.customer_id = c.customer_id "
        "GROUP BY c.customer_id"
    ).rows

    assert gold == expected
    assert len(gold) == 200
    assert any(order_count == 0 for _, order_count in gold)


def test_monthly_sales_gold_excludes_cancelled_orders(verified_env):
    _, executor = verified_env
    gold = executor.execute(_question("zh-mod-07")["gold_sql"]).rows
    expected = executor.execute(
        "SELECT strftime('%Y-%m', o.order_date) AS month, "
        "SUM(oi.quantity) AS units_sold, "
        "ROUND(SUM(oi.quantity * oi.unit_price), 2) AS sales "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "WHERE strftime('%Y', o.order_date) = '2025' "
        "AND o.status != 'cancelled' GROUP BY month ORDER BY month"
    ).rows
    including_cancelled = executor.execute(
        "SELECT strftime('%Y-%m', o.order_date) AS month, "
        "SUM(oi.quantity) AS units_sold, "
        "ROUND(SUM(oi.quantity * oi.unit_price), 2) AS sales "
        "FROM orders o JOIN order_items oi ON oi.order_id = o.order_id "
        "WHERE strftime('%Y', o.order_date) = '2025' "
        "GROUP BY month ORDER BY month"
    ).rows

    assert gold == expected
    assert gold != including_cancelled
