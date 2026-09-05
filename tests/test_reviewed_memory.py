import json
import sqlite3
import time

import pytest

from text2sql_agent.learnings import LearningStore
from text2sql_agent.schema import SchemaIntrospector


def catalog(tmp_path):
    p = tmp_path / 'db.sqlite'
    with sqlite3.connect(p) as c:
        c.execute('CREATE TABLE customers (id INTEGER)')
    return SchemaIntrospector(p).introspect()


def test_only_explicitly_reviewed_matching_memory_is_retrievable(tmp_path):
    cat = catalog(tmp_path)
    store = LearningStore(tmp_path / 'memory.jsonl', database_id='test',
                          schema_fingerprint=cat.schema_fingerprint())
    record_id = store.record_success('customer count', 'SELECT COUNT(*) FROM customers')
    assert store.success_examples() == []
    store.review(record_id, 'approved', cat)
    assert store.success_examples()[0].sql == 'SELECT COUNT(*) FROM customers'
    assert LearningStore(store.path, database_id='different',
                         schema_fingerprint=cat.schema_fingerprint()).success_examples() == []
    assert LearningStore(store.path, database_id='test', schema_fingerprint='changed').success_examples() == []
    store.review(record_id, 'rejected', cat)
    assert store.success_examples() == []


def test_legacy_corrupt_or_forged_memory_does_not_enter_retrieval(tmp_path):
    cat = catalog(tmp_path)
    p = tmp_path / 'memory.jsonl'
    p.write_text('\n'.join(['not json', '[]', json.dumps({'question':'q', 'sql':'SELECT 1', 'ok':True})]))
    store = LearningStore(p, database_id='test', schema_fingerprint=cat.schema_fingerprint())
    assert store.success_examples() == []
    assert len(store.all_records()) == 1
    assert store.all_records()[0]['review_status'] == 'unverified'


def test_claimed_approval_and_legacy_unbound_review_event_are_unverified(tmp_path):
    cat = catalog(tmp_path)
    p = tmp_path / 'memory.jsonl'
    base = {'id':'record-1', 'question':'q', 'sql':'SELECT 1', 'ok':True,
            'database_id':'test', 'schema_fingerprint':cat.schema_fingerprint(),
            'source':'learned', 'review_status':'approved'}
    event = {'event':'review', 'record_id':'record-1',
             'review_status':'approved', 'ts':123}
    p.write_text('\n'.join((json.dumps(base), json.dumps(event))), encoding='utf-8')
    store = LearningStore(p, database_id='test',
                          schema_fingerprint=cat.schema_fingerprint())
    assert store.all_records()[0]['review_status'] == 'unverified'
    assert store.success_examples() == []


def test_editing_reviewed_content_invalidates_approval_digest(tmp_path):
    cat = catalog(tmp_path)
    p = tmp_path / 'memory.jsonl'
    store = LearningStore(p, database_id='test',
                          schema_fingerprint=cat.schema_fingerprint())
    record_id = store.record_success('count', 'SELECT COUNT(*) FROM customers')
    store.review(record_id, 'approved', cat)
    lines = [json.loads(line) for line in p.read_text().splitlines()]
    assert isinstance(lines[1].get('record_digest'), str)
    lines[0]['sql'] = 'SELECT id FROM customers'
    p.write_text('\n'.join(json.dumps(line) for line in lines), encoding='utf-8')
    assert store.all_records()[0]['review_status'] == 'unverified'
    assert store.success_examples() == []


def test_approval_revalidates_sql_and_requires_current_scope(tmp_path):
    cat = catalog(tmp_path)
    store = LearningStore(tmp_path / 'memory.jsonl', database_id='test',
                          schema_fingerprint=cat.schema_fingerprint())
    bad_id = store.record_success('bad', 'DELETE FROM customers')
    with pytest.raises(ValueError):
        store.review(bad_id, 'approved', cat)
    assert store.success_examples() == []
    with pytest.raises(ValueError):
        store.review('missing', 'approved', cat)


def test_live_and_snapshot_memory_are_never_written_by_disabled_learning(tmp_path):
    from text2sql_agent.config import AgentConfig
    from text2sql_agent.context import ContextService
    cat = catalog(tmp_path)
    store = LearningStore(tmp_path / 'memory.jsonl', database_id='test',
                          schema_fingerprint=cat.schema_fingerprint())
    rid = store.record_success('count customers', 'SELECT COUNT(*) FROM customers')
    store.review(rid, 'approved', cat)
    before = store.path.read_bytes()
    cfg = AgentConfig(db_path=cat.db_path, database_id='test', catalog_path=None,
                      few_shot_path=None, glossary_path=None, enable_learning=False,
                      memory_snapshot=store.path)
    context = ContextService(cfg)
    assert context.search('customer count')['examples'][0]['source'] == 'learned'
    assert store.path.read_bytes() == before


def test_memory_reads_have_explicit_limits_and_deadlines(tmp_path):
    p = tmp_path / 'memory.jsonl'
    p.write_text('\n'.join(json.dumps({'question':f'q{i}', 'sql':'SELECT 1', 'ok':True})
                           for i in range(3)), encoding='utf-8')
    with pytest.raises(ValueError, match='record limit'):
        LearningStore(p, max_records=2).all_records()
    with pytest.raises(ValueError, match='byte limit'):
        LearningStore(p, max_bytes=10).all_records()
    with pytest.raises(TimeoutError, match='deadline'):
        LearningStore(p).all_records(deadline=time.monotonic() - 1)
