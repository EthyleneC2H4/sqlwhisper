"""Run artifact behavior for reliable, resumable evaluation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import eval.run_eval as eval_runner
import pytest
from eval.artifacts import freeze_few_shot, sanitized_config
from eval.run_eval import main
from text2sql_agent.config import AgentConfig
from text2sql_agent.context import ContextService, resolve_context
from text2sql_agent.llm import QuotaExhaustedError
from text2sql_agent.sample_db import build_db


def _question(qid: str) -> dict:
    return {
        "id": qid,
        "scenario_id": "count-customers",
        "lang": "en",
        "difficulty": "simple",
        "features": ["aggregation"],
        "requires_order": False,
        "question": "How many customers are there?",
        "gold_sql": "SELECT COUNT(*) FROM customers",
        "parallel_to": None,
    }


def _write_eval_set(path: Path, count: int = 1) -> None:
    path.write_text(
        "".join(json.dumps(_question(f"en-x{i}")) + "\n" for i in range(1, count + 1)),
        encoding="utf-8",
    )


def _config(tmp_path: Path) -> AgentConfig:
    db = tmp_path / "db.sqlite"
    build_db(db)
    return AgentConfig(
        db_path=db,
        catalog_path=Path(__file__).resolve().parents[1] / "data" / "catalog.json",
    )


def _success_run(*, raw_sql: str = "SELECT COUNT(*) FROM customers"):
    return SimpleNamespace(
        status="success",
        rows=[(200,)],
        attempts=[SimpleNamespace(index=1, outcome="success", sql=raw_sql, detail="")],
        total_attempts=1,
        sql=raw_sql,
        raw_sql=raw_sql,
        mode="workflow",
        run_id="runner-id",
        stop_reason="finished",
        trace=[
            {"event": "context", "tables": ["customers"], "sources": []},
            {"event": "model", "usage": {"total_tokens": 7}, "elapsed_ms": 2},
            {"event": "tool", "tool": "submit_sql", "outcome": "success",
             "arguments": {"sql": raw_sql}},
        ],
        limit_applied=False,
    )


def _install_config(monkeypatch, config: AgentConfig) -> None:
    monkeypatch.setattr(eval_runner.AgentConfig, "load", classmethod(lambda cls: config))
    monkeypatch.setattr(eval_runner, "has_provider_key", lambda provider: True)


def test_success_creates_unique_run_directory_and_comparison(tmp_path, monkeypatch):
    monkeypatch.setattr(eval_runner, '_git_revision', lambda root: 'a' * 40)
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    class FakePipeline:
        def __init__(self, received):
            self.config = received

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": None}

        def run(self, question):
            return _success_run()

    monkeypatch.setattr(eval_runner, "Text2SQLPipeline", FakePipeline)

    assert main(["--eval-set", str(eval_set)]) == 0
    assert main(["--eval-set", str(eval_set)]) == 0

    run_dirs = sorted((tmp_path / "eval" / "runs").iterdir())
    assert len(run_dirs) == 2
    assert run_dirs[0].name != run_dirs[1].name
    record = json.loads((run_dirs[0] / "results.jsonl").read_text().splitlines()[0])
    metadata = json.loads((run_dirs[0] / "metadata.json").read_text())
    comparison = json.loads((run_dirs[0] / "comparison.json").read_text())
    assert record["run_id"] == run_dirs[0].name
    assert record["mode"] == "workflow"
    assert record["row_index"] == 1
    assert record["schema_recall"] == 1.0
    assert record["calls"] == 1
    assert record["tokens"] == 7
    assert metadata["status"] == "completed"
    assert metadata["git_revision"] == 'a' * 40
    assert metadata["input_sha256"]
    assert metadata["config"]["enable_learning"] is False
    assert metadata["config"]["max_gen_tokens"] == config.max_gen_tokens
    assert comparison["modes"]["workflow"]["ex_overall"] == 100.0


def test_quota_interrupt_keeps_incremental_run_and_old_explicit_output(
        tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set, count=2)
    _install_config(monkeypatch, config)
    out = tmp_path / "published" / "report.md"
    out.parent.mkdir()
    out.write_text("old report\n", encoding="utf-8")
    (out.parent / "results.jsonl").write_text("old results\n", encoding="utf-8")

    class InterruptingPipeline:
        calls = 0

        def __init__(self, received):
            self.config = received

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": None}

        def run(self, question):
            type(self).calls += 1
            if self.calls == 2:
                raise QuotaExhaustedError("quota")
            return _success_run()

    monkeypatch.setattr(eval_runner, "Text2SQLPipeline", InterruptingPipeline)

    assert main(["--eval-set", str(eval_set), "--out", str(out)]) == 2

    assert out.read_text(encoding="utf-8") == "old report\n"
    assert (out.parent / "results.jsonl").read_text(encoding="utf-8") == "old results\n"
    run_dir = next((out.parent / "runs").iterdir())
    records = (run_dir / "results.jsonl").read_text().splitlines()
    metadata = json.loads((run_dir / "metadata.json").read_text())
    assert len(records) == 1
    assert metadata["status"] == "interrupted"
    assert metadata["stop_reason"] == "quota_exhausted"
    assert metadata["rows_completed"] == 1
    assert metadata["current_question_id"] == "en-x2"


def test_multiple_modes_have_distinct_records_and_metrics(tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    class FakeRunner:
        def __init__(self, mode):
            self.mode = mode

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            sql = "SELECT COUNT(*) FROM customers" if self.mode == "workflow" else "SELECT 1"
            result = _success_run(raw_sql=sql)
            result.mode = self.mode
            return result

    monkeypatch.setattr(eval_runner, "_make_runner", lambda cfg, mode: FakeRunner(mode))

    assert main(["--eval-set", str(eval_set), "--modes", "workflow,agent"]) == 0

    run_dir = next((tmp_path / "eval" / "runs").iterdir())
    records = [json.loads(line) for line in (run_dir / "results.jsonl").read_text().splitlines()]
    comparison = json.loads((run_dir / "comparison.json").read_text())
    assert [(r["row_index"], r["mode"], r["status"]) for r in records] == [
        (1, "workflow", "exact_pass"),
        (2, "agent", "wrong_result"),
    ]
    assert comparison["modes"]["workflow"]["ex_overall"] == 100.0
    assert comparison["modes"]["agent"]["ex_overall"] == 0.0
    assert comparison["per_question"][0]["statuses"] == {
        "workflow": "exact_pass", "agent": "wrong_result",
    }


def test_memory_is_disabled_unless_snapshot_is_explicit(tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    snapshot = tmp_path / "approved.jsonl"
    snapshot_bytes = b'{"approved":true}\n'
    snapshot.write_bytes(snapshot_bytes)
    glossary = tmp_path / "glossary.md"
    glossary.write_text("customer: buyer\n", encoding="utf-8")
    config = config.model_copy(update={"glossary_path": glossary})
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)
    seen = []

    class FakeRunner:
        def __init__(self, received):
            seen.append(received)

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            return _success_run()

    monkeypatch.setattr(eval_runner, "_make_runner", lambda cfg, mode: FakeRunner(cfg))

    assert main(["--eval-set", str(eval_set)]) == 0
    assert main([
        "--eval-set", str(eval_set), "--memory-snapshot", str(snapshot),
    ]) == 0

    assert seen[0].enable_learning is False
    assert getattr(seen[0], "memory_snapshot", None) is None
    frozen_snapshot = getattr(seen[1], "memory_snapshot", None)
    assert frozen_snapshot != snapshot
    assert frozen_snapshot.parent.parent.name == "runs"
    assert frozen_snapshot.read_bytes() == snapshot_bytes

    run_dirs = sorted((tmp_path / "eval" / "runs").iterdir())
    snapshot_run = next(
        path for path in run_dirs
        if json.loads((path / "metadata.json").read_text())["input_hashes"]
           ["memory_snapshot"] is not None
    )
    metadata = json.loads((snapshot_run / "metadata.json").read_text())
    hashes = metadata["input_hashes"]
    assert hashes["database"]["sha256"] == hashlib.sha256(config.db_path.read_bytes()).hexdigest()
    assert hashes["glossary"]["sha256"] == hashlib.sha256(glossary.read_bytes()).hexdigest()
    assert hashes["memory_snapshot"]["sha256"] == hashlib.sha256(snapshot_bytes).hexdigest()


def test_missing_database_from_context_is_not_auto_created(tmp_path, monkeypatch, capsys):
    missing_db = tmp_path / "missing-chinook.db"
    manifest = tmp_path / "context.json"
    manifest.write_text(json.dumps({
        "database_id": "chinook",
        "db_path": missing_db.name,
    }), encoding="utf-8")
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, AgentConfig())

    rc = main([
        "--context", str(manifest), "--eval-set", str(eval_set), "--dry-run",
    ])

    assert rc == 1
    assert not missing_db.exists()
    assert "does not exist" in capsys.readouterr().err


def test_unknown_mode_is_rejected_before_runner_or_artifacts(tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)
    calls = []

    def make_runner(config, mode):
        calls.append(mode)
        return SimpleNamespace()

    monkeypatch.setattr(eval_runner, "_make_runner", make_runner)

    assert main(["--eval-set", str(eval_set), "--modes", "workflow,bogus"]) == 1
    assert calls == []
    assert not (tmp_path / "eval" / "runs").exists()


def test_runner_initialization_error_finalizes_interrupted_metadata(
        tmp_path, monkeypatch, capsys):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    def unavailable_runner(config, mode):
        raise RuntimeError("optional runtime is unavailable")

    monkeypatch.setattr(eval_runner, "_make_runner", unavailable_runner)

    assert main(["--eval-set", str(eval_set), "--modes", "agent"]) == 1

    run_dir = next((tmp_path / "eval" / "runs").iterdir())
    metadata = json.loads((run_dir / "metadata.json").read_text())
    assert metadata["status"] == "interrupted"
    assert metadata["stop_reason"] == "runner_initialization_failed"
    assert metadata["rows_completed"] == 0
    assert metadata["current_mode"] == "agent"
    assert "optional runtime is unavailable" in metadata["error"]
    assert "optional runtime is unavailable" in capsys.readouterr().err


def test_sanitized_config_removes_url_credentials_but_keeps_routing_values():
    config = AgentConfig(
        provider="opencode",
        opencode_base_url=(
            "https://fake-user:fake-password@gateway.example.test:8443/v1/models"
            "?api_key=fake-api-key&auth=fake-auth&region=cn&hockey=keep"
        ),
        main_model="route-model",
    )

    sanitized = sanitized_config(config)
    serialized = json.dumps(sanitized)

    assert "fake-user" not in serialized
    assert "fake-password" not in serialized
    assert "fake-api-key" not in serialized
    assert "fake-auth" not in serialized
    assert sanitized["provider"] == "opencode"
    assert sanitized["main_model"] == "route-model"
    assert sanitized["opencode_base_url"].startswith(
        "https://gateway.example.test:8443/v1/models?"
    )
    assert "region=cn" in sanitized["opencode_base_url"]
    assert "hockey=keep" in sanitized["opencode_base_url"]


def test_eval_freezes_seeds_and_filters_full_eval_scenarios_before_limit(
        tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    questions = [_question("en-one"), _question("en-two")]
    questions[0]["scenario_id"] = "scenario-in-limit"
    questions[1]["scenario_id"] = "scenario-outside-limit"
    eval_set.write_text(
        "".join(json.dumps(row) + "\n" for row in questions), encoding="utf-8",
    )
    seeds = tmp_path / "few-shot.jsonl"
    seed_rows = [
        {"scenario_id": "scenario-in-limit", "question": "same zh", "sql": "SELECT 1",
         "source": "seed"},
        {"scenario_id": "scenario-outside-limit", "question": "English paraphrase",
         "sql": "SELECT 2", "source": "seed"},
        {"scenario_id": "seed-only", "question": "kept", "sql": "SELECT 3",
         "source": "seed"},
    ]
    seeds.write_text(
        "".join(json.dumps(row) + "\n" for row in seed_rows), encoding="utf-8",
    )
    config = config.model_copy(update={"few_shot_path": seeds})
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)
    seen = []

    class FakeRunner:
        def __init__(self, received):
            seen.append(received)

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            return _success_run()

    monkeypatch.setattr(eval_runner, "_make_runner", lambda cfg, mode: FakeRunner(cfg))

    assert main(["--eval-set", str(eval_set), "--limit", "1"]) == 0

    frozen = seen[0].few_shot_path
    frozen_rows = [json.loads(line) for line in frozen.read_text().splitlines()]
    assert frozen != seeds
    assert frozen_rows == [seed_rows[2]]
    metadata = json.loads((frozen.parent / "metadata.json").read_text())
    assert metadata["few_shot_filter"] == {
        "source_rows": 3,
        "kept_rows": 1,
        "excluded_rows": 2,
        "excluded_scenario_ids": ["scenario-in-limit", "scenario-outside-limit"],
    }
    assert metadata["input_hashes"]["few_shot"]["path"] == str(frozen.resolve())
    assert metadata["input_hashes"]["few_shot_source"]["path"] == str(seeds.resolve())


def test_eval_never_reads_disabled_live_learning_file(tmp_path, monkeypatch):
    config = _config(tmp_path)
    live_learning = tmp_path / "live-learnings.jsonl"
    live_learning.write_text('{"private":"record"}\n', encoding="utf-8")
    config = config.model_copy(update={
        "enable_learning": True,
        "learnings_path": live_learning,
    })
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    original_open = Path.open

    def guarded_open(path, *args, **kwargs):
        if path == live_learning:
            raise AssertionError("evaluation read live learning")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded_open)

    class FakePipeline:
        def __init__(self, received):
            assert received.enable_learning is False

        def _ensure_client(self):
            return None

        def _usage_snapshot(self):
            return {"total_tokens": 0, "cost_usd": 0.0}

        def run(self, question):
            return _success_run()

    monkeypatch.setattr(eval_runner, "Text2SQLPipeline", FakePipeline)

    assert main(["--eval-set", str(eval_set)]) == 0
    run_dir = next((tmp_path / "eval" / "runs").iterdir())
    metadata = json.loads((run_dir / "metadata.json").read_text())
    assert metadata["input_hashes"]["learnings"] is None


def test_dry_run_validates_without_provider_or_run_artifacts(tmp_path, monkeypatch):
    config = _config(tmp_path)
    eval_set = tmp_path / "questions.jsonl"
    _write_eval_set(eval_set)
    _install_config(monkeypatch, config)
    monkeypatch.setattr(eval_runner, "ROOT", tmp_path)

    def provider_check_would_be_a_bug(provider):
        raise AssertionError("dry-run checked provider credentials")

    monkeypatch.setattr(eval_runner, "has_provider_key", provider_check_would_be_a_bug)

    assert main(["--eval-set", str(eval_set), "--dry-run"]) == 0
    assert not (tmp_path / "eval" / "runs").exists()


def test_context_reresolution_uses_frozen_filtered_seed_snapshot(tmp_path):
    db = tmp_path / "db.sqlite"
    build_db(db)
    seeds = tmp_path / "few-shot.jsonl"
    seeds.write_text(
        json.dumps({"scenario_id": "eval-overlap", "question": "overlap",
                    "sql": "SELECT 1", "source": "seed"}) + "\n"
        + json.dumps({"scenario_id": "seed-only", "question": "kept",
                      "sql": "SELECT 2", "source": "seed"}) + "\n",
        encoding="utf-8",
    )
    manifest = tmp_path / "context.json"
    manifest.write_text(json.dumps({
        "database_id": "test",
        "db_path": db.name,
        "few_shot_path": seeds.name,
    }), encoding="utf-8")
    config = resolve_context(AgentConfig(context_path=manifest))
    run_dir = tmp_path / "run"
    run_dir.mkdir()

    frozen_config, _, _ = freeze_few_shot(config, run_dir, {"eval-overlap"})
    service = ContextService(frozen_config)
    examples = service.build_retriever()._examples

    assert service.config.few_shot_path == seeds
    assert frozen_config.few_shot_snapshot == run_dir / "few_shot.jsonl"
    assert [(example.question, example.sql) for example in examples] == [
        ("kept", "SELECT 2"),
    ]


def test_freeze_few_shot_rejects_oversized_or_malformed_sources(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    oversized = tmp_path / "oversized.jsonl"
    oversized.write_bytes(b"x" * (1024 * 1024 + 1))

    with pytest.raises(ValueError, match="exceeds"):
        freeze_few_shot(
            AgentConfig(few_shot_path=oversized), run_dir, set(),
        )

    malformed = tmp_path / "malformed.jsonl"
    malformed.write_text('{"question":"missing close"\n', encoding="utf-8")
    with pytest.raises(ValueError, match="invalid few-shot JSON.*line 1"):
        freeze_few_shot(
            AgentConfig(few_shot_path=malformed), run_dir, set(),
        )
