"""CLI tests: argparse handlers driven directly with capsys + fakes."""

import dataclasses
import json

import pytest

from text2sql_agent.cli import main
from text2sql_agent.pipeline import AttemptRecord, PipelineResult


def _ok_result():
    return PipelineResult(
        status="success", question="q", answer="共有 200 位客户。",
        sql="SELECT COUNT(*) FROM customers LIMIT 200",
        columns=["COUNT(*)"], rows=[(200,)], truncated=False,
        attempts=[AttemptRecord(1, "SELECT COUNT(*) FROM customers", "success")],
        total_attempts=1, elapsed_s=1.234,
        assumptions=[], confidence="high",
        usage_snapshot={"calls": 1, "cost_usd": 0.0123},
    )


class FakePipeline:
    last_instance = None

    def __init__(self, config):
        self.config = config
        self.ran_with = None
        self.ran_kwargs = None
        FakePipeline.last_instance = self

    def run(self, question, *, execute=True):
        self.ran_with = question
        self.ran_kwargs = {"execute": execute}
        return _ok_result()


class ExplodingPipeline(FakePipeline):
    def run(self, question, *, execute=True):
        raise RuntimeError("boom")


@pytest.fixture(autouse=True)
def fake_api_key(monkeypatch):
    monkeypatch.setattr("text2sql_agent.cli.has_provider_key",
                        lambda provider: True)


@pytest.fixture()
def fake_pipeline(monkeypatch):
    monkeypatch.setattr("text2sql_agent.cli.Text2SQLPipeline", FakePipeline)
    return FakePipeline


# --------------------------------------------------------------------- ask
def test_ask_prints_answer_and_sql(fake_pipeline, capsys):
    rc = main(["ask", "有多少位客户？"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "共有 200 位客户。" in out
    assert "SELECT COUNT(*) FROM customers" in out
    assert FakePipeline.last_instance.ran_with == "有多少位客户？"


def test_ask_json_serializable(fake_pipeline, capsys):
    rc = main(["ask", "q", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "success"
    assert payload["total_attempts"] == 1


def test_ask_no_execute_flag_passed_through(fake_pipeline):
    main(["ask", "q", "--no-execute"])
    assert FakePipeline.last_instance.ran_kwargs == {"execute": False}


def test_pipeline_exception_stderr_exit_1(monkeypatch, capsys):
    monkeypatch.setattr("text2sql_agent.cli.Text2SQLPipeline", ExplodingPipeline)
    rc = main(["ask", "q"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "boom" in err


# ---------------------------------------------------------------- init-db
def test_init_db_creates_file(tmp_path, monkeypatch, capsys):
    out = tmp_path / "new.db"
    rc = main(["init-db", "--out", str(out)])
    assert rc == 0 and out.is_file()


def test_init_db_refuses_overwrite_without_force(tmp_path, monkeypatch, capsys):
    existing = tmp_path / "ecommerce.db"
    existing.write_bytes(b"x")
    rc = main(["init-db", "--out", str(existing)])
    assert rc != 0
    assert "force" in capsys.readouterr().err.lower()
    assert existing.read_bytes() == b"x"          # untouched


def test_init_db_force_overwrites(tmp_path):
    p = tmp_path / "ecommerce.db"
    p.write_bytes(b"x")
    assert main(["init-db", "--out", str(p), "--force"]) == 0
    assert p.stat().st_size > 1000                # real db content now


# ------------------------------------------------------------------- eval
def test_eval_delegates_to_eval_runner(fake_pipeline, monkeypatch, capsys):
    calls = {}

    def fake_eval_main(argv):
        calls["argv"] = argv
        return 0

    import sys, types
    mod = types.ModuleType("eval.run_eval")
    mod.main = fake_eval_main
    pkg = types.ModuleType("eval")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "eval", pkg)
    monkeypatch.setitem(sys.modules, "eval.run_eval", mod)

    rc = main(["eval", "--tag", "demo", "--limit", "5"])
    assert rc == 0
    assert calls["argv"] == ["--tag", "demo", "--limit", "5"]


def test_eval_pace_passthrough(fake_pipeline, monkeypatch, capsys):
    calls = {}

    def fake_eval_main(argv):
        calls["argv"] = argv
        return 0

    import sys, types
    mod = types.ModuleType("eval.run_eval")
    mod.main = fake_eval_main
    pkg = types.ModuleType("eval")
    pkg.__path__ = []
    monkeypatch.setitem(sys.modules, "eval", pkg)
    monkeypatch.setitem(sys.modules, "eval.run_eval", mod)

    rc = main(["eval", "--pace-s", "10"])
    assert rc == 0
    assert calls["argv"] == ["--pace-s", "10.0"]
