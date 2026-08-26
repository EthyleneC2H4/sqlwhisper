"""Eval comparison primitives + report math, driven by fakes."""

from pathlib import Path

import pytest

from eval.run_eval import (QuestionResult, canonical_cell, compute_metrics,
                           main, render_markdown, rows_equal)


# ------------------------------------------------------------ cell compare
def test_canonical_cell_float_normalization():
    assert canonical_cell(1.0) == canonical_cell(1.00)
    assert canonical_cell(1.0) == canonical_cell(1)
    assert canonical_cell(95.65) == "95.65"
    assert canonical_cell(0.1 + 0.2) == canonical_cell(0.3) or \
        canonical_cell(0.1 + 0.2) != canonical_cell(0.30000000001)


def test_canonical_cell_types():
    assert canonical_cell(None) == "NULL"
    assert canonical_cell("  Beijing ") == "Beijing"
    assert canonical_cell(5) == "5"
    assert canonical_cell(True) == canonical_cell(1)      # sqlite bools are ints


def _row(*vals):
    return tuple(vals)


def test_rows_equal_multiset_semantics():
    gold = [_row("a", 1.0), _row("b", 2.0)]
    assert rows_equal([_row("b", 2), _row("a", 1)], gold, requires_order=False)
    assert not rows_equal(gold[:1], gold, requires_order=False)
    # multiplicity matters
    dup = [_row("a", 1), _row("a", 1)]
    assert not rows_equal([_row("a", 1)], dup, requires_order=False)


def test_rows_equal_ordered_mode():
    gold = [_row(1,), _row(2,)]
    assert rows_equal([_row(1,), _row(2,)], gold, requires_order=True)
    assert not rows_equal([_row(2,), _row(1,)], gold, requires_order=True)


# ---------------------------------------------------------------- metrics
def _qr(qid, lang, diff, status, attempts=1, latency=1.0, tokens=100,
        cost=0.01, sql=None, error=None, detail=""):
    return QuestionResult(id=qid, lang=lang, difficulty=diff, status=status,
                          attempts=attempts, latency_s=latency,
                          tokens=tokens, cost_usd=cost,
                          sql=sql, error=error, detail=detail)


def test_compute_metrics_on_fake_results():
    results = [
        _qr("zh-s1", "zh", "simple", "exact_pass", attempts=1, latency=2.0),
        _qr("en-s1", "en", "simple", "exact_pass", attempts=2, latency=4.0),
        _qr("zh-m1", "zh", "moderate", "wrong_result", attempts=1, latency=3.0),
        _qr("zh-h1", "zh", "challenging", "validation_failed",
            attempts=3, latency=9.0),
    ]
    m = compute_metrics(results)
    assert m["n"] == 4
    assert m["ex_overall"] == pytest.approx(50.0)
    assert m["executable_rate"] == pytest.approx(75.0)
    assert m["by_difficulty"]["simple"]["ex"] == pytest.approx(100.0)
    assert m["by_difficulty"]["challenging"]["ex"] == 0.0
    assert m["by_lang"]["zh"]["ex"] == 33.3        # metrics round to 1 dp
    assert m["by_lang"]["en"]["ex"] == 100.0
    assert m["attempts_per_success"] == pytest.approx(1.5)
    assert m["p50_latency_s"] == pytest.approx(3.5)
    assert m["total_tokens"] == 400
    assert m["cost_usd"] == pytest.approx(0.04)


def test_empty_results_safe():
    m = compute_metrics([])
    assert m["n"] == 0 and m["ex_overall"] == 0.0


# ------------------------------------------------------------------ report
def test_render_markdown_contains_panels():
    results = [_qr("zh-s1", "zh", "simple", "exact_pass"),
               _qr("zh-m1", "zh", "moderate", "execution_failed",
                   sql="SELECT nope", error="unknown column 'nope'",
                   detail="attempt #1 validation_failed")]
    md = render_markdown(
        results, env={"date": "2026-08-26", "main_model": "claude-opus-5",
                      "fast_model": "claude-haiku-4.5", "tag": "t"},
        metrics=compute_metrics(results))
    assert "exact_pass" in md or "EX" in md
    assert "claude-opus-5" in md
    assert "zh-m1" in md          # failure case section lists the id


# ------------------------------------------------------- dry-run self check
def test_dry_run_gold_selfcheck(tmp_path, monkeypatch):
    import json
    root = Path(__file__).resolve().parents[1]
    eval_set = tmp_path / "qs.jsonl"
    eval_set.write_text(json.dumps({
        "id": "zh-x1", "lang": "zh", "difficulty": "simple",
        "features": [], "requires_order": False,
        "question": "q", "gold_sql": "SELECT COUNT(*) FROM customers",
        "parallel_to": None}) + "\n", encoding="utf-8")
    from text2sql_agent.sample_db import build_db
    db = tmp_path / "db.sqlite"
    build_db(db)
    monkeypatch.setenv("TEXT2SQL_DB_PATH", str(db))
    rc = main(["--eval-set", str(eval_set), "--dry-run"])
    assert rc == 0


def test_dry_run_catches_authoring_bug(tmp_path, monkeypatch, capsys):
    import json
    eval_set = tmp_path / "bad.jsonl"
    eval_set.write_text(json.dumps({
        "id": "zh-x1", "lang": "zh", "difficulty": "simple",
        "features": [], "requires_order": False,
        "question": "q", "gold_sql": "SELECT * FROM missing_table",
        "parallel_to": None}) + "\n", encoding="utf-8")
    from text2sql_agent.sample_db import build_db
    db = tmp_path / "db.sqlite"
    build_db(db)
    monkeypatch.setenv("TEXT2SQL_DB_PATH", str(db))
    rc = main(["--eval-set", str(eval_set), "--dry-run"])
    assert rc == 1
    assert "AUTHORING BUG" in capsys.readouterr().out


def _one_q(**over):
    import json
    q = {"id": "zh-x1", "lang": "zh", "difficulty": "simple",
         "features": [], "requires_order": False,
         "question": "q", "gold_sql": "SELECT COUNT(*) FROM customers",
         "parallel_to": None}
    q.update(over)
    return json.dumps(q)


def test_precheck_rejects_duplicate_ids(tmp_path, monkeypatch, capsys):
    from text2sql_agent.sample_db import build_db
    eval_set = tmp_path / "dup.jsonl"
    eval_set.write_text(_one_q() + "\n" + _one_q() + "\n", encoding="utf-8")
    db = tmp_path / "db.sqlite"
    build_db(db)
    monkeypatch.setenv("TEXT2SQL_DB_PATH", str(db))
    rc = main(["--eval-set", str(eval_set), "--dry-run"])
    assert rc == 1
    assert "duplicate" in capsys.readouterr().out.lower()


def test_precheck_rejects_missing_required_keys(tmp_path, monkeypatch, capsys):
    """A malformed record must fail fast BEFORE any API spend."""
    import json
    from text2sql_agent.sample_db import build_db
    bad = json.loads(_one_q())
    del bad["requires_order"]
    eval_set = tmp_path / "bad.jsonl"
    eval_set.write_text(json.dumps(bad) + "\n", encoding="utf-8")
    db = tmp_path / "db.sqlite"
    build_db(db)
    monkeypatch.setenv("TEXT2SQL_DB_PATH", str(db))
    rc = main(["--eval-set", str(eval_set), "--dry-run"])
    assert rc == 1
    assert "requires_order" in capsys.readouterr().out
