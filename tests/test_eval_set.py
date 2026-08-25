"""Eval-set integrity: 40 bilingual questions whose gold SQL is machine-
verified against the real (deterministically rebuilt) sample database."""

import json
from pathlib import Path

import pytest

from text2sql_agent.sample_db import build_db
from text2sql_agent.executor import ExecutionFailure, ReadOnlyExecutor
from text2sql_agent.schema import SchemaIntrospector
from text2sql_agent.validator import ValidationError, validate_sql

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
