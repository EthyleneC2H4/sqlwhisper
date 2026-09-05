import json
import sqlite3
import time
from pathlib import Path

import pytest

from text2sql_agent.config import AgentConfig
from text2sql_agent.schema import SchemaIntrospector


def tiny_db(path):
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE customers (id INTEGER PRIMARY KEY, city TEXT)')
        db.executemany('INSERT INTO customers VALUES (?, ?)', [(1, '北京'), (2, 'Berlin')])
    return path


def test_manifest_is_relative_and_does_not_inherit_demo_sidecars(tmp_path):
    from text2sql_agent.context import resolve_context
    manifest = tmp_path / 'context.json'
    manifest.write_text(json.dumps({'database_id': 'test', 'db_path': 'test.db'}))
    cfg = resolve_context(AgentConfig(), manifest)
    assert cfg.db_path == tmp_path / 'test.db'
    assert cfg.database_id == 'test'
    assert cfg.catalog_path is None and cfg.few_shot_path is None
    assert cfg.glossary_path is None


def test_custom_db_with_custom_id_clears_only_unchanged_demo_sidecars(tmp_path):
    from text2sql_agent.context import resolve_context
    custom_glossary = tmp_path / 'glossary.md'
    cfg = resolve_context(AgentConfig(
        db_path=tmp_path / 'custom.db', database_id='warehouse',
        glossary_path=custom_glossary,
    ))
    assert cfg.database_id == 'warehouse'
    assert cfg.catalog_path is None
    assert cfg.few_shot_path is None
    assert cfg.learnings_path is None
    assert cfg.glossary_path == custom_glossary
    synthesized = resolve_context(AgentConfig(db_path=tmp_path / 'other.db'))
    assert synthesized.database_id.startswith('sqlite-')


def test_manifest_rejects_typo_and_missing_database_id(tmp_path):
    from text2sql_agent.context import resolve_context
    p = tmp_path / 'context.json'
    for data in ({'db_path': 'x.db'}, {'database_id': 'x', 'db_path': 'x.db', 'glosary_path': 'x'}):
        p.write_text(json.dumps(data))
        with pytest.raises(ValueError):
            resolve_context(AgentConfig(), p)


def test_metadata_discovery_does_not_sample_data_by_default(tmp_path):
    cat = SchemaIntrospector(tiny_db(tmp_path / 'test.db')).introspect()
    assert cat.tables['customers'].row_count is None
    assert cat.tables['customers'].columns[1].samples == ()
    assert cat.tables['customers'].columns[1].distinct_count is None


def test_schema_fingerprint_tracks_structure_not_rows_or_location(tmp_path):
    a, b = tiny_db(tmp_path / 'a.db'), tiny_db(tmp_path / 'b.db')
    fingerprint = SchemaIntrospector(a).introspect().schema_fingerprint()
    with sqlite3.connect(b) as db:
        db.execute('INSERT INTO customers VALUES (3, "Tokyo")')
    assert SchemaIntrospector(b).introspect().schema_fingerprint() == fingerprint
    with sqlite3.connect(b) as db:
        db.execute('ALTER TABLE customers ADD COLUMN age INTEGER')
    assert SchemaIntrospector(b).introspect().schema_fingerprint() != fingerprint


def test_context_exposes_sources_and_budget_omissions(tmp_path):
    from text2sql_agent.context import ContextService
    cfg = AgentConfig(db_path=tiny_db(tmp_path / 'test.db'), catalog_path=None,
                      glossary_path=None, few_shot_path=None, schema_char_budget=64,
                      enable_learning=False)
    with sqlite3.connect(cfg.db_path) as db:
        db.execute('ALTER TABLE customers ADD COLUMN long_customer_description_for_schema_budget TEXT')
    context = ContextService(cfg)
    result = context.search('customers')
    assert len(result['schema']) <= 64
    assert result['omitted_tables'] == ['customers']
    assert result['sources']
    assert context.table_directory()['tables'][0]['name'] == 'customers'


def test_schema_identifiers_with_quotes_are_read_safely(tmp_path):
    p = tmp_path / 'test ?#.db'
    with sqlite3.connect(p) as db:
        db.execute('CREATE TABLE "odd""table" ("odd""column" TEXT)')
    cat = SchemaIntrospector(p).introspect()
    assert cat.tables['odd"table'].columns[0].name == 'odd"column'


def test_context_rejects_expired_deadline_and_oversized_glossary(tmp_path):
    from text2sql_agent.context import ContextService
    db_path = tiny_db(tmp_path / 'test.db')
    glossary = tmp_path / 'glossary.md'
    glossary.write_bytes(b'x' * (1024 * 1024 + 1))
    context = ContextService(AgentConfig(
        db_path=db_path, database_id='test', catalog_path=None,
        glossary_path=glossary, few_shot_path=None, enable_learning=False,
    ))
    with pytest.raises(TimeoutError, match='deadline'):
        context.search('customers', deadline=time.monotonic() - 1)
    with pytest.raises(ValueError, match='glossary.*1048576'):
        context.search('customers')


def test_context_passes_bounded_catalog_content_without_a_second_file_read(
        tmp_path, monkeypatch):
    from text2sql_agent.context import ContextService
    catalog_path = tmp_path / 'catalog.json'
    catalog_path.write_text(json.dumps({
        'tables': {'customers': {'comment': 'bounded comment', 'columns': {}}},
    }))
    context = ContextService(AgentConfig(
        db_path=tiny_db(tmp_path / 'test.db'), database_id='test',
        catalog_path=catalog_path, glossary_path=None, few_shot_path=None,
        enable_learning=False,
    ))

    def reject_unbounded_read(*args, **kwargs):
        raise AssertionError('catalog must not be read a second time')

    monkeypatch.setattr(Path, 'read_text', reject_unbounded_read)
    assert context.table_directory()['tables'][0]['description'] == 'bounded comment'


def test_agent_tools_reject_exhausted_timeout_and_forward_deadline(tmp_path, monkeypatch):
    from text2sql_agent.agent_tools import AgentTools
    from text2sql_agent.context import ContextService
    from text2sql_agent.executor import ExecutionFailure
    context = ContextService(AgentConfig(
        db_path=tiny_db(tmp_path / 'test.db'), database_id='test',
        catalog_path=None, glossary_path=None, few_shot_path=None,
        enable_learning=False,
    ))
    tools = AgentTools(context, execute=False)
    with pytest.raises(ExecutionFailure) as caught:
        tools.call('list_tables', {}, timeout_s=0)
    assert caught.value.category == 'timeout'

    captured = {}
    original = context.table_directory

    def table_directory(*, deadline=None):
        captured['deadline'] = deadline
        return original(deadline=deadline)

    monkeypatch.setattr(context, 'table_directory', table_directory)
    assert tools.call('list_tables', {}, timeout_s=1)['tables']
    assert captured['deadline'] is not None
    assert captured['deadline'] > time.monotonic()

    def timed_out(*, deadline=None):
        raise TimeoutError('context deadline exceeded')

    monkeypatch.setattr(context, 'table_directory', timed_out)
    with pytest.raises(ExecutionFailure) as caught:
        tools.call('list_tables', {}, timeout_s=1)
    assert caught.value.category == 'timeout'
