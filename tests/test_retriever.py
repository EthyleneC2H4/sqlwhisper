import time

import pytest

from text2sql_agent.linking import tokenize
from text2sql_agent.retriever import BM25Index, Example, FewShotRetriever


def test_bm25_ranks_matching_doc_first():
    idx = BM25Index()
    doc_a = idx.add(tokenize("apple banana apple cherry"))
    idx.add(tokenize("banana cherry"))
    hits = idx.search(tokenize("apple juice"), k=2)
    assert hits and hits[0][0] == doc_a


def test_bm25_empty_query_returns_nothing():
    idx = BM25Index()
    idx.add(tokenize("something here"))
    assert idx.search([], k=3) == []


def test_retrieve_prefers_topically_similar(tmp_path):
    f = tmp_path / "pool.jsonl"
    rows = [
        {"question": "客户的邮箱是什么格式", "sql": "SELECT email FROM customers LIMIT 5"},
        {"question": "每个月的销售额是多少", "sql": "SELECT 1"},
        {"question": "每个城市的库存总量", "sql": "SELECT 2"},
    ]
    f.write_text("\n".join(_dumps(r) for r in rows), encoding="utf-8")
    r = FewShotRetriever([f])
    top = r.retrieve("去年每个月的销售额是多少？", k=1)
    assert len(top) == 1
    assert top[0].sql == "SELECT 1"


def test_retrieve_dedupes_identical_questions(tmp_path):
    f = tmp_path / "pool.jsonl"
    rows = [
        {"question": "VIP 客户有多少", "sql": "SELECT 1"},
        {"question": "vip 客户 有多少", "sql": "SELECT 2"},   # same normalized
    ]
    f.write_text("\n".join(_dumps(r) for r in rows), encoding="utf-8")
    r = FewShotRetriever([f])
    assert len(r._examples) == 1                      # collapsed at load
    assert r.retrieve("VIP 客户有多少", k=5) == []      # never its own example


def test_unrelated_query_returns_empty(tmp_path):
    f = tmp_path / "pool.jsonl"
    f.write_text(_dumps({"question": "每个月销售额", "sql": "SELECT 1"}), encoding="utf-8")
    assert FewShotRetriever([f]).retrieve(" completely unrelated topic", k=3) == []


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        FewShotRetriever([tmp_path / "nope.jsonl"])


def test_few_shot_files_have_explicit_size_limit_and_deadline(tmp_path):
    path = tmp_path / 'pool.jsonl'
    path.write_bytes(b'x' * (1024 * 1024 + 1))
    with pytest.raises(ValueError, match='few-shot.*1048576'):
        FewShotRetriever([path])
    with pytest.raises(TimeoutError, match='deadline'):
        FewShotRetriever([path], deadline=time.monotonic() - 1)


def test_raw_learned_source_cannot_bypass_review(tmp_path):
    f1 = tmp_path / "seed.jsonl"
    f2 = tmp_path / "learned.jsonl"
    f1.write_text(_dumps({"question": "a 问题", "sql": "SELECT 1"}), encoding="utf-8")
    f2.write_text(_dumps({"question": "b 问题", "sql": "SELECT 2",
                          "source": "learned"}), encoding="utf-8")
    exs = FewShotRetriever([f1, f2]).retrieve("b 相关", k=5)
    assert exs == []


def test_learning_records_skip_unsuccessful_and_malformed_rows(tmp_path):
    seed = tmp_path / "seed.jsonl"
    learned = tmp_path / "learnings.jsonl"
    seed.write_text(_dumps({"question": "seed question", "sql": "SELECT 1"}), encoding="utf-8")
    learned.write_text("\n".join([
        _dumps({"question": "failed", "sql": "SELECT 2", "ok": False}),
        _dumps({"question": "missing sql", "sql": None, "ok": True}),
        _dumps(["not", "an", "object"]),
        _dumps({"question": 12, "sql": "SELECT 3", "ok": True}),
        _dumps({"question": "wrong sql", "sql": 3, "ok": True}),
        "{broken json",
        _dumps({"question": "valid learned", "sql": "SELECT 4", "ok": True}),
    ]), encoding="utf-8")

    examples = FewShotRetriever([seed, learned])._examples

    assert [(example.question, example.sql, example.source) for example in examples] == [
        ("seed question", "SELECT 1", "seed"),
    ]


def test_retriever_keeps_only_the_most_recent_500_successful_learnings(tmp_path):
    learned = tmp_path / "learnings.jsonl"
    learned.write_text("\n".join(
        _dumps({"question": f"question {i}", "sql": f"SELECT {i}", "ok": True})
        for i in range(501)
    ), encoding="utf-8")

    examples = FewShotRetriever([learned], approved_examples=[
        Example(f'question {i}', f'SELECT {i}', 'learned')
        for i in reversed(range(501))])._examples

    assert len(examples) == 500
    assert all(example.source == "learned" for example in examples)
    assert {example.question for example in examples} == {
        f"question {i}" for i in range(1, 501)
    }


def test_retriever_uses_newest_duplicate_learning_question(tmp_path):
    learned = tmp_path / "learnings.jsonl"
    learned.write_text("\n".join([
        _dumps({"question": "monthly sales", "sql": "SELECT old", "ok": True}),
        _dumps({"question": "monthly sales", "sql": "SELECT new", "ok": True}),
    ]), encoding="utf-8")

    examples = FewShotRetriever([learned], approved_examples=[
        Example('monthly sales', 'SELECT new', 'learned'),
        Example('monthly sales', 'SELECT old', 'learned')])._examples

    assert [(example.question, example.sql) for example in examples] == [
        ("monthly sales", "SELECT new"),
    ]


def test_curated_seed_keeps_priority_over_matching_learning_question(tmp_path):
    seed = tmp_path / "seed.jsonl"
    learned = tmp_path / "learnings.jsonl"
    seed.write_text(_dumps({"question": "monthly sales", "sql": "SELECT curated"}), encoding="utf-8")
    learned.write_text(_dumps({"question": "monthly sales", "sql": "SELECT learned", "ok": True}), encoding="utf-8")

    examples = FewShotRetriever([learned, seed])._examples

    assert [(example.question, example.sql, example.source) for example in examples] == [
        ("monthly sales", "SELECT curated", "seed"),
    ]


def _dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


def test_example_defaults():
    e = Example(question="q", sql="SELECT 1")
    assert e.source == "seed"
