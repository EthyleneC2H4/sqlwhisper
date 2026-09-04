"""Eval comparison primitives + report math, driven by fakes."""

from pathlib import Path
from types import SimpleNamespace

import pytest

import eval.run_eval as eval_runner
from eval.run_eval import (QuestionResult, canonical_cell, compute_metrics,
                           main, render_markdown, rows_equal)
from text2sql_agent.config import AgentConfig
from text2sql_agent.llm import QuotaExhaustedError
from text2sql_agent.sample_db import build_db


# ------------------------------------------------------------ cell compare
def test_canonical_cell_float_normalization():
    assert canonical_cell(1.0) == canonical_cell(1.00)
    assert canonical_cell(1.0) == canonical_cell(1)
    assert canonical_cell(0.1 + 0.2) == canonical_cell(0.3)
    assert canonical_cell(95.65)[0] == "numeric"


def test_canonical_cell_types():
    assert canonical_cell(None)[0] == "null"
    assert canonical_cell("  Beijing ")[0] == "text"
    assert canonical_cell(5)[0] == "numeric"
    assert canonical_cell(True) == canonical_cell(1)      # sqlite bools are ints
    assert canonical_cell(None) != canonical_cell("NULL")
    assert canonical_cell(1) != canonical_cell("1")
    assert canonical_cell("  Beijing ") != canonical_cell("Beijing")
    assert all(isinstance(hash(canonical_cell(value)), int)
               for value in (None, 1, 1.5, "value"))


def test_rows_equal_canonicalizes_non_finite_floats_without_raising():
    values = [(float("inf"),), (float("-inf"),), (float("nan"),)]

    assert canonical_cell(float("inf")) == ("numeric", "inf")
    assert canonical_cell(float("-inf")) == ("numeric", "-inf")
    assert canonical_cell(float("nan")) == ("numeric", "nan")
    assert all(isinstance(hash(canonical_cell(value[0])), int) for value in values)
    assert rows_equal(values, values, requires_order=True)
    assert not rows_equal(values, values[::-1], requires_order=True)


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


def test_eval_forces_learning_off_and_preserves_store(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    build_db(db)
    learnings = tmp_path / "learnings.jsonl"
    original_learning = '{"question":"historical","sql":"SELECT 1","ok":true}\n'
    learnings.write_text(original_learning, encoding="utf-8")
    config = AgentConfig(
        db_path=db,
        catalog_path=Path(__file__).resolve().parents[1] / "data" / "catalog.json",
        learnings_path=learnings,
        enable_learning=True,
    )
    eval_set = tmp_path / "qs.jsonl"
    eval_set.write_text(_one_q() + "\n", encoding="utf-8")
    out_path = tmp_path / "report.md"

    class FakePipeline:
        seen_config = None

        def __init__(self, received_config):
            type(self).seen_config = received_config
            assert received_config.enable_learning is False

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            return SimpleNamespace(
                status="success", rows=[(200,)], attempts=[],
                total_attempts=1, sql="SELECT COUNT(*) FROM customers",
            )

    monkeypatch.setattr(eval_runner.AgentConfig, "load",
                        classmethod(lambda cls: config))
    monkeypatch.setattr(eval_runner, "has_provider_key", lambda provider: True)
    monkeypatch.setattr(eval_runner, "Text2SQLPipeline", FakePipeline)

    rc = main(["--eval-set", str(eval_set), "--out", str(out_path)])

    assert rc == 0
    assert FakePipeline.seen_config is not config
    assert config.enable_learning is True
    assert learnings.read_text(encoding="utf-8") == original_learning


def _install_quota_limited_eval(tmp_path, monkeypatch, *, questions=2):
    db = tmp_path / "db.sqlite"
    build_db(db)
    config = AgentConfig(
        db_path=db,
        catalog_path=Path(__file__).resolve().parents[1] / "data" / "catalog.json",
    )
    eval_set = tmp_path / "quota-qs.jsonl"
    eval_set.write_text(
        "\n".join(_one_q(id=f"zh-x{i}") for i in range(1, questions + 1)) + "\n",
        encoding="utf-8",
    )

    class QuotaLimitedPipeline:
        calls = 0

        def __init__(self, received_config):
            assert received_config.enable_learning is False

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            type(self).calls += 1
            raise QuotaExhaustedError("daily free quota exhausted")

    monkeypatch.setattr(eval_runner.AgentConfig, "load",
                        classmethod(lambda cls: config))
    monkeypatch.setattr(eval_runner, "has_provider_key", lambda provider: True)
    monkeypatch.setattr(eval_runner, "Text2SQLPipeline", QuotaLimitedPipeline)
    return eval_set, QuotaLimitedPipeline


def test_eval_quota_exhaustion_stops_and_preserves_custom_artifacts(
        tmp_path, monkeypatch, capsys):
    eval_set, fake_pipeline = _install_quota_limited_eval(tmp_path, monkeypatch)
    out_path = tmp_path / "reports" / "existing.md"
    results_path = out_path.parent / "results.jsonl"
    out_path.parent.mkdir()
    out_path.write_text("previous report\n", encoding="utf-8")
    results_path.write_text("previous results\n", encoding="utf-8")

    rc = main(["--eval-set", str(eval_set), "--out", str(out_path)])

    assert rc == 2
    assert fake_pipeline.calls == 1
    assert out_path.read_text(encoding="utf-8") == "previous report\n"
    assert results_path.read_text(encoding="utf-8") == "previous results\n"
    assert "quota" in capsys.readouterr().err.lower()


def test_eval_quota_exhaustion_does_not_create_default_artifacts(
        tmp_path, monkeypatch):
    eval_set, fake_pipeline = _install_quota_limited_eval(tmp_path, monkeypatch)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    rc = main(["--eval-set", str(eval_set)])

    assert rc == 2
    assert fake_pipeline.calls == 1
    assert not (tmp_path / "eval" / "EVALUATION.md").exists()
    assert not (tmp_path / "eval" / "results.jsonl").exists()
