import json

from text2sql_agent.learnings import LearningStore


def test_record_success_and_read_back(tmp_path):
    store = LearningStore(tmp_path / "nested" / "learnings.jsonl")
    store.record_success("有多少VIP客户？", "SELECT COUNT(*) FROM customers WHERE segment='vip'")
    exs = store.success_examples()
    assert len(exs) == 1
    assert exs[0].source == "learned"
    assert "segment = 'vip'" in exs[0].sql.replace(" ", " ") or "segment='vip'" in exs[0].sql


def test_failures_not_returned_as_examples(tmp_path):
    store = LearningStore(tmp_path / "l.jsonl")
    store.record_failure("坏问题", None, "validation_error")
    store.record_failure("另一个", "SELECT typo FROM x", "execution_error")
    assert store.success_examples() == []
    lines = [json.loads(l) for l in (tmp_path / "l.jsonl").read_text().splitlines()]
    assert len(lines) == 2 and all(r["ok"] is False for r in lines)
    assert lines[0]["error_category"] == "validation_error"


def test_corrupt_lines_tolerated(tmp_path):
    p = tmp_path / "l.jsonl"
    p.write_text('{"question":"q1","sql":"SELECT 1","ok":true}\nnot json at all\n', encoding="utf-8")
    store = LearningStore(p)
    assert len(store.success_examples()) == 1


def test_limit_most_recent_first(tmp_path):
    store = LearningStore(tmp_path / "l.jsonl")
    for i in range(10):
        store.record_success(f"问题 {i}", f"SELECT {i}")
    exs = store.success_examples(limit=3)
    assert len(exs) == 3
    # most recent first
    assert exs[0].sql == "SELECT 9"
